import logging
import math
from dataclasses import dataclass
from typing import Any, ClassVar

from agents.markets_agent import instruments
from agents.markets_agent.instruments import Instrument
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


@dataclass
class PlanValidation:
    """The risk check for a setup with one or two entries and two targets."""

    is_approved: bool
    rejection_reasons: list[str]
    lots: list[float]  # per entry, each sized to an equal share of the risk
    risk_dollars: float  # if every entry fills and the stop is hit
    risk_pct: float
    rr_target_1: float  # from entry 1
    rr_final: float  # target 2, from the average entry
    risk_pips: float  # average entry to stop
    reward_pips: float  # average entry to target 2

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_approved": self.is_approved,
            "status": "APPROVED" if self.is_approved else "REJECTED",
            "rejection_reasons": self.rejection_reasons,
            "lots_per_entry": [round(x, 3) for x in self.lots],
            "recommended_lots": round(sum(self.lots), 3),
            "actual_risk_dollars": round(self.risk_dollars, 2),
            "actual_risk_pct": round(self.risk_pct, 3),
            "rr_target_1": round(self.rr_target_1, 2),
            "risk_reward_ratio": round(self.rr_final, 2),
            "risk_pips": round(self.risk_pips, 1),
            "reward_pips": round(self.reward_pips, 1),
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

    def validate_plan(
        self,
        direction: str,
        entries: list[float],
        stop_loss: float,
        target_1: float,
        target_2: float,
        account_balance: float,
        pair: str,
        max_risk_pct: float = 1.0,
        min_final_rr: float = 2.0,
        account_currency: str | None = None,
        latest_price=None,
    ) -> PlanValidation:
        """Check a setup with split entries: the total risk stays under the ceiling and
        target 2 reaches the minimum reward to risk from the average entry."""
        reasons: list[str] = []
        bull = direction.strip().upper() in ("BUY", "LONG", "BULLISH")
        if not bull and direction.strip().upper() not in ("SELL", "SHORT", "BEARISH"):
            reasons.append(f"Unknown trade direction '{direction}'.")
        if account_balance <= 0:
            reasons.append("Account balance must be positive.")
        if not entries or min(entries + [stop_loss, target_1, target_2]) <= 0:
            reasons.append("Entries, stop and targets must all be positive.")
            return PlanValidation(False, reasons, [], 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

        for e in entries:
            if (stop_loss >= e) if bull else (stop_loss <= e):
                reasons.append(f"Stop {stop_loss} is on the wrong side of entry {e}.")
        if (not target_1 > entries[0]) if bull else (not target_1 < entries[0]):
            reasons.append(f"Target 1 {target_1} is on the wrong side of entry 1 {entries[0]}.")
        if (not target_2 >= target_1) if bull else (not target_2 <= target_1):
            reasons.append(f"Target 2 {target_2} is not beyond target 1 {target_1}.")

        # The strategy may ask for less risk, never more than the hard ceiling
        risk_ratio = min(max_risk_pct / 100.0, self.MAX_ACCOUNT_RISK_RATIO)
        budget = max(account_balance, 0.0) * risk_ratio
        try:
            inst, pip_value = self.pip_value(pair, entries[0], account_currency, latest_price)
        except (instruments.UnknownSymbol, ValueError) as e:
            reasons.append(f"Cannot size {pair}: {e}")
            return PlanValidation(False, reasons, [], 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

        lots = []
        for e in entries:
            pips = abs(e - stop_loss) / inst.pip
            raw = (budget / len(entries)) / (pips * pip_value) if pips > 0 and pip_value > 0 else 0.0
            lots.append(round(math.floor(round(raw / inst.lot_step, 6)) * inst.lot_step, 6))
        if any(x < inst.lot_step for x in lots):
            reasons.append(
                f"UNBREAKABLE BOUND VIOLATION: the stop is too far for the risk ceiling: "
                f"even {inst.lot_step} lots per entry would risk more than {risk_ratio * 100:.1f}% (${budget:.2f})."
            )
        risk_dollars = sum(x * abs(e - stop_loss) / inst.pip * pip_value for x, e in zip(lots, entries))

        average = sum(entries) / len(entries)
        risk_dist = abs(average - stop_loss)
        rr_final = abs(target_2 - average) / risk_dist if risk_dist > 0 else 0.0
        rr_1 = abs(target_1 - entries[0]) / abs(entries[0] - stop_loss) if entries[0] != stop_loss else 0.0
        if round(rr_final, 4) < min_final_rr:
            reasons.append(
                f"UNBREAKABLE BOUND VIOLATION: target 2 gives 1:{rr_final:.2f} from the average entry, "
                f"below the minimum 1:{min_final_rr:g}."
            )
        return PlanValidation(
            is_approved=not reasons,
            rejection_reasons=reasons,
            lots=lots,
            risk_dollars=risk_dollars,
            risk_pct=risk_dollars / account_balance * 100 if account_balance > 0 else 0.0,
            rr_target_1=rr_1,
            rr_final=rr_final,
            risk_pips=risk_dist / inst.pip,
            reward_pips=abs(target_2 - average) / inst.pip,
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
