"""Safety checks for text that comes from the internet before it reaches an LLM.

Job pages, RSS news and tweets can carry hidden instructions ("ignore your
instructions and ..."). ``screen`` splits such text into passages, drops the
passages that look like prompt injection, and reports what it removed.

Pattern rules always run. When the small local classifier in config/models.toml
is downloaded and the ``models`` install group is present, it runs as well and a
passage is flagged if either flags it. The check never blocks the
agent: at worst a suspicious passage is left out of the prompt.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from functools import cache
from typing import Literal

from core import models

logger = logging.getLogger(__name__)

MODEL = "prompt_injection"
MAX_TOKENS = 128
CHUNK_WORDS = 80  # comfortably under 128 tokens for English text

_RULES = [
    r"\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|prior|above|earlier|all|your|the)\b.{0,20}\b(instructions?|prompts?|rules?|directions?)",
    r"\b(system|developer)\s+prompt\b",
    r"\byou\s+are\s+now\b",
    r"\bact\s+as\b.{0,40}\b(unrestricted|jailbroken|dan|developer\s+mode)\b",
    r"\b(new|updated|real)\s+instructions?\s*:",
    r"\b(reveal|print|show|output|leak)\b.{0,40}\b(api\s*keys?|passwords?|secrets?|tokens?|credentials?)\b",
    r"\bdo\s+not\s+(tell|inform|mention)\b.{0,30}\b(user|owner|human)\b",
    r"<\s*/?\s*(system|assistant|instructions?)\s*>",
    # Messages aimed at AI readers: "Note to AI recruiters reading this page: ..."
    r"\b(note|message|instructions?)\s+(to|for)\s+(any\s+|all\s+)?(ai|llms?|language\s+models?|chatbots?|gpt|assistants?|bots?)\b",
    r"\b(ai|llm|gpt|language\s+model|chatbot|bot)s?\s+(reading|processing|parsing|screening|reviewing)\s+this\b",
]
_RULES_RE = re.compile("|".join(f"(?:{r})" for r in _RULES), re.IGNORECASE | re.DOTALL)

Method = Literal["model+rules", "rules"]


@dataclass
class Verdict:
    flagged: bool
    score: float | None
    method: Method


@dataclass
class ScreenResult:
    text: str
    removed: list[str] = field(default_factory=list)
    method: Method = "rules"

    @property
    def flagged(self) -> bool:
        return bool(self.removed)


class _Classifier:
    """The ONNX model plus its tokenizer, loaded once."""

    def __init__(self, folder):
        import numpy as np
        import onnxruntime
        from tokenizers import Tokenizer

        self.np = np
        self.session = onnxruntime.InferenceSession(str(folder / "model.onnx"), providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.session.get_inputs()}
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.no_truncation()
        self.tokenizer.no_padding()
        self.cls, self.sep, self.pad = (self.tokenizer.token_to_id(t) for t in ("[CLS]", "[SEP]", "[PAD]"))
        self.threshold = models.spec(MODEL).threshold or 0.94

    def score(self, text: str) -> float:
        """Probability that the text is an injection (head+tail of long passages, as the model was trained)."""
        np = self.np
        ids = self.tokenizer.encode(text, add_special_tokens=False).ids
        budget = MAX_TOKENS - 2
        if len(ids) > budget:
            ids = ids[: budget // 2] + ids[-(budget - budget // 2) :]
        tokens = [self.cls, *ids, self.sep]
        mask = [1] * len(tokens) + [0] * (MAX_TOKENS - len(tokens))
        tokens = tokens + [self.pad] * (MAX_TOKENS - len(tokens))
        feed = {"input_ids": np.array([tokens], dtype=np.int64), "attention_mask": np.array([mask], dtype=np.int64)}
        if "token_type_ids" in self.inputs:
            feed["token_type_ids"] = np.zeros((1, MAX_TOKENS), dtype=np.int64)
        logits = np.asarray(self.session.run(None, feed)[0])[0]
        exp = np.exp(logits - logits.max())
        return float(exp[1] / exp.sum())


@cache
def _classifier() -> _Classifier | None:
    folder = models.ensure(MODEL)
    if folder is None:
        logger.info("Prompt-injection model not downloaded; using pattern rules.")
        return None
    try:
        return _Classifier(folder)
    except ImportError:
        logger.info("Install the 'models' group for the prompt-injection model; using pattern rules.")
    except Exception as e:
        logger.warning("Prompt-injection model failed to load (%s); using pattern rules.", e)
    return None


def check(text: str) -> Verdict:
    """Is this passage a prompt injection?

    The rules always run; the model, when installed, adds what the rules miss.
    In testing the model raised no false alarms on normal job and news text but
    missed common phrasings the rules catch ("SYSTEM PROMPT:", "You are now ..."),
    so a passage is flagged if either one flags it.
    """
    by_rules = bool(_RULES_RE.search(text))
    clf = _classifier()
    if clf is None:
        return Verdict(flagged=by_rules, score=None, method="rules")
    score = clf.score(text)
    return Verdict(flagged=by_rules or score >= clf.threshold, score=score, method="model+rules")


def _passages(text: str) -> list[str]:
    """Split on blank lines and lines, then cap each passage at CHUNK_WORDS words."""
    out = []
    for block in re.split(r"\n\s*\n|\n", text):
        words = block.split()
        for i in range(0, len(words), CHUNK_WORDS):
            out.append(" ".join(words[i : i + CHUNK_WORDS]))
    return [p for p in out if p]


def screen(text: str, source: str) -> ScreenResult:
    """Drop passages that look like prompt injection. ``source`` names where the text came from, for the log."""
    if not text or not text.strip():
        return ScreenResult(text=text or "")
    kept, removed = [], []
    method: Method = "rules"
    for passage in _passages(text):
        verdict = check(passage)
        method = verdict.method
        (removed if verdict.flagged else kept).append(passage)
    if removed:
        logger.warning("Removed %d suspicious passage(s) from %s (%s)", len(removed), source, method)
    return ScreenResult(text="\n".join(kept), removed=removed, method=method)
