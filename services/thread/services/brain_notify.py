"""Tell Brain that threads are gone, so it forgets them (memory vectors, weavings).

Fire-and-forget like the Gateway's CREATE events. If Brain is down the message is lost, but
Brain also prunes memory of deleted threads at its start (GET /api/thread/hippo/thread-ids).
"""

from __future__ import annotations

import logging
import os
import threading

import httpx

logger = logging.getLogger("thread.brain")


def forget_threads(thread_ids: list[str], family_id: str | None = None) -> None:
    url = os.environ.get("BRAIN_URL", "").rstrip("/")
    key = os.environ.get("BRAIN_API_KEY", "")
    ids = [i for i in thread_ids if i]
    if not (url and key and ids):
        return

    def post():
        try:
            httpx.post(f"{url}/api/brain/events", headers={"X-API-Key": key}, timeout=3.0,
                       json={"event_action": "DELETE", "entity_type": "thread", "entity_ids": ids,
                             "family_id": family_id})
        except Exception as exc:
            logger.warning("Brain not told about %d deleted thread(s): %s", len(ids), exc)

    threading.Thread(target=post, daemon=True).start()


def remember_thread(row: dict) -> None:
    """A thread was edited: Brain embeds its new text again (same point id, so it replaces the old)."""
    url = os.environ.get("BRAIN_URL", "").rstrip("/")
    key = os.environ.get("BRAIN_API_KEY", "")
    if not (url and key and row.get("familyId")):
        return
    import json as _json
    trigger = row.get("trigger")
    acl = row.get("acl")
    event = {
        "event_action": "CREATE", "event_type": "add_thread", "service": "thread",
        "user_id": row.get("triggerSource"), "family_id": row.get("familyId"), "source": "web",
        "entities": {
            "thread_id": row["id"], "content": row.get("content") or "", "category": row.get("category"),
            "trigger": _json.loads(trigger) if isinstance(trigger, str) else trigger,
            "acl_tier": (_json.loads(acl) if isinstance(acl, str) else (acl or {})).get("tier", "shared"),
        },
    }

    def post():
        try:
            httpx.post(f"{url}/api/brain/events", headers={"X-API-Key": key}, json=event, timeout=3.0)
        except Exception as exc:
            logger.warning("Brain not told about edited thread %s: %s", row["id"], exc)

    threading.Thread(target=post, daemon=True).start()
