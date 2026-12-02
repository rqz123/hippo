"""Unsure receipts: the local reader marks them; the cloud model reads them only when the
"receipt_check" switch is on or a person asks for one receipt."""

import asyncio
import io
import os
import sys
from datetime import datetime
from unittest.mock import patch

import pytest
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))

from models.schema import ExpenseCategory, ReceiptExtractionResult, ReceiptItemData  # noqa: E402
from services import ai  # noqa: E402
from services.ai.providers.local_provider import merge, read_rules  # noqa: E402
from services.receipt_ingestion_service import ReceiptIngestionService  # noqa: E402
from storage.database import Database  # noqa: E402
from storage.file_storage import FileStorage  # noqa: E402


def _result(merchant, total, doubts=(), read_by="local"):
    return ReceiptExtractionResult(
        merchant_name=merchant, purchase_date=datetime(2026, 11, 7), total_amount=total,
        items=[ReceiptItemData(description="MILK", total_price=total, category=ExpenseCategory.FOOD)],
        confidence_score=0.6, category_suggestion=ExpenseCategory.FOOD,
        doubts=list(doubts), read_by=read_by)


def test_rules_mark_what_they_are_unsure_of():
    sure = read_rules(["COSTCOWHOLESALE", "11/28/2026", "BANANAS 1.99", "TOTAL $1.99"])
    assert sure["doubts"] == []
    unsure = read_rules(["Corner Shop", "BANANAS 1.99", "EGGS 3.49"])
    assert unsure["doubts"] == ["store", "total", "date"]
    out = merge(read_rules(["Corner Shop", "no amounts here"]), {})
    assert out.total_amount == 0.0 and "total" in out.doubts and out.confidence_score <= 0.6


class _Fake:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, 0

    async def extract_receipt_data(self, image, mime):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result


def _run(switch, local, cloud):
    provider = ai.SettingProvider()
    provider._providers = {"local": local, "cloud": cloud}

    async def amode(feature):
        return {"vision": "local", "receipt_check": switch}[feature]

    with patch.object(ai.local_ai, "amode", amode):
        return asyncio.run(provider.extract_receipt_data(b"img", "image/jpeg"))


def test_switch_off_keeps_the_photo_at_home():
    cloud = _Fake(_result("Example Market", 19.50, read_by="cloud:gpt-5.6-terra"))
    got = _run("local", _Fake(_result("SHOP 0000", 20.00, ["store"])), cloud)
    assert got.doubts == ["store"] and got.read_by == "local" and cloud.calls == 0


def test_switch_on_checks_only_unsure_receipts():
    cloud = _Fake(_result("Example Market", 19.50, read_by="cloud:gpt-5.6-terra"))
    got = _run("cloud", _Fake(_result("SHOP 0000", 20.00, ["store"])), cloud)
    assert got.total_amount == 19.50 and got.read_by == "cloud:gpt-5.6-terra"
    sure = _run("cloud", _Fake(_result("Costco Wholesale", 20.97)), cloud)
    assert sure.read_by == "local" and cloud.calls == 1
    failed = _run("cloud", _Fake(_result("SHOP 0000", 20.00, ["store"])), _Fake(error=RuntimeError("offline")))
    assert failed.read_by == "local" and failed.doubts == ["store"]


def test_settings_unreachable_means_switch_off():
    assert ai.local_ai._pick({}, "receipt_check") == "local"
    assert ai.local_ai._pick({}, "vision") == "local"  # the photo stays home on a guess


@pytest.fixture
def svc(tmp_path):
    db = Database(str(tmp_path / "oc.db"))
    with db.get_connection() as conn:
        conn.execute("INSERT INTO families (name) VALUES ('F')")
        conn.execute("INSERT INTO users (username, email, password_hash) VALUES ('u', 'u@x', 'x')")
    return ReceiptIngestionService(db, FileStorage(base_path=str(tmp_path / "receipts")))


def _jpeg() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 60), "white").save(out, "JPEG")
    return out.getvalue()


def test_person_asks_cloud_check_of_one_receipt(svc):
    svc.ai_provider = _Fake(_result("SHOP 0000", 20.00, ["store", "total"]))
    _, rid, _ = asyncio.run(svc.process_receipt_upload(1, 1, _jpeg(), "a.jpg", "image/jpeg"))
    d = svc.get_receipt_details(1, rid)
    assert d["doubts"] == "store,total" and d["read_by"] == "local"

    terra = _Fake(_result("Example Market", 19.50, read_by="cloud:gpt-5.6-terra"))
    with patch.object(ai, "cloud_checker", lambda: terra):
        out = asyncio.run(svc.cloud_check(1, rid))
    assert out["before"]["total_amount"] == 20.00 and out["after"]["total_amount"] == 19.50
    d = svc.get_receipt_details(1, rid)
    assert d["doubts"] is None and d["read_by"] == "cloud:gpt-5.6-terra" and d["total_amount"] == 19.50

    svc.update_receipt_status(1, rid, __import__("models.schema").schema.ReceiptStatus.CONFIRMED)
    with patch.object(ai, "cloud_checker", lambda: terra), pytest.raises(PermissionError):
        asyncio.run(svc.cloud_check(1, rid))
    with pytest.raises(LookupError):
        asyncio.run(svc.cloud_check(1, 999))
