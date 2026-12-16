"""Explains a setup the strategy engine found, in plain words.

The engine (strategy.py) sets every level. This module only turns its result into
a short explanation: the LLM writes it from the facts (markets.explain prompt), and
if no LLM answers, the code writes a plain one itself. Nothing here can change a
price, so an LLM failure never blocks or alters a setup.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from agents.markets_agent.schemas import Explanation
from agents.markets_agent.strategy import Setup
from core.prompts import render
from shared.llm import generate_json_with_failover

logger = logging.getLogger("MarketsAdvisor")


def _hhmm(ts: int | None) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%H:%M UTC") if ts else ""


def facts(setup: Setup, risk: dict[str, Any], hold_reason: str | None = None) -> dict[str, Any]:
    """Everything the explanation may mention, and nothing else."""
    ev = setup.evidence
    out: dict[str, Any] = {
        "symbol": setup.symbol,
        "direction": setup.direction,
        "strategy": ev.get("strategy"),
        "current_price": ev.get("price"),
        "entry_1_gap_midpoint": setup.entry_1,
        "entry_2_order_block_midpoint": setup.entry_2,
        "stop": setup.stop,
        "target_1": setup.target_1,
        "target_2_liquidity": setup.target_2,
        "reward_to_risk_on_target_2": setup.final_rr,
        "status": setup.status.replace("_", " "),
        "timeframes": {"bias": ev.get("bias_timeframe"), "entry": ev.get("entry_timeframe")},
        "news_hold": hold_reason or None,
    }
    if ev.get("sweep"):
        out["sweep"] = {"level": ev["sweep"]["level"], "time": _hhmm(ev["sweep"]["time"])}
    if ev.get("choch"):
        out["change_of_character"] = {"level": ev["choch"]["level"], "time": _hhmm(ev["choch"]["time"])}
    if ev.get("gap"):
        out["fair_value_gap"] = {"bottom": ev["gap"]["bottom"], "top": ev["gap"]["top"]}
    if ev.get("block"):
        out["order_block"] = {"bottom": ev["block"]["bottom"], "top": ev["block"]["top"]}
    if ev.get("zone"):
        out["zone"] = {"name": ev["zone"]["label"], "bottom": ev["zone"]["bottom"], "top": ev["zone"]["top"]}
    if risk.get("actual_risk_pct") is not None:
        out["account_risk_percent"] = risk.get("actual_risk_pct")
    return {k: v for k, v in out.items() if v is not None}


def plain_explanation(setup: Setup, hold_reason: str | None = None) -> str:
    """The explanation the code writes when no LLM answers."""
    ev = setup.evidence
    side = "low" if setup.direction == "bullish" else "high"
    parts = []
    if ev.get("sweep"):
        parts.append(f"Price swept the {ev['sweep']['level']} swing {side}, then changed character through {ev['choch']['level']}.")
    else:
        parts.append(f"Price changed character through {ev['choch']['level']} in the {setup.direction} direction.")
    entries = f"{setup.entry_1}" + (f" and {setup.entry_2}" if setup.entry_2 is not None else "")
    parts.append(
        f"The plan: limit entries at {entries}, stop at {setup.stop}, target 1 at {setup.target_1} "
        f"and target 2 at {setup.target_2} (1:{setup.final_rr} on target 2)."
    )
    parts.append(f"It is cancelled if price reaches {setup.stop} before the entries fill.")
    if hold_reason:
        parts.append("A news hold is active: new orders should wait until it ends.")
    return " ".join(parts)


class MarketsAdvisor:
    """Writes the explanation for a setup. Never sets or changes a level."""

    def explain(self, setup: Setup, risk: dict[str, Any], hold_reason: str | None = None) -> tuple[str, str]:
        """(explanation, who wrote it: 'llm' or 'code')."""
        f = facts(setup, risk, hold_reason)
        prompt = render("markets.explain", symbol=setup.symbol, facts=json.dumps(f, indent=2))
        try:
            answer = generate_json_with_failover(prompt_text=prompt, temperature=0.2, max_attempts=2, schema=Explanation)
            thesis = str(answer.get("thesis", "")).strip()
            if thesis:
                return thesis, "llm"
        except Exception as e:  # noqa: BLE001  any LLM failure falls back to the code's own words
            logger.warning(f"Explanation unavailable, using the plain one: {e}")
        return plain_explanation(setup, hold_reason), "code"
