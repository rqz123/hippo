"""Hippo's local / cloud AI choice for the services other than the gateway.

The choice per feature (chat, stt, vision, embedding) lives in the gateway — registry
``services/gateway/app/services/ai_settings.py`` — and is read here from
GET /api/internal/ai-settings (cached 10 s).

Local language AI is the Qwen model Earshot has loaded (EARSHOT_URL, EARSHOT_LLM_KEY).
When it does not answer, the gateway is asked once to start Earshot and wait for its model
(POST /api/internal/ai/ensure-local). There is no silent fallback to the cloud:
LocalUnavailable is raised instead.
"""

from __future__ import annotations

import json
import logging
import os
import time

import httpx

logger = logging.getLogger("hippo.local_ai")

LOCAL_UNAVAILABLE = "The local AI model is not available right now. Please try again in a moment."
_TTL = 10.0
_cache: tuple[float, dict] = (0.0, {})


class LocalUnavailable(Exception):
    pass


def gateway_url() -> str:
    return os.environ.get("GATEWAY_URL", "http://localhost:8000").rstrip("/")


def internal_headers() -> dict:
    return {"X-Hippo-API-Key": os.environ.get("HIPPO_INTERNAL_KEY", "")}


def earshot_url() -> str:
    return os.environ.get("EARSHOT_URL", "http://127.0.0.1:8080").rstrip("/")


def earshot_headers() -> dict:
    return {"Authorization": f"Bearer {os.environ.get('EARSHOT_LLM_KEY', '')}"}


# Private data never goes to the cloud on a guess: while the gateway's settings are unknown
# (e.g. it is still starting), receipt photos are read locally and the cloud check is off.
_LOCAL_IF_UNKNOWN = {"vision", "receipt_check"}


def _pick(settings: dict, feature: str) -> str:
    return settings.get(feature) or ("local" if feature in _LOCAL_IF_UNKNOWN else "cloud")


def mode(feature: str) -> str:
    """"local" or "cloud" for a feature (blocking)."""
    global _cache
    at, settings = _cache
    if time.monotonic() - at > _TTL:
        try:
            r = httpx.get(f"{gateway_url()}/api/internal/ai-settings", headers=internal_headers(), timeout=3)
            if r.status_code == 200:
                settings = r.json()
                _cache = (time.monotonic(), settings)
        except httpx.HTTPError as exc:
            logger.warning("AI settings unavailable (%s); using the last known ones", exc)
    return _pick(settings, feature)


async def amode(feature: str) -> str:
    """"local" or "cloud" for a feature."""
    global _cache
    at, settings = _cache
    if time.monotonic() - at > _TTL:
        try:
            async with httpx.AsyncClient(timeout=3) as c:
                r = await c.get(f"{gateway_url()}/api/internal/ai-settings", headers=internal_headers())
            if r.status_code == 200:
                settings = r.json()
                _cache = (time.monotonic(), settings)
        except httpx.HTTPError as exc:
            logger.warning("AI settings unavailable (%s); using the last known ones", exc)
    return _pick(settings, feature)


async def aensure_local() -> bool:
    """Ask the gateway to start Earshot / wait for its model."""
    try:
        async with httpx.AsyncClient(timeout=180) as c:
            r = await c.post(f"{gateway_url()}/api/internal/ai/ensure-local", headers=internal_headers())
        return bool(r.json().get("ready"))
    except (httpx.HTTPError, ValueError):
        return False


def json_template(schema: dict):
    """A short example shaped like a JSON schema, for a small local model: enums become
    "a|b|c", strings "…", numbers 0. The model copies a pasted schema instead of answering
    ('"intent": {"type": "string", "enum": …'), and a long prompt breaks it more often.
    (Twin: services/gateway/app/services/ai_client.py)"""
    if not isinstance(schema, dict):
        return None
    for alt in schema.get("anyOf") or []:
        if alt.get("type") != "null":
            return json_template(alt)
    if schema.get("enum"):
        return "|".join(str(v) for v in schema["enum"] if v is not None)
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), "string")
    if kind == "object":
        return {k: json_template(v) for k, v in (schema.get("properties") or {}).items()}
    if kind == "array":
        return [json_template(schema.get("items") or {})]
    if kind in ("number", "integer"):
        return 0
    if kind == "boolean":
        return False
    return "…"


def local_body(messages, response_format=None, max_tokens=None, temperature=None) -> dict:
    """Request body for Earshot's /v1/chat/completions. A JSON answer: the schema goes into
    the prompt and llama.cpp's JSON mode is switched on."""
    body = {"messages": [dict(m) for m in messages], "max_tokens": max_tokens or 512,
            "temperature": 0.2 if temperature is None else temperature}
    if response_format:
        if response_format.get("type") == "json_schema":
            shape = json.dumps(json_template(response_format["json_schema"].get("schema", {})), ensure_ascii=False)
            note = "\nAnswer with one JSON object shaped like this (fill in the values, null when unknown): " + shape
        else:
            note = "\nAnswer with one JSON object."
        if body["messages"] and body["messages"][0]["role"] == "system":
            body["messages"][0]["content"] += note
        else:
            body["messages"].insert(0, {"role": "system", "content": note.strip()})
        body["response_format"] = {"type": "json_object"}
    return body


async def achat(messages, response_format=None, max_tokens=None, temperature=None) -> str:
    """The assistant's text from Earshot's Qwen. Raises LocalUnavailable."""
    body = local_body(messages, response_format, max_tokens, temperature)
    problem = ""
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(timeout=120) as c:
                r = await c.post(f"{earshot_url()}/v1/chat/completions", json=body, headers=earshot_headers())
            if r.status_code == 200:
                return r.json()["choices"][0]["message"]["content"] or ""
            problem = f"HTTP {r.status_code}"
            if r.status_code in (400, 502):  # Earshot answered: the model failed (already retried there)
                break
        except httpx.HTTPError as exc:
            problem = str(exc) or type(exc).__name__
        if attempt == 0 and await aensure_local():
            continue
        break
    logger.warning("local AI unavailable: %s", problem)
    raise LocalUnavailable(problem)


# Earshot states during which its model and the GPU belong to captions / conversation.
_EARSHOT_BUSY = {"running", "paused", "loading"}


async def earshot_busy() -> bool:
    """True while someone is using Earshot (captions or a conversation running, paused or
    starting). Earshot not running or not answering counts as not busy."""
    try:
        async with httpx.AsyncClient(timeout=2) as c:
            r = await c.get(f"{earshot_url()}/api/state")
        st = r.json() if r.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        return False
    return st.get("state") in _EARSHOT_BUSY or bool(st.get("web_conv"))
