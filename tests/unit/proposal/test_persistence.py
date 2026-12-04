from datetime import date
from decimal import Decimal

import pytest

from catering_agent.db.models import (
    ProposalLineItemRecord,
    ProposalRecord,
    SourceReferenceRecord,
)
from catering_agent.proposal.persistence import (
    ProposalPersistenceError,
    _proposal_from_records,
)


def test_rebuilds_a_reviewable_proposal_only_when_all_sources_are_present() -> None:
    proposal = _proposal_from_records(
        _proposal_record(), (_line_item_record(),), (_source_record(),)
    )

    assert proposal.proposal_id == "proposal-001"
    assert proposal.line_items[0].source_ref.source_ref_id == "source-001"
    assert proposal.total is not None
    assert proposal.total.amount == Decimal("20.00")


def test_rejects_a_review_record_when_a_persisted_source_is_missing() -> None:
    with pytest.raises(ProposalPersistenceError, match="source records"):
        _proposal_from_records(_proposal_record(), (_line_item_record(),), ())


def _source_record() -> SourceReferenceRecord:
    return SourceReferenceRecord(
        source_ref_id="source-001",
        provider="local_filesystem",
        provider_source_id="catalog.json",
        content_hash="0" * 64,
        location={"section": "sanitized"},
        catalog_version="catalog-001",
        region_spec_id="region-001",
        region_spec_version="1",
    )


def _proposal_record() -> ProposalRecord:
    return ProposalRecord(
        proposal_id="proposal-001",
        status="RENDERED",
        brief={
            "client_name": "Sanitized Client",
            "event_date": date(2027, 1, 1).isoformat(),
            "venue_id": "venue-001",
            "guest_count": 1,
            "event_type": "corporate",
            "service_styles": ["buffet"],
        },
        region_spec_id="region-001",
        region_spec_version="1",
        regional_policy_version="policy-001",
        catalog_version="catalog-001",
        rules_version="rules-001",
        prompt_version="extract_brief.v1",
        llm_model="recorded-model",
        locale="en-US",
        currency="USD",
        timezone="America/Los_Angeles",
        original_brief_text="Sanitized event brief",
        total_amount=Decimal("20.00"),
        source_ref_ids=["source-001"],
        warnings=[],
        needs_input=[],
        docx_path="/data/docstore/proposal-001/proposal.docx",
        pdf_path="/data/docstore/proposal-001/proposal.pdf",
    )


def _line_item_record() -> ProposalLineItemRecord:
    return ProposalLineItemRecord(
        line_item_id="item-001",
        proposal_id="proposal-001",
        quantity=Decimal("1"),
        unit="flat",
        unit_price=Decimal("20.00"),
        total=Decimal("20.00"),
        currency="USD",
        source_ref_id="source-001",
    )
