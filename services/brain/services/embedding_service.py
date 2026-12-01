"""Text embeddings for Brain's memory, local or cloud per Hippo's AI setting "embedding".

local = paraphrase-multilingual-MiniLM-L12-v2, int8 for ARM64, in this process (onnxruntime,
        384 dims, ~400 MB; loaded on first use, freed after HIPPO_MODEL_IDLE_S without use —
        shared/idle_model.py). Chosen 2026-11-30 over bge-small-zh: on
        thread/expense pairs it finds the right expense first 9/10 times like OpenAI does
        (bge-small-zh: 5/10) and handles English next to Chinese. Files are downloaded once
        into HIPPO_MODELS_DIR (default <repo>/data/models).
cloud = OpenAI text-embedding-3-small (1536 dims).

The two kinds of vectors cannot be compared, so each mode has its own Qdrant collections
(qdrant_service). get_embedding returns (mode, vector), or (mode, None) when the model is
unavailable — never a silent switch to the cloud, never a zero vector.
"""

import logging
import os
import threading
from pathlib import Path

from openai import OpenAI

from config import get_settings
from shared import local_ai
from shared.idle_model import IdleModel

logger = logging.getLogger("brain.embedding")

LOCAL_REPO = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
LOCAL_FILE = "onnx/model_qint8_arm64.onnx"
DIMENSIONS = {"local": 384, "cloud": 1536}

_client: OpenAI | None = None
_local_lock = threading.Lock()  # one inference at a time
_REPO = Path(__file__).resolve().parents[3]


def mode() -> str:
    return local_ai.mode("embedding")


def _cloud(text: str) -> list[float]:
    global _client
    if _client is None:
        _client = OpenAI(api_key=get_settings().openai_api_key)
    resp = _client.embeddings.create(model="text-embedding-3-small", input=text[:8000])
    return resp.data[0].embedding


def _load_local():
    import onnxruntime as ort
    from huggingface_hub import hf_hub_download
    from tokenizers import Tokenizer
    cache = Path(os.environ.get("HIPPO_MODELS_DIR") or _REPO / "data" / "models") / "hf"
    model = hf_hub_download(LOCAL_REPO, LOCAL_FILE, cache_dir=str(cache))
    tok = Tokenizer.from_file(hf_hub_download(LOCAL_REPO, "tokenizer.json", cache_dir=str(cache)))
    tok.enable_truncation(256)
    opts = ort.SessionOptions()
    opts.enable_cpu_mem_arena = False  # one short text at a time; the arena only holds memory
    opts.intra_op_num_threads = 2
    sess = ort.InferenceSession(model, opts, providers=["CPUExecutionProvider"])
    return sess, tok, {i.name for i in sess.get_inputs()}


_local = IdleModel("local embedding model", _load_local)


def _local_embed(text: str) -> list[float]:
    import numpy as np
    sess, tok, inputs = _local.get()
    with _local_lock:
        enc = tok.encode(text)
        ids = np.array([enc.ids], dtype=np.int64)
        mask = np.array([enc.attention_mask], dtype=np.int64)
        feeds = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in inputs:
            feeds["token_type_ids"] = np.zeros_like(ids)
        hidden = sess.run(None, feeds)[0]
    vec = (hidden * mask[..., None]).sum(1)[0] / mask.sum()  # mean pooling
    return [float(x) for x in vec / np.linalg.norm(vec)]


def embed(text: str, in_mode: str) -> list[float] | None:
    """A vector of the given mode, or None when that model is unavailable."""
    try:
        return _local_embed(text) if in_mode == "local" else _cloud(text)
    except Exception as exc:
        logger.error("%s embedding failed: %s", in_mode, exc)
        return None


def get_embedding(text: str) -> tuple[str, list[float] | None]:
    """(mode, vector) for the current AI setting. Switching the setting starts a re-index of
    the stored memory into the new mode's collections (qdrant_service.reindex)."""
    m = mode()
    from services import qdrant_service
    qdrant_service.reindex_in_background(m)
    return m, embed(text, m)
