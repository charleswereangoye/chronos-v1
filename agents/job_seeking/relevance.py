"""How well a job fits the candidate, scored with a small local embedding model.

The model (job_relevance in config/models.toml: all-MiniLM-L6-v2, Apache-2.0, 23 MB,
runs on the CPU) turns the profile and each job into a vector; relevance is their
cosine similarity. It replaces the old keyword lists, which missed jobs worded
differently and let in anything containing "engineer". Without the model (not
downloaded, or the 'models' group not installed) the keyword filter is used, and
the log says so.

Two rules stay rules, because similarity can't judge them: senior titles for an
early-career profile, and listings that need another language or charge to apply.
"""

from __future__ import annotations

import logging
from functools import cache
from typing import Any

from core import models

logger = logging.getLogger("JobRelevance")

MODEL = "job_relevance"
MAX_TOKENS = 256

SENIOR_TERMS = [
    "senior", "sr.", "sr ", "principal", "staff", "lead", "director",
    "vp ", "head of", "architect", "manager", "7+ years", "8+ years", "10+ years",
]
EARLY_CAREER = ("intern", "junior", "entry-level", "student")
EXCLUDE_TERMS = ("german", "deutsch", "pay to apply", "application fee")


class Embedder:
    """The ONNX model plus its tokenizer, loaded once. Vectors are mean-pooled and unit length."""

    def __init__(self, folder):
        import numpy as np
        import onnxruntime
        from tokenizers import Tokenizer

        self.np = np
        self.session = onnxruntime.InferenceSession(str(folder / "model.onnx"), providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.session.get_inputs()}
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.enable_truncation(MAX_TOKENS)
        self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("[PAD]") or 0, pad_token="[PAD]")
        self.threshold = models.spec(MODEL).threshold or 0.3

    def embed(self, texts: list[str]):
        np = self.np
        enc = self.tokenizer.encode_batch(texts)
        ids = np.array([e.ids for e in enc], dtype=np.int64)
        mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
        feed = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self.inputs:
            feed["token_type_ids"] = np.zeros_like(ids)
        hidden = np.asarray(self.session.run(None, feed)[0])  # (batch, tokens, 384)
        weights = mask[..., None].astype(hidden.dtype)
        pooled = (hidden * weights).sum(axis=1) / np.clip(weights.sum(axis=1), 1e-9, None)
        return pooled / np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-9, None)


@cache
def embedder() -> Embedder | None:
    folder = models.ensure(MODEL)
    if folder is None:
        logger.info("Job relevance model not downloaded (python -m core.models download job_relevance); using keywords.")
        return None
    try:
        return Embedder(folder)
    except ImportError:
        logger.info("Install the 'models' group for job relevance scoring; using keywords.")
    except Exception as e:
        logger.warning("Job relevance model failed to load (%s); using keywords.", e)
    return None


def profile_text(candidate: dict[str, Any]) -> str:
    projects = candidate.get("projects") or candidate.get("top_projects") or []
    stacks = [p.get("stack", "") if isinstance(p, dict) else str(p) for p in projects]
    skills = candidate.get("skills") or []
    return ". ".join(x for x in [
        f"{candidate.get('seniority_level', '')} {candidate.get('title', '')}".strip(),
        "Skills: " + ", ".join(map(str, skills)) if skills else "",
        str(candidate.get("summary", "")),
        "Projects use " + ", ".join(s for s in stacks if s) if any(stacks) else "",
    ] if x)


def job_text(job: dict[str, Any]) -> str:
    tags = job.get("tags") or []
    return f"{job.get('title', '')}. {', '.join(map(str, tags))}. {str(job.get('description', ''))[:400]}"


def ruled_out(job: dict[str, Any], seniority: str) -> str | None:
    """Why a job is excluded whatever its score, or None."""
    title, desc = str(job.get("title", "")).lower(), str(job.get("description", "")).lower()
    if any(t in title or t in desc for t in EXCLUDE_TERMS):
        return "language requirement or pay to apply"
    if seniority in EARLY_CAREER and any(t in title for t in SENIOR_TERMS):
        return "senior title"
    return None


def score_jobs(jobs: list[dict[str, Any]], candidate: dict[str, Any], model: Embedder | None = None) -> list[tuple[dict, float]] | None:
    """(job, similarity) for every job, best first; None if the model isn't available."""
    model = model or embedder()
    if model is None or not jobs:
        return None if model is None else []
    vectors = model.embed([profile_text(candidate)] + [job_text(j) for j in jobs])
    sims = vectors[1:] @ vectors[0]
    return sorted(zip(jobs, (float(s) for s in sims)), key=lambda js: -js[1])


def relevant(jobs: list[dict[str, Any]], candidate: dict[str, Any], keyword_filter, model: Embedder | None = None) -> list[dict[str, Any]]:
    """The jobs worth showing, best first. Uses the model when it's there, else `keyword_filter(job) -> bool`."""
    seniority = str(candidate.get("seniority_level", "junior")).lower()
    allowed = [j for j in jobs if ruled_out(j, seniority) is None]
    scored = score_jobs(allowed, candidate, model)
    if scored is None:
        return [j for j in allowed if keyword_filter(j)]
    active = model or embedder()
    assert active is not None  # score_jobs only returns scores when a model is loaded
    threshold = active.threshold
    out = []
    for job, sim in scored:
        if sim >= threshold:
            job["relevance"] = round(sim, 3)
            out.append(job)
    return out
