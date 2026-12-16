"""Shape of the trade briefing the forex advisor asks the LLM for."""

from typing import Literal

from pydantic import BaseModel


class KeyLevels(BaseModel):
    htf_ob_zone: str = ""
    entry_1_aggressive_fvg: float = 0.0
    entry_2_extreme_ob: float = 0.0
    stop_loss: float = 0.0
    target_1: float = 0.0
    target_2: float = 0.0


class ForexBriefing(BaseModel):
    market_bias: Literal["BULLISH", "BEARISH", "NEUTRAL"]
    key_levels: KeyLevels
    thesis: str
