"""Local receipt reading: rules for totals, dates, stores and categories (no OCR, no model)."""

import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))  # shared

from services.ai.providers.local_provider import merge, read_rules

COSTCO = ["COSTCOWHOLESALE", "#423 SanJose,CA", "11/28/2026 14:32", "KSWATER40PK 5.99",
          "ORGANICEGGS24CT 8.49", "BANANAS 1.99", "SUBTOTAL 20.97", "TAX 0.00", "TOTAL $20.97",
          "VISA ****1234", "THANKYOU"]
HEMA = ["盒马鲜生（徐汇店）", "日期：2026年11月29日 18:05", "有机牛奶1L ¥15.80", "儿童感冒药 ¥28.50",
        "小计 ¥116.20", "优惠 -¥6.20", "实付金额 ¥110.00", "支付方式：微信支付"]


def test_us_receipt_total_date_store_items():
    r = read_rules(COSTCO)
    assert r["total_amount"] == 20.97 and r["currency"] == "USD"
    assert r["purchase_date"] == datetime(2026, 11, 28)
    assert r["merchant_name"] == "Costco Wholesale" and r["store_category"] == "food"
    assert [i["description"] for i in r["items"]] == ["KSWATER40PK", "ORGANICEGGS24CT", "BANANAS"]
    assert all(i["category"] == "food" for i in r["items"])


def test_chinese_receipt_paid_amount_not_subtotal_or_discount():
    r = read_rules(HEMA)
    assert r["total_amount"] == 110.00 and r["currency"] == "CNY"
    assert r["purchase_date"] == datetime(2026, 11, 29)
    cats = {i["description"]: i["category"] for i in r["items"]}
    assert cats == {"有机牛奶1L": "food", "儿童感冒药": "healthcare"}


def test_model_only_fills_unknown_items_and_store_number_is_dropped():
    r = read_rules(["BEST BUY #1021", "2026-11-27", "SONY HEADPHONES 278.00", "TOTAL 278.00"])
    assert r["merchant_name"] == "BEST BUY" and r["items"][0]["category"] is None
    out = merge(r, {0: "entertainment"})
    assert out.items[0].category.value == "entertainment" and out.total_amount == 278.00
    assert merge(r, {}).items[0].category.value == "other"  # model unavailable: still a result
