"""Bulk receipt upload: photos are stored and queued at once, read later one at a time.

Upload returns in seconds (no AI during the request). A reader task takes queued photos and
runs them through the normal ingestion (ReceiptIngestionService.process_receipt_upload), which
creates `pending_confirmation` receipts for review in the web Receipts page.

The reader runs only when OURCENTS_QUEUE_READER=1: the local vision model that reads them
(Qwen2.5-VL on Earshot, when Earshot is idle) is switched on separately; until then photos wait.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
from pathlib import Path

logger = logging.getLogger("ourcents.queue")

_HEIC = ("image/heic", "image/heif")


def _to_jpeg_if_heic(content: bytes, filename: str, mime_type: str) -> tuple[bytes, str, str]:
    """iPhone photos (HEIC) → JPEG, so every reader and the browser can open them."""
    if mime_type.lower() not in _HEIC and not filename.lower().endswith((".heic", ".heif")):
        return content, filename, mime_type
    import pillow_heif
    from PIL import Image
    pillow_heif.register_heif_opener()
    out = io.BytesIO()
    Image.open(io.BytesIO(content)).convert("RGB").save(out, "JPEG", quality=92)
    return out.getvalue(), Path(filename).with_suffix(".jpg").name, "image/jpeg"


def enqueue(db, storage, family_id: int, user_id: int, filename: str, content: bytes, mime_type: str) -> dict:
    """Store one photo and queue it. {"id", "status": queued|duplicate, "filename"}."""
    content, filename, mime_type = _to_jpeg_if_heic(content, filename, mime_type)
    content_hash = storage.compute_file_hash(content)
    with db.get_connection() as conn:
        seen = conn.execute(
            "SELECT id, status FROM receipt_queue WHERE content_hash=? AND family_id=?", (content_hash, family_id)
        ).fetchone()
        if seen:
            return {"id": seen["id"], "status": "duplicate", "filename": filename, "of": seen["id"]}
        if conn.execute("SELECT 1 FROM upload_files WHERE content_hash=? AND family_id=?",
                        (content_hash, family_id)).fetchone():
            return {"id": None, "status": "duplicate", "filename": filename}
    ext = Path(filename).suffix.lower() or ".jpg"
    rel = f"queue/{family_id}/{content_hash}{ext}"
    storage.save_file(content, rel)
    with db.get_connection() as conn:
        cur = conn.execute(
            "INSERT INTO receipt_queue (family_id, user_id, filename, content_hash, mime_type, file_path) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (family_id, user_id, filename, content_hash, mime_type, rel),
        )
        qid = cur.lastrowid
    logger.info("queued receipt photo %s as #%s", filename, qid)
    return {"id": qid, "status": "queued", "filename": filename}


def listing(db, family_id: int, limit: int = 500) -> dict:
    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT id, filename, status, receipt_id, error, created_at, updated_at FROM receipt_queue "
            "WHERE family_id=? ORDER BY id DESC LIMIT ?", (family_id, limit)
        ).fetchall()
        counts = dict(conn.execute(
            "SELECT status, COUNT(*) FROM receipt_queue WHERE family_id=? GROUP BY status", (family_id,)
        ).fetchall())
    return {"items": [dict(r) for r in rows], "counts": counts, "reader": reader_enabled(),
            "waiting_for_earshot": _waiting}


_waiting = False  # the reader is waiting for Earshot to finish


async def _wait_for_earshot() -> bool:
    """Reading locally shares Earshot's model and memory: while Earshot is in use, photos wait."""
    global _waiting
    from shared import local_ai
    busy = await local_ai.amode("vision") == "local" and await local_ai.earshot_busy()
    if busy != _waiting:
        logger.info("Earshot is in use: receipts wait" if busy else "Earshot is free: reading receipts")
    _waiting = busy
    return busy


def reader_enabled() -> bool:
    return os.environ.get("OURCENTS_QUEUE_READER", "0") == "1"


def _set(db, qid: int, **fields) -> None:
    cols = ", ".join(f"{k}=?" for k in fields)
    with db.get_connection() as conn:
        conn.execute(f"UPDATE receipt_queue SET {cols}, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                     (*fields.values(), qid))


async def read_next(db, storage) -> bool:
    """Read the oldest queued photo. True when one was handled (try again at once)."""
    from services.receipt_ingestion_service import ReceiptIngestionService
    with db.get_connection() as conn:
        row = conn.execute("SELECT * FROM receipt_queue WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
    if row is None:
        return False
    if await _wait_for_earshot():
        return False
    _set(db, row["id"], status="reading", attempts=row["attempts"] + 1)
    content = storage.get_file(row["file_path"])
    try:
        svc = ReceiptIngestionService(db, storage)
        status, receipt_id, _info = await svc.process_receipt_upload(
            family_id=row["family_id"], user_id=row["user_id"], file_content=content,
            filename=row["filename"], mime_type=row["mime_type"])
    except Exception as exc:  # the reader was busy or failed: try again later, give up after 3
        failed = row["attempts"] + 1 >= 3
        _set(db, row["id"], status="failed" if failed else "queued", error=str(exc)[:500])
        logger.warning("reading queued receipt #%s failed (%s): %s", row["id"], row["attempts"] + 1, exc)
        return False
    _set(db, row["id"], status="duplicate" if status == "duplicate_hash" else "done",
         receipt_id=receipt_id, error=None)
    storage.delete_file(row["file_path"])  # ingestion keeps its own copy with the receipt
    logger.info("queued receipt #%s read: %s receipt=%s", row["id"], status, receipt_id)
    return True


async def reader_loop(db, storage, pause_s: float = 15.0) -> None:
    """Background task: work through the queue; wait when it is empty or the reader is busy."""
    with db.get_connection() as conn:  # photos left 'reading' by a restart go back to the queue
        conn.execute("UPDATE receipt_queue SET status='queued' WHERE status='reading'")
    while True:
        try:
            if reader_enabled() and await read_next(db, storage):
                continue
        except Exception:
            logger.exception("receipt queue reader")
        await asyncio.sleep(pause_s)
