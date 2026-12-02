"""A second speech recognizer for voice messages: SenseVoice (sherpa-onnx, CPU, on this device).

Earshot's streaming recognizer and SenseVoice make different mistakes on Chinese-English
speech (2026-12-01: Earshot heard "Anna李 … wife" right but wrote "David Zhang" as
"David John"; SenseVoice the other way round). The voice fix gets both texts. The model
(~240 MB, int8) is loaded on first use and freed after HIPPO_MODEL_IDLE_S without use.
No model or no library: None, and the fix works from Earshot's text alone.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Optional

_ROOT = Path(__file__).resolve().parents[4]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared.idle_model import IdleModel  # noqa: E402

logger = logging.getLogger("hippo.stt")

MODEL_DIR = Path(os.environ.get(
    "SENSEVOICE_DIR", _ROOT / "data/models/asr/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"))


def _load():
    import sherpa_onnx
    return sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(MODEL_DIR / "model.int8.onnx"), tokens=str(MODEL_DIR / "tokens.txt"),
        use_itn=True, num_threads=2, language="auto")


_model = IdleModel("SenseVoice", _load)


def _decode(audio: bytes):
    """Any audio Telegram sends (OGG/Opus voice notes, m4a, mp3) as 16 kHz mono float32."""
    import io

    import av
    import numpy as np
    out = []
    with av.open(io.BytesIO(audio)) as box:
        rs = av.AudioResampler(format="flt", layout="mono", rate=16000)
        for frame in box.decode(audio=0):
            out += [f.to_ndarray().reshape(-1) for f in rs.resample(frame)]
        out += [f.to_ndarray().reshape(-1) for f in rs.resample(None)]
    return np.concatenate(out) if out else np.zeros(0, dtype=np.float32)


def available() -> bool:
    return (MODEL_DIR / "model.int8.onnx").exists()


def transcribe(audio: bytes) -> Optional[str]:
    if not available():
        return None
    try:
        rec = _model.get()
        stream = rec.create_stream()
        stream.accept_waveform(16000, _decode(audio))
        rec.decode_stream(stream)
        return stream.result.text.strip() or None
    except Exception as exc:  # missing library, undecodable audio
        logger.warning("SenseVoice unavailable: %s", exc)
        return None
