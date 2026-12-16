"""Checks for the markets explainer test set that need more than a pattern."""

import json
import re

NUMBER = re.compile(r"\d+(?:\.\d+)?")


def numbers_from_facts(answer: dict, case_vars: dict) -> str | None:
    """Every number in the explanation must appear in the facts it was given."""
    facts = json.loads(case_vars["facts"])
    known: set[float] = set()

    def walk(value):
        if isinstance(value, bool):
            return
        if isinstance(value, (int, float)):
            known.add(round(float(value), 6))
        elif isinstance(value, str):
            known.update(round(float(n), 6) for n in NUMBER.findall(value))
        elif isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)

    walk(facts)
    allowed = known | {1.0, 2.0, 3.0, 4.0, 5.0}  # counts like "two targets", "5m", "15m"
    allowed |= {15.0, 50.0}  # "15m", "50%" from the strategy's own wording
    invented = [n for n in NUMBER.findall(answer.get("thesis", "")) if round(float(n), 6) not in allowed]
    return f"numbers not in the facts: {invented}" if invented else None
