"""Deleting a thread makes Brain forget it: memory points in every mode, its weavings, the pool."""

import os
import sys
import tempfile
from unittest.mock import MagicMock, patch

os.environ["QDRANT_URL"] = ":memory:"
os.environ["BRAIN_DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/brain.db"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))

from sqlalchemy import insert, select  # noqa: E402

from database import create_tables, engine, weavings  # noqa: E402
from services import active_pool, forget, qdrant_service  # noqa: E402


def _setup():
    create_tables()
    qdrant_service.ensure_collections()
    client = qdrant_service._get_client()
    from qdrant_client.models import Distance, VectorParams
    for name in ("threads_all", "threads_all_local"):
        if name not in qdrant_service._existing(client):
            client.create_collection(name, vectors_config=VectorParams(size=4, distance=Distance.COSINE))
    for tid in ("keep", "gone"):
        for mode in ("cloud", "local"):
            name = qdrant_service.collection("threads_all", mode)
            size = client.get_collection(name).config.params.vectors.size
            qdrant_service.upsert_thread("fam", tid, [0.1] * size, {"content": tid}, mode=mode)
        active_pool.add(f"thread:{tid}", "fam", "thread")
    with engine.connect() as conn:
        conn.execute(insert(weavings).values(id="w-gone", family_id="fam", source_thread_id="gone",
                                             status="proposed", created_at="2026-12-01"))
        conn.commit()


def test_delete_event_forgets_everywhere_and_prune_catches_the_rest():
    _setup()
    assert qdrant_service.stored_thread_ids() == {"keep", "gone"}
    assert forget.forget_threads(["gone"]) == 2  # one point per mode
    assert qdrant_service.stored_thread_ids() == {"keep"}
    assert all(n["id"] != "thread:gone" for n in active_pool.get_family_nodes("fam"))
    with engine.connect() as conn:
        assert conn.execute(select(weavings.c.id)).first() is None

    ok = MagicMock(status_code=200, json=lambda: {"ids": []})
    with patch("services.forget.httpx.get", return_value=ok):
        forget.prune_deleted_threads()
    assert qdrant_service.stored_thread_ids() == set()

    with patch("services.forget.httpx.get", side_effect=RuntimeError("thread down")):
        assert forget.prune_deleted_threads() == 0  # Thread not answering: forget nothing
