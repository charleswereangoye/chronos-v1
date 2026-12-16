"""Read the text in an image on this machine (RapidOCR, Apache-2.0, models bundled).

Needs the 'ocr' install group; without it `available()` is False and nothing changes.
"""

from __future__ import annotations

import logging
from functools import cache

logger = logging.getLogger(__name__)


@cache
def _engine():
    try:
        from rapidocr import RapidOCR
    except ImportError:
        logger.info("Install the 'ocr' group to read text in images locally.")
        return None
    try:
        return RapidOCR()
    except Exception as e:
        logger.warning("OCR failed to load (%s).", e)
        return None


def available() -> bool:
    return _engine() is not None


def read_text(path: str, min_score: float = 0.5) -> str:
    """The text found in the image, line by line ('' if none). Runs on the CPU, no network."""
    engine = _engine()
    if engine is None:
        raise RuntimeError("OCR isn't installed")
    result = engine(path)
    texts = getattr(result, "txts", None) or ()
    scores = getattr(result, "scores", None) or [1.0] * len(texts)
    return "\n".join(t for t, s in zip(texts, scores) if t and s >= min_score)
