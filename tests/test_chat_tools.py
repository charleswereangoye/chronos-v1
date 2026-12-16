"""Chat runs the other agents' read-only actions (step F1)."""

import tomllib
from pathlib import Path

import pytest

from agents.general_chat import tools
from agents.general_chat.tools import Route
from core import markets
from core.llm.providers import Completion
from core.profile import load_profile

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("text, hinted", [
    ("How does gold look?", True), ("scan EURUSD", True), ("any new jobs?", True), ("what's on my calendar today", True),
    ("brief me", True), ("show my journal", True), ("Tell me a joke", False), ("hello there", False), ("", False),
    ("x " * 300, False),  # long texts are chat, not commands
])
def test_cheap_keyword_check(text, hinted):
    assert tools.maybe_action(text) is hinted


def test_route_uses_the_llm_and_falls_back_to_chat(monkeypatch):
    monkeypatch.setattr(tools, "generate_json_with_failover", lambda **k: {"tool": "market_scan", "symbol": "XAUUSD"})
    assert tools.route("how does gold look") == Route(tool="market_scan", symbol="XAUUSD")
    monkeypatch.setattr(tools, "generate_json_with_failover", lambda **k: {"tool": "market_scan", "symbol": ""})
    assert tools.route("scan something").tool == "none"  # no symbol: just chat
    monkeypatch.setattr(tools, "generate_json_with_failover", lambda **k: {"tool": "entry_check", "entry_text": ""})
    assert tools.route("XAUUSD buy 2650 sl 2645").entry_text == "XAUUSD buy 2650 sl 2645"

    def down(**k):
        raise RuntimeError("no providers")

    monkeypatch.setattr(tools, "generate_json_with_failover", down)
    assert tools.route("scan gold").tool == "none"


def test_route_test_set_uses_the_real_tool_list():
    data = tomllib.loads((ROOT / "agents/general_chat/evals/route.toml").read_text(encoding="utf-8"))
    real = "\n".join(f"- {name}: {about}" for name, about in tools.TOOLS.items())
    assert all(case["vars"]["tools"] == real for case in data["cases"])


async def test_market_scan_reply_is_the_scan_itself(monkeypatch):
    setup = {"pair": "XAUUSD", "trade_action": "READY_FOR_HITL_REVIEW", "market_bias": "BULLISH", "current_price": 2659.8,
             "key_levels": {"entry_1_aggressive_fvg": 2657.6, "entry_2_extreme_ob": 2656.3, "stop_loss": 2653.1, "target_1": 2662.1, "target_2": 2671.4},
             "risk_evaluation": {"risk_reward_ratio": 2.83}, "thesis": "Swept the low, changed character."}

    async def scan(symbol, trigger="telegram"):
        return markets.ScanResult(pair=symbol, ok=True, setup=setup)

    monkeypatch.setattr(markets, "scan", scan)
    reply, note = await tools.run(Route(tool="market_scan", symbol="XAUUSD"))
    assert "2657.6 / 2656.3" in reply and "stop 2653.1" in reply and "1:2.83" in reply
    assert note == "[ran a market scan of XAUUSD: READY_FOR_HITL_REVIEW]"


async def test_calendar_and_journal(monkeypatch):
    from agents.daily_updates import calendar_feed

    def not_set_up(now=None, ics=None):
        raise calendar_feed.CalendarError("The calendar isn't set up: add CALENDAR_ICS_URL")

    monkeypatch.setattr(calendar_feed, "today", not_set_up)
    reply, _ = await tools.run(Route(tool="calendar_today"))
    assert "CALENDAR_ICS_URL" in reply
    reply, _ = await tools.run(Route(tool="journal"))
    assert "journal is empty" in reply


@pytest.fixture
def chat_agent(tmp_path, monkeypatch):
    from agents.general_chat.chat_agent import ChatAgent
    from core import llm

    agent = ChatAgent.__new__(ChatAgent)
    agent.memory_size, agent.memories, agent.memory_file = 15, {}, str(tmp_path / "m.json")
    agent.chat_settings = load_profile().chat
    chatted = []
    monkeypatch.setattr(llm, "generate", lambda prompt, **k: chatted.append(str(prompt)) or Completion(text="chat reply", provider="gemini", model="m"))
    return agent, chatted


async def test_chat_runs_an_action_and_remembers_a_note(chat_agent, monkeypatch):
    agent, chatted = chat_agent
    monkeypatch.setattr(tools, "route", lambda text: Route(tool="journal"))
    reply = await agent.chat(1, "show my journal")
    assert "journal is empty" in reply and chatted == []  # no chat call: the action answered
    assert agent.memories["1"] == [{"role": "user", "content": "show my journal"}, {"role": "assistant", "content": "[showed the journal]"}]


async def test_ordinary_chat_makes_no_routing_call(chat_agent, monkeypatch):
    agent, chatted = chat_agent
    monkeypatch.setattr(tools, "route", lambda text: pytest.fail("routing should not run"))
    assert await agent.chat(1, "Tell me a joke") == "chat reply"


async def test_router_says_none_so_it_chats(chat_agent, monkeypatch):
    agent, chatted = chat_agent
    monkeypatch.setattr(tools, "route", lambda text: Route())
    assert await agent.chat(1, "What is a fair value gap in trading?") == "chat reply" and len(chatted) == 1


async def test_a_failing_action_is_reported(chat_agent, monkeypatch):
    agent, _ = chat_agent
    monkeypatch.setattr(tools, "route", lambda text: Route(tool="job_matches"))

    async def boom(r):
        raise RuntimeError("job boards unreachable")

    monkeypatch.setattr(tools, "run", boom)
    assert (await agent.chat(1, "any new jobs?")).startswith("❌ That action failed")
