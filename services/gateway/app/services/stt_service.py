"""Speech to text for Telegram voice messages, local or cloud per the AI setting "stt".

local = the recognizer Earshot has loaded (POST {EARSHOT_URL}/v1/audio/transcriptions);
cloud = OpenAI. No silent fallback: ai_client.LocalUnavailable when local does not answer.
"""

import logging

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
        return _transcribe_local(audio_bytes, filename, content_type)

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