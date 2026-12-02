"""Forget deleted threads: memory points (Qdrant, every mode), weavings and the active pool.

Thread tells Brain when it deletes threads (event_action DELETE). Because that message can be
lost (Brain down), Brain also compares its memory with Thread's list of ids at start and daily.
"""

from __future__ import annotations

import logging

import httpx
from sqlalchemy import delete

from config import get_settings
from database import engine, weavings
from services import active_pool, qdrant_service

logger = logging.getLogger("brain.forget")


def forget_threads(thread_ids: list[str]) -> int:
    ids = [t for t in thread_ids if t]
    if not ids:
        return 0
    removed = qdrant_service.delete_threads(ids)
    with engine.connect() as conn:
        conn.execute(delete(weavings).where(weavings.c.source_thread_id.in_(ids)))
        conn.commit()
    active_pool.remove([f"thread:{t}" for t in ids])
    logger.info("Forgot %d deleted thread(s) (%d memory point(s))", len(ids), removed)
    return removed


def prune_deleted_threads() -> int:
    """Forget threads that no longer exist in Thread. Does nothing when Thread does not answer."""
    s = get_settings()
    try:
        r = httpx.get(f"{s.thread_url}/hippo/thread-ids", headers={"X-Hippo-API-Key": s.thread_api_key},
                      timeout=5.0)
        r.raise_for_status()
        existing = set(r.json()["ids"])
    except Exception as exc:
        logger.warning("Memory prune skipped, thread ids unavailable: %s", exc)
        return 0
    gone = sorted(qdrant_service.stored_thread_ids() - existing)
    return forget_threads(gone) if gone else 0
