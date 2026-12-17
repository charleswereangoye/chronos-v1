"""One market scan: news calendar -> candles -> strategy engine -> risk check -> explanation.

Every level comes from the strategy engine (strategy.py) working on the candles.
The LLM is called only to explain a setup the code found and the risk check
approved, outside a news hold; otherwise the code's own words are used. The
result is a dict for the Telegram card, the journal and the scheduler.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from agents.markets_agent import instruments, market_data, strategy
from agents.markets_agent.advisor import MarketsAdvisor, plain_explanation
from agents.markets_agent.calendar_monitor import CalendarMonitor
from agents.markets_agent.market_data import MarketData
from agents.markets_agent.regime_analyzer import RegimeAnalyzer
from agents.markets_agent.risk_guard import RiskGuard
from shared.base_agent import AgentResult, AgentStatus, BaseAgent

logger = logging.getLogger("MarketsCoordinator")

READY = "READY_FOR_HITL_REVIEW"


class MarketsCoordinator(BaseAgent):
    def __init__(self, name: str = "MarketsCoordinator", data: MarketData | None = None,
                 config: strategy.StrategyConfig | None = None, charts: bool | None = None):
        import os

        super().__init__(name=name)
        # Chart images: on unless MARKET_CHARTS=off (or charts=False)
        self.charts = charts if charts is not None else os.getenv("MARKET_CHARTS", "on").strip().lower() not in ("off", "0", "false", "no")
        self.calendar_monitor = CalendarMonitor()
        self.data = data or market_data.source()
        self.config = config
        self.advisor = MarketsAdvisor()
        self.risk_guard = RiskGuard()

    def _result(self, pair: str, action: str, summary: str, **extra: Any) -> dict[str, Any]:
        base = {
            "pair": pair,
            "trade_action": action,
            "summary_status": summary,
            "market_bias": "NEUTRAL",
            "current_price": None,
            "key_levels": {},
            "risk_evaluation": {},
            "thesis": summary,
            "explained_by": "code",
            "evidence": {},
            "setup_status": None,
            "no_setup_reason": None,
        }
        base.update(extra)
        return base

    async def analyze_market(
        self,
        pair: str = "XAUUSD",
        account_balance: float = 10000.0,
        reference_time: Any | None = None,
        custom_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        custom_payload = custom_payload or {}
        cfg = self.config or strategy.load_strategy()
        try:
            inst = instruments.lookup(pair)
        except instruments.UnknownSymbol as e:
            return self._result(instruments.normalize(pair), "DATA_UNAVAILABLE", f"NO ANALYSIS: {e}")
        pair = inst.symbol

        # 1. News calendar: a hold pauses new orders, but the analysis still shows
        calendar_res = await self.calendar_monitor.run(
            {"pair": pair, "reference_time": reference_time, **custom_payload.get("calendar", {})}
        )
        calendar = calendar_res.data if calendar_res.is_success else {}
        hold = bool(calendar.get("defensive_hold"))
        hold_reason = calendar.get("hold_reason") if hold else None
        common = {
            "calendar_ok": calendar.get("calendar_ok", True) and calendar_res.is_success,
            "calendar_error": calendar.get("calendar_error"),
            "defensive_hold": hold,
            "hold_reason": hold_reason,
            "high_impact_events": calendar.get("high_impact_events", []),
            "sessions": RegimeAnalyzer.identify_market_sessions(
                datetime.fromisoformat(reference_time) if isinstance(reference_time, str) else reference_time
            ),
            "strategy": cfg.name,
        }

        # 2. Candles for every timeframe the strategy uses
        # The download blocks: keep it off the bot's event loop
        candles = await asyncio.to_thread(market_data.fetch_timeframes, self.data, inst, cfg.needed_timeframes())
        used_for = getattr(self.data, "used_for", None)  # only the fallback chain says which source answered
        used = used_for(pair) if used_for else [getattr(self.data, "name", "")]
        common["price_source"] = ", ".join(market_data.LABELS.get(n, n) for n in used if n)
        missing = [tf for tf in (cfg.timeframes.entry, cfg.timeframes.bias) if not candles.get(tf)]
        if missing:
            return self._result(pair, "DATA_UNAVAILABLE", f"NO ANALYSIS: no live {', '.join(missing)} candles from the price source", **common)
        price = candles[cfg.timeframes.entry][-1].close

        # 3. The strategy engine
        found = strategy.evaluate(inst, candles, cfg)
        if isinstance(found, strategy.NoSetup):
            bias = (found.bias or "NEUTRAL").upper()
            action = "DEFENSIVE_HOLD" if hold else "NEUTRAL_STANDBY"
            summary = f"HOLD: {hold_reason}" if hold else f"STANDBY: {found.reason}"
            result = self._result(pair, action, summary, market_bias=bias, current_price=price,
                                  thesis=f"No setup: {found.reason}.", no_setup_reason=found.reason,
                                  decimals=inst.decimals, **common)
            return await self._with_chart(result, candles[cfg.timeframes.entry], cfg.timeframes.entry, inst.decimals)

        # 4. Risk check for the plan (split entries, reward to risk on target 2)
        plan = self.risk_guard.validate_plan(
            direction="BUY" if found.direction == "bullish" else "SELL",
            entries=found.entries,
            stop_loss=found.stop,
            target_1=found.target_1,
            target_2=found.target_2,
            account_balance=account_balance,
            pair=pair,
            max_risk_pct=cfg.risk.max_risk_pct,
            min_final_rr=cfg.risk.min_final_rr,
            latest_price=self.data.last_price,
        )
        risk = plan.to_dict()
        if hold:
            action, summary = "DEFENSIVE_HOLD", f"HOLD: {hold_reason}"
        elif not plan.is_approved:
            action, summary = "REJECTED_BY_RISK_GUARD", "REJECTED: " + "; ".join(plan.rejection_reasons)
        else:
            action, summary = READY, f"VALIDATED: {cfg.name}; 1:{found.final_rr} on target 2, risk {risk['actual_risk_pct']}%"

        # 5. Explanation: the LLM only for a setup you'd act on; the code's words otherwise
        if action == READY:
            thesis, by = self.advisor.explain(found, risk, hold_reason)
        else:
            thesis, by = plain_explanation(found, hold_reason), "code"

        result = self._result(
            pair, action, summary,
            market_bias=found.direction.upper(),
            current_price=price,
            key_levels={
                "entry_1_aggressive_fvg": found.entry_1,
                "entry_2_extreme_ob": found.entry_2,
                "stop_loss": found.stop,
                "target_1": found.target_1,
                "target_2": found.target_2,
            },
            risk_evaluation=risk,
            thesis=thesis,
            explained_by=by,
            evidence=found.evidence,
            setup_status=found.status,
            decimals=inst.decimals,
            **common,
        )
        return await self._with_chart(result, candles[cfg.timeframes.entry], cfg.timeframes.entry, inst.decimals)

    async def _with_chart(self, result: dict[str, Any], candles, timeframe: str, decimals: int) -> dict[str, Any]:
        """Add a chart image of the scan (chart_path), drawn from the same candles. Optional."""
        if not self.charts:
            return result
        from agents.markets_agent import chart

        result["chart_path"] = await asyncio.to_thread(chart.chart_for_scan, result["pair"], candles, result, timeframe, decimals)
        return result

    async def execute(self, payload: dict[str, Any] | None = None) -> AgentResult:
        payload = payload or {}
        setup = await self.analyze_market(
            pair=payload.get("pair", "XAUUSD"),
            account_balance=float(payload.get("account_balance", payload.get("balance", 10000.0))),
            reference_time=payload.get("reference_time"),
            custom_payload=payload,
        )
        return AgentResult(status=AgentStatus.SUCCESS, data=setup)
