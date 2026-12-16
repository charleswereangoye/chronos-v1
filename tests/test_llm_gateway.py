"""The LLM gateway: providers, routing, fallbacks, logging, budgets."""

import httpx
import pytest

from core import llm
from core.db import connect
from core.llm import config as llm_config
from core.llm import providers
from core.llm.providers import Completion, ProviderError


class FakeProvider:
    def __init__(self, name, ok=True, available=True, text="hello"):
        self.name, self.ok, self._available, self.text = name, ok, available, text
        self.calls = []

    def available(self):
        return self._available

    def complete(self, req, attempts=3):
        self.calls.append(req)
        if not self.ok:
            raise ProviderError(f"{self.name} down")
        return Completion(text=self.text, provider=self.name, model=f"{self.name}-model", input_tokens=5, output_tokens=2)


@pytest.fixture
def fakes(monkeypatch):
    registry = {}

    def install(**specs):
        for name, spec in specs.items():
            registry[name] = FakeProvider(name, **spec)
        monkeypatch.setattr(llm, "build", lambda name, cfg: registry[name])
        return registry

    return install


def _calls():
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM llm_calls ORDER BY id")]


# --- routing and fallback --------------------------------------------------------

def test_gemini_is_first_by_default(fakes):
    p = fakes(gemini={}, groq={}, openrouter={}, openai={}, anthropic={}, ollama={})
    out = llm.generate("hi", task="social.creator_agent")
    assert out.provider == "gemini" and p["groq"].calls == []


def test_falls_back_in_order_and_logs_every_attempt(fakes):
    fakes(gemini={"ok": False}, groq={"available": False}, openrouter={"text": "from openrouter"}, openai={}, anthropic={}, ollama={})
    out = llm.generate("hello there", task="jobs.cover_letter_generator")
    assert out.text == "from openrouter"
    rows = _calls()
    assert [(r["provider"], r["ok"]) for r in rows] == [("gemini", 0), ("openrouter", 1)]
    assert rows[0]["error"] == "gemini down" and rows[1]["agent"] == "jobs"
    assert rows[1]["input_chars"] == len("hello there") and rows[1]["input_tokens"] == 5


def test_all_failing_raises_with_each_reason(fakes):
    fakes(gemini={"ok": False}, groq={"ok": False}, openrouter={"available": False}, openai={"available": False},
          anthropic={"available": False}, ollama={"available": False})
    with pytest.raises(llm.LLMError, match="gemini: gemini down.*groq: groq down"):
        llm.generate("x", task="markets.advisor")


def test_nothing_configured_is_its_own_error(fakes):
    fakes(**{n: {"available": False} for n in ("gemini", "groq", "openrouter", "openai", "anthropic", "ollama")})
    with pytest.raises(llm.NoProvider, match="GEMINI_API_KEY"):
        llm.generate("x", task="chat.chat_agent")


def test_per_task_routing_uses_most_specific_prefix(monkeypatch, tmp_path, fakes):
    local = tmp_path / "llm.local.toml"
    local.write_text('[routing.tasks]\n"social" = ["groq"]\n"social.creator_agent" = ["ollama", "gemini"]\n')
    monkeypatch.setenv("CHRONOS_LLM_CONFIG", str(local))
    llm_config.load.cache_clear()
    fakes(gemini={}, groq={}, ollama={"text": "local"}, openrouter={}, openai={}, anthropic={})
    assert llm.generate("x", task="social.creator_agent").provider == "ollama"
    assert llm.generate("x", task="social.news_agent").provider == "groq"
    assert llm.generate("x", task="jobs.job_scraper").provider == "gemini"


def test_local_override_merges_with_defaults(monkeypatch, tmp_path):
    local = tmp_path / "llm.local.toml"
    local.write_text('[providers.openai]\nmodel = "my-model"\n[budget]\ndaily_calls_per_agent = 5\n')
    monkeypatch.setenv("CHRONOS_LLM_CONFIG", str(local))
    llm_config.load.cache_clear()
    cfg = llm_config.load()
    assert cfg.providers["openai"].model == "my-model"
    assert cfg.providers["openai"].base_url == "https://api.openai.com/v1"  # kept from llm.toml
    assert cfg.budget.daily_calls_per_agent == 5


# --- budget ----------------------------------------------------------------------

def test_daily_budget_per_agent(monkeypatch, tmp_path, fakes):
    local = tmp_path / "llm.local.toml"
    local.write_text("[budget]\ndaily_calls_per_agent = 2\n")
    monkeypatch.setenv("CHRONOS_LLM_CONFIG", str(local))
    llm_config.load.cache_clear()
    fakes(gemini={}, groq={}, openrouter={}, openai={}, anthropic={}, ollama={})
    llm.generate("1", task="social.a")
    llm.generate("2", task="social.b")
    with pytest.raises(llm.BudgetExceeded, match="social reached its daily limit of 2"):
        llm.generate("3", task="social.c")
    assert llm.generate("other agent", task="jobs.x").provider == "gemini"  # budgets are per agent
    assert llm.usage_today() == {"social": 2, "jobs": 1}


# --- task names ----------------------------------------------------------------

def test_task_is_inferred_from_the_calling_agent_module(fakes):
    fakes(gemini={}, groq={}, openrouter={}, openai={}, anthropic={}, ollama={})
    caller = {"__name__": "agents.social_agent.creator_agent", "llm": llm}
    exec("def make():\n    return llm.generate('x')", caller)
    caller["make"]()
    assert _calls()[-1]["task"] == "social.creator_agent"


def test_shared_helper_tags_the_real_caller(fakes):
    fakes(gemini={}, groq={}, openrouter={}, openai={}, anthropic={}, ollama={})
    from shared import llm as shared_llm

    caller = {"__name__": "agents.markets_agent.advisor", "helper": shared_llm.generate_content_with_failover}
    exec("def make():\n    return helper('x')", caller)
    assert caller["make"]().text == "hello"
    assert _calls()[-1]["task"] == "markets.advisor"


# --- JSON ----------------------------------------------------------------------

@pytest.mark.parametrize(("text", "expected"), [
    ('{"a": 1}', {"a": 1}),
    ('```json\n{"a": 1}\n```', {"a": 1}),
    ('Sure! {"a": 1} hope that helps', {"a": 1}),
    ("[1, 2]", [1, 2]),
])
def test_parse_json(text, expected):
    assert llm.parse_json(text) == expected


def test_json_helper_retries_only_on_invalid_json(fakes):
    from shared import llm as shared_llm

    p = fakes(gemini={"text": "not json"}, groq={}, openrouter={}, openai={}, anthropic={}, ollama={})
    assert shared_llm.generate_json_with_failover("x", max_attempts=3, default_fallback={"ok": False}) == {"ok": False}
    assert len(p["gemini"].calls) == 3 and all(c.json_mode for c in p["gemini"].calls)


def test_json_helper_does_not_retry_an_outage(fakes):
    from shared import llm as shared_llm

    p = fakes(**{n: {"ok": False} for n in ("gemini", "groq", "openrouter", "openai", "anthropic", "ollama")})
    assert shared_llm.generate_json_with_failover("x", max_attempts=3, default_fallback={"safe": True}) == {"safe": True}
    assert len(p["gemini"].calls) == 1


def test_json_helper_raises_without_fallback(fakes):
    from shared import llm as shared_llm

    fakes(**{n: {"ok": False} for n in ("gemini", "groq", "openrouter", "openai", "anthropic", "ollama")})
    with pytest.raises(llm.LLMError):
        shared_llm.generate_json_with_failover("x")


# --- providers ------------------------------------------------------------------

def test_gemini_key_groups_match_v1(monkeypatch):
    for i, key in enumerate(["k1", "k2", "", "k4", "k5"], start=1):
        monkeypatch.setenv(f"GEMINI_API_KEY_{i}", key)
    p = providers.GeminiProvider("gemini", llm_config.ProviderConfig(type="gemini", models=["model-a", "model-b"]))
    assert p.keys() == [("k1", "model-a"), ("k2", "model-a"), ("k4", "model-b"), ("k5", "model-b")]


def test_gemini_single_unnumbered_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "solo")
    p = providers.GeminiProvider("gemini", llm_config.ProviderConfig(type="gemini", models=["m"]))
    assert p.keys() == [("solo", "m")]


def _capture(monkeypatch, response):
    seen = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        seen.update(url=url, body=json, headers=headers)
        return httpx.Response(200, json=response)

    monkeypatch.setattr(providers.httpx, "post", fake_post)
    return seen


def test_openai_compatible_request(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gk")
    seen = _capture(monkeypatch, {"choices": [{"message": {"content": "hi"}}], "usage": {"prompt_tokens": 3, "completion_tokens": 1}})
    cfg = llm_config.ProviderConfig(type="openai", base_url="https://api.groq.com/openai/v1", api_key_env="GROQ_API_KEY", model="llama")
    out = providers.OpenAICompatibleProvider("groq", cfg).complete(providers.Request("q", system="sys", temperature=0.2, json_mode=True))
    assert seen["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert seen["headers"]["Authorization"] == "Bearer gk"
    assert seen["body"]["messages"] == [{"role": "system", "content": "sys"}, {"role": "user", "content": "q"}]
    assert seen["body"]["response_format"] == {"type": "json_object"} and seen["body"]["temperature"] == 0.2
    assert (out.text, out.input_tokens, out.output_tokens) == ("hi", 3, 1)


def test_local_ollama_needs_no_key_but_needs_a_model():
    cfg = llm_config.ProviderConfig(type="openai", base_url="http://localhost:11434/v1", model="")
    assert not providers.OpenAICompatibleProvider("ollama", cfg).available()
    cfg.model = "llama3.2"
    assert providers.OpenAICompatibleProvider("ollama", cfg).available()


def test_anthropic_request(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ak")
    seen = _capture(monkeypatch, {"content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 4, "output_tokens": 1}})
    cfg = llm_config.ProviderConfig(type="anthropic", api_key_env="ANTHROPIC_API_KEY", model="claude-model")
    out = providers.AnthropicProvider("anthropic", cfg).complete(providers.Request("q", system="sys", json_mode=True))
    assert seen["url"] == "https://api.anthropic.com/v1/messages"
    assert seen["headers"]["x-api-key"] == "ak" and seen["body"]["system"] == "sys"
    assert "JSON object" in seen["body"]["messages"][0]["content"]
    assert (out.text, out.input_tokens) == ("ok", 4)


def test_http_errors_become_provider_errors(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setattr(providers.httpx, "post", lambda *a, **k: httpx.Response(429, text="rate limited"))
    cfg = llm_config.ProviderConfig(type="openai", base_url="https://api.openai.com/v1", api_key_env="OPENAI_API_KEY", model="m")
    with pytest.raises(ProviderError, match="HTTP 429"):
        providers.OpenAICompatibleProvider("openai", cfg).complete(providers.Request("q"))


def test_unset_model_means_unavailable(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    cfg = llm_config.load().providers["openai"]
    assert cfg.model == "" and not providers.build("openai", cfg).available()


# --- doctor ----------------------------------------------------------------------

def test_doctor_accepts_any_provider(monkeypatch, tmp_path):
    from core import doctor

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("OWNER_TELEGRAM_ID", "1")
    monkeypatch.setenv("GROQ_API_KEY", "g")  # no Gemini at all
    lines, can_start = doctor.report()
    assert can_start
    assert any("groq: llama-3.3-70b-versatile" in line for line in lines)


def test_doctor_fails_with_no_provider(monkeypatch):
    from core import doctor

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("OWNER_TELEGRAM_ID", "1")
    lines, can_start = doctor.report()
    assert not can_start and any("no AI provider configured" in line for line in lines)


def test_gemini_client_stays_alive_for_the_request(monkeypatch):
    """Regression: a client used in one expression was garbage collected (and closed) before the call."""
    import types
    import weakref

    class FakeModels:
        def __init__(self, parent):
            self.parent = parent

        def generate_content(self, model, contents, config):
            if self.parent() is None:
                raise RuntimeError("Cannot send a request, as the client has been closed.")
            return types.SimpleNamespace(text="alive", usage_metadata=None)

    class FakeClient:
        def __init__(self, api_key, http_options=None):
            self.models = FakeModels(weakref.ref(self))

    from google import genai

    monkeypatch.setattr(genai, "Client", FakeClient)
    monkeypatch.setenv("GEMINI_API_KEY_1", "k")
    p = providers.GeminiProvider("gemini", llm_config.ProviderConfig(type="gemini", models=["m"]))
    assert p.complete(providers.Request("hi")).text == "alive"


def test_gemini_calls_have_a_timeout(monkeypatch):
    """Regression: with no timeout a stalled Gemini call hung for 9+ minutes."""
    import types

    seen = {}

    class FakeClient:
        def __init__(self, api_key, http_options=None):
            seen["timeout"] = getattr(http_options, "timeout", None)
            self.models = types.SimpleNamespace(
                generate_content=lambda model, contents, config: types.SimpleNamespace(text="ok", usage_metadata=None)
            )

    from google import genai

    monkeypatch.setattr(genai, "Client", FakeClient)
    monkeypatch.setenv("GEMINI_API_KEY_1", "k")
    p = providers.GeminiProvider("gemini", llm_config.ProviderConfig(type="gemini", models=["m"]))
    p.complete(providers.Request("hi"))
    assert seen["timeout"] == providers.GEMINI_TIMEOUT_MS
