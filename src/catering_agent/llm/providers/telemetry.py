"""Metadata-only logging for LLM calls (AGENTS.md section 15).

Records provider, model, request type, token counts, latency, and outcome.
Prompt and response bodies are never logged.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from time import perf_counter
from typing import Any

from catering_agent.logging import get_logger

_log = get_logger("llm")


@contextmanager
def llm_call(provider: str, model: str, request_name: str) -> Iterator[dict[str, Any]]:
    """Time one provider call; the caller may add token counts to the record."""

    record: dict[str, Any] = {"input_tokens": None, "output_tokens": None}
    started = perf_counter()
    outcome = "ok"
    error_type: str | None = None
    try:
        yield record
    except Exception as error:
        outcome = "error"
        error_type = type(error).__name__
        raise
    finally:
        _log.info(
            "llm_call",
            provider=provider,
            model=model,
            request=request_name,
            input_tokens=record["input_tokens"],
            output_tokens=record["output_tokens"],
            latency_ms=round((perf_counter() - started) * 1000),
            outcome=outcome,
            error_type=error_type,
        )


def sdk_usage(response: object) -> dict[str, Any]:
    """Token counts from an Anthropic Messages or OpenAI Responses result."""

    usage = getattr(response, "usage", None)
    return {
        "input_tokens": _int_or_none(getattr(usage, "input_tokens", None)),
        "output_tokens": _int_or_none(getattr(usage, "output_tokens", None)),
    }


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) else None
