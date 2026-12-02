"""Dashboard stats: a year or a month, by month / year / category / store, confirmed or with pending."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))

from services.dashboard_service import receipt_stats  # noqa: E402
from storage.database import Database  # noqa: E402


def _db(tmp_path):
    db = Database(str(tmp_path / "oc.db"))
    rows = [("Shop A", "2026-11-03", 10.0, "food", "confirmed"), ("Shop A", "2026-11-20", 30.0, "food", "confirmed"),
            ("Shop B", "2026-10-05", 50.0, "tools", "confirmed"), ("Shop C", "2026-11-07", 5.0, "food", "pending"),
            ("Shop D", "2026-11-08", 99.0, "food", "duplicate_suspected"), ("Shop A", "2025-12-30", 7.0, "food", "confirmed")]
    with db.get_connection() as conn:
        conn.execute("INSERT INTO families (name) VALUES ('F')")
        conn.execute("INSERT INTO users (username, email, password_hash) VALUES ('u', 'u@x', 'x')")
        for i, (m, d, amt, cat, st) in enumerate(rows, 1):
            conn.execute("INSERT INTO upload_files (family_id, user_id, filename, content_hash, file_size, mime_type, storage_path) "
                         "VALUES (1, 1, 'f', ?, 1, 'image/jpeg', '')", (f"h{i}",))
            conn.execute("INSERT INTO receipts (family_id, user_id, upload_file_id, merchant_name, merchant_normalized, "
                         "purchase_date, total_amount, currency, category, status, confidence_score) "
                         "VALUES (1, 1, ?, ?, ?, ?, ?, 'USD', ?, ?, 0.9)", (i, m, m.lower(), d, amt, cat, st))
    return db


def test_year_month_and_breakdowns(tmp_path):
    db = _db(tmp_path)
    r = receipt_stats(db, 1)  # the latest year with receipts
    assert r["year"] == 2026 and r["summary"]["count"] == 3 and r["summary"]["total"] == 90.0
    assert [y["year"] for y in r["by_year"]] == [2026, 2025]
    assert r["by_month"][10]["count"] == 2 and r["by_month"][9]["total"] == 50.0 and len(r["by_month"]) == 12
    nov = receipt_stats(db, 1, 2026, 11)
    assert nov["summary"]["count"] == 2 and nov["top_stores"][0] == {"merchant_name": "Shop A", "count": 2, "total": 40.0}
    assert nov["waiting_for_confirmation"] == 1


def test_pending_only_on_request_and_duplicates_never(tmp_path):
    db = _db(tmp_path)
    nov = receipt_stats(db, 1, 2026, 11, include_pending=True)
    assert nov["summary"]["count"] == 3 and nov["summary"]["unconfirmed"] == 1
    assert all(s["merchant_name"] != "Shop D" for s in nov["top_stores"])
