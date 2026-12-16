"""Step B fixes: template escaping, media library, Critic verdicts, A/B scores."""

import json
import random
from pathlib import Path

import pytest

from core import media

HOSTILE = '<script>alert("x")</script><img src=x onerror=alert(1)>'


# --- template escaping ----------------------------------------------------------

def test_cv_escapes_llm_and_scraped_text():
    from agents.job_seeking.tailor_engine import TailorEngine

    html = TailorEngine().render_html_cv("#123456", {"name": "Sam", "summary": HOSTILE, "skills": [HOSTILE]})
    assert "<script>" not in html and "<img" not in html
    assert "&lt;script&gt;" in html


def test_cover_letter_escapes_the_letter_body():
    from agents.job_seeking.cover_letter_generator import render_letter_html

    html = render_letter_html(HOSTILE, {"name": "Sam"})
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


# --- media library --------------------------------------------------------------

@pytest.fixture
def clip(tmp_path):
    f = tmp_path / "clip.mp4"
    f.write_bytes(b"fake video")
    return f


@pytest.fixture
def no_legacy(monkeypatch, tmp_path):
    monkeypatch.setattr(media, "LEGACY_DIRS", (tmp_path / "none",))


def test_saved_template_is_picked_for_reels(clip, no_legacy):
    saved = media.save_template(clip, "Wolf of Wall Street chest thump")
    assert saved.parent == media.library_dir() / "general"
    assert saved.name == "wolf_of_wall_street_chest_thump.mp4"
    assert media.pick_template("general") == str(saved)
    assert media.pick_template("SARCASTIC_REALIST") == str(saved)  # unknown category falls back to general


def test_save_never_overwrites(clip, no_legacy):
    a = media.save_template(clip, "same")
    b = media.save_template(clip, "same")
    assert a != b and a.exists() and b.exists()


def test_pick_prefers_templates_not_used_recently(clip, no_legacy):
    a = media.save_template(clip, "one")
    b = media.save_template(clip, "two")
    for _ in range(20):
        assert media.pick_template("general", avoid={a.name}) == str(b)


def test_legacy_folders_still_work(monkeypatch, tmp_path):
    legacy = tmp_path / "assets_video_templates"
    (legacy / "general").mkdir(parents=True)
    (legacy / "general" / "old.mp4").write_bytes(b"x")
    monkeypatch.setattr(media, "LEGACY_DIRS", (legacy,))
    assert media.pick_template("general").endswith("old.mp4")


def test_no_templates_returns_empty(no_legacy):
    assert media.pick_template("general") == ""


def test_video_agent_uses_the_library(clip, no_legacy, monkeypatch, tmp_path):
    from agents.social_agent import video_meme_agent
    from shared import memory

    monkeypatch.setattr(memory, "HISTORY_FILE_PATH", tmp_path / "history.json")
    saved = media.save_template(clip, "meme")
    assert video_meme_agent.VideoMemeAgent().select_template("general") == str(saved)


# --- Critic -------------------------------------------------------------------

@pytest.fixture
def critic_module():
    from agents.social_agent import critic_agent

    return critic_agent


def test_critic_error_is_not_a_pass(monkeypatch, critic_module):
    def boom(**kw):
        raise RuntimeError("quota")

    monkeypatch.setattr(critic_module, "generate_json_with_failover", boom)
    verdict = critic_module.CriticAgent().evaluate_content({}, {})
    assert verdict == {"pass": False, "feedback": "", "unavailable": True}


def test_critic_unusable_verdict_is_not_a_pass(monkeypatch, critic_module):
    monkeypatch.setattr(critic_module, "generate_json_with_failover", lambda **kw: {"pass": "yes"})
    assert critic_module.CriticAgent().evaluate_content({}, {})["unavailable"] is True


def test_critic_real_verdict(monkeypatch, critic_module):
    monkeypatch.setattr(critic_module, "generate_json_with_failover", lambda **kw: {"pass": False, "feedback": "too preachy"})
    assert critic_module.CriticAgent().evaluate_content({}, {}) == {"pass": False, "feedback": "too preachy", "unavailable": False}


class _Stub:
    def __init__(self, **methods):
        self.__dict__.update(methods)


async def _persona_draft(monkeypatch, verdicts):
    from agents.social_agent.social_coordinator import SocialAgentCoordinator

    coordinator = SocialAgentCoordinator.__new__(SocialAgentCoordinator)
    calls = {"creator": 0}

    def create(profile, critic_feedback=None):
        calls["creator"] += 1
        return {"image_quote": f"q{calls['creator']}", "x_post_text": "x", "meta_caption": "c"}

    async def fake_async(*a, **kw):
        return {}

    coordinator.analytics = _Stub(fetch_and_save_performance=fake_async)
    coordinator.researcher = _Stub(fetch_daily_research=lambda: _awaitable({"macro_news": ""}))
    coordinator.strategist = _Stub(generate_persona=lambda r, a: {"emotional_filter": "WICK_VICTIM"})
    coordinator.creator = _Stub(generate_unique_quote=create)
    it = iter(verdicts)
    coordinator.critic = _Stub(evaluate_content=lambda c, p: next(it))
    draft = await coordinator.generate_persona_draft()
    return draft, calls["creator"]


async def _awaitable(value):
    return value


async def test_critic_outage_flags_draft_without_retrying(monkeypatch):
    draft, creations = await _persona_draft(monkeypatch, [{"pass": False, "unavailable": True}])
    assert draft["critic"] == "unavailable" and creations == 1


async def test_three_rejections_keep_last_attempt_and_feedback(monkeypatch):
    rejections = [{"pass": False, "feedback": f"no {i}", "unavailable": False} for i in range(3)]
    draft, creations = await _persona_draft(monkeypatch, rejections)
    assert creations == 3
    assert draft["critic"] == "rejected" and draft["critic_feedback"] == "no 2" and draft["quote"] == "q3"


async def test_pass_on_second_try(monkeypatch):
    verdicts = [{"pass": False, "feedback": "meh", "unavailable": False}, {"pass": True, "feedback": "", "unavailable": False}]
    draft, creations = await _persona_draft(monkeypatch, verdicts)
    assert draft["critic"] == "passed" and creations == 2


def test_review_message_warns_when_critic_did_not_approve():
    from orchestrator.telegram_orchestrator import _critic_note

    assert _critic_note({"critic": "passed"}) == ""
    assert "couldn't review" in _critic_note({"critic": "unavailable"})
    assert "too preachy" in _critic_note({"critic": "rejected", "critic_feedback": "too preachy"})
    assert _critic_note({}) == ""  # drafts from before this change


# --- A/B scores -----------------------------------------------------------------

def test_choose_archetype_skips_last_and_follows_scores():
    from agents.social_agent.strategist_agent import MEME_ARCHETYPES, choose_archetype

    random.seed(1)
    picks = [choose_archetype({"GOLD_DEGEN": 1000}, last_used="WICK_VICTIM") for _ in range(200)]
    assert "WICK_VICTIM" not in picks
    assert picks.count("GOLD_DEGEN") > 150
    assert set(picks) <= set(MEME_ARCHETYPES)


def test_strategy_keeps_the_style_chosen_in_code(monkeypatch):
    from agents.social_agent import strategist_agent
    from shared import memory

    monkeypatch.setattr(memory, "HISTORY_FILE_PATH", Path("/nonexistent/history.json"))
    monkeypatch.setattr(strategist_agent, "choose_archetype", lambda scores, last: "CHART_ADDICT")
    monkeypatch.setattr(strategist_agent, "generate_json_with_failover", lambda **kw: {"emotional_filter": "SOMETHING_ELSE", "core_theme": "t"})
    strategy = strategist_agent.StrategistAgent().generate_persona({}, {})
    assert strategy["emotional_filter"] == "CHART_ADDICT" and strategy["core_theme"] == "t"


async def test_old_analytics_files_are_mapped_to_real_styles(monkeypatch, tmp_path):
    from agents.social_agent import analytics_agent
    from agents.social_agent.strategist_agent import MEME_ARCHETYPES
    from shared import memory

    old = tmp_path / "analytics.json"
    old.write_text(json.dumps({"format_scores": {"RELATABLE_MEME_TEXT": 85, "GOLD_DEGEN": 70}}))
    monkeypatch.setattr(memory, "HISTORY_FILE_PATH", tmp_path / "history.json")
    monkeypatch.setattr(analytics_agent, "STATE_FILE_PATH", tmp_path / "no_cookies.json")
    agent = analytics_agent.AnalyticsAgent()
    agent.analytics_file = old
    data = await agent.fetch_and_save_performance()
    assert set(data["format_scores"]) == set(MEME_ARCHETYPES)
    assert data["format_scores"]["GOLD_DEGEN"] == 70
