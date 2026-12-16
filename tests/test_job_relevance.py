"""Job relevance with the small embedding model (step F2), and its baseline: the old keyword filter."""

import json
from pathlib import Path

import pytest

from agents.job_seeking import relevance
from agents.job_seeking.job_scraper import JobScraper
from core import models

REAL_MODEL_DIR = models.data_dir()  # read before the per-test data folder is set
DATA = json.loads((Path(__file__).parent / "fixtures" / "job_relevance.json").read_text(encoding="utf-8"))


def keyword_filter(job, seniority="junior"):
    return JobScraper.__new__(JobScraper).is_relevant_job(job["title"], job.get("tags", []), job.get("description", ""), seniority)


def f1(pred, truth):
    tp = sum(p and t for p, t in zip(pred, truth))
    fp = sum(p and not t for p, t in zip(pred, truth))
    fn = sum(t and not p for p, t in zip(pred, truth))
    return 2 * tp / (2 * tp + fp + fn)


class FakeModel:
    """Vectors from keyword counts, so tests don't need the real model."""

    threshold = 0.5
    WORDS = ("python", "react", "api", "web", "software", "developer")

    def embed(self, texts):
        import numpy as np

        v = np.array([[t.lower().count(w) for w in self.WORDS] + [0.1] for t in texts], dtype=float)
        return v / np.linalg.norm(v, axis=1, keepdims=True)


def test_profile_and_job_text():
    text = relevance.profile_text(DATA["candidate"])
    assert text.startswith("junior Software Engineer") and "Python, FastAPI" in text and "React, TypeScript" in text
    assert relevance.job_text({"title": "Dev", "tags": ["a", "b"], "description": "x" * 900}).count("x") == 400


def test_rules_still_apply():
    assert relevance.ruled_out({"title": "Senior Python Developer"}, "junior") == "senior title"
    assert relevance.ruled_out({"title": "Senior Python Developer"}, "senior") is None
    assert relevance.ruled_out({"title": "Dev", "description": "Fluent German required"}, "junior")


def test_ranks_with_the_model_and_drops_weak_matches():
    jobs = [
        {"title": "Office Manager", "description": "Run the office"},
        {"title": "Python Web Developer", "description": "React and API work in python"},
        {"title": "Senior Python Developer", "description": "python python"},
    ]
    kept = relevance.relevant(jobs, DATA["candidate"], keyword_filter, model=FakeModel())
    assert [j["title"] for j in kept] == ["Python Web Developer"] and kept[0]["relevance"] > 0.5


def test_falls_back_to_keywords_without_the_model(monkeypatch):
    monkeypatch.setattr(relevance, "embedder", lambda: None)
    jobs = [{"title": "Junior Python Developer"}, {"title": "Platform Reliability Specialist", "description": "Python services"}]
    assert [j["title"] for j in relevance.relevant(jobs, DATA["candidate"], keyword_filter)] == ["Junior Python Developer"]


def test_the_labelled_set_is_balanced_and_the_baseline_is_known():
    truth = [j["relevant"] for j in DATA["jobs"]]
    assert len(truth) == 40 and sum(truth) == 20
    assert f1([keyword_filter(j) for j in DATA["jobs"]], truth) == pytest.approx(0.77, abs=0.01)


@pytest.mark.skipif(not (REAL_MODEL_DIR / "models").exists() or not models.is_downloaded("job_relevance"), reason="model not downloaded")
def test_real_model_beats_the_keyword_filter(monkeypatch):
    monkeypatch.setenv("CHRONOS_DATA_DIR", str(REAL_MODEL_DIR))
    relevance.embedder.cache_clear()
    model = relevance.embedder()
    assert model is not None and model.threshold == 0.35
    jobs = [dict(j) for j in DATA["jobs"]]
    kept = {j["title"] for j in relevance.relevant(jobs, DATA["candidate"], keyword_filter)}
    pred = [j["title"] in kept for j in DATA["jobs"]]
    truth = [j["relevant"] for j in DATA["jobs"]]
    model_f1, keyword_f1 = f1(pred, truth), f1([keyword_filter(j) for j in DATA["jobs"]], truth)
    assert model_f1 > keyword_f1 and model_f1 >= 0.85
    assert all(p for p, t in zip(pred, truth) if t)  # every relevant job kept
    relevance.embedder.cache_clear()


async def test_job_radar_ranks_listings_with_the_model(monkeypatch):
    monkeypatch.setattr(relevance, "embedder", lambda: FakeModel())
    seen = {}
    from agents.job_seeking import sources as extra_sources

    monkeypatch.setattr(extra_sources, "extra_sources", lambda candidate: [])  # no network in tests

    class Synth:
        async def get_base_profile(self, force_refresh=False):
            return DATA["candidate"]

    scraper = JobScraper.__new__(JobScraper)
    scraper.synthesizer = Synth()
    listings = [{"source": "R", "title": t, "company": "C", "url": "u", "tags": [], "description": d} for t, d in (
        ("Office Manager", "Run the office"), ("Python Web Developer", "React and API work in python"))]
    for name in ("fetch_remotive_jobs", "fetch_arbeitnow_jobs", "fetch_remoteok_jobs", "fetch_jobicy_jobs"):
        setattr(scraper, name, lambda seniority_level="junior", filter_jobs=True, _n=name: seen.setdefault(_n, filter_jobs) is None or [dict(x) for x in listings] if _n == "fetch_remotive_jobs" else [])

    from agents.job_seeking import job_scraper

    prompts = []
    monkeypatch.setattr(job_scraper, "generate_content_with_failover", lambda prompt_text: prompts.append(str(prompt_text)) or type("C", (), {"text": "matches"})())
    reply = await scraper.find_matches()
    assert reply.startswith("matches") and "kept 1 of 2 listings" in reply
    assert seen["fetch_remotive_jobs"] is False  # unfiltered: the model decides
    assert "Python Web Developer" in prompts[0] and "Office Manager" not in prompts[0]
