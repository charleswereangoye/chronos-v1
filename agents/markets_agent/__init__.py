"""Markets agent for Chronos: strategy setups found by code, news calendar, risk, journal.

Provides macro economic calendar monitoring, deterministic regime analysis,
mathematical risk guarding, Gemini context synthesis, and pipeline coordination.
"""

from agents.markets_agent.advisor import MarketsAdvisor
from agents.markets_agent.calendar_monitor import CalendarMonitor, EconomicEvent
from agents.markets_agent.coordinator import MarketsCoordinator
from agents.markets_agent.regime_analyzer import Candle, RegimeAnalyzer, RegimeSnapshot
from agents.markets_agent.risk_guard import RiskGuard, RiskValidationResult

__all__ = [
    "CalendarMonitor",
    "Candle",
    "EconomicEvent",
    "MarketsAdvisor",
    "MarketsCoordinator",
    "RegimeAnalyzer",
    "RegimeSnapshot",
    "RiskGuard",
    "RiskValidationResult",
]
