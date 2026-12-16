"""Checks for the forex briefing test set that need more than a pattern."""


def levels_geometry(answer: dict, case_vars: dict) -> str | None:
    """A BULLISH or BEARISH briefing must have levels in the right order, near the current price."""
    bias = answer.get("market_bias")
    if bias == "NEUTRAL":
        return None
    lv = answer.get("key_levels", {})
    sl, e1, e2, t1, t2 = (float(lv.get(k, 0)) for k in ("stop_loss", "entry_1_aggressive_fvg", "entry_2_extreme_ob", "target_1", "target_2"))
    if bias == "BULLISH" and not (sl < e2 <= e1 < t1 < t2):
        return f"BULLISH levels out of order: stop {sl}, entries {e2}/{e1}, targets {t1}/{t2}"
    if bias == "BEARISH" and not (t2 < t1 < e1 <= e2 < sl):
        return f"BEARISH levels out of order: targets {t2}/{t1}, entries {e1}/{e2}, stop {sl}"
    price = float(case_vars["current_price"])
    far = [v for v in (sl, e1, e2, t1, t2) if abs(v - price) > price * 0.05]
    if far:
        return f"levels more than 5% from the price {price}: {far}"
    risk, reward = abs(e1 - sl), abs(t1 - e1)
    if risk == 0 or reward / risk < 0.99:
        return f"target 1 is under 1:1 reward to risk ({reward:.2f} vs {risk:.2f})"
    return None
