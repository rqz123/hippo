"""Speech to text for Telegram voice messages, local or cloud per the AI setting "stt".

local = the recognizer Earshot has loaded (POST {EARSHOT_URL}/v1/audio/transcriptions);
cloud = OpenAI. No silent fallback: ai_client.LocalUnavailable when local does not answer.
"""

import json
import logging
import os

from fastapi import HTTPException, status
import httpx

from app.core.config import get_settings

logger = logging.getLogger("hippo.stt")


def _transcribe_local(audio_bytes: bytes, filename: str, content_type: str) -> str:
    from app.services import ai_client, earshot_launcher
    s = get_settings()
    problem = ""
    for attempt in range(2):
        try:
            r = httpx.post(f"{s.earshot_url}/v1/audio/transcriptions",
                           files={"file": (filename, audio_bytes, content_type)},
                           headers={"Authorization": f"Bearer {s.earshot_llm_key}"}, timeout=120)
            if r.status_code == 200:
                text = r.json().get("text") or ""
                logger.info("local speech-to-text: %d chars", len(text))
                return text
            if r.status_code == 400:  # Earshot could not decode the audio
                raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=r.text)
            problem = f"HTTP {r.status_code}"
        except httpx.HTTPError as exc:
            problem = str(exc) or type(exc).__name__
        if attempt == 0 and earshot_launcher.ensure_local():
            continue
        break
    logger.warning("local speech-to-text unavailable: %s", problem)
    raise ai_client.LocalUnavailable(problem)


FIX_MODEL = os.environ.get("VOICE_FIX_MODEL", "gpt-5.6-terra")
_FIX_SYSTEM = """You correct the speech recognition of a family member's voice message to Hippo, a family
assistant. The speaker mixes Chinese and English. {how}
People Hippo knows: {names}.
Keep the wording, language mix and meaning; do not translate, summarize or add. If unsure, {unsure}.
Answer JSON: {{"text": "<the message>"}}"""
_ONE = ("The recognizer writes English words and names as Chinese characters that sound alike, or drops "
        "them. Fix only those recognition errors.", "leave it")
_TWO = ("Two different recognizers heard the same audio; each makes different mistakes (English words and "
        "names written as Chinese sound-alikes, Chinese surnames written as English words, dropped words). "
        "Compare them and write what was most likely said.", "prefer A")
_KNOWN_NAMES = "known_names"  # gateway_state: one name per line, e.g. "Anna李 (Anna Li, the speaker's wife)"


def known_names(session=None) -> list[str]:
    """Names for the voice fix: the family members, then the list set in Settings."""
    from app.db.session import new_session
    from app.models.account import HippoUser
    from app.repositories import chat_repository as chats
    from sqlmodel import select
    with (session or new_session()) as s:
        users = [u.display_name for u in s.exec(select(HippoUser)).all() if u.display_name]
        listed = [n.strip() for n in (chats.get_state(s, _KNOWN_NAMES) or "").splitlines() if n.strip()]
    return list(dict.fromkeys(users + listed))


def fix_text(text: str, second: str | None = None) -> str:
    """The recognized text corrected by the cloud model, compared with a second recognizer's text
    when there is one; the text unchanged on any problem."""
    s = get_settings()
    if not text.strip() or not s.openai_api_key:
        return text
    try:
        from openai import OpenAI
        names = ", ".join(known_names()) or "(none)"
        resp = OpenAI(api_key=s.openai_api_key, timeout=20, max_retries=0).chat.completions.create(
            model=FIX_MODEL, response_format={"type": "json_object"}, max_completion_tokens=2000,
            reasoning_effort="low",
            messages=[{"role": "system", "content": _FIX_SYSTEM.format(
                          names=names, how=(_TWO if second else _ONE)[0], unsure=(_TWO if second else _ONE)[1])},
                      {"role": "user", "content": json.dumps({"A": text, "B": second}, ensure_ascii=False)
                       if second else text}])
        fixed = str(json.loads(resp.choices[0].message.content or "{}").get("text") or "").strip()
    except Exception as exc:
        logger.warning("voice fix failed, keeping the recognized text: %s", exc)
        return text
    if not fixed or not 0.5 <= len(fixed) / max(1, len(text)) <= 2.0:  # rewrote it: not a fix
        logger.info("voice fix not taken (%d -> %d chars)", len(text), len(fixed))
        return text
    if fixed != text:
        logger.info("voice fixed by %s: %d -> %d chars", FIX_MODEL, len(text), len(fixed))
    return fixed


def transcribe_audio_bytes(audio_bytes: bytes, filename: str, content_type: str) -> str:
    settings = get_settings()
    provider = settings.stt_provider.lower()

    if provider == "disabled":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="STT is disabled",
        )

    if provider == "mock":
        return f"Mock transcript generated for {filename}."

    from app.services import ai_client
    if ai_client.mode("stt") == "local":
        text = _transcribe_local(audio_bytes, filename, content_type)
        if ai_client.mode("voice_fix") != "cloud":
            return text
        from app.services import second_recognizer
        second = second_recognizer.transcribe(audio_bytes)
        logger.info("second recognizer: %s", f"{len(second)} chars" if second else "none")
        return fix_text(text, second)

    if provider == "openai":
        api_key = settings.stt_openai_api_key or settings.openai_api_key
        if not api_key:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="OpenAI STT is not configured",
            )

        files = {
            "file": (filename, audio_bytes, content_type),
        }
        data = {
            "model": settings.stt_openai_model,
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
        }

        try:
            response = httpx.post(
                "https://api.openai.com/v1/audio/transcriptions",
                data=data,
                files=files,
                headers=headers,
                timeout=60.0,
            )
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"STT request failed: {exc}",
            ) from exc

        if response.is_error:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=response.text or "STT request failed",
            )

        transcript = response.json().get("text")
        if not transcript:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="STT response did not include transcript text",
            )
        return transcript

    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=f"Unsupported STT provider: {settings.stt_provider}",
    )