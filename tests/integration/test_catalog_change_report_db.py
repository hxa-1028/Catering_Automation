"""Catalog change report on a real database: what an import added, removed,
or changed compared with the catalog that was active before."""

from __future__ import annotations

import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text

from catering_agent.catalog.ingestion import (
    CatalogBundle,
    parse_catalog_manifest,
    persist_catalog,
    preview_catalog_changes,
)
from catering_agent.config import get_settings
from catering_agent.db.engine import get_engine
from catering_agent.integrations.local_source import SourceDocument
from catering_agent.knowledge.ingest import main as ingest_main

ROOT = Path(__file__).parents[2]
SAMPLE_CATALOG = ROOT / "data" / "samples" / "catalog.json"
LUNCH = "price_list_items/sample-us-west/1/sample-lunch-service"


def test_first_import_reports_every_record_as_added(database_url: str) -> None:
    result = persist_catalog(_bundle(_sample()), database_url)

    assert result.change_report is not None
    assert result.change_report.previous_catalog_version is None
    assert result.change_report.summary["removed"] == 0
    assert result.change_report.summary["changed"] == 0
    assert result.change_report.summary["added"] > 0


def test_report_shows_exact_price_change_and_ignores_reordering(
    database_url: str,
) -> None:
    persist_catalog(_bundle(_sample()), database_url)
    payload = _sample("sample-next")
    payload["price_list_items"].reverse()
    payload["venues"].reverse()
    _price(payload, "sample-lunch-service")["unit_price"]["amount"] = "32.50"

    result = persist_catalog(_bundle(payload), database_url)

    assert result.change_report is not None
    report = result.change_report.to_json()
    assert report["previous_catalog_version"] == "sample-2026-12-10"
    assert report["summary"] == {"added": 0, "removed": 0, "changed": 1}
    assert report["changes"] == [
        {
            "collection": "price_list_items",
            "key": LUNCH,
            "change": "changed",
            "fields": [{"field": "unit_price", "before": "30.00", "after": "32.50"}],
        }
    ]


def test_same_amount_written_differently_is_not_a_change(database_url: str) -> None:
    persist_catalog(_bundle(_sample()), database_url)
    payload = _sample("sample-next")
    _price(payload, "sample-lunch-service")["unit_price"]["amount"] = "30.0"

    result = persist_catalog(_bundle(payload), database_url)

    assert result.change_report is not None
    assert result.change_report.changes == ()


def test_report_lists_added_and_removed_records(database_url: str) -> None:
    persist_catalog(_bundle(_sample()), database_url)
    with_extra = _sample("sample-with-extra")
    extra = deepcopy(_price(with_extra, "sample-venue-fee"))
    extra.update({"sku": "sample-dessert-service", "description": "Synthetic dessert"})
    with_extra["price_list_items"].append(extra)
    added = persist_catalog(_bundle(with_extra), database_url).change_report

    removed = persist_catalog(
        _bundle(_sample("sample-without-extra")), database_url
    ).change_report

    key = "price_list_items/sample-us-west/1/sample-dessert-service"
    assert added is not None and removed is not None
    assert [(c.change, c.key) for c in added.changes] == [("added", key)]
    assert [(c.change, c.key) for c in removed.changes] == [("removed", key)]


def test_report_is_stored_with_the_catalog_version(database_url: str) -> None:
    persist_catalog(_bundle(_sample()), database_url)
    payload = _sample("sample-next")
    _price(payload, "sample-lunch-service")["unit_price"]["amount"] = "32.50"
    persist_catalog(_bundle(payload), database_url)

    with get_engine(database_url).connect() as connection:
        stored = connection.execute(
            text(
                "SELECT validation_report FROM catalog_versions "
                "WHERE catalog_version = 'sample-next'"
            )
        ).scalar_one()

    assert stored["status"] == "valid"
    assert stored["change_report"]["summary"] == {
        "added": 0,
        "removed": 0,
        "changed": 1,
    }


def test_preview_reports_changes_without_activating_or_storing(
    database_url: str,
) -> None:
    persist_catalog(_bundle(_sample()), database_url)
    payload = _sample("sample-next")
    _price(payload, "sample-lunch-service")["unit_price"]["amount"] = "32.50"

    report = preview_catalog_changes(_bundle(payload), database_url)

    assert [(c.change, c.key) for c in report.changes] == [("changed", LUNCH)]
    with get_engine(database_url).connect() as connection:
        versions = connection.execute(
            text("SELECT catalog_version, is_active FROM catalog_versions")
        ).all()
        stored_lunch_prices = connection.execute(
            text(
                "SELECT count(*) FROM price_list_items "
                "WHERE sku = 'sample-lunch-service'"
            )
        ).scalar_one()
    assert versions == [("sample-2026-12-10", True)]
    assert stored_lunch_prices == 1


def test_ingest_command_previews_then_activates_with_a_readable_report(
    database_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    persist_catalog(_bundle(_sample()), database_url)
    payload = _sample("sample-next")
    _price(payload, "sample-lunch-service")["unit_price"]["amount"] = "32.50"
    (tmp_path / "catalog.json").write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setenv("CATERING_DATABASE_URL", database_url)
    get_settings.cache_clear()
    args = ["--source", "local", "--path", str(tmp_path)]
    expected_change = f"  CHANGED  {LUNCH}  unit_price: 30.00 -> 32.50"

    try:
        assert ingest_main([*args, "--preview"]) == 0
        preview_output = capsys.readouterr().out
        assert ingest_main(args) == 0
        activation_output = capsys.readouterr().out
    finally:
        get_settings.cache_clear()

    assert "not activated" in preview_output
    assert expected_change in preview_output.splitlines()
    assert "Activated catalog version sample-next" in activation_output
    assert expected_change in activation_output.splitlines()


def _sample(catalog_version: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(SAMPLE_CATALOG.read_text(encoding="utf-8"))
    if catalog_version is not None:
        payload["catalog_version"] = catalog_version
    return payload


def _price(payload: dict[str, Any], sku: str) -> dict[str, Any]:
    matches = [item for item in payload["price_list_items"] if item["sku"] == sku]
    assert len(matches) == 1
    return matches[0]


def _bundle(payload: dict[str, Any]) -> CatalogBundle:
    content = json.dumps(payload).encode("utf-8")
    return parse_catalog_manifest(
        SourceDocument(
            provider="local_filesystem",
            provider_source_id="catalog.json",
            content_hash=sha256(content).hexdigest(),
            content=content,
        )
    )
