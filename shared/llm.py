"""Compatibility helpers for the agents: both go through the LLM gateway (core.llm).

Provider order, fallbacks, logging and daily budgets are handled there and
configured in config/llm.toml. New code should call core.llm directly.
"""

import logging
from typing import Any, Dict, Optional

from pydantic import BaseModel

from core import llm
from core.llm import parse_json as extract_clean_json  # noqa: F401  (kept for older imports)

logger = logging.getLogger("LLMHelper")


def generate_content_with_failover(
    prompt_text: str,
    system_instruction: Optional[str] = None,
    temperature: Optional[float] = None,
    max_attempts: int = 3,
    use_groq_fallback: bool = True,  # kept for compatibility; fallbacks come from config/llm.toml
) -> llm.Completion:
    """Text from the first configured provider that answers. The result has a ``.text``."""
    return llm.generate(
        prompt_text,
        task=llm.infer_task(),
        system=system_instruction,
        temperature=temperature,
        attempts=max_attempts,
    )


def generate_json_with_failover(
    prompt_text: str,
    system_instruction: Optional[str] = None,
    temperature: Optional[float] = None,
    max_attempts: int = 3,
    default_fallback: Optional[Dict[str, Any]] = None,
    schema: Optional[type[BaseModel]] = None,
) -> Any:
    """A JSON answer. With ``schema`` (a Pydantic model) the answer must match it; a mismatch counts
    as an invalid answer and is asked again. With ``default_fallback``, that value is returned if
    every attempt fails."""
    task = llm.infer_task()
    last_error: Exception | None = None
    for attempt in range(1, max(1, max_attempts) + 1):
        try:
            return llm.generate_json(
                prompt_text, task=task, system=system_instruction, temperature=temperature, schema=schema, attempts=3
            )
        except ValueError as e:  # the answer wasn't valid JSON: ask again
            last_error = e
            logger.warning(f"JSON attempt {attempt} for {task} returned invalid JSON: {e}")
        except llm.LLMError as e:  # every provider failed (or budget reached): asking again won't help
            last_error = e
            break
    if default_fallback is not None:
        logger.warning(f"Returning default JSON fallback for {task}: {last_error}")
        return default_fallback
    raise last_error or RuntimeError("Failed to generate valid JSON.")
