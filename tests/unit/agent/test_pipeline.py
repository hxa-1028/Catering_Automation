from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path

from catering_agent.agent.pipeline import PipelineRequest, _regional_today, run_pipeline
from catering_agent.catalog.ingestion import parse_catalog_manifest
from catering_agent.catalog.resolution import CatalogSnapshot
from catering_agent.intake.extraction import ExtractionContext
from catering_agent.integrations.local_source import SourceDocument
from catering_agent.llm.providers.base import LLMProviderError

ROOT = Path(__file__).parents[3]
SAMPLE_PATH = ROOT / "data" / "samples" / "catalog.json"
BRIEF_TEXT = (
    "Synthetic Client is planning a corporate buffet for 50 guests at Sample "
    "Harbor Hall in Sample City on 2026-06-01."
)


@dataclass
class FakeBriefProvider:
    response: Mapping[str, object]
    selection_response: Mapping[str, object] = field(default_factory=dict)
    selection_error: LLMProviderError | None = None
    provider_name: str = "fake"
    model_id: str = "fake-model"
    requests: list[dict[str, object]] = field(default_factory=list)
    selection_requests: list[dict[str, object]] = field(default_factory=list)

    def extract(self, **kwargs: object) -> Mapping[str, object]:
        self.requests.append(kwargs)
        return self.response

    def select_menu(self, **kwargs: object) -> Mapping[str, object]:
        self.selection_requests.append(kwargs)
        if self.selection_error is not None:
            raise self.selection_error
        return self.selection_response


def test_resolves_catalog_after_one_evidence_backed_extraction() -> None:
    provider = FakeBriefProvider(_complete_response())

    result = run_pipeline(provider, _snapshot(), _request())

    assert result.status == "SOURCES_RESOLVED"
    assert result.brief.venue_id == "sample-harbor-hall"
    assert result.catalog_resolution is not None
    assert [menu.menu_id for menu in result.catalog_resolution.eligible_menus] == [
        "sample-breakfast",
        "sample-lunch",
    ]
    assert len(provider.requests) == 1
    assert provider.selection_requests == []
    assert "event_type IDs: corporate, wedding" in str(
        provider.requests[0]["system_prompt"]
    )
    assert "service_style IDs: buffet, reception, seated, station" in str(
        provider.requests[0]["system_prompt"]
    )


def test_selects_only_an_eligible_menu_and_returns_catalog_citations() -> None:
    response = _complete_response()
    response["menu_preferences"] = "light lunch"
    response["field_evidence"] = _evidence(
        menu_preferences={"evidence_span": "light lunch", "confidence": 0.9}
    )
    provider = FakeBriefProvider(
        response,
        selection_response={"selected_menu_id": "sample-lunch"},
    )

    result = run_pipeline(
        provider,
        _snapshot(),
        _request(brief_text=f"{BRIEF_TEXT} Prefers a light lunch."),
    )

    assert result.status == "PRICED"
    assert result.menu_selection is not None
    assert result.menu_selection.selected_menu.menu_id == "sample-lunch"
    assert len(result.menu_selection.cited_source_refs) == 3
    assert result.pricing is not None
    assert [line.total.amount for line in result.pricing.line_items] == [
        1500,
        100,
    ]
    assert result.pricing.total.amount == 1600
    assert len(provider.selection_requests) == 1


def test_ineligible_menu_selection_stops_for_clarification() -> None:
    response = _complete_response()
    response["menu_preferences"] = "light lunch"
    response["field_evidence"] = _evidence(
        menu_preferences={"evidence_span": "light lunch", "confidence": 0.9}
    )

    result = run_pipeline(
        FakeBriefProvider(
            response,
            selection_response={"selected_menu_id": "not-an-eligible-menu"},
        ),
        _snapshot(),
        _request(brief_text=f"{BRIEF_TEXT} Prefers a light lunch."),
    )

    assert result.status == "NEEDS_CLARIFICATION"
    assert result.menu_selection is None
    assert [item.model_dump() for item in result.needs_input] == [
        {"field": "menu", "reason": "invalid_selection"}
    ]


def test_menu_selection_provider_failure_stops_without_a_guess() -> None:
    response = _complete_response()
    response["menu_preferences"] = "light lunch"
    response["field_evidence"] = _evidence(
        menu_preferences={"evidence_span": "light lunch", "confidence": 0.9}
    )

    result = run_pipeline(
        FakeBriefProvider(
            response,
            selection_error=LLMProviderError("sanitized provider failure"),
        ),
        _snapshot(),
        _request(brief_text=f"{BRIEF_TEXT} Prefers a light lunch."),
    )

    assert result.status == "NEEDS_CLARIFICATION"
    assert result.menu_selection is None
    assert [item.model_dump() for item in result.needs_input] == [
        {"field": "menu", "reason": "selection_failed"}
    ]


def test_explicit_eligible_menu_bypasses_the_menu_selection_provider() -> None:
    response = _complete_response()
    response.update(
        {
            "event_location": "Sample City",
            "venue_query": "Studio Loft",
            "event_type": "corporate",
            "service_styles": ["station"],
            "menu_preferences": None,
            "field_evidence": _evidence(
                venue_query={"evidence_span": "Studio Loft", "confidence": 0.9},
                service_styles={"evidence_span": "station service", "confidence": 0.9},
                menu_preferences=None,
            ),
        }
    )
    provider = FakeBriefProvider(
        response,
        selection_error=LLMProviderError("selection must not be called"),
    )

    result = run_pipeline(
        provider,
        _snapshot(),
        _request(
            brief_text=(
                "Synthetic Client is planning a corporate station service for 50 "
                "guests at Studio Loft in Sample City on 2026-06-01 and prefers "
                "Sample Station."
            )
        ),
    )

    assert result.status == "PRICED"
    assert result.menu_selection is not None
    assert result.menu_selection.selected_menu.menu_id == "sample-station"
    assert result.menu_selection.prompt_version == "deterministic_exact_menu.v1"
    assert provider.selection_requests == []
    assert result.pricing is not None
    assert result.pricing.total.amount == 2250


def test_exact_catalog_venue_replaces_a_model_normalized_query() -> None:
    response = _complete_response()
    response["venue_query"] = "Studio Loft in Sample City"
    response["field_evidence"] = _evidence(
        venue_query={
            "evidence_span": "Studio Loft in Sample City",
            "confidence": 0.9,
        }
    )
    result = run_pipeline(
        FakeBriefProvider(response),
        _snapshot(),
        _request(brief_text=BRIEF_TEXT.replace("Sample Harbor Hall", "Studio Loft")),
    )

    assert result.status == "SOURCES_RESOLVED"
    assert result.brief.venue_id == "sample-studio-loft"
    assert result.catalog_resolution is not None
    assert result.catalog_resolution.venue is not None
    assert result.catalog_resolution.venue.venue_id == "sample-studio-loft"


def test_missing_intake_value_stops_before_catalog_resolution() -> None:
    response = _complete_response()
    response["client_name"] = None
    response["field_evidence"] = _evidence()

    result = run_pipeline(FakeBriefProvider(response), _snapshot(), _request())

    assert result.status == "NEEDS_CLARIFICATION"
    assert result.catalog_resolution is None
    assert [item.model_dump() for item in result.needs_input] == [
        {"field": "client_name", "reason": "missing"}
    ]


def test_exact_catalog_venue_fills_an_omitted_model_venue() -> None:
    response = _complete_response()
    response["venue_query"] = None
    response["field_evidence"] = _evidence(venue_query=None)

    result = run_pipeline(FakeBriefProvider(response), _snapshot(), _request())

    assert result.status == "SOURCES_RESOLVED"
    assert result.brief.venue_id == "sample-harbor-hall"


def test_exact_catalog_labels_fill_omitted_model_values() -> None:
    response = _complete_response()
    response["event_type"] = None
    response["service_styles"] = None
    response["field_evidence"] = _evidence(
        event_type=None,
        service_styles=None,
    )

    result = run_pipeline(FakeBriefProvider(response), _snapshot(), _request())

    assert result.status == "SOURCES_RESOLVED"
    assert result.brief.event_type == "corporate"
    assert result.brief.service_styles == ("buffet",)


def test_unlisted_venue_stays_missing_without_fuzzy_matching() -> None:
    response = _complete_response()
    response["venue_query"] = None
    response["field_evidence"] = _evidence(venue_query=None)

    result = run_pipeline(
        FakeBriefProvider(response),
        _snapshot(),
        _request(brief_text=BRIEF_TEXT.replace("Sample Harbor Hall", "Unlisted Hall")),
    )

    assert result.status == "NEEDS_CLARIFICATION"
    assert result.catalog_resolution is None
    assert [item.model_dump() for item in result.needs_input] == [
        {"field": "venue", "reason": "missing"}
    ]


def test_catalog_clarification_is_returned_without_a_guess() -> None:
    response = _complete_response()
    response["venue_query"] = "Unknown Hall"
    response["field_evidence"] = _evidence(
        venue_query={"evidence_span": "Unknown Hall", "confidence": 0.9}
    )

    result = run_pipeline(
        FakeBriefProvider(response),
        _snapshot(),
        _request(brief_text=BRIEF_TEXT.replace("Sample Harbor", "Unknown")),
    )

    assert result.status == "NEEDS_CLARIFICATION"
    assert result.catalog_resolution is not None
    assert [item.model_dump() for item in result.needs_input] == [
        {"field": "venue", "reason": "not_in_regional_catalog"}
    ]


def test_invalid_extraction_falls_back_to_clarification() -> None:
    result = run_pipeline(FakeBriefProvider({}), _snapshot(), _request())

    assert result.status == "NEEDS_CLARIFICATION"
    assert result.extraction is None
    assert [item.model_dump() for item in result.needs_input] == [
        {"field": "event_brief", "reason": "extraction_failed"}
    ]


def test_unapproved_service_style_is_discarded_before_catalog_resolution() -> None:
    response = _complete_response()
    response["service_styles"] = ["unapproved-style"]
    response["field_evidence"] = _evidence(
        service_styles={"evidence_span": "unapproved-style", "confidence": 0.9}
    )

    result = run_pipeline(
        FakeBriefProvider(response),
        _snapshot(),
        _request(brief_text=BRIEF_TEXT.replace("corporate buffet", "corporate event")),
    )

    assert result.status == "NEEDS_CLARIFICATION"
    assert result.catalog_resolution is None
    assert [item.model_dump() for item in result.needs_input] == [
        {"field": "service_styles", "reason": "missing"}
    ]


def test_regional_today_uses_the_regional_timezone_not_utc() -> None:
    # 05:00 UTC on 2 June is still 1 June (22:00) in America/Los_Angeles.
    now = datetime(2026, 6, 2, 5, 0, tzinfo=UTC)

    assert _regional_today(_snapshot(), _request().context, now) == date(2026, 6, 1)


def test_regional_today_is_unknown_for_an_unconfigured_region() -> None:
    context = ExtractionContext(
        region_spec_id="sample-us-west",
        region_spec_version="unknown-version",
        preferred_language="en-US",
    )

    assert _regional_today(_snapshot(), context) is None


def test_pipeline_fails_closed_when_regional_today_cannot_be_resolved() -> None:
    request = _request(
        reference_date=None,
        context=ExtractionContext(
            region_spec_id="sample-us-west",
            region_spec_version="unknown-version",
            preferred_language="en-US",
        ),
    )

    result = run_pipeline(FakeBriefProvider(_complete_response()), _snapshot(), request)

    assert result.status == "NEEDS_CLARIFICATION"
    assert [item.model_dump() for item in result.needs_input] == [
        {"field": "regional_specification", "reason": "timezone_unresolved"}
    ]


def _request(**changes: object) -> PipelineRequest:
    payload: dict[str, object] = {
        "brief_text": BRIEF_TEXT,
        "context": ExtractionContext(
            region_spec_id="sample-us-west",
            region_spec_version="1",
            preferred_language="en-US",
        ),
        "reference_date": date(2026, 1, 1),
    }
    payload.update(changes)
    return PipelineRequest.model_validate(payload)


def _snapshot() -> CatalogSnapshot:
    content = SAMPLE_PATH.read_bytes()
    bundle = parse_catalog_manifest(
        SourceDocument(
            provider="local_filesystem",
            provider_source_id="catalog.json",
            content_hash=sha256(content).hexdigest(),
            content=content,
        )
    )
    return CatalogSnapshot.from_bundle(bundle)


def _complete_response() -> dict[str, object]:
    return {
        "client_name": "Synthetic Client",
        "client_contact": None,
        "event_date": "2026-06-01",
        "event_location": "Sample City",
        "venue_query": "Sample Harbor Hall",
        "guest_count": 50,
        "event_type": "corporate",
        "service_styles": ["buffet"],
        "menu_preferences": None,
        "dietary_requirements": None,
        "other_requirements": None,
        "field_evidence": _evidence(),
    }


def _evidence(**changes: object) -> dict[str, object]:
    evidence: dict[str, object] = {
        "client_name": {"evidence_span": "Synthetic Client", "confidence": 0.9},
        "client_contact": None,
        "event_date": {"evidence_span": "2026-06-01", "confidence": 0.9},
        "event_location": {"evidence_span": "Sample City", "confidence": 0.9},
        "venue_query": {"evidence_span": "Sample Harbor Hall", "confidence": 0.9},
        "guest_count": {"evidence_span": "50 guests", "confidence": 0.9},
        "event_type": {"evidence_span": "corporate", "confidence": 0.9},
        "service_styles": {"evidence_span": "buffet", "confidence": 0.9},
        "menu_preferences": None,
        "dietary_requirements": None,
        "other_requirements": None,
    }
    evidence.update(changes)
    return evidence
