import logging
import math
from dataclasses import dataclass
from typing import Any, ClassVar

from agents.forex_agent import instruments
from agents.forex_agent.instruments import Instrument
from shared.base_agent import AgentResult, AgentStatus, BaseAgent

logger = logging.getLogger("RiskGuard")


@dataclass
class RiskValidationResult:
    is_approved: bool
    status: str  # "APPROVED" or "REJECTED"
    risk_reward_ratio: float
    risk_distance: float
    reward_distance: float
    risk_pips: float
    reward_pips: float
    max_risk_dollars: float
    actual_risk_dollars: float
    actual_risk_pct: float
    recommended_lots: float
    rejection_reasons: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_approved": self.is_approved,
            "status": self.status,
            "risk_reward_ratio": round(self.risk_reward_ratio, 2),
            "risk_distance": round(self.risk_distance, 5),
            "reward_distance": round(self.reward_distance, 5),
            "risk_pips": round(self.risk_pips, 1),
            "reward_pips": round(self.reward_pips, 1),
            "max_risk_dollars": round(self.max_risk_dollars, 2),
            "actual_risk_dollars": round(self.actual_risk_dollars, 2),
            "actual_risk_pct": round(self.actual_risk_pct, 3),
            "recommended_lots": round(self.recommended_lots, 3),
            "rejection_reasons": self.rejection_reasons,
        }


class RiskGuard(BaseAgent):
    """Mathematical Safety Bounds & Capital Protection Gatekeeper.

    Enforces unbreakable risk constraints:
    1. Maximum 1.0% account risk per trade setup.
    2. Unbreakable minimum 1:2.0 Risk-to-Reward ratio.
    Rejects any trade setup that fails these institutional safety bounds.
    """

    MAX_ACCOUNT_RISK_RATIO: ClassVar[float] = 0.01  # Hard ceiling: 1%
    MIN_RISK_REWARD_RATIO: ClassVar[float] = 2.0  # Hard floor: 1:2 RR

    def __init__(self, name: str = "RiskGuard"):
        super().__init__(name=name)

    @staticmethod
    def pip_value(pair: str, price: float, account: str | None = None, latest_price=None) -> tuple[Instrument, float]:
        """(instrument, value of a one-pip move on 1.00 lot in the account currency).

        Raises UnknownSymbol for a symbol with no spec, ValueError if a needed
        currency conversion has no price.
        """
        inst = instruments.lookup(pair)
        account = (account or instruments.account_currency()).upper()
        rate = instruments.quote_to_account_rate(inst, price, account, latest_price or (lambda symbol: None))
        return inst, inst.pip_value_per_lot() * rate

    def validate_setup(
        self,
        direction: str,
        entry_price: float,
        stop_loss: float,
        target_price: float,
        account_balance: float = 10000.0,
        pair: str = "EURUSD",
        account_currency: str | None = None,
        latest_price=None,
    ) -> RiskValidationResult:
        """Mathematically verifies strict risk compliance against unbreakable bounds."""
        rejection_reasons: list[str] = []
        dir_clean = direction.strip().upper()

        if account_balance <= 0:
            rejection_reasons.append(
                f"Invalid account balance: ${account_balance:.2f}. Balance must be positive."
            )
            account_balance = 10000.0

        if entry_price <= 0 or stop_loss <= 0 or target_price <= 0:
            rejection_reasons.append("Entry, Stop Loss, and Target must all be positive numbers.")
            return RiskValidationResult(
                is_approved=False,
                status="REJECTED",
                risk_reward_ratio=0.0,
                risk_distance=0.0,
                reward_distance=0.0,
                risk_pips=0.0,
                reward_pips=0.0,
                max_risk_dollars=account_balance * self.MAX_ACCOUNT_RISK_RATIO,
                actual_risk_dollars=0.0,
                actual_risk_pct=0.0,
                recommended_lots=0.0,
                rejection_reasons=rejection_reasons,
            )

        max_risk_dollars = account_balance * self.MAX_ACCOUNT_RISK_RATIO
        try:
            inst, pip_value_usd = self.pip_value(pair, entry_price, account_currency, latest_price)
            pip_size, lot_step = inst.pip, inst.lot_step
        except (instruments.UnknownSymbol, ValueError) as e:
            # No spec or no conversion rate: the setup can't be sized, so it can't be approved
            rejection_reasons.append(f"Cannot size {pair}: {e}")
            inst, pip_value_usd, pip_size, lot_step = None, 0.0, 1.0, 0.01

        # Directional Geometry & Distance Checks
        if dir_clean in ("BUY", "LONG", "BULLISH"):
            if stop_loss >= entry_price:
                rejection_reasons.append(
                    f"Structural violation: For a LONG setup, Stop Loss ({stop_loss}) "
                    f"must be strictly below Entry ({entry_price})."
                )
            if target_price <= entry_price:
                rejection_reasons.append(
                    f"Structural violation: For a LONG setup, Target ({target_price}) "
                    f"must be strictly above Entry ({entry_price})."
                )
            risk_dist = max(0.0, entry_price - stop_loss)
            reward_dist = max(0.0, target_price - entry_price)

        elif dir_clean in ("SELL", "SHORT", "BEARISH"):
            if stop_loss <= entry_price:
                rejection_reasons.append(
                    f"Structural violation: For a SHORT setup, Stop Loss ({stop_loss}) "
                    f"must be strictly above Entry ({entry_price})."
                )
            if target_price >= entry_price:
                rejection_reasons.append(
                    f"Structural violation: For a SHORT setup, Target ({target_price}) "
                    f"must be strictly below Entry ({entry_price})."
                )
            risk_dist = max(0.0, stop_loss - entry_price)
            reward_dist = max(0.0, entry_price - target_price)

        else:
            rejection_reasons.append(
                f"Unknown trade direction '{direction}'. Must be BUY/LONG or SELL/SHORT."
            )
            risk_dist = abs(entry_price - stop_loss)
            reward_dist = abs(target_price - entry_price)

        if risk_dist <= 0:
            rejection_reasons.append("Zero or negative risk distance. Cannot calculate Risk-to-Reward.")
            rr_ratio = 0.0
            risk_pips = 0.0
            reward_pips = 0.0
        else:
            rr_ratio = round(reward_dist / risk_dist, 2)
            risk_pips = round(risk_dist / pip_size, 1)
            reward_pips = round(reward_dist / pip_size, 1)

        # Unbreakable Rule 1: Risk-to-Reward Floor (1:2.0)
        # Using 4 decimal places rounding to avoid IEEE 754 precision artifacts (e.g. 1.999999999999911 < 2.0)
        if round(rr_ratio, 4) < self.MIN_RISK_REWARD_RATIO:
            rejection_reasons.append(
                f"UNBREAKABLE BOUND VIOLATION: Risk-to-Reward ratio 1:{rr_ratio:.2f} "
                f"is strictly below the mandatory institutional threshold of 1:{self.MIN_RISK_REWARD_RATIO:.1f}."
            )

        # Unbreakable Rule 2: Maximum 1% Account Risk Position Sizing
        if risk_pips > 0 and pip_value_usd > 0:
            raw_lot_size = max_risk_dollars / (risk_pips * pip_value_usd)
            # Round down to the broker's lot step so the risk never exceeds the ceiling
            steps = math.floor(round(raw_lot_size / lot_step, 6))
            recommended_lots = round(steps * lot_step, 6)

            if recommended_lots < lot_step:
                # Even the smallest lot exceeds the risk ceiling
                micro_risk_dollars = lot_step * risk_pips * pip_value_usd
                micro_risk_pct = (micro_risk_dollars / account_balance) * 100.0
                rejection_reasons.append(
                    f"UNBREAKABLE BOUND VIOLATION: Stop loss distance ({risk_pips:.1f} pips) "
                    f"would risk {micro_risk_pct:.2f}% even at the smallest lot ({lot_step} lots), "
                    f"exceeding the strict 1.0% account ceiling (${max_risk_dollars:.2f})."
                )
                recommended_lots = 0.0
                actual_risk_dollars = micro_risk_dollars
                actual_risk_pct = micro_risk_pct
            else:
                actual_risk_dollars = recommended_lots * risk_pips * pip_value_usd
                actual_risk_pct = (actual_risk_dollars / account_balance) * 100.0
        else:
            recommended_lots = 0.0
            actual_risk_dollars = 0.0
            actual_risk_pct = 0.0

        is_approved = len(rejection_reasons) == 0

        return RiskValidationResult(
            is_approved=is_approved,
            status="APPROVED" if is_approved else "REJECTED",
            risk_reward_ratio=rr_ratio,
            risk_distance=risk_dist,
            reward_distance=reward_dist,
            risk_pips=risk_pips,
            reward_pips=reward_pips,
            max_risk_dollars=max_risk_dollars,
            actual_risk_dollars=actual_risk_dollars,
            actual_risk_pct=actual_risk_pct,
            recommended_lots=recommended_lots,
            rejection_reasons=rejection_reasons,
        )

    async def execute(self, payload: dict[str, Any] | None = None) -> AgentResult:
        payload = payload or {}
        pair = payload.get("pair", "EURUSD")
        direction = payload.get("direction", "BUY")
        entry = float(payload.get("entry_price", payload.get("entry", 1.0850)))
        stop_loss = float(payload.get("stop_loss", 1.0800))
        target = float(payload.get("target_price", payload.get("target", 1.0950)))
        balance = float(payload.get("account_balance", payload.get("balance", 10000.0)))

        validation = self.validate_setup(
            direction=direction,
            entry_price=entry,
            stop_loss=stop_loss,
            target_price=target,
            account_balance=balance,
            pair=pair,
            latest_price=payload.get("latest_price"),  # symbol -> price, for currency conversion
        )

        return AgentResult(
            status=AgentStatus.SUCCESS,
            data={
                "pair": pair,
                "direction": direction,
                "entry_price": entry,
                "stop_loss": stop_loss,
                "target_price": target,
                "account_balance": balance,
                "validation": validation.to_dict(),
            },
        )
