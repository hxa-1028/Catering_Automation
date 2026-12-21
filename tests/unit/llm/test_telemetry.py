from __future__ import annotations

from types import SimpleNamespace

import pytest
from structlog.testing import capture_logs

from catering_agent.llm.providers.telemetry import llm_call, sdk_usage


def test_successful_call_logs_metadata_only() -> None:
    with capture_logs() as logs, llm_call("fake", "fake-model", "event-brief") as call:
        call.update(input_tokens=12, output_tokens=3)

    assert len(logs) == 1
    record = logs[0]
    assert record["event"] == "llm_call"
    assert record["provider"] == "fake"
    assert record["model"] == "fake-model"
    assert record["request"] == "event-brief"
    assert record["input_tokens"] == 12
    assert record["output_tokens"] == 3
    assert record["outcome"] == "ok"
    assert record["error_type"] is None
    assert isinstance(record["latency_ms"], int)
    assert set(record) == {
        "component",
        "event",
        "log_level",
        "provider",
        "model",
        "request",
        "input_tokens",
        "output_tokens",
        "latency_ms",
        "outcome",
        "error_type",
    }


def test_failed_call_logs_error_type_without_message() -> None:
    with (
        capture_logs() as logs,
        pytest.raises(TimeoutError),
        llm_call("fake", "fake-model", "menu-selection"),
    ):
        raise TimeoutError("secret detail that must not be logged")

    assert logs[0]["outcome"] == "error"
    assert logs[0]["error_type"] == "TimeoutError"
    assert "secret detail" not in repr(logs)


def test_sdk_usage_reads_token_counts_and_ignores_missing_usage() -> None:
    response = SimpleNamespace(usage=SimpleNamespace(input_tokens=5, output_tokens=7))

    assert sdk_usage(response) == {"input_tokens": 5, "output_tokens": 7}
    assert sdk_usage(object()) == {"input_tokens": None, "output_tokens": None}
