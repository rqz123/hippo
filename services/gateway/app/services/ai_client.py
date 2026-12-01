"""Language-model calls for Hippo, local or cloud per the AI setting (ai_settings).

local = Earshot's loaded Qwen on this machine (OpenAI-compatible /v1/chat/completions);
        nothing leaves the device. Earshot is started when it does not answer.
cloud = OpenAI.

There is no silent fallback from local to cloud: LocalUnavailable is raised instead.
"""

from __future__ import annotations

import json
import logging
from typing import Optional

import httpx

from app.core.config import get_settings
from app.db.session import new_session
from app.services import ai_settings, earshot_launcher

logger = logging.getLogger("hippo.ai")

LOCAL_UNAVAILABLE = "The local AI model is not available right now. Please try again in a moment."


class LocalUnavailable(Exception):
    pass


class AINotConfigured(Exception):
    pass


def mode(feature: str = "chat") -> str:
    with new_session() as s:
        return ai_settings.mode(s, feature)


def chat(messages: list[dict], feature: str = "chat", json_schema: Optional[dict] = None,
         max_tokens: int = 300, temperature: float = 0.2, timeout: float = 15.0) -> str:
    """The assistant's text. json_schema: OpenAI json_schema object; the answer is JSON
    (local: the schema goes into the prompt and llama.cpp's JSON mode is on)."""
    if mode(feature) == "local":
        return _local(messages, json_schema, max_tokens, temperature)
    return _cloud(messages, json_schema, max_tokens, temperature, timeout)


def _cloud(messages, json_schema, max_tokens, temperature, timeout) -> str:
    s = get_settings()
    if not s.chat_api_key:
        raise AINotConfigured("OPENAI_API_KEY not set")
    from openai import OpenAI
    kw = {}
    if json_schema:
        kw["response_format"] = {"type": "json_schema", "json_schema": json_schema}
    resp = OpenAI(api_key=s.chat_api_key).chat.completions.create(
        model=s.intent_openai_model, messages=messages, max_tokens=max_tokens, temperature=temperature,
        timeout=timeout, **kw)
    return resp.choices[0].message.content or ""


def json_template(schema: dict):
    """A short example shaped like a JSON schema, for a small local model: enums become
    "a|b|c", strings "…", numbers 0. The model copies a pasted schema instead of answering
    ('"intent": {"type": "string", "enum": …'), and a long prompt breaks it more often.
    (Twin: shared/local_ai.py)"""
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


def _local(messages, json_schema, max_tokens, temperature) -> str:
    s = get_settings()
    body = {"messages": list(messages), "max_tokens": max_tokens, "temperature": temperature}
    if json_schema:
        shape = json.dumps(json_template(json_schema.get("schema", json_schema)), ensure_ascii=False)
        msgs = body["messages"]
        if msgs and msgs[0]["role"] == "system":
            msgs[0] = dict(msgs[0], content=msgs[0]["content"]
                           + "\nAnswer with one JSON object shaped like this (fill in the values, null when unknown): " + shape)
        body["response_format"] = {"type": "json_object"}
    for attempt in range(2):
        try:
            r = httpx.post(f"{s.earshot_url}/v1/chat/completions", json=body,
                           headers={"Authorization": f"Bearer {s.earshot_llm_key}"}, timeout=120)
            if r.status_code == 200:
                text = r.json()["choices"][0]["message"]["content"] or ""
                logger.info("local AI answered (%d chars)", len(text))
                return text
            problem = f"HTTP {r.status_code}"
            if r.status_code in (400, 502):  # Earshot answered: the model failed (already retried there)
                break
        except httpx.HTTPError as exc:
            problem = str(exc) or type(exc).__name__
        if attempt == 0 and earshot_launcher.ensure_local():
            continue
        break
    logger.warning("local AI unavailable: %s", problem)
    raise LocalUnavailable(problem)
