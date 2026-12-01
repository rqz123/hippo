"""A local model that is loaded on first use and freed after a while without use.

The Jetson's 7.4 GB are shared by Earshot's model (GPU), captions and Hippo; Hippo's own
local models (OCR ~300 MB, embeddings ~400 MB) are only needed now and then. They leave
memory after HIPPO_MODEL_IDLE_S seconds without use (default 600) and come back on the
next use (OCR ~0.3 s, embeddings ~2.5 s).
"""

from __future__ import annotations

import ctypes
import gc
import logging
import os
import threading
import time
from typing import Any, Callable

logger = logging.getLogger("hippo.idle_model")


def _idle_seconds() -> float:
    try:
        return max(5.0, float(os.environ.get("HIPPO_MODEL_IDLE_S", "600")))
    except ValueError:
        return 600.0


def _release_memory() -> None:
    gc.collect()
    try:  # hand freed heap pages back to the system (glibc keeps them otherwise)
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass


class IdleModel:
    def __init__(self, name: str, load: Callable[[], Any]):
        self.name, self._load = name, load
        self._model: Any = None
        self._last_use = 0.0
        self._lock = threading.Lock()
        self._watcher: threading.Thread | None = None

    def get(self) -> Any:
        """The model (loading it if needed). Callers keep the returned reference while they
        use it, so an unload in the middle of a call does not break that call."""
        with self._lock:
            if self._model is None:
                t = time.monotonic()
                self._model = self._load()
                logger.info("%s loaded in %.1f s", self.name, time.monotonic() - t)
            self._last_use = time.monotonic()
            if self._watcher is None:
                self._watcher = threading.Thread(target=self._unload_when_idle, daemon=True,
                                                 name=f"idle-{self.name}")
                self._watcher.start()
            return self._model

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def _unload_when_idle(self) -> None:
        idle = _idle_seconds()
        while True:
            time.sleep(min(30.0, idle / 2))
            with self._lock:
                if time.monotonic() - self._last_use < idle:
                    continue
                self._model, self._watcher = None, None
            _release_memory()
            logger.info("%s unloaded after %d s without use", self.name, idle)
            return
