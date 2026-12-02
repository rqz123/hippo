"""Local receipt extraction: nothing leaves this machine.

1. OCR on this machine (RapidOCR / PP-OCR, onnxruntime, ~300 MB; loaded on first use, freed
   after HIPPO_MODEL_IDLE_S without use — shared/idle_model.py).
2. Rules read what they can: total, date, currency, merchant, priced lines, and the
   category of items and stores they know (keywords).
3. Only what rules cannot place goes to Earshot's loaded Qwen (shared/local_ai.py): the
   categories of the remaining items, by number — a short answer, so it stays quick.
   Totals and dates always come from the rules; the small model is not reliable with numbers.

When Earshot's model is unavailable the rule result is returned on its own (unknown items
take the store's category or "other"): still local, never a switch to the cloud.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Optional

from models.schema import (
    DeductionType, EvidenceLevel, ExpenseCategory, ReceiptExtractionResult, ReceiptItemData,
)
from services.ai.receipt_ai_provider import ReceiptAIProvider
from shared import local_ai
from shared.idle_model import IdleModel

logger = logging.getLogger("ourcents.local_receipt")

_AMOUNT = re.compile(r"(?<![\d.,])(\d{1,6}(?:,\d{3})*[.,]\d{2})(?![\d])")
_TOTAL = re.compile(r"total|amount\s*due|balance\s*due|合计|总计|總計|实付|實付|应付|應付|实收", re.I)
_NOT_TOTAL = re.compile(r"sub\s*-?total|小计|小計|tax|税|稅|saving|节省|discount|优惠|items?\s+sold|件数", re.I)
_NOT_ITEM = re.compile(
    r"total|tax|税|稅|visa|master|amex|debit|credit|card|cash|change|找零|现金|現金|小计|小計|合计|總計|总计|"
    r"实付|应付|实收|balance|tender|payment|支付|微信|支付宝|auth|approval|ref\b|saving|discount|优惠", re.I)
# OCR drops spaces, so a time is often glued to the year: "09/21/202609:41PM", "11/21/2611:42AM".
_TIME_OR_END = r"(?=\d{1,2}:\d{2}|[^\d]|$)"
_MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
_DATE_PATTERNS = (
    (re.compile(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})"), ("y", "m", "d")),
    (re.compile(r"(\d{1,2})[/-](\d{1,2})[/-](20\d{2})" + _TIME_OR_END), ("m", "d", "y")),
    (re.compile(r"(\d{1,2})[/-](\d{1,2})[/-](\d{2})" + _TIME_OR_END), ("m", "d", "yy")),
    (re.compile(r"(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|N[O0]V|DEC)[A-Z]*\.?\s*(\d{1,2}),?\s*(20\d{2})", re.I),
     ("mon", "d", "y")),
)
_NOT_PURCHASE_DATE = re.compile(r"expire|polic|return|valid|until|exp\b|有效期", re.I)
_CJK_RANGE = "一-鿿"
_CJK = re.compile(f"[{_CJK_RANGE}]")
_NOT_LETTER = re.compile(f"[^A-Za-z{_CJK_RANGE}]")
_CATEGORIES = {c.value for c in ExpenseCategory}

# Known stores: (keywords, clean name, category). Spaces are ignored (OCR drops them).
_STORES = [
    (("costco",), "Costco Wholesale", "food"), (("walmart",), "Walmart", "food"),
    (("safeway",), "Safeway", "food"), (("traderjoe",), "Trader Joe's", "food"),
    (("wholefoods",), "Whole Foods Market", "food"), (("99ranch",), "99 Ranch Market", "food"),
    (("cvs",), "CVS Pharmacy", "healthcare"), (("walgreens",), "Walgreens", "healthcare"),
    (("homedepot",), "The Home Depot", "tools"), (("lowe's", "lowes"), "Lowe's", "tools"),
    (("starbucks",), "Starbucks", "restaurant"), (("mcdonald",), "McDonald's", "restaurant"),
    (("chevron",), "Chevron", "transportation"), (("marukai",), "Marukai Market", "food"),
    (("hmart", "h-mart"), "H Mart", "food"), (("t&tsupermarket", "tntsupermarket", "t&t"), "T&T Supermarket", "food"),
    (("marinafoods",), "Marina Foods", "food"), (("ranchmarket", "99ranch"), "99 Ranch Market", "food"),
    (("howdoersgetmoredone",), "The Home Depot", "tools"), (("ranch99",), "99 Ranch Market", "food"),
]
_STORE_NAMES = {name for _, name, _ in _STORES}
# (keywords, category) — first match wins, so specific before general.
_STORE_KINDS = [
    (("药房", "药店", "pharmacy"), "healthcare"),
    (("加油", "石化", "石油", "gasstation"), "transportation"),
    (("餐厅", "饭店", "酒家", "餐馆", "咖啡", "茶饮", "restaurant", "cafe", "grill", "pizza"), "restaurant"),
    (("超市", "鲜生", "生鲜", "菜市场", "便利店", "market", "grocery", "supermarket", "foods"), "food"),
    (("五金", "hardware"), "tools"),
    (("书店", "bookstore"), "education"),
]
_ITEM_KINDS = [
    (("药", "医", "诊", "牙", "维生素", "口罩", "创可贴", "pharm", "medic", "vitamin", "tylenol", "advil",
      "ibuprofen", "bandage"), "healthcare"),
    (("加油", "汽油", "停车", "过路", "地铁", "打车", "gasoline", "unleaded", "parking", "toll"), "transportation"),
    (("衣", "裤", "裙", "鞋", "袜", "外套", "shirt", "pants", "jeans", "shoes", "socks", "jacket", "dress"),
     "clothing"),
    (("书", "课", "文具", "笔记本", "book", "tuition", "pencil", "notebook", "crayon"), "education"),
    (("电影", "门票", "游戏", "玩具", "movie", "ticket", "game", "toy"), "entertainment"),
    (("螺丝", "工具", "电池", "灯泡", "screw", "tool", "battery", "bulb", "tape", "drill"), "tools"),
    (("纸巾", "洗衣", "清洁", "垃圾袋", "tissue", "detergent", "towel", "trashbag", "cleaner"), "maintenance"),
    (("奶", "蛋", "鸡", "鸭", "鱼", "虾", "肉", "菜", "果", "米", "面", "油", "盐", "糖", "饮料", "茶", "咖啡",
      "水", "包子", "零食", "豆", "milk", "egg", "banana", "apple", "water", "bread", "meat", "chicken", "beef",
      "pork", "fish", "salmon", "shrimp", "fruit", "veg", "rice", "juice", "coffee", "snack", "cheese",
      "yogurt", "butter", "organic", "lettuce", "tomato", "onion", "berr", "avocado", "cereal", "pasta"),
     "food"),
]


def _load_ocr():
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR()


_ocr = IdleModel("local OCR", _load_ocr)


def ocr_lines(image: bytes) -> list[str]:
    """Text lines top to bottom; boxes on the same row (item + price) are joined."""
    result, _ = _ocr.get()(image)
    boxes = []
    for box, text, _score in result or []:
        ys = [p[1] for p in box]
        boxes.append(((min(ys) + max(ys)) / 2, max(ys) - min(ys), min(p[0] for p in box), text.strip()))
    boxes.sort()
    rows: list[list] = []
    for cy, h, x, text in boxes:
        if rows and abs(cy - rows[-1][0]) < max(h, rows[-1][1]) * 0.6:
            rows[-1][2].append((x, text))
        else:
            rows.append([cy, h, [(x, text)]])
    return [" ".join(t for _, t in sorted(parts)) for _, _, parts in rows if parts]


def _money(s: str) -> float:
    if re.fullmatch(r"\d{1,3}(,\d{3})+\.\d{2}", s):
        s = s.replace(",", "")
    return float(s.replace(",", "."))


def _date(lines: list[str]) -> Optional[datetime]:
    """The purchase date: the date printed most often (receipts repeat it at the top and with the
    card payment), never one on a return-policy / expiry line, never in the future."""
    found: list[datetime] = []
    latest = datetime.now() + timedelta(days=1)
    for line in lines:
        if _NOT_PURCHASE_DATE.search(line):
            continue
        for pattern, order in _DATE_PATTERNS:
            for m in pattern.finditer(line):
                v = dict(zip(order, m.groups()))
                try:
                    month = (_MONTHS.index(v["mon"].upper().replace("0", "O")[:3]) + 1) if "mon" in v else int(v["m"])
                    year = int(v["y"]) if "y" in v else 2000 + int(v["yy"])
                    d = datetime(year, month, int(v["d"]))
                except (ValueError, KeyError):
                    continue
                if d <= latest:
                    found.append(d)
    if not found:
        return None
    return max(found, key=lambda d: (found.count(d), -found.index(d)))


def _currency(text: str) -> str:
    if re.search(r"[¥￥]|元|RMB|CNY", text):
        return "CNY"
    if "€" in text or "EUR" in text:
        return "EUR"
    if "£" in text or "GBP" in text:
        return "GBP"
    if "$" in text or "USD" in text:
        return "USD"
    return "CNY" if _CJK.search(text) else "USD"


def _kind(text: str, table) -> Optional[str]:
    t = text.lower().replace(" ", "")
    for words, kind in table:
        if any(w in t for w in words):
            return kind
    return None


def _store(merchant: str, lines: list[str]) -> tuple[str, Optional[str]]:
    """(clean merchant name, store category) from the store tables."""
    head = "".join(lines[:4]).lower().replace(" ", "")
    every = "".join(lines).lower().replace(" ", "")  # the logo is often not text; the name is in the footer
    for text in (head, every):
        for words, name, kind in _STORES:
            if any(w in text for w in words):
                return name, kind
    return merchant, _kind(head, _STORE_KINDS)


def read_rules(lines: list[str]) -> dict:
    """What rules can read from the OCR lines."""
    total = None
    for line in lines:
        if _TOTAL.search(line) and not _NOT_TOTAL.search(line):
            amounts = _AMOUNT.findall(line)
            if amounts:
                total = _money(amounts[-1])
                break
    total_on_line = total is not None
    all_amounts = [_money(a) for line in lines for a in _AMOUNT.findall(line)]
    if total is None and all_amounts:
        total = max(all_amounts)
    merchant = ""
    for line in lines[:5]:
        if len(_NOT_LETTER.sub("", line)) >= 3 and not _AMOUNT.search(line) and not line.lstrip().startswith("#"):
            merchant = re.sub(r"\s*(#|No\.?\s*)\d+.*$", "", line.strip())  # store number
            break
    items = []
    for line in lines:
        amounts = _AMOUNT.findall(line)
        if not amounts or _NOT_ITEM.search(line):
            continue
        name = _AMOUNT.sub("", line).strip(" $¥￥:：-*")
        if len(_NOT_LETTER.sub("", name)) >= 2:
            items.append({"description": name, "total_price": _money(amounts[-1]),
                          "category": _kind(name, _ITEM_KINDS)})
    merchant, store_kind = _store(merchant, lines)
    purchase_date = _date(lines)
    # Measured on 25 hand-checked receipts (2026-12-01): every receipt the rules got wrong had
    # at least one of these; about a third of the receipts are marked.
    doubts = [name for name, unsure in (("store", merchant not in _STORE_NAMES),
                                        ("total", not total_on_line),
                                        ("date", purchase_date is None)) if unsure]
    return {"merchant_name": merchant, "store_category": store_kind, "purchase_date": purchase_date,
            "total_amount": total, "currency": _currency("\n".join(lines)), "items": items, "doubts": doubts}


_SYSTEM = (
    "You sort purchases from a shopping receipt into categories. Categories: "
    + ", ".join(sorted(_CATEGORIES)) + ". Reply with JSON: "
    '{"categories": {"<item number>": "<category>", ...}} for every numbered item.'
)


async def _ask_model(merchant: str, unknown: list[tuple[int, str]]) -> dict[int, str]:
    """Categories of the items rules could not place: {item index: category}."""
    listing = "\n".join(f"{n}. {desc}" for n, desc in unknown)
    messages = [{"role": "system", "content": _SYSTEM},
                {"role": "user", "content": f"Store: {merchant or 'unknown'}\nItems:\n{listing}"}]
    if await local_ai.earshot_busy():  # never take Earshot's model from captions / a conversation
        logger.info("Earshot is in use: receipt categories from rules only")
        return {}
    try:
        text = await local_ai.achat(messages, {"type": "json_object"}, max_tokens=40 + 12 * len(unknown),
                                    temperature=0.0)
        got = json.loads(text).get("categories") or {}
        return {int(k): v for k, v in got.items() if str(k).isdigit() and v in _CATEGORIES}
    except local_ai.LocalUnavailable:
        logger.warning("Earshot's model unavailable: receipt categories from rules only")
    except (ValueError, TypeError, AttributeError) as exc:
        logger.warning("local model returned no usable categories: %s", exc)
    return {}


def merge(rules: dict, model_categories: dict[int, str]) -> ReceiptExtractionResult:
    total = rules["total_amount"]
    if total is None:  # keep the receipt (marked) so a person or the cloud check can fill it in
        total = 0.0
        rules = {**rules, "doubts": sorted(set(rules.get("doubts") or []) | {"total"})}
    store_kind = rules.get("store_category")
    items, spent = [], {}
    for n, it in enumerate(rules["items"]):
        cat = it.get("category") or model_categories.get(n) or store_kind or "other"
        items.append(ReceiptItemData(description=it["description"][:120], total_price=it["total_price"],
                                     category=ExpenseCategory(cat)))
        spent[cat] = spent.get(cat, 0) + it["total_price"]
    overall = store_kind or (max(spent, key=spent.get) if spent else "other")
    known = sum(1 for n, it in enumerate(rules["items"]) if it.get("category") or n in model_categories)
    doubts = rules.get("doubts") or []
    confidence = 0.5 + 0.2 * (rules["purchase_date"] is not None) + 0.2 * (known == len(items))
    if doubts:
        confidence = min(confidence, 0.6)
    return ReceiptExtractionResult(
        merchant_name=(rules["merchant_name"] or "Unknown merchant")[:120],
        purchase_date=rules["purchase_date"] or datetime.now(),
        total_amount=total,
        currency=rules["currency"],
        items=items,
        confidence_score=round(confidence, 2),
        category_suggestion=ExpenseCategory(overall),
        tax_deductible=False,
        deduction_type=DeductionType.NONE,
        deduction_evidence="",
        evidence_level=EvidenceLevel.NONE,
        doubts=doubts,
        read_by="local",
    )


class LocalReceiptProvider(ReceiptAIProvider):
    """OCR + rules + Earshot's Qwen, all on this machine."""

    async def extract_receipt_data(self, image_content: bytes, mime_type: str) -> ReceiptExtractionResult:
        lines = await asyncio.to_thread(ocr_lines, image_content)
        if not lines:
            raise ValueError("no text found on the image")
        rules = read_rules(lines)
        unknown = [(n, it["description"]) for n, it in enumerate(rules["items"]) if not it["category"]]
        logger.info("local receipt: %d lines, total=%s date=%s, %d item(s), %d for the model",
                    len(lines), rules["total_amount"], rules["purchase_date"], len(rules["items"]), len(unknown))
        return merge(rules, await _ask_model(rules["merchant_name"], unknown) if unknown else {})

    def validate_configuration(self) -> bool:
        return True

    @property
    def provider_name(self) -> str:
        return "local"
