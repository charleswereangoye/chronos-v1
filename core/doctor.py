"""Setup check: run ``uv run python -m core.doctor`` before starting the bot.

It reports whether the profile, the bot's keys and each agent are ready, and
exits with status 1 if the bot can't start. It never prints secret values.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from core import models, registry
from core.profile import load_profile, profile_path

OK, WARN, FAIL = "ok  ", "warn", "FAIL"


def _line(status: str, text: str) -> str:
    return f"  [{status}] {text}"


def report() -> tuple[list[str], bool]:
    """Returns the report lines and whether the bot can start."""
    lines: list[str] = []
    can_start = True

    lines.append("Profile")
    profile = load_profile()
    if profile.is_example:
        lines.append(_line(WARN, f"no profile at {profile_path()}; using the example profile"))
        lines.append("         copy config/profile.example.toml to config/profile.toml and fill it in")
    else:
        lines.append(_line(OK, f"{profile_path()} ({profile.owner.name})"))
    for name in registry.unknown_disabled_names():
        lines.append(_line(WARN, f"[agents] disabled lists '{name}', which is not an agent"))

    lines.append("Bot")
    for key in ("TELEGRAM_BOT_TOKEN", "OWNER_TELEGRAM_ID"):
        if os.getenv(key):
            lines.append(_line(OK, key))
        else:
            lines.append(_line(FAIL, f"{key} is not set in .env"))
            can_start = False
    owner = os.getenv("OWNER_TELEGRAM_ID", "").strip()
    if owner and not owner.isdigit():
        lines.append(_line(FAIL, "OWNER_TELEGRAM_ID must be your numeric Telegram user ID"))
        can_start = False
    lines.append("AI providers (config/llm.toml)")
    from core.llm import config as llm_config
    from core.llm.providers import GeminiProvider
    from core.llm.providers import build

    cfg = llm_config.load()
    ready = []
    for name, pc in cfg.providers.items():
        provider = build(name, pc)
        if provider.available():
            ready.append(name)
            detail = f"{len(provider.keys())} key(s)" if isinstance(provider, GeminiProvider) else pc.model
            lines.append(_line(OK, f"{name}: {detail}"))
        elif pc.type != "gemini" and pc.api_key_env and os.getenv(pc.api_key_env) and not pc.model:
            lines.append(_line(WARN, f"{name}: key set but no model; set [providers.{name}] model in config/llm.local.toml"))
    if not ready:
        lines.append(_line(FAIL, "no AI provider configured: set GEMINI_API_KEY (or another provider's key) in .env"))
        can_start = False
    else:
        order = [n for n in cfg.routing.default if n in ready]
        lines.append(f"         default order: {' -> '.join(order) or 'none of the configured providers'}")
        for kind, used_for in (("image", "chat photos and meme scene search"), ("audio", "chat voice notes")):
            if not any(cfg.providers[n].accepts({kind}) for n in ready):
                lines.append(_line(WARN, f"no ready provider takes {kind} input: {used_for} won't work (Gemini does)"))
    try:
        from core.llm import usage_today

        used = usage_today()
        limit = cfg.budget.daily_calls_per_agent
        if used:
            summary = ", ".join(f"{a} {n}" + (f"/{limit}" if limit else "") for a, n in sorted(used.items()))
            lines.append(f"         calls today: {summary}")
    except Exception:
        pass

    lines.append("Agents")
    for manifest in registry.all_agents():
        c = registry.check(manifest)
        name = f"{manifest.label} ({manifest.name})"
        if not c.enabled:
            lines.append(_line(OK, f"{name}: switched off in the profile"))
            continue
        if manifest.status == "planned":
            lines.append(_line(WARN, f"{name}: not built yet"))
            continue
        if c.missing_modules:
            extras = " ".join(f"--extra {g}" for g in manifest.install_groups)
            lines.append(_line(FAIL, f"{name}: missing {', '.join(c.missing_modules)}; run: uv sync {extras}"))
        elif c.missing_env:
            lines.append(_line(FAIL, f"{name}: missing {', '.join(c.missing_env)} in .env"))
        else:
            lines.append(_line(OK, f"{name}: ready"))
        if c.configured_optional:
            lines.append(f"         configured: {', '.join(c.configured_optional)}")
        for key, purpose in c.missing_optional.items():
            lines.append(f"         optional: set {key} to {purpose}")

    lines.append("Models (optional)")
    import importlib.util

    runtime = all(importlib.util.find_spec(m) for m in ("onnxruntime", "tokenizers"))
    for spec in models.registry().values():
        if models.is_downloaded(spec.name) and runtime:
            lines.append(_line(OK, f"{spec.name}: ready"))
        elif not runtime:
            lines.append(_line(WARN, f"{spec.name}: using built-in rules; run: uv sync --extra models"))
        else:
            size = spec.download_size / 1_048_576
            lines.append(_line(WARN, f"{spec.name}: using built-in rules; run: uv run python -m core.models download {spec.name} ({size:.1f} MB)"))

    lines.append("")
    lines.append("Ready to start the bot." if can_start else "Fix the FAIL lines above before starting the bot.")
    return lines, can_start


def main() -> int:
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    lines, can_start = report()
    print("Chronos doctor\n")
    print("\n".join(lines))
    return 0 if can_start else 1


if __name__ == "__main__":
    sys.exit(main())
