"""Structured logging with a conservative redaction processor."""

import logging
import re
from collections.abc import Mapping, MutableMapping
from typing import Any

import structlog

from catering_agent.constants import SECRET_MASK

_SENSITIVE_KEYS = frozenset(
    {
        "actor_id",
        "api_key",
        "authorization",
        "brief_text",
        "client_contact",
        "client_name",
        "cookie",
        "database_url",
        "display_name",
        "email",
        "original_brief_text",
        "password",
        "phone",
        "secret",
        "selection_input",
        "system_prompt",
        "token",
        "user_brief",
        "username",
    }
)


_EMAIL_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def _redact_value(value: object) -> object:
    if isinstance(value, str):
        return _EMAIL_ADDRESS.sub(SECRET_MASK, value)
    if isinstance(value, Mapping):
        return {
            str(key): (
                SECRET_MASK
                if str(key).lower() in _SENSITIVE_KEYS
                else _redact_value(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_value(item) for item in value)
    return value


def redact_sensitive_values(
    _: Any,
    __: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    """Mask known secret and PII keys in structured event data."""

    redacted: dict[str, Any] = {}
    for key, value in event_dict.items():
        redacted[key] = (
            SECRET_MASK if key.lower() in _SENSITIVE_KEYS else _redact_value(value)
        )
    return redacted


def get_logger(component: str) -> Any:
    """Return a structured logger bound to one component (intake, render, ...).

    Log actions, IDs, timings, and error types only. Never pass brief text,
    prompts, model responses, credentials, or client details; the redaction
    processor is a safety net, not permission.
    """

    # Initial values keep the logger lazy; .bind() here would build a concrete
    # logger at import time that ignores later configure_logging() calls.
    return structlog.get_logger(component=component)


def configure_logging(log_level: str) -> None:
    """Configure JSON logs for container and local development output."""

    level = logging.getLevelNamesMapping()[log_level.upper()]
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            redact_sensitive_values,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True, key="ts"),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        # Module-level loggers must follow reconfiguration (tests capture logs,
        # the app re-applies its level); caching would pin the first processors.
        cache_logger_on_first_use=False,
    )
