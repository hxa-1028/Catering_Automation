from typing import Any

from catering_agent.constants import SECRET_MASK
from catering_agent.logging import redact_sensitive_values


def test_redaction_masks_sensitive_values_in_nested_data() -> None:
    event: dict[str, Any] = {
        "event": "request_received",
        "client_name": "Example Client",
        "metadata": {"token": "not-for-logs", "safe": "value"},
    }

    result = redact_sensitive_values(None, "info", event)

    assert result["client_name"] == SECRET_MASK
    assert result["metadata"]["token"] == SECRET_MASK
    assert result["metadata"]["safe"] == "value"


def test_redaction_masks_brief_text_prompts_and_identity_keys() -> None:
    event: dict[str, Any] = {
        "event": "draft_requested",
        "brief_text": "Planning a dinner for the Example family",
        "system_prompt": "prompt body",
        "actor_id": "reviewer-object-id",
        "database_url": "postgresql://catering:pw@db/catering",
    }

    result = redact_sensitive_values(None, "info", event)

    for key in ("brief_text", "system_prompt", "actor_id", "database_url"):
        assert result[key] == SECRET_MASK


def test_redaction_masks_email_addresses_inside_any_string() -> None:
    event: dict[str, Any] = {
        "event": "lookup failed for someone@example.test",
        "detail": ["contact first.last+tag@sub.example.test today"],
    }

    result = redact_sensitive_values(None, "info", event)

    assert result["event"] == f"lookup failed for {SECRET_MASK}"
    assert result["detail"] == [f"contact {SECRET_MASK} today"]


def test_redaction_keeps_dates_and_identifiers_readable() -> None:
    event: dict[str, Any] = {
        "event": "catalog_loaded",
        "catalog_version": "2026-10-11T20:15:00Z",
        "proposal_id": "proposal-0001",
    }

    assert redact_sensitive_values(None, "info", event) == event
