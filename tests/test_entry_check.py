"""'Is my entry good?' and the any-symbol menu (step D7)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from core import markets


@pytest.mark.parametrize("text, parsed", [
    ("XAUUSD buy 2650 sl 2645 tp 2665", ("XAUUSD", "BUY", 2650.0, 2645.0, 2665.0)),
    ("sell eur/usd 1.0850 1.0870", ("EURUSD", "SELL", 1.085, 1.087, None)),
    ("gold long 2650 2645", ("XAUUSD", "BUY", 2650.0, 2645.0, None)),
])
def test_parse_entry(text, parsed):
    assert markets.parse_entry(text) == parsed


def test_parse_entry_explains_the_format():
    with pytest.raises(ValueError, match="XAUUSD buy 2650"):
        markets.parse_entry("XAUUSD 2650")


SETUP = {
    "pair": "XAUUSD", "trade_action": "READY_FOR_HITL_REVIEW", "market_bias": "BULLISH", "defensive_hold": False,
    "key_levels": {"entry_1_aggressive_fvg": 2650.0, "entry_2_extreme_ob": 2648.0, "stop_loss": 2645.0, "target_1": 2655.0, "target_2": 2665.0},
}


@pytest.fixture
def scanned(monkeypatch):
    def install(setup):
        async def fake_scan(symbol, trigger="telegram"):
            return markets.ScanResult(pair=symbol, ok=True, setup=setup)
        monkeypatch.setattr(markets, "scan", fake_scan)
    return install


async def test_a_trade_that_lines_up(scanned):
    scanned(SETUP)
    check = await markets.check_entry("XAUUSD buy 2650.5 sl 2644.5 tp 2665")
    assert check.ok and check.verdict.startswith("Lines up")
    assert any("with the bullish bias" in p for p in check.points)
    assert any("1:2.42" in p for p in check.points)
    assert check.lots == 0.16  # $100 / (60 pips x $10) = 0.166 -> 0.16


async def test_against_the_bias_and_too_little_reward(scanned):
    scanned(SETUP)
    check = await markets.check_entry("XAUUSD sell 2650 sl 2655 tp 2645")
    assert check.ok and check.verdict.startswith("Against")
    assert any("against the bullish bias" in p for p in check.points)
    assert any("only 1:1.00" in p for p in check.points)


async def test_tight_stop_and_missing_target_use_the_code_levels(scanned):
    scanned(SETUP)
    check = await markets.check_entry("XAUUSD buy 2650 2647")
    assert any("inside the structure" in p for p in check.points)
    assert any("code's target 2" in p for p in check.points)
    assert check.verdict.startswith("Reasonable")


async def test_news_hold_and_bad_input(scanned):
    scanned({**SETUP, "defensive_hold": True, "hold_reason": "US CPI in 10 minutes"})
    held = await markets.check_entry("XAUUSD buy 2650 sl 2645 tp 2665")
    assert held.verdict.startswith("Against") and any("US CPI" in p for p in held.points)
    wrong_side = await markets.check_entry("XAUUSD buy 2650 sl 2655 tp 2665")
    assert not wrong_side.ok and "below the entry" in wrong_side.error
    unknown = await markets.check_entry("FOOBAR buy 10 9 13")
    assert not unknown.ok and "markets.local.toml" in unknown.error


def _update(text):
    update = MagicMock()
    update.message.text = text
    update.message.reply_text = AsyncMock()
    return update


async def test_menu_routes_to_symbol_and_entry_screens():
    from orchestrator import telegram_orchestrator as bot

    assert await bot.markets_menu_handler(_update("2. 🔎 Analyze Another Symbol"), MagicMock()) == bot.MARKETS_CUSTOM_PAIR
    assert await bot.markets_menu_handler(_update("3. ✅ Is My Entry Good?"), MagicMock()) == bot.MARKETS_ENTRY_CHECK
    assert await bot.receive_entry_check(_update("0. 🔙 Back to Markets Menu"), MagicMock()) == bot.MARKETS_MENU


async def test_entry_check_screen_replies_with_the_verdict(scanned):
    from orchestrator import telegram_orchestrator as bot

    scanned(SETUP)
    update = _update("XAUUSD buy 2650.5 sl 2644.5 tp 2665")
    assert await bot.receive_entry_check(update, MagicMock()) == bot.MARKETS_MENU
    sent = " ".join(str(c.args[0]) for c in update.message.reply_text.call_args_list)
    assert "Lines up with the strategy" in sent and "never places trades" in sent


def test_old_forex_buttons_still_work():
    import inspect

    from orchestrator import telegram_orchestrator as bot

    assert 'data.startswith("forex_")' in inspect.getsource(bot.handle_callback_query)


def test_old_balance_variable_still_works(monkeypatch):
    monkeypatch.delenv("MARKETS_ACCOUNT_BALANCE", raising=False)
    monkeypatch.setenv("FOREX_ACCOUNT_BALANCE", "5000")
    assert markets.account_balance() == 5000
    monkeypatch.setenv("MARKETS_ACCOUNT_BALANCE", "7000")
    assert markets.account_balance() == 7000


async def test_a_plan_without_a_stop_is_compared_without_crashing(scanned):
    # Found by the type check: the stop comparison ran even when the code's plan had no stop
    levels = {k: v for k, v in SETUP["key_levels"].items() if k != "stop_loss"}
    scanned({**SETUP, "key_levels": levels})
    check = await markets.check_entry("XAUUSD buy 2650 sl 2645 tp 2665")
    assert check.ok and not any("inside the structure" in p for p in check.points)
