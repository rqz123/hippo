"""Bulk receipt upload queue: store at once, duplicates caught, read later one at a time."""

import asyncio
import io
import os
import sys
from unittest.mock import patch

import pytest
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))

from services import receipt_queue as q  # noqa: E402
from storage.database import Database  # noqa: E402
from storage.file_storage import FileStorage  # noqa: E402


def _jpeg(color="white") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 60), color).save(out, "JPEG")
    return out.getvalue()


@pytest.fixture
def env(tmp_path):
    db = Database(str(tmp_path / "oc.db"))
    with db.get_connection() as conn:
        conn.execute("INSERT INTO families (name) VALUES ('F')")
    return db, FileStorage(base_path=str(tmp_path / "receipts"))


def test_enqueue_stores_and_catches_duplicates(env):
    db, st = env
    a = q.enqueue(db, st, 1, 1, "a.jpg", _jpeg(), "image/jpeg")
    b = q.enqueue(db, st, 1, 1, "b.jpg", _jpeg("black"), "image/jpeg")
    again = q.enqueue(db, st, 1, 1, "a copy.jpg", _jpeg(), "image/jpeg")
    assert a["status"] == b["status"] == "queued" and again["status"] == "duplicate"
    listing = q.listing(db, 1)
    assert listing["counts"] == {"queued": 2} and len(listing["items"]) == 2


def test_heic_becomes_jpeg(env):
    import pillow_heif
    pillow_heif.register_heif_opener()
    out = io.BytesIO()
    Image.new("RGB", (40, 60), "red").save(out, "HEIF")
    db, st = env
    r = q.enqueue(db, st, 1, 1, "IMG_0001.HEIC", out.getvalue(), "image/heic")
    assert r["filename"] == "IMG_0001.jpg"
    with db.get_connection() as conn:
        row = conn.execute("SELECT mime_type, file_path FROM receipt_queue").fetchone()
    assert row["mime_type"] == "image/jpeg" and st.get_file(row["file_path"])[:2] == b"\xff\xd8"


def test_reader_reads_one_and_retries_failures(env):
    db, st = env
    q.enqueue(db, st, 1, 1, "a.jpg", _jpeg(), "image/jpeg")
    q.enqueue(db, st, 1, 1, "b.jpg", _jpeg("black"), "image/jpeg")

    async def ok(self, **kw):
        return "success", 42, None

    async def busy(self, **kw):
        raise RuntimeError("local model busy")

    with patch("services.receipt_ingestion_service.ReceiptIngestionService.process_receipt_upload", ok):
        assert asyncio.run(q.read_next(db, st)) is True
    with patch("services.receipt_ingestion_service.ReceiptIngestionService.process_receipt_upload", busy):
        assert asyncio.run(q.read_next(db, st)) is False
    items = {i["filename"]: i for i in q.listing(db, 1)["items"]}
    assert items["a.jpg"]["status"] == "done" and items["a.jpg"]["receipt_id"] == 42
    assert items["b.jpg"]["status"] == "queued" and "busy" in items["b.jpg"]["error"]


def test_reader_waits_while_earshot_is_in_use(env):
    db, st = env
    q.enqueue(db, st, 1, 1, "a.jpg", _jpeg(), "image/jpeg")
    calls = []

    async def ok(self, **kw):
        calls.append(1)
        return "success", 7, None

    async def local(feature):
        return "local"

    async def busy():
        return True

    async def free():
        return False

    with patch("services.receipt_ingestion_service.ReceiptIngestionService.process_receipt_upload", ok), \
            patch("shared.local_ai.amode", local):
        with patch("shared.local_ai.earshot_busy", busy):
            assert asyncio.run(q.read_next(db, st)) is False
        assert calls == [] and q.listing(db, 1)["waiting_for_earshot"] is True
        assert q.listing(db, 1)["counts"] == {"queued": 1}
        with patch("shared.local_ai.earshot_busy", free):
            assert asyncio.run(q.read_next(db, st)) is True
    assert calls == [1] and q.listing(db, 1)["counts"] == {"done": 1}
