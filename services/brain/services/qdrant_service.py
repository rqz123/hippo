import logging
import threading
import uuid
from typing import Any

from config import get_settings

logger = logging.getLogger("brain.qdrant")

_client = None
_VECTOR_SIZE = 1536  # cloud (OpenAI); the local model's size: embedding_service.DIMENSIONS
_COLLECTIONS = ("threads_all", "ourcents_expenses")
_MODES = ("cloud", "local")


def collection(base: str, mode: str) -> str:
    """Vectors of different embedding models cannot be compared, so every mode has its own
    collections. Cloud keeps the original names (existing data), local adds "_local"."""
    return base if mode == "cloud" else f"{base}_{mode}"


def _mode(mode: str | None) -> str:
    """The given mode, or the current AI setting (which also starts a pending re-index)."""
    if mode is None:
        from services import embedding_service
        mode = embedding_service.mode()
        reindex_in_background(mode)
    return mode

# Per-category cosine similarity thresholds for cross-category Weaving search
CATEGORY_THRESHOLDS: dict[str, float] = {
    "pro":     0.80,
    "life":    0.72,
    "emo":     0.65,
    "routine": 0.75,
}


def _get_client():
    """
    Return a Qdrant client. Three modes based on QDRANT_URL:
      - ":memory:"           → in-process in-memory (ephemeral, great for dev/test)
      - "local:///some/path" → in-process persistent file storage (no server needed)
      - "http://host:port"   → remote Qdrant server (Docker / production)
    """
    global _client
    if _client is None:
        from qdrant_client import QdrantClient
        url = get_settings().qdrant_url
        if url == ":memory:":
            _client = QdrantClient(":memory:")
            logger.info("Qdrant: in-memory mode")
        elif url.startswith("local://"):
            path = url[len("local://"):]  # strip "local://"
            _client = QdrantClient(path=path)
            logger.info("Qdrant: local file mode at %s", path)
        else:
            _client = QdrantClient(url=url, timeout=10)
            logger.info("Qdrant: remote server at %s", url)
    return _client


def ensure_collections() -> None:
    """Create Qdrant collections if they don't exist yet. Migrate threads_life → threads_all."""
    if not get_settings().qdrant_enabled:
        return
    from qdrant_client.models import VectorParams, Distance, PayloadSchemaType
    try:
        client = _get_client()
        existing = {c.name for c in client.get_collections().collections}

        # Migrate: threads_life was the old name; re-create points under threads_all
        if "threads_life" in existing and "threads_all" not in existing:
            logger.info("Migrating threads_life → threads_all")
            client.create_collection(
                collection_name="threads_all",
                vectors_config=VectorParams(size=_VECTOR_SIZE, distance=Distance.COSINE),
            )
            client.create_payload_index("threads_all", "family_id", PayloadSchemaType.KEYWORD)
            client.create_payload_index("threads_all", "lock_status", PayloadSchemaType.KEYWORD)
            client.create_payload_index("threads_all", "category", PayloadSchemaType.KEYWORD)
            # Copy all points from the old collection
            offset = None
            while True:
                results, next_offset = client.scroll(
                    "threads_life", limit=100, offset=offset, with_payload=True, with_vectors=True
                )
                if results:
                    from qdrant_client.models import PointStruct
                    client.upsert(
                        "threads_all",
                        points=[
                            PointStruct(
                                id=r.id,
                                vector=r.vector,
                                payload={**(r.payload or {}), "node_type": "thread"},
                            )
                            for r in results
                        ],
                    )
                if next_offset is None:
                    break
                offset = next_offset
            client.delete_collection("threads_life")
            logger.info("Migration threads_life → threads_all complete")
            existing = {c.name for c in client.get_collections().collections}

        from services.embedding_service import DIMENSIONS
        for mode, base in ((m, b) for m in _MODES for b in _COLLECTIONS):
            name = collection(base, mode)
            if name not in existing:
                client.create_collection(
                    collection_name=name,
                    vectors_config=VectorParams(size=DIMENSIONS[mode], distance=Distance.COSINE),
                )
                client.create_payload_index(name, "family_id", PayloadSchemaType.KEYWORD)
                client.create_payload_index(name, "lock_status", PayloadSchemaType.KEYWORD)
                if base == "threads_all":
                    client.create_payload_index(name, "category", PayloadSchemaType.KEYWORD)
                    client.create_payload_index(name, "acl_tier", PayloadSchemaType.KEYWORD)
                logger.info("Created Qdrant collection: %s", name)
        # Ensure acl_tier index exists on threads_all for existing deployments
        try:
            if "threads_all" in {c.name for c in client.get_collections().collections}:
                client.create_payload_index("threads_all", "acl_tier", PayloadSchemaType.KEYWORD)
        except Exception:
            pass
    except Exception as exc:
        logger.error("Qdrant ensure_collections failed: %s", exc)


def upsert_thread(
    family_id: str,
    thread_id: str,
    embedding: list[float],
    payload: dict[str, Any],
    mode: str | None = None,
) -> None:
    if not get_settings().qdrant_enabled:
        return
    from qdrant_client.models import PointStruct
    try:
        client = _get_client()
        mode = _mode(mode)
        point_id = _stable_uuid(thread_id)
        full_payload = {
            **payload,
            "family_id": family_id,
            "thread_id": thread_id,
            "node_type": "thread",
            "lock_status": "ready",
        }
        client.upsert(
            collection("threads_all", mode),
            points=[PointStruct(id=point_id, vector=embedding, payload=full_payload)],
        )
    except Exception as exc:
        logger.error("upsert_thread failed for %s: %s", thread_id, exc)


def upsert_expense(
    family_id: str,
    expense_id: str,
    embedding: list[float],
    payload: dict[str, Any],
    mode: str | None = None,
) -> None:
    if not get_settings().qdrant_enabled:
        return
    from qdrant_client.models import PointStruct
    try:
        client = _get_client()
        mode = _mode(mode)
        point_id = _stable_uuid(expense_id)
        full_payload = {
            **payload,
            "family_id": family_id,
            "expense_id": expense_id,
            "lock_status": "ready",
        }
        client.upsert(
            collection("ourcents_expenses", mode),
            points=[PointStruct(id=point_id, vector=embedding, payload=full_payload)],
        )
    except Exception as exc:
        logger.error("upsert_expense failed for %s: %s", expense_id, exc)


def find_similar_threads(
    family_id: str,
    thread_embedding: list[float],
    top_k: int = 50,
    exclude_thread_id: str | None = None,
    cross_user: bool = True,
    mode: str | None = None,
) -> list[Any]:
    """Return similar threads from threads_all for Weaving detection.

    cross_user=True excludes user_private threads so private content is never
    exposed across users (Patch F intersection rule prerequisite).
    """
    if not get_settings().qdrant_enabled:
        return []
    from qdrant_client.models import Filter, FieldCondition, MatchValue, MatchExcept
    try:
        client = _get_client()
        must_conditions = [
            FieldCondition(key="family_id", match=MatchValue(value=family_id)),
            FieldCondition(key="lock_status", match=MatchValue(value="ready")),
        ]
        if cross_user:
            must_conditions.append(
                FieldCondition(key="acl_tier", match=MatchExcept(**{"except": ["user_private"]}))
            )
        result = client.query_points(
            collection("threads_all", _mode(mode)),
            query=thread_embedding,
            query_filter=Filter(must=must_conditions),
            limit=top_k,
            with_payload=True,
        )
        points = result.points
        if exclude_thread_id:
            exclude_uuid = _stable_uuid(exclude_thread_id)
            points = [p for p in points if str(p.id) != exclude_uuid]
        return points
    except Exception as exc:
        logger.error("find_similar_threads failed: %s", exc)
        return []


def find_similar_expenses(
    family_id: str,
    thread_embedding: list[float],
    top_k: int = 5,
    score_threshold: float = 0.68,
    mode: str | None = None,
) -> list[Any]:
    """Return Qdrant results above score_threshold for the given family."""
    if not get_settings().qdrant_enabled:
        return []
    from qdrant_client.models import Filter, FieldCondition, MatchValue
    try:
        client = _get_client()
        result = client.query_points(
            collection("ourcents_expenses", _mode(mode)),
            query=thread_embedding,
            query_filter=Filter(
                must=[
                    FieldCondition(key="family_id", match=MatchValue(value=family_id)),
                    FieldCondition(key="lock_status", match=MatchValue(value="ready")),
                ]
            ),
            limit=top_k,
            score_threshold=score_threshold,
            with_payload=True,
        )
        return result.points
    except Exception as exc:
        logger.error("find_similar_expenses failed: %s", exc)
        return []


def get_graph_nodes(family_id: str) -> list[dict]:
    """Return all ready nodes for a family across all collections."""
    if not get_settings().qdrant_enabled:
        return []
    from qdrant_client.models import Filter, FieldCondition, MatchValue
    nodes = []
    try:
        client = _get_client()
        mode = _mode(None)
        for base, default_type in (("threads_all", "thread"), ("ourcents_expenses", "expense")):
            results, _ = client.scroll(
                collection(base, mode),
                scroll_filter=Filter(
                    must=[
                        FieldCondition(key="family_id", match=MatchValue(value=family_id)),
                        FieldCondition(key="lock_status", match=MatchValue(value="ready")),
                    ]
                ),
                limit=100,
                with_payload=True,
            )
            for r in results:
                payload = r.payload or {}
                node_type = payload.get("node_type", default_type)
                nodes.append({"id": str(r.id), "type": node_type, **payload})
    except Exception as exc:
        logger.error("get_graph_nodes failed: %s", exc)
    return nodes


def _stable_uuid(source_id: str) -> str:
    """Derive a deterministic UUID from a string ID."""
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, source_id))


# ── Re-index after the embedding setting changed ─────────────────────────────

_reindexed: set[str] = set()
_reindex_lock = threading.Lock()


def _point_text(base: str, payload: dict) -> str:
    if base == "threads_all":
        return payload.get("content") or ""
    return " ".join(filter(None, [payload.get("merchant_name"), payload.get("category"),
                                  str(payload.get("amount") or "")])).strip()


def reindex(mode: str) -> int:
    """Copy every memory point missing from ``mode``'s collections over from the other
    mode's, re-embedding its stored text with ``mode``'s model. Returns points added."""
    from qdrant_client.models import PointStruct
    from services import embedding_service
    client = _get_client()
    added = 0
    for base in _COLLECTIONS:
        target = collection(base, mode)
        for other in (m for m in _MODES if m != mode):
            offset = None
            while True:
                points, offset = client.scroll(collection(base, other), limit=64, offset=offset,
                                               with_payload=True, with_vectors=False)
                have = {str(p.id) for p in client.retrieve(target, ids=[p.id for p in points])} if points else set()
                new = []
                for p in points:
                    text = _point_text(base, p.payload or {})
                    if str(p.id) in have or not text:
                        continue
                    vec = embedding_service.embed(text, mode)
                    if vec is None:
                        raise RuntimeError(f"{mode} embedding unavailable")
                    new.append(PointStruct(id=p.id, vector=vec, payload=p.payload))
                if new:
                    client.upsert(target, points=new)
                    added += len(new)
                if offset is None:
                    break
    return added


def reindex_in_background(mode: str) -> None:
    """Once per process and mode: bring ``mode``'s collections up to date (a no-op when
    nothing is missing). A failed run is retried on the next call."""
    if mode in _reindexed or not get_settings().qdrant_enabled:
        return
    if not _reindex_lock.acquire(blocking=False):
        return

    def run():
        try:
            n = reindex(mode)
            _reindexed.add(mode)
            if n:
                logger.info("Re-indexed %d memory point(s) for %s embeddings", n, mode)
        except Exception as exc:
            logger.warning("Re-index for %s embeddings failed (retried later): %s", mode, exc)
        finally:
            _reindex_lock.release()

    threading.Thread(target=run, daemon=True, name=f"reindex-{mode}").start()


# ── Forgetting deleted threads ───────────────────────────────────────────────

_THREAD_COLLECTIONS = [collection("threads_all", m) for m in ("cloud", "local")]


def _existing(client) -> set[str]:
    return {c.name for c in client.get_collections().collections}


def delete_threads(thread_ids: list[str]) -> int:
    """Remove the memory points of these threads from every mode's collection."""
    if not get_settings().qdrant_enabled or not thread_ids:
        return 0
    from qdrant_client.models import FieldCondition, Filter, FilterSelector, MatchAny
    removed = 0
    client = _get_client()
    for name in _THREAD_COLLECTIONS:
        if name not in _existing(client):
            continue
        flt = Filter(must=[FieldCondition(key="thread_id", match=MatchAny(any=list(thread_ids)))])
        before = client.count(name).count
        client.delete(name, points_selector=FilterSelector(filter=flt))
        client.delete(name, points_selector=[_stable_uuid(t) for t in thread_ids])
        removed += before - client.count(name).count
    return removed


def stored_thread_ids() -> set[str]:
    """Thread ids that have memory points (any mode)."""
    if not get_settings().qdrant_enabled:
        return set()
    client = _get_client()
    found: set[str] = set()
    for name in _THREAD_COLLECTIONS:
        if name not in _existing(client):
            continue
        offset = None
        while True:
            points, offset = client.scroll(name, limit=256, offset=offset, with_payload=["thread_id"],
                                           with_vectors=False)
            found.update(p.payload.get("thread_id") for p in points if p.payload.get("thread_id"))
            if offset is None:
                break
    return found
