#!/usr/bin/env python3
"""Compare receipt readers on real receipts: local vision models vs OCR + rules vs cloud.

Every engine gets the same photos and must answer in the same JSON shape; the reference is
gpt-4o (cloud, used only for this sample). Results and the report stay in data/receipt-eval/
(receipts are private: nothing is published).

Run every engine with services/ourcents/.venv/bin/python:
  local-vl3b, local-vl2b   llama.cpp's llama-server (~/projects/llama.cpp, CUDA); stop Earshot
                           first (systemctl --user stop earshot-headless) — they share the GPU
  local-ocr                RapidOCR + rules (today's local reader)
  cloud-mini, reference    OpenAI gpt-4o-mini / gpt-4o (OPENAI_API_KEY)

  python eval.py run  <engine> [--limit 25]     read the sample with one engine
  python eval.py report                          compare all engines with the reference

The sample: the first --limit photos waiting in the OurCents upload queue (receipt_queue).
"""

from __future__ import annotations

import argparse
import base64
import html
import io
import json
import os
import re
import sqlite3
import sys
import time
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OUT = REPO / "data" / "receipt-eval"
MODELS = Path.home() / "projects/earshot/bench/models/llm"
VL = {
    "local-vl3b": ("Qwen2.5-VL-3B-Instruct-Q4_K_M.gguf", "mmproj-Qwen2.5-VL-3B-Instruct-Q8_0.gguf", "Qwen25VLChatHandler"),
    "local-vl2b": ("Qwen2-VL-2B-Instruct-Q4_K_M.gguf", "mmproj-Qwen2-VL-2B-Instruct-Q8_0.gguf", "Qwen25VLChatHandler"),
}
ENGINES = [*VL, "local-ocr", "cloud-mini", "reference"]
CATEGORIES = "food|restaurant|tools|maintenance|utilities|healthcare|transportation|entertainment|clothing|education|other"

PROMPT = (
    "Read this shopping receipt. Answer with one JSON object only (no other text) with these keys:\n"
    "merchant_name: the store name as printed at the top of the receipt\n"
    "purchase_date: the purchase date as YYYY-MM-DD\n"
    "total_amount: the amount actually paid (after discounts and tax), a number — not the subtotal\n"
    "currency: 3-letter code (USD, CNY, EUR, ...) from the symbols or the country of the store\n"
    "items: a list of {description, total_price} for the purchased items, names as printed\n"
    "category: one of " + CATEGORIES + "\n"
    "Use null for anything you cannot read. Do not invent values."
)


def env() -> dict:
    out = dict(os.environ)
    for line in (REPO / ".env").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out.setdefault(k.strip(), v.strip().strip('"'))
    return out


def sample(limit: int) -> list[dict]:
    """The first `limit` photos in the upload queue: {"key", "path"}."""
    e = env()
    db = (REPO / "services/ourcents" / e.get("OURCENTS_DATABASE_PATH", "../../data/ourcents.db")).resolve()
    base = (REPO / "services/ourcents" / e.get("OURCENTS_RECEIPTS_STORAGE_PATH", "../../data/receipts")).resolve()
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    rows = c.execute("SELECT id, filename, file_path FROM receipt_queue ORDER BY id LIMIT ?", (limit,)).fetchall()
    return [{"key": f"{qid:04d}-{name}", "path": str(base / rel)} for qid, name, rel in rows if (base / rel).exists()]


def jpeg_b64(path: str, long_side: int) -> str:
    from PIL import Image, ImageOps
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    img.thumbnail((long_side, long_side))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return base64.b64encode(out.getvalue()).decode()


def parse_json(text: str):
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(text[start:end + 1])
        return obj if isinstance(obj, dict) else None
    except ValueError:
        return None


# ── engines ──────────────────────────────────────────────────────────────────

def engine_vl(name: str):
    """A vision model in llama.cpp's llama-server (built with CUDA in ~/projects/llama.cpp; the
    Jetson llama-cpp-python wheel Earshot uses has no multimodal library)."""
    import atexit
    import subprocess
    import httpx
    model, mmproj, _ = VL[name]
    server = Path.home() / "projects/llama.cpp/build/bin/llama-server"
    port = 8090
    # Jetson: cudaMalloc does not reclaim the page cache (NvMap error 12) — drop it first, as
    # Earshot does before loading its model (passwordless sudo; best effort).
    subprocess.run(["sudo", "-n", "sh", "-c", "sync; echo 3 > /proc/sys/vm/drop_caches"], capture_output=True)

    def kill_me_first():  # under memory pressure the kernel ends this server, not Earshot
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("500")
    proc = subprocess.Popen(
        [str(server), "-m", str(MODELS / model), "--mmproj", str(MODELS / mmproj), "--host", "127.0.0.1",
         "--port", str(port), "-c", "4096", "-np", "1", "-ub", "256",
         "--image-max-tokens", "1024", "--fit", "on", "--no-webui", *os.environ.get("VL_EXTRA_ARGS", "").split()],
        stdout=open(OUT / f"{name}-server.log", "w"), stderr=subprocess.STDOUT, preexec_fn=kill_me_first)
    atexit.register(proc.terminate)
    for _ in range(180):
        try:
            if httpx.get(f"http://127.0.0.1:{port}/health", timeout=2).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        if proc.poll() is not None:
            raise SystemExit(f"llama-server exited — see {OUT / (name + '-server.log')}")
        time.sleep(1)
    else:
        raise SystemExit("llama-server did not become ready")

    def read(path: str):
        r = httpx.post(f"http://127.0.0.1:{port}/v1/chat/completions", timeout=300, json={
            "temperature": 0.0, "max_tokens": 700, "cache_prompt": False,
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + jpeg_b64(path, 1024)}},
                {"type": "text", "text": PROMPT}]}]})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"] or ""
    return read


def engine_ocr():
    sys.path[:0] = [str(REPO / "services/ourcents"), str(REPO)]
    from services.ai.providers import local_provider as lp

    def read(path: str):
        rules = lp.read_rules(lp.ocr_lines(Path(path).read_bytes()))
        d = rules["purchase_date"]
        return json.dumps({"merchant_name": rules["merchant_name"], "purchase_date": d.date().isoformat() if d else None,
                           "total_amount": rules["total_amount"], "currency": rules["currency"],
                           "items": [{"description": i["description"], "total_price": i["total_price"]} for i in rules["items"]],
                           "category": rules.get("store_category")}, ensure_ascii=False)
    return read


def engine_cloud(model: str):
    from openai import OpenAI
    client = OpenAI(api_key=env()["OPENAI_API_KEY"])

    reasoning = model.startswith(("gpt-5", "o3", "o4"))  # no temperature; tokens include reasoning
    extra = {"max_completion_tokens": 6000} if reasoning else {"temperature": 0, "max_tokens": 900}

    def read(path: str):
        r = client.chat.completions.create(
            model=model, response_format={"type": "json_object"}, **extra,
            messages=[{"role": "user", "content": [
                {"type": "text", "text": PROMPT},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + jpeg_b64(path, 2048), "detail": "high"}}]}])
        return r.choices[0].message.content or ""
    return read


def run(name: str, limit: int) -> None:
    photos = sample(limit)
    if not photos:
        raise SystemExit("No photos in the upload queue yet.")
    OUT.mkdir(parents=True, exist_ok=True)
    read = (engine_vl(name) if name in VL else engine_ocr() if name == "local-ocr"
            else engine_cloud(name.split(":", 1)[1]) if name.startswith("cloud:")
            else engine_cloud("gpt-4o-mini" if name == "cloud-mini" else "gpt-4o"))
    out_file = OUT / f"{name}.json"
    results = json.loads(out_file.read_text()) if out_file.exists() else {}
    for i, p in enumerate(photos, 1):
        if p["key"] in results:
            continue
        t = time.time()
        try:
            raw = read(p["path"])
        except Exception as exc:
            raw = f"ERROR: {exc}"
        results[p["key"]] = {"raw": raw, "json": parse_json(raw), "seconds": round(time.time() - t, 1), "path": p["path"]}
        out_file.write_text(json.dumps(results, ensure_ascii=False, indent=1))
        print(f"[{name}] {i}/{len(photos)} {p['key']}: {results[p['key']]['seconds']} s", flush=True)


# ── report ───────────────────────────────────────────────────────────────────

def _num(v):
    m = re.search(r"-?\d+(?:\.\d+)?", str(v).replace(",", "")) if v is not None else None
    return round(float(m.group(0)), 2) if m else None


def _date(v):
    """YYYY-MM-DD, MM/DD/YYYY, MM/DD/YY, MM-DD-YYYY → date (receipts here are US)."""
    t = str(v or "")
    m = re.search(r"(20\d\d)-(\d{1,2})-(\d{1,2})", t)
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = re.search(r"(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})", t)
        if not m:
            return None
        mo, d, y = map(int, m.groups())
        y += 2000 if y < 100 else 0
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def _name(v) -> set:
    """Distinctive words of a store name ("Market Basket" must not match "Marukai Market")."""
    generic = {"the", "inc", "store", "llc", "market", "supermarket", "supermart", "foods", "food", "wholesale",
               "restaurant", "cafe", "caffe", "us", "co", "company", "by"}
    pattern = r"[a-z0-9]+|[" + chr(0x4E00) + "-" + chr(0x9FFF) + "]"
    return {w for w in re.findall(pattern, str(v or "").lower()) if w not in generic}


def score(got: dict | None, ref: dict) -> dict:
    g = got or {}
    rn, gn = _name(ref.get("merchant_name")), _name(g.get("merchant_name"))
    items = g.get("items") if isinstance(g.get("items"), list) else []
    item_sum = sum(_num(i.get("total_price")) or 0 for i in items if isinstance(i, dict))
    total = _num(g.get("total_amount"))
    return {
        "total": total is not None and total == _num(ref.get("total_amount")),
        "date": _date(g.get("purchase_date")) is not None and _date(g.get("purchase_date")) == _date(ref.get("purchase_date")),
        "merchant": bool(rn and gn and rn & gn),
        "currency": str(g.get("currency") or "").upper() == str(ref.get("currency") or "").upper(),
        "items_add_up": bool(items) and total is not None and abs(item_sum - total) <= max(1.0, 0.15 * total),
        "json": got is not None,
    }


def report() -> None:
    """Score every engine against truth.json (read by eye from the photos) when it exists,
    else against the gpt-4o reference."""
    ref = json.loads((OUT / "reference.json").read_text())
    truth_file = OUT / "truth.json"
    if truth_file.exists():
        truth = json.loads(truth_file.read_text())
        ref = {k: {"json": v, "path": ref[k]["path"]} for k, v in truth.items() if k in ref}
        engines = [e for e in ENGINES if (OUT / f"{e}.json").exists()] + sorted(
            f.stem for f in OUT.glob("cloud:*.json"))
        against = "the photos (checked by eye)"
    else:
        engines = [e for e in ENGINES if e != "reference" and (OUT / f"{e}.json").exists()]
        against = "gpt-4o"
    data = {e: json.loads((OUT / f"{e}.json").read_text()) for e in engines}
    keys = [k for k in ref if ref[k]["json"]]
    fields = ["total", "date", "merchant", "currency", "items_add_up", "json"]
    lines = [f"Receipts compared with {against}: {len(keys)}\n",
             f"{'engine':18} " + " ".join(f"{f:>12}" for f in fields) + f" {'s/receipt':>10}"]
    for e in engines:
        s = [score(data[e].get(k, {}).get("json"), ref[k]["json"]) for k in keys]
        secs = [data[e][k]["seconds"] for k in keys if k in data[e]]
        lines.append(f"{e:18} " + " ".join(f"{sum(x[f] for x in s):>9}/{len(s):<2}" for f in fields)
                     + f" {sum(secs) / max(1, len(secs)):>10.1f}")
    table = "\n".join(lines)
    print(table)
    (OUT / "summary.txt").write_text(table + "\n")

    cells = []
    for k in keys:
        r = ref[k]["json"]
        rows = "".join(
            f"<tr><td>{e}</td>" + "".join(
                f"<td class='{'ok' if score(data[e].get(k, {}).get('json'), r)[f] else 'bad'}'>"
                f"{html.escape(str((data[e].get(k, {}).get('json') or {}).get(c, '')))}</td>"
                for f, c in (("merchant", "merchant_name"), ("date", "purchase_date"), ("total", "total_amount"), ("currency", "currency")))
            + "</tr>" for e in engines)
        img = jpeg_b64(ref[k]["path"], 700)
        cells.append(
            f"<section><img src='data:image/jpeg;base64,{img}'><div><h3>{html.escape(k)}</h3>"
            f"<table><tr><th></th><th>merchant</th><th>date</th><th>total</th><th>cur</th></tr>"
            f"<tr class='ref'><td>truth</td><td>{html.escape(str(r.get('merchant_name')))}</td><td>{r.get('purchase_date')}</td>"
            f"<td>{r.get('total_amount')}</td><td>{r.get('currency')}</td></tr>{rows}</table></div></section>")
    (OUT / "report.html").write_text(
        "<!doctype html><meta charset='utf-8'><title>Receipt readers</title><style>"
        "body{font:14px system-ui;margin:16px}pre{background:#f8fafc;padding:8px}section{display:flex;gap:16px;"
        "border-top:1px solid #e2e8f0;padding:12px 0}img{max-width:320px;max-height:520px}td,th{padding:2px 8px;"
        "text-align:left}.ok{color:#166534}.bad{color:#b91c1c;background:#fef2f2}.ref td{font-weight:600}</style>"
        f"<h1>Receipt readers vs gpt-4o</h1><pre>{html.escape(table)}</pre>" + "".join(cells))
    print(f"\nReport: {OUT / 'report.html'}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("engine", help=f"{', '.join(ENGINES)}, or cloud:<OpenAI model> (e.g. cloud:gpt-5.5)")
    r.add_argument("--limit", type=int, default=25)
    sub.add_parser("report")
    a = ap.parse_args()
    run(a.engine, a.limit) if a.cmd == "run" else report()


if __name__ == "__main__":
    main()
