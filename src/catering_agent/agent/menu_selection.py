"""Constrained menu selection and exact catalog-source citations."""

from __future__ import annotations

import json
import re
from importlib.resources import files
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from catering_agent.catalog.resolution import CatalogResolution
from catering_agent.domain.models import EventBrief, Identifier, Menu, SourceRef
from catering_agent.llm.providers.base import BriefExtractionProvider

PROMPT_VERSION: Literal["select_menu.v1"] = "select_menu.v1"
DETERMINISTIC_SELECTION_VERSION: Literal["deterministic_exact_menu.v1"] = (
    "deterministic_exact_menu.v1"
)


class MenuSelectionError(ValueError):
    """Raised when a menu-selection response cannot be safely used."""


class InvalidMenuSelectionError(MenuSelectionError):
    """Raised when a response names an ID outside the eligible candidate list."""


class MenuSelectionOutput(BaseModel):
    """The only value an LLM may return for the menu-selection step."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    selected_menu_id: Identifier


class MenuSelectionResult(BaseModel):
    """An approved selected menu and exact catalog citations for later stages."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    selected_menu: Menu
    cited_source_refs: tuple[SourceRef, ...]
    prompt_version: Literal["select_menu.v1", "deterministic_exact_menu.v1"] = (
        PROMPT_VERSION
    )


def select_menu(
    provider: BriefExtractionProvider,
    brief: EventBrief,
    catalog_resolution: CatalogResolution,
) -> MenuSelectionResult:
    """Select one supplied menu ID and preserve exact source references."""

    if not brief.menu_preferences or not brief.menu_preferences.strip():
        raise MenuSelectionError("menu preferences are required for menu selection")
    candidates = _eligible_candidates(catalog_resolution)
    try:
        output = MenuSelectionOutput.model_validate(
            provider.select_menu(
                system_prompt=_selection_prompt(),
                selection_input=_selection_input(brief, candidates),
                output_schema=MenuSelectionOutput.model_json_schema(),
            )
        )
    except ValidationError as error:
        raise MenuSelectionError(
            "provider returned an invalid menu-selection schema"
        ) from error

    selected = next(
        (menu for menu in candidates if menu.menu_id == output.selected_menu_id), None
    )
    if selected is None:
        raise InvalidMenuSelectionError("provider selected an ineligible menu")
    return _selection_result(selected, catalog_resolution, PROMPT_VERSION)


def select_explicit_menu(
    brief_text: str, catalog_resolution: CatalogResolution
) -> MenuSelectionResult | None:
    """Select one explicitly named eligible menu without another model call."""

    matches = tuple(
        menu
        for menu in _eligible_candidates(catalog_resolution)
        if _exact_phrase_span(brief_text, menu.name) is not None
    )
    if len(matches) != 1:
        return None
    return _selection_result(
        matches[0], catalog_resolution, DETERMINISTIC_SELECTION_VERSION
    )


def _eligible_candidates(catalog_resolution: CatalogResolution) -> tuple[Menu, ...]:
    if (
        catalog_resolution.venue is None
        or catalog_resolution.regional_specification is None
        or not catalog_resolution.eligible_menus
    ):
        raise MenuSelectionError("resolved catalog records are required")
    return tuple(catalog_resolution.eligible_menus)


def _selection_result(
    selected: Menu,
    catalog_resolution: CatalogResolution,
    prompt_version: Literal["select_menu.v1", "deterministic_exact_menu.v1"],
) -> MenuSelectionResult:
    assert catalog_resolution.venue is not None
    assert catalog_resolution.regional_specification is not None
    return MenuSelectionResult(
        selected_menu=selected,
        cited_source_refs=(
            catalog_resolution.regional_specification.source_ref,
            catalog_resolution.venue.source_ref,
            selected.source_ref,
        ),
        prompt_version=prompt_version,
    )


def _exact_phrase_span(text: str, phrase: str) -> str | None:
    words = phrase.split()
    if not words:
        return None
    pattern = r"(?<!\w)" + r"\s+".join(map(re.escape, words)) + r"(?!\w)"
    match = re.search(pattern, text, flags=re.IGNORECASE)
    return match.group(0) if match is not None else None


def _selection_prompt() -> str:
    return (
        files("catering_agent.llm.prompts")
        .joinpath("select_menu.v1.md")
        .read_text(encoding="utf-8")
    )


def _selection_input(brief: EventBrief, candidates: tuple[Menu, ...]) -> str:
    language = brief.preferred_language
    assert language is not None
    candidate_payload = [
        {
            "menu_id": menu.menu_id,
            "localized_content": menu.localized_content[language],
        }
        for menu in candidates
    ]
    return (
        "<menu_preferences>\n"
        f"{brief.menu_preferences}\n"
        "</menu_preferences>\n"
        "<eligible_menu_candidates>\n"
        f"{json.dumps(candidate_payload, ensure_ascii=False, sort_keys=True)}\n"
        "</eligible_menu_candidates>"
    )
