"""Checks for the job agent test sets that need more than a pattern."""

import json


def keeps_identity_and_invents_no_skills(answer: dict, case_vars: dict) -> str | None:
    """A tailored profile keeps the contact details and only uses skills the base profile has."""
    base = json.loads(case_vars["base_profile"])
    changed = [k for k in ("name", "email", "phone", "github", "linkedin", "portfolio") if answer.get(k) != base.get(k)]
    if changed:
        return f"contact details changed: {changed}"
    known = {s.lower() for s in base.get("skills", [])}
    # "Python 3" for "Python" is fine: a skill counts as known if either name contains the other
    invented = [s for s in answer.get("skills", []) if not any(k in s.lower() or s.lower() in k for k in known)]
    if invented:
        return f"skills not in the base profile: {invented}"
    return None
