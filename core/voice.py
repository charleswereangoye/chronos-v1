"""Transcribe voice notes on this machine (Whisper tiny via faster-whisper, MIT).

Needs the 'voice' install group and the model (python -m core.models download
voice_notes). Without either, `available()` is False and voice notes go to an LLM
that takes audio, as before. VOICE_NOTES=llm sends them to the LLM even when the
local model is there.
"""

from __future__ import annotations

import logging
import os
from functools import cache

from core import models

logger = logging.getLogger(__name__)

MODEL = "voice_notes"


@cache
def _model():
    folder = models.ensure(MODEL)
    if folder is None:
        logger.info("Voice model not downloaded (python -m core.models download voice_notes); voice notes go to the LLM.")
        return None
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        logger.info("Install the 'voice' group to transcribe voice notes locally; they go to the LLM.")
        return None
    try:
        return WhisperModel(str(folder), device="cpu", compute_type="int8")
    except Exception as e:
        logger.warning("Voice model failed to load (%s); voice notes go to the LLM.", e)
        return None


def available() -> bool:
    if os.getenv("VOICE_NOTES", "local").strip().lower() == "llm":
        return False
    return _model() is not None


def decode(path: str):
    """Audio as 16 kHz mono float32 samples, as Whisper expects.

    Done here with PyAV rather than by faster-whisper, whose decoder passes an option
    (metadata_errors) that PyAV 19 no longer accepts.
    """
    import av
    import numpy as np

    chunks = []
    resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
    with av.open(path, mode="r") as container:
        stream = container.streams.audio[0]
        for frame in container.decode(stream):
            for out in resampler.resample(frame):
                chunks.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):  # flush
            chunks.append(out.to_ndarray().reshape(-1))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32) / 32768.0


def transcribe(path: str) -> str:
    """The words in an audio file ('' if none were heard). Runs on the CPU, no network."""
    model = _model()
    if model is None:
        raise RuntimeError("the local voice model isn't available")
    audio = decode(path)
    if audio.size == 0:
        return ""
    segments, _info = model.transcribe(audio, beam_size=1, vad_filter=False, condition_on_previous_text=False)
    return " ".join(s.text.strip() for s in segments).strip()
