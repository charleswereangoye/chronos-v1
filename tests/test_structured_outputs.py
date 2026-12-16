"""Structured outputs: schemas are sent to the model and answers are checked against them."""

import json
import types
import weakref

import pytest

from core import llm
from core.llm import config as llm_config
from core.llm import providers
from core.llm.providers import Completion

from agents.markets_agent.schemas import Explanation
from agents.job_seeking.schemas import CandidateProfile
from agents.social_agent.schemas import CriticVerdict, SocialPost


class OneProvider:
    """Answers with the queued texts, one per call, and records each request."""

    def __init__(self, *texts):
        self.texts = list(texts)
        self.requests = []

    def available(self):
        return True

    def complete(self, req, attempts=3):
        self.requests.append(req)
        return Completion(text=self.texts.pop(0), provider="gemini", model="m")


@pytest.fixture
def answers(monkeypatch):
    def install(*texts):
        provider = OneProvider(*texts)
        monkeypatch.setattr(llm, "build", lambda name, cfg: provider)
        return provider

    return install


# --- schemas -----------------------------------------------------------------------

def test_schemas_are_self_contained_for_the_model():
    schema = llm.json_schema(CandidateProfile)
    assert "$ref" not in json.dumps(schema) and "$defs" not in schema
    assert list(schema["properties"]["projects"]["items"]["properties"]) == ["name", "role", "stack", "highlights"]


def test_critic_schema_keeps_the_pass_field_name():
    assert list(llm.json_schema(CriticVerdict)["properties"]) == ["pass", "feedback"]


# --- gateway validation -------------------------------------------------------------

def test_valid_answer_comes_back_in_the_schema_shape(answers):
    provider = answers('{"pass": true}')
    assert llm.generate_json("judge", task="social.critic_agent", schema=CriticVerdict) == {"pass": True, "feedback": ""}
    sent = provider.requests[0]
    assert sent.schema == llm.json_schema(CriticVerdict) and sent.json_mode


def test_answer_missing_a_field_is_rejected(answers):
    answers('{"image_quote": "hi"}')
    with pytest.raises(ValueError, match="doesn't match SocialPost"):
        llm.generate_json("write", task="social.creator_agent", schema=SocialPost)


def test_wrong_value_is_rejected(answers):
    answers('{"market_bias": "SIDEWAYS", "key_levels": {}, "thesis": "t"}')
    with pytest.raises(ValueError, match="Explanation"):
        llm.generate_json("brief", task="markets.advisor", schema=Explanation)


def test_helper_asks_again_after_a_mismatch(answers):
    from shared.llm import generate_json_with_failover

    provider = answers('{"image_quote": ""}', '{"image_quote": "ok", "x_post_text": "x", "meta_caption": "c"}')
    out = generate_json_with_failover("write", max_attempts=2, schema=SocialPost)
    assert out == {"image_quote": "ok", "x_post_text": "x", "meta_caption": "c"}
    assert len(provider.requests) == 2


def test_helper_falls_back_when_every_answer_mismatches(answers):
    from shared.llm import generate_json_with_failover

    answers("{}", "{}")
    assert generate_json_with_failover("x", max_attempts=2, schema=SocialPost, default_fallback={"safe": 1}) == {"safe": 1}


# --- providers receive the schema ---------------------------------------------------

def test_gemini_gets_the_schema_natively(monkeypatch):
    from google import genai

    seen = {}

    class Models:
        def __init__(self, parent):
            self.parent = parent

        def generate_content(self, model, contents, config):
            seen["config"] = config
            return types.SimpleNamespace(text="{}", usage_metadata=None)

    class Client:
        def __init__(self, api_key, http_options=None):
            self.models = Models(weakref.ref(self))

    monkeypatch.setattr(genai, "Client", Client)
    monkeypatch.setenv("GEMINI_API_KEY_1", "k")
    p = providers.GeminiProvider("gemini", llm_config.ProviderConfig(type="gemini", models=["m"]))
    schema = llm.json_schema(CriticVerdict)
    p.complete(providers.Request("judge", schema=schema))
    assert seen["config"].response_json_schema == schema
    assert seen["config"].response_mime_type == "application/json"


def test_other_providers_get_the_schema_in_the_prompt(monkeypatch):
    import httpx

    monkeypatch.setenv("GROQ_API_KEY", "g")
    seen = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        seen["body"] = json
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    monkeypatch.setattr(providers.httpx, "post", fake_post)
    cfg = llm_config.ProviderConfig(type="openai", base_url="https://api.groq.com/openai/v1", api_key_env="GROQ_API_KEY", model="m")
    providers.OpenAICompatibleProvider("groq", cfg).complete(providers.Request("judge", schema=llm.json_schema(CriticVerdict)))
    content = seen["body"]["messages"][-1]["content"]
    assert content.startswith("judge") and '"pass"' in content and "JSON Schema" in content
    assert seen["body"]["response_format"] == {"type": "json_object"}


# --- each agent asks with its schema --------------------------------------------------

@pytest.fixture
def capture(monkeypatch):
    def install(module, result):
        seen = {}

        def fake(**kwargs):
            seen.update(kwargs)
            return result

        monkeypatch.setattr(module, "generate_json_with_failover", fake)
        return seen

    return install


def test_critic_uses_its_schema(capture):
    from agents.social_agent import critic_agent

    seen = capture(critic_agent, {"pass": True, "feedback": ""})
    critic_agent.CriticAgent().evaluate_content({}, {})
    assert seen["schema"] is CriticVerdict


def test_markets_advisor_uses_its_schema(capture):
    from agents.markets_agent import advisor

    from agents.markets_agent.strategy import Setup

    seen = capture(advisor, {"thesis": "A plain explanation of the setup."})
    setup = Setup("XAUUSD", "bullish", 2650.0, None, 2645.0, 2655.0, 2665.0, 3.0, "waiting", {"choch": {"level": 2652.0, "time": 0}})
    advisor.MarketsAdvisor().explain(setup, {})
    assert seen["schema"] is Explanation


def test_creator_uses_schema_and_still_skips_duplicates(capture, monkeypatch, tmp_path):
    from agents.social_agent import creator_agent
    from shared import memory

    history = tmp_path / "history.json"
    history.write_text(json.dumps({"quotes": ["seen before"]}))
    monkeypatch.setattr(memory, "HISTORY_FILE_PATH", history)
    answers_iter = iter([
        {"image_quote": "seen before", "x_post_text": "x", "meta_caption": "c"},
        {"image_quote": "fresh joke", "x_post_text": "x", "meta_caption": "c"},
    ])
    seen = {}

    def fake(**kwargs):
        seen.update(kwargs)
        return next(answers_iter)

    monkeypatch.setattr(creator_agent, "generate_json_with_failover", fake)
    out = creator_agent.CreatorAgent().generate_unique_quote({"emotional_filter": "WICK_VICTIM"})
    assert out["image_quote"] == "fresh joke" and seen["schema"] is SocialPost


def test_profile_synthesis_uses_candidate_schema(capture):
    import asyncio

    from agents.job_seeking import profile_synthesizer

    seen = capture(profile_synthesizer, {"name": "Alex Example"})
    synth = profile_synthesizer.ProfileSynthesizer()
    tailored = asyncio.run(_tailor(synth))
    assert seen["schema"] is CandidateProfile and tailored["name"] == "Alex Example"


async def _tailor(synth):
    async def base(force_refresh=False):
        return {"name": "Alex Example", "skills": ["Python"]}

    synth.get_base_profile = base
    return await synth.synthesize("Python backend role")
