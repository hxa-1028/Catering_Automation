"""Fixed, read-only intake and catalog-resolution pipeline."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict

from catering_agent.agent.menu_selection import (
    InvalidMenuSelectionError,
    MenuSelectionError,
    MenuSelectionResult,
    select_explicit_menu,
    select_menu,
)
from catering_agent.catalog.resolution import (
    CatalogLookup,
    CatalogResolution,
    CatalogSnapshot,
    resolve_catalog,
)
from catering_agent.domain.models import EventBrief, FieldEvidence, NeedInput
from catering_agent.intake.clarification import assess_event_brief
from catering_agent.intake.extraction import (
    BriefExtractionError,
    BriefExtractionResult,
    ExtractionContext,
    extract_event_brief,
)
from catering_agent.llm.providers.base import BriefExtractionProvider, LLMProviderError
from catering_agent.rules.pricing import PricingError, PricingResult, price_menu


class PipelineRequest(BaseModel):
    """The bounded input accepted by the internal proposal pipeline."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    brief_text: str
    context: ExtractionContext
    reference_date: date | None = None


class PipelineResult(BaseModel):
    """A clarification request or source-backed catalog resolution."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["NEEDS_CLARIFICATION", "SOURCES_RESOLVED", "PRICED"]
    brief: EventBrief
    extraction: BriefExtractionResult | None = None
    catalog_resolution: CatalogResolution | None = None
    menu_selection: MenuSelectionResult | None = None
    pricing: PricingResult | None = None
    needs_input: tuple[NeedInput, ...] = ()


def _regional_today(
    snapshot: CatalogSnapshot,
    context: ExtractionContext,
    now: datetime | None = None,
) -> date | None:
    """Today's date in the selected regional specification's IANA timezone.

    The host machine's timezone is never used: near midnight it can disagree
    with the event's region about which day it is. No match means no date.
    """

    matches = [
        spec
        for spec in snapshot.regional_specifications
        if spec.region_spec_id == context.region_spec_id
        and spec.version == context.region_spec_version
    ]
    if len(matches) != 1:
        return None
    try:
        zone = ZoneInfo(matches[0].timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return None
    return (now or datetime.now(UTC)).astimezone(zone).date()


def run_pipeline(
    provider: BriefExtractionProvider,
    snapshot: CatalogSnapshot,
    request: PipelineRequest,
) -> PipelineResult:
    """Run one extraction, clarification, and deterministic catalog lookup."""

    try:
        extraction = extract_event_brief(
            provider,
            request.brief_text,
            _context_with_catalog_values(snapshot, request.context),
        )
    except (BriefExtractionError, LLMProviderError):
        return PipelineResult(
            status="NEEDS_CLARIFICATION",
            brief=_context_brief(request.context),
            needs_input=(NeedInput(field="event_brief", reason="extraction_failed"),),
        )

    extraction = _fill_exact_catalog_matches(
        extraction,
        request.brief_text,
        snapshot,
        request.context,
    )

    reference_date = request.reference_date or _regional_today(
        snapshot, request.context
    )
    if reference_date is None:
        return PipelineResult(
            status="NEEDS_CLARIFICATION",
            brief=extraction.brief,
            extraction=extraction,
            needs_input=(
                NeedInput(field="regional_specification", reason="timezone_unresolved"),
            ),
        )
    assessment = assess_event_brief(
        extraction.brief,
        reference_date=reference_date,
        require_venue_id=False,
    )
    if assessment.status == "NEEDS_CLARIFICATION":
        return PipelineResult(
            status="NEEDS_CLARIFICATION",
            brief=assessment.brief,
            extraction=extraction,
            needs_input=assessment.needs_input,
        )
    if extraction.venue_query is None or not extraction.venue_query.strip():
        return PipelineResult(
            status="NEEDS_CLARIFICATION",
            brief=assessment.brief,
            extraction=extraction,
            needs_input=(NeedInput(field="venue", reason="missing"),),
        )

    lookup = CatalogLookup.model_validate(
        {
            "region_spec_id": request.context.region_spec_id,
            "region_spec_version": request.context.region_spec_version,
            "venue_query": extraction.venue_query,
            "event_date": assessment.brief.event_date,
            "event_type": assessment.brief.event_type,
            "service_styles": assessment.brief.service_styles,
            "language": request.context.preferred_language,
        }
    )
    catalog_resolution = resolve_catalog(snapshot, lookup)
    if catalog_resolution.status == "NEEDS_CLARIFICATION":
        return PipelineResult(
            status="NEEDS_CLARIFICATION",
            brief=assessment.brief,
            extraction=extraction,
            catalog_resolution=catalog_resolution,
            needs_input=catalog_resolution.needs_input,
        )

    if catalog_resolution.venue is None:
        return PipelineResult(
            status="NEEDS_CLARIFICATION",
            brief=assessment.brief,
            extraction=extraction,
            catalog_resolution=catalog_resolution,
            needs_input=(NeedInput(field="venue", reason="unresolved"),),
        )
    resolved_brief = assessment.brief.model_copy(
        update={"venue_id": catalog_resolution.venue.venue_id}
    )
    explicit_menu_selection = select_explicit_menu(
        request.brief_text, catalog_resolution
    )
    if (
        not resolved_brief.menu_preferences
        or not resolved_brief.menu_preferences.strip()
    ) and explicit_menu_selection is None:
        return PipelineResult(
            status="SOURCES_RESOLVED",
            brief=resolved_brief,
            extraction=extraction,
            catalog_resolution=catalog_resolution,
        )

    menu_selection = explicit_menu_selection
    if menu_selection is None:
        try:
            menu_selection = select_menu(provider, resolved_brief, catalog_resolution)
        except InvalidMenuSelectionError:
            return PipelineResult(
                status="NEEDS_CLARIFICATION",
                brief=resolved_brief,
                extraction=extraction,
                catalog_resolution=catalog_resolution,
                needs_input=(NeedInput(field="menu", reason="invalid_selection"),),
            )
        except (MenuSelectionError, LLMProviderError):
            return PipelineResult(
                status="NEEDS_CLARIFICATION",
                brief=resolved_brief,
                extraction=extraction,
                catalog_resolution=catalog_resolution,
                needs_input=(NeedInput(field="menu", reason="selection_failed"),),
            )

    if catalog_resolution.regional_specification is None:
        return PipelineResult(
            status="NEEDS_CLARIFICATION",
            brief=resolved_brief,
            extraction=extraction,
            catalog_resolution=catalog_resolution,
            menu_selection=menu_selection,
            needs_input=(
                NeedInput(field="regional_specification", reason="unresolved"),
            ),
        )
    assert resolved_brief.event_date is not None
    assert resolved_brief.guest_count is not None
    try:
        pricing = price_menu(
            menu=menu_selection.selected_menu,
            venue=catalog_resolution.venue,
            regional_specification=catalog_resolution.regional_specification,
            event_date=resolved_brief.event_date,
            guest_count=resolved_brief.guest_count,
            price_list_items=snapshot.price_list_items,
        )
    except PricingError as error:
        return PipelineResult(
            status="NEEDS_CLARIFICATION",
            brief=resolved_brief,
            extraction=extraction,
            catalog_resolution=catalog_resolution,
            menu_selection=menu_selection,
            needs_input=(NeedInput(field="pricing", reason=error.reason),),
        )
    return PipelineResult(
        status="PRICED",
        brief=resolved_brief,
        extraction=extraction,
        catalog_resolution=catalog_resolution,
        menu_selection=menu_selection,
        pricing=pricing,
    )


def _context_brief(context: ExtractionContext) -> EventBrief:
    return EventBrief(
        region_spec_id=context.region_spec_id,
        region_spec_version=context.region_spec_version,
        preferred_language=context.preferred_language,
    )


def _context_with_catalog_values(
    snapshot: CatalogSnapshot, context: ExtractionContext
) -> ExtractionContext:
    regional_menus = tuple(
        menu
        for menu in snapshot.menus
        if (
            menu.region_spec_id == context.region_spec_id
            and menu.region_spec_version == context.region_spec_version
        )
    )
    return context.model_copy(
        update={
            "allowed_event_types": tuple(
                sorted(
                    {
                        event_type
                        for menu in regional_menus
                        for event_type in menu.event_types
                    }
                )
            ),
            "allowed_service_styles": tuple(
                sorted(
                    {
                        service_style
                        for menu in regional_menus
                        for service_style in menu.service_styles
                    }
                )
            ),
        }
    )


def _fill_exact_catalog_matches(
    extraction: BriefExtractionResult,
    brief_text: str,
    snapshot: CatalogSnapshot,
    context: ExtractionContext,
) -> BriefExtractionResult:
    """Recover omitted catalog labels only when the salesperson wrote one exactly."""

    regional_venues = tuple(
        venue
        for venue in snapshot.venues
        if (
            venue.region_spec_id == context.region_spec_id
            and venue.region_spec_version == context.region_spec_version
        )
    )
    venue_matches = {
        venue.venue_id: span
        for venue in regional_venues
        for name in (venue.display_name, *venue.aliases)
        if (span := _exact_phrase_span(brief_text, name)) is not None
    }
    venue_query = extraction.venue_query
    if len(venue_matches) == 1:
        # Use the exact source label from the brief when the model adds
        # surrounding words or otherwise normalizes the venue query.
        venue_query = next(iter(venue_matches.values()))

    context_with_catalog_values = _context_with_catalog_values(snapshot, context)
    brief = extraction.brief
    evidence = dict(brief.field_evidence)
    update: dict[str, object] = {}
    if brief.event_type is None:
        event_type = _unique_catalog_label(
            brief_text, context_with_catalog_values.allowed_event_types
        )
        if event_type is not None:
            event_type_span = _exact_phrase_span(brief_text, event_type)
            assert event_type_span is not None
            update["event_type"] = event_type
            evidence["event_type"] = FieldEvidence(
                evidence_span=event_type_span, confidence=1
            )
    if not brief.service_styles:
        service_style = _unique_catalog_label(
            brief_text, context_with_catalog_values.allowed_service_styles
        )
        if service_style is not None:
            service_style_span = _exact_phrase_span(brief_text, service_style)
            assert service_style_span is not None
            update["service_styles"] = (service_style,)
            evidence["service_styles"] = FieldEvidence(
                evidence_span=service_style_span, confidence=1
            )
    if update:
        update["field_evidence"] = evidence
        brief = brief.model_copy(update=update)
    return extraction.model_copy(update={"brief": brief, "venue_query": venue_query})


def _unique_catalog_label(brief_text: str, labels: tuple[str, ...]) -> str | None:
    matches = tuple(
        label for label in labels if _exact_phrase_span(brief_text, label) is not None
    )
    return matches[0] if len(matches) == 1 else None


def _exact_phrase_span(brief_text: str, phrase: str) -> str | None:
    words = phrase.split()
    if not words:
        return None
    pattern = r"(?<!\w)" + r"\s+".join(map(re.escape, words)) + r"(?!\w)"
    match = re.search(pattern, brief_text, flags=re.IGNORECASE)
    return match.group(0) if match is not None else None
