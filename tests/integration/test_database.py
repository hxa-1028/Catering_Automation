"""Behaviour that only a real PostgreSQL can prove: migrations, constraints,
triggers, and the readiness probe."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from catering_agent.agent.pipeline import PipelineRequest, run_pipeline
from catering_agent.catalog.ingestion import (
    CatalogBundle,
    parse_catalog_manifest,
    persist_catalog,
)
from catering_agent.catalog.resolution import CatalogSnapshot
from catering_agent.config import Settings
from catering_agent.db.engine import get_engine
from catering_agent.db.runtime import database_is_ready
from catering_agent.domain.models import Proposal, ProposalStatus
from catering_agent.intake.extraction import ExtractionContext
from catering_agent.integrations.local_source import SourceDocument
from catering_agent.proposal.assembly import assemble_proposal
from catering_agent.proposal.persistence import (
    list_proposal_audit_events,
    load_proposal,
    persist_proposal,
    persist_rendered_proposal,
    transition_proposal,
)

ROOT = Path(__file__).parents[2]
SAMPLE_CATALOG = ROOT / "data" / "samples" / "catalog.json"
GOLDEN_CASE = ROOT / "evals" / "golden" / "golden-06-preferred-menu-selection"


@dataclass(frozen=True)
class RecordedProvider:
    extraction_response: Mapping[str, object]
    selection_response: Mapping[str, object]
    provider_name: str = "recorded"
    model_id: str = "structured-eval"

    def extract(self, **_: object) -> Mapping[str, object]:
        return self.extraction_response

    def select_menu(self, **_: object) -> Mapping[str, object]:
        return self.selection_response


def test_migrations_reach_head_with_pgvector(database_url: str) -> None:
    heads = set(
        ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini"))).get_heads()
    )

    with get_engine(database_url).connect() as connection:
        current = set(
            connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalars()
        )
        vector = connection.execute(
            text("SELECT count(*) FROM pg_extension WHERE extname = 'vector'")
        ).scalar_one()

    assert current == heads
    assert vector == 1


def test_readiness_needs_an_active_catalog(database_url: str) -> None:
    settings = Settings(database_url=database_url)

    assert database_is_ready(settings) is False

    persist_catalog(_bundle(), database_url)

    assert database_is_ready(settings) is True


def test_activating_a_new_catalog_leaves_exactly_one_active(database_url: str) -> None:
    persist_catalog(_bundle(), database_url)
    persist_catalog(_bundle(catalog_version="integration-second"), database_url)

    with get_engine(database_url).connect() as connection:
        active = (
            connection.execute(
                text("SELECT catalog_version FROM catalog_versions WHERE is_active")
            )
            .scalars()
            .all()
        )

    assert active == ["integration-second"]


def test_database_rejects_a_second_active_catalog(database_url: str) -> None:
    persist_catalog(_bundle(), database_url)

    with pytest.raises(IntegrityError), get_engine(database_url).begin() as connection:
        connection.execute(
            text(
                "INSERT INTO catalog_versions "
                "(catalog_version, source_hashes, validation_report, is_active) "
                "VALUES ('rogue', '[]', '{}', true)"
            )
        )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_events SET reason = 'rewritten'",
        "DELETE FROM audit_events",
        "TRUNCATE audit_events",
    ],
)
def test_audit_events_are_append_only(database_url: str, statement: str) -> None:
    persist_catalog(_bundle(), database_url)
    persist_proposal(_priced_proposal(), database_url)

    with (
        pytest.raises(DBAPIError, match="append-only"),
        get_engine(database_url).begin() as connection,
    ):
        connection.execute(text(statement))

    events = list_proposal_audit_events("proposal-integration", database_url)
    assert [(event.from_status, event.to_status) for event in events] == [
        (None, "PRICED")
    ]


def test_proposal_review_lifecycle_round_trips_with_identical_figures(
    database_url: str,
) -> None:
    persist_catalog(_bundle(), database_url)
    priced = persist_proposal(_priced_proposal(), database_url)
    rendered = Proposal.model_validate(
        {
            **priced.model_dump(mode="json"),
            "status": ProposalStatus.RENDERED,
            "docx_path": "/data/docstore/proposal-integration/proposal.docx",
            "pdf_path": "/data/docstore/proposal-integration/proposal.pdf",
        }
    )
    persist_rendered_proposal(rendered, database_url)
    transition_proposal(
        "proposal-integration", ProposalStatus.IN_REVIEW, "reviewer", None, database_url
    )
    transition_proposal(
        "proposal-integration", ProposalStatus.APPROVED, "reviewer", None, database_url
    )

    loaded = load_proposal("proposal-integration", database_url)
    events = list_proposal_audit_events("proposal-integration", database_url)

    assert loaded is not None
    assert loaded.status == ProposalStatus.APPROVED
    assert loaded.total == priced.total
    assert loaded.line_items == priced.line_items
    assert loaded.source_refs == priced.source_refs
    assert [(event.from_status, event.to_status) for event in events] == [
        (None, "PRICED"),
        ("PRICED", "RENDERED"),
        ("RENDERED", "IN_REVIEW"),
        ("IN_REVIEW", "APPROVED"),
    ]


def _bundle(catalog_version: str | None = None) -> CatalogBundle:
    payload = json.loads(SAMPLE_CATALOG.read_text(encoding="utf-8"))
    if catalog_version is not None:
        payload["catalog_version"] = catalog_version
    content = json.dumps(payload).encode("utf-8")
    return parse_catalog_manifest(
        SourceDocument(
            provider="local_filesystem",
            provider_source_id="catalog.json",
            content_hash=sha256(content).hexdigest(),
            content=content,
        )
    )


def _priced_proposal() -> Proposal:
    context = json.loads((GOLDEN_CASE / "context.json").read_text(encoding="utf-8"))
    reference_date = date.fromisoformat(str(context.pop("reference_date")))
    brief_text = (GOLDEN_CASE / "brief.txt").read_text(encoding="utf-8")
    result = run_pipeline(
        RecordedProvider(
            json.loads((GOLDEN_CASE / "extraction.json").read_text(encoding="utf-8")),
            json.loads((GOLDEN_CASE / "selection.json").read_text(encoding="utf-8")),
        ),
        CatalogSnapshot.from_bundle(_bundle()),
        PipelineRequest(
            brief_text=brief_text,
            context=ExtractionContext.model_validate(context),
            reference_date=reference_date,
        ),
    )
    return assemble_proposal(result, "proposal-integration", brief_text)
