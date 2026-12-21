"""Run deterministic golden evaluations without a live LLM call."""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from pathlib import Path

from catering_agent.agent.pipeline import PipelineRequest, PipelineResult, run_pipeline
from catering_agent.catalog.ingestion import parse_catalog_manifest, record_key
from catering_agent.catalog.resolution import CatalogSnapshot
from catering_agent.intake.extraction import ExtractionContext
from catering_agent.integrations.local_source import SourceDocument
from catering_agent.logging import configure_logging

ROOT = Path(__file__).parents[1]
GOLDEN_ROOT = ROOT / "evals" / "golden"
FIXTURE_ROOT = ROOT / "evals" / "fixtures"
SAMPLE_CATALOG = ROOT / "data" / "samples" / "catalog.json"


class EvaluationFailure(AssertionError):
    """Raised when a golden result differs from its approved expectation."""


@dataclass(frozen=True)
class RecordedBriefProvider:
    """Return a scrubbed, recorded extraction instead of calling an LLM."""

    response: Mapping[str, object]
    selection_response: Mapping[str, object] | None = None
    provider_name: str = "recorded"
    model_id: str = "structured-eval"

    def extract(self, **_: object) -> Mapping[str, object]:
        return self.response

    def select_menu(self, **_: object) -> Mapping[str, object]:
        return self.selection_response or {}


def run_golden_suite(case_root: Path = GOLDEN_ROOT) -> tuple[str, ...]:
    """Run every sanitized golden case against the prototype catalog."""

    sample = _snapshot(SAMPLE_CATALOG)
    failures: list[str] = []
    passed: list[str] = []
    for case_path in sorted(path for path in case_root.iterdir() if path.is_dir()):
        try:
            _run_case(case_path, sample)
        except EvaluationFailure as error:
            failures.append(f"{case_path.name}: {error}")
        else:
            passed.append(case_path.name)
    if failures:
        raise EvaluationFailure("\n".join(failures))
    return tuple(passed)


def main(argv: list[str] | None = None) -> int:
    """Run the supported offline evaluation suite."""

    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", choices=("golden",), required=True)
    parser.add_argument("--mode", choices=("structured",), default="structured")
    parser.parse_args(argv)
    # Keep stdout to the eval verdict; pipeline info logs are not part of it.
    configure_logging("WARNING")
    try:
        passed = run_golden_suite()
    except EvaluationFailure as error:
        print(error)
        return 1
    print(f"golden: {len(passed)} passed")
    return 0


def _run_case(case_path: Path, sample: CatalogSnapshot) -> None:
    context_payload = _load_json(case_path / "context.json")
    reference_date = date.fromisoformat(str(context_payload.pop("reference_date")))
    # A case may name a deliberately defective fixture catalog (for example one
    # with a missing price) to prove the pipeline asks instead of guessing.
    fixture = context_payload.pop("catalog_fixture", None)
    snapshot = sample if fixture is None else _snapshot(FIXTURE_ROOT / str(fixture))
    request = PipelineRequest(
        brief_text=(case_path / "brief.txt").read_text(encoding="utf-8"),
        context=ExtractionContext.model_validate(context_payload),
        reference_date=reference_date,
    )
    result = run_pipeline(
        RecordedBriefProvider(
            _load_json(case_path / "extraction.json"),
            _load_json(case_path / "selection.json")
            if (case_path / "selection.json").is_file()
            else None,
        ),
        snapshot,
        request,
    )
    expected = _load_json(case_path / "expected.json")
    actual = _result_projection(result, _source_keys(snapshot))
    if actual != expected:
        raise EvaluationFailure(f"expected {expected}, got {actual}")
    _assert_source_backed(result)


def _result_projection(
    result: PipelineResult, source_keys: Mapping[str, str]
) -> dict[str, object]:
    """Project a result onto stable values.

    Sources are compared by record key (for example
    ``price_list_items/sample-us-west/1/sample-lunch-service``), so an expectation
    changes only when a cited record changes, not when an unrelated catalog edit
    changes the catalog version or the source file's bytes.
    """

    catalog = result.catalog_resolution

    def key(source_ref_id: str) -> str:
        try:
            return source_keys[source_ref_id]
        except KeyError as error:
            raise EvaluationFailure(
                f"result cites a source outside the catalog: {source_ref_id}"
            ) from error

    return {
        "status": result.status,
        "needs_input": [item.model_dump() for item in result.needs_input],
        "venue_id": result.brief.venue_id,
        "eligible_menu_ids": [menu.menu_id for menu in catalog.eligible_menus]
        if catalog is not None
        else [],
        "selected_menu_id": (
            result.menu_selection.selected_menu.menu_id
            if result.menu_selection is not None
            else None
        ),
        "cited_sources": (
            [
                key(source.source_ref_id)
                for source in result.menu_selection.cited_source_refs
            ]
            if result.menu_selection is not None
            else []
        ),
        "line_items": (
            [
                {
                    "line_item_id": line.line_item_id,
                    "quantity": str(line.quantity),
                    "unit": line.unit,
                    "unit_price": str(line.unit_price.amount),
                    "total": str(line.total.amount),
                    "currency": line.total.currency,
                    "source": key(line.source_ref.source_ref_id),
                }
                for line in result.pricing.line_items
            ]
            if result.pricing is not None
            else []
        ),
        "total": (
            {
                "amount": str(result.pricing.total.amount),
                "currency": result.pricing.total.currency,
            }
            if result.pricing is not None
            else None
        ),
        "pricing_sources": (
            [key(source.source_ref_id) for source in result.pricing.cited_source_refs]
            if result.pricing is not None
            else []
        ),
    }


def _source_keys(snapshot: CatalogSnapshot) -> dict[str, str]:
    """Map each source reference ID in a snapshot to its record key."""

    keys: dict[str, str] = {}
    for spec in snapshot.regional_specifications:
        keys[spec.source_ref.source_ref_id] = record_key(
            "regional_specifications",
            {"region_spec_id": spec.region_spec_id, "version": spec.version},
        )
    for venue in snapshot.venues:
        keys[venue.source_ref.source_ref_id] = record_key(
            "venues", {"venue_id": venue.venue_id}
        )
    for menu in snapshot.menus:
        keys[menu.source_ref.source_ref_id] = record_key(
            "menus", {"menu_id": menu.menu_id}
        )
    for price in snapshot.price_list_items:
        keys[price.source_ref.source_ref_id] = record_key(
            "price_list_items",
            {
                "region_spec_id": price.region_spec_id,
                "region_spec_version": price.region_spec_version,
                "sku": price.sku,
            },
        )
    return keys


def _assert_source_backed(result: PipelineResult) -> None:
    if result.status not in {"SOURCES_RESOLVED", "PRICED"}:
        return
    catalog = result.catalog_resolution
    if catalog is None or catalog.venue is None or not catalog.eligible_menus:
        raise EvaluationFailure("resolved result is missing catalog records")
    if not catalog.venue.source_ref.source_ref_id or any(
        not menu.source_ref.source_ref_id for menu in catalog.eligible_menus
    ):
        raise EvaluationFailure("resolved catalog record is missing source provenance")
    if (
        result.menu_selection is not None
        and len(result.menu_selection.cited_source_refs) != 3
    ):
        raise EvaluationFailure("selected menu is missing a required source citation")
    if result.status == "PRICED":
        if result.pricing is None or not result.pricing.line_items:
            raise EvaluationFailure("priced result is missing line items")
        if any(not line.source_ref.source_ref_id for line in result.pricing.line_items):
            raise EvaluationFailure("priced line item is missing source provenance")


def _snapshot(path: Path) -> CatalogSnapshot:
    content = path.read_bytes()
    bundle = parse_catalog_manifest(
        SourceDocument(
            provider="local_filesystem",
            provider_source_id=path.name,
            content_hash=sha256(content).hexdigest(),
            content=content,
        )
    )
    return CatalogSnapshot.from_bundle(bundle)


def _load_json(path: Path) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise EvaluationFailure(f"{path} must contain a JSON object")
    return value


if __name__ == "__main__":
    raise SystemExit(main())
