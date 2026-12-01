"""Make sure Earshot's local model is there when Hippo needs local AI.

Earshot runs as a systemd --user service. When local AI is chosen and Earshot does not
answer, Hippo starts the first enabled unit of ``EARSHOT_UNITS`` and waits for its model
(GET /v1/health → llm_ready). Earshot itself loads (or reloads) the model on request.
"""

from __future__ import annotations

import logging
import subprocess
import threading
import time

import httpx

from app.core.config import get_settings

logger = logging.getLogger("hippo.earshot.launcher")
_lock = threading.Lock()


def _headers() -> dict:
    return {"Authorization": f"Bearer {get_settings().earshot_llm_key}"}


def health() -> dict | None:
    """Earshot's /v1/health, or None when it does not answer."""
    s = get_settings()
    try:
        r = httpx.get(f"{s.earshot_url}/v1/health", headers=_headers(), timeout=3)
        if r.status_code == 200:
            return r.json()
        logger.warning("Earshot /v1/health: HTTP %s", r.status_code)
        return {"llm_ready": False, "error": f"HTTP {r.status_code}"}
    except httpx.HTTPError:
        return None


def _unit() -> str | None:
    for unit in [u.strip() for u in get_settings().earshot_units.split(",") if u.strip()]:
        try:
            out = subprocess.run(["systemctl", "--user", "is-enabled", unit], capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if out.stdout.strip() in ("enabled", "static", "linked"):
            return unit
    return None


def start_earshot() -> bool:
    unit = _unit()
    if unit is None:
        logger.warning("No enabled Earshot unit among %s", get_settings().earshot_units)
        return False
    logger.info("Local AI needed: starting %s", unit)
    try:
        subprocess.run(["systemctl", "--user", "start", unit], capture_output=True, timeout=20, check=True)
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Could not start %s: %s", unit, exc)
        return False


def ensure_local(timeout: float | None = None) -> bool:
    """True once Earshot's model is ready; starts Earshot if it does not answer."""
    if not get_settings().earshot_llm_key:
        logger.warning("EARSHOT_LLM_KEY not set: local AI unavailable")
        return False
    h = health()
    if h and h.get("llm_ready"):
        return True
    with _lock:  # one launcher at a time; the others wait for its result
        h = health()
        if h and h.get("llm_ready"):
            return True
        if h is None and not start_earshot():
            return False
        deadline = time.monotonic() + (timeout or get_settings().local_ai_start_timeout)
        while time.monotonic() < deadline:
            time.sleep(2)
            h = health()
            if h and h.get("llm_ready"):
                logger.info("Earshot model ready (%s)", h.get("model"))
                return True
        logger.warning("Earshot model not ready after waiting: %s", h)
        return False
