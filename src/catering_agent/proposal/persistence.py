"""Transactional persistence for already validated proposal drafts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from catering_agent.db.models import (
    AuditEventRecord,
    ProposalLineItemRecord,
    ProposalRecord,
    SourceReferenceRecord,
)
from catering_agent.domain.models import Proposal, ProposalStatus


class ProposalPersistenceError(RuntimeError):
    """A validated proposal could not be written without risking its integrity."""


class ProposalReviewError(ProposalPersistenceError):
    """A review action would violate the persisted proposal lifecycle."""


@dataclass(frozen=True)
class ProposalSummary:
    """Small, read-only proposal metadata for the internal review list."""

    proposal_id: str
    status: str
    total_amount: Decimal | None
    currency: str
    created_at: datetime


@dataclass(frozen=True)
class ProposalAuditEvent:
    """One immutable lifecycle transition shown in the internal portal."""

    actor_id: str
    from_status: str | None
    to_status: str
    reason: str | None
    occurred_at: datetime


def persist_proposal(proposal: Proposal, database_url: str) -> Proposal:
    """Persist a complete proposal and its lines in one transaction."""

    try:
        proposal = Proposal.model_validate(proposal.model_dump(mode="json"))
    except ValidationError as error:
        raise ProposalPersistenceError("proposal validation failed") from error
    if proposal.status != ProposalStatus.PRICED or proposal.total is None:
        raise ProposalPersistenceError(
            "only complete priced proposals can be persisted"
        )
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with Session(engine) as session, session.begin():
            if session.get(ProposalRecord, proposal.proposal_id) is not None:
                raise ProposalPersistenceError("proposal ID already exists")
            _require_source_references(session, proposal)
            session.add(_proposal_record(proposal))
            session.add_all(_line_item_records(proposal))
            session.add(
                _audit_event(
                    proposal.proposal_id,
                    None,
                    ProposalStatus.PRICED,
                    "system",
                )
            )
    except SQLAlchemyError as error:
        raise ProposalPersistenceError("proposal persistence failed") from error
    finally:
        engine.dispose()
    return proposal


def persist_rendered_proposal(proposal: Proposal, database_url: str) -> Proposal:
    """Record artifacts only for the exact priced proposal that produced them."""

    try:
        proposal = Proposal.model_validate(proposal.model_dump(mode="json"))
    except ValidationError as error:
        raise ProposalPersistenceError("proposal validation failed") from error
    if proposal.status != ProposalStatus.RENDERED or proposal.total is None:
        raise ProposalPersistenceError(
            "only a complete rendered proposal can be stored"
        )
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with Session(engine) as session, session.begin():
            record = session.get(ProposalRecord, proposal.proposal_id)
            if record is None:
                raise ProposalPersistenceError("priced proposal ID does not exist")
            _require_matching_priced_record(record, proposal)
            _require_matching_priced_line_items(session, proposal)
            record.status = ProposalStatus.RENDERED.value
            record.docx_path = proposal.docx_path
            record.pdf_path = proposal.pdf_path
            record.updated_at = datetime.now(UTC)
            session.add(
                _audit_event(
                    proposal.proposal_id,
                    ProposalStatus.PRICED,
                    ProposalStatus.RENDERED,
                    "system",
                )
            )
    except SQLAlchemyError as error:
        raise ProposalPersistenceError(
            "rendered proposal persistence failed"
        ) from error
    finally:
        engine.dispose()
    return proposal


def list_proposal_summaries(database_url: str) -> tuple[ProposalSummary, ...]:
    """Return persisted proposals without deriving any business values."""

    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with Session(engine) as session:
            records = tuple(
                session.scalars(
                    select(ProposalRecord).order_by(ProposalRecord.created_at.desc())
                )
            )
            return tuple(
                ProposalSummary(
                    proposal_id=record.proposal_id,
                    status=record.status,
                    total_amount=record.total_amount,
                    currency=record.currency,
                    created_at=record.created_at,
                )
                for record in records
            )
    except SQLAlchemyError as error:
        raise ProposalPersistenceError("proposal records are unavailable") from error
    finally:
        engine.dispose()


def load_proposal(proposal_id: str, database_url: str) -> Proposal | None:
    """Load one immutable proposal snapshot with all stored provenance."""

    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with Session(engine) as session:
            record = session.get(ProposalRecord, proposal_id)
            if record is None:
                return None
            line_records = tuple(
                session.scalars(
                    select(ProposalLineItemRecord).where(
                        ProposalLineItemRecord.proposal_id == proposal_id
                    )
                )
            )
            source_records = tuple(
                session.scalars(
                    select(SourceReferenceRecord).where(
                        SourceReferenceRecord.source_ref_id.in_(record.source_ref_ids)
                    )
                )
            )
            return _proposal_from_records(record, line_records, source_records)
    except ProposalPersistenceError:
        raise
    except (SQLAlchemyError, ValidationError) as error:
        raise ProposalPersistenceError("stored proposal is unavailable") from error
    finally:
        engine.dispose()


def list_proposal_audit_events(
    proposal_id: str, database_url: str
) -> tuple[ProposalAuditEvent, ...]:
    """Return lifecycle evidence in the order actions were recorded."""

    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with Session(engine) as session:
            return tuple(
                ProposalAuditEvent(
                    actor_id=event.actor_id,
                    from_status=event.from_status,
                    to_status=event.to_status,
                    reason=event.reason,
                    occurred_at=event.occurred_at,
                )
                for event in session.scalars(
                    select(AuditEventRecord)
                    .where(AuditEventRecord.proposal_id == proposal_id)
                    .order_by(
                        AuditEventRecord.occurred_at, AuditEventRecord.audit_event_id
                    )
                )
            )
    except SQLAlchemyError as error:
        raise ProposalPersistenceError(
            "proposal audit history is unavailable"
        ) from error
    finally:
        engine.dispose()


def transition_proposal(
    proposal_id: str,
    to_status: ProposalStatus,
    actor_id: str,
    reason: str | None,
    database_url: str,
) -> None:
    """Atomically move a rendered proposal through its allowed review states."""

    if not actor_id.strip():
        raise ProposalReviewError("review actor is required")
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with Session(engine) as session, session.begin():
            record = session.get(ProposalRecord, proposal_id)
            if record is None:
                raise ProposalReviewError("proposal does not exist")
            _apply_review_transition(session, record, to_status, actor_id, reason)
    except ProposalReviewError:
        raise
    except SQLAlchemyError as error:
        raise ProposalPersistenceError("proposal review update failed") from error
    finally:
        engine.dispose()


def _proposal_from_records(
    record: ProposalRecord,
    line_records: tuple[ProposalLineItemRecord, ...],
    source_records: tuple[SourceReferenceRecord, ...],
) -> Proposal:
    """Rebuild a proposal only from its persisted fields and source records."""

    sources = {
        source.source_ref_id: {
            "source_ref_id": source.source_ref_id,
            "provider": source.provider,
            "provider_source_id": source.provider_source_id,
            "content_hash": source.content_hash,
            "location": source.location,
            "catalog_version": source.catalog_version,
            "region_spec_id": source.region_spec_id,
            "region_spec_version": source.region_spec_version,
        }
        for source in source_records
    }
    if set(record.source_ref_ids) != set(sources):
        raise ProposalPersistenceError("proposal source records are unavailable")
    payload = {
        "proposal_id": record.proposal_id,
        "status": record.status,
        "brief": record.brief,
        "region_spec_id": record.region_spec_id,
        "region_spec_version": record.region_spec_version,
        "regional_policy_version": record.regional_policy_version,
        "catalog_version": record.catalog_version,
        "rules_version": record.rules_version,
        "prompt_version": record.prompt_version,
        "llm_model": record.llm_model,
        "locale": record.locale,
        "currency": record.currency,
        "timezone": record.timezone,
        "original_brief_text": record.original_brief_text,
        "line_items": [
            {
                "line_item_id": line.line_item_id,
                "quantity": line.quantity,
                "unit": line.unit,
                "unit_price": {"amount": line.unit_price, "currency": line.currency},
                "total": {"amount": line.total, "currency": line.currency},
                "source_ref": sources[line.source_ref_id],
            }
            for line in line_records
        ],
        "total": (
            None
            if record.total_amount is None
            else {"amount": record.total_amount, "currency": record.currency}
        ),
        "source_refs": [sources[source_id] for source_id in record.source_ref_ids],
        "warnings": record.warnings,
        "needs_input": record.needs_input,
        "docx_path": record.docx_path,
        "pdf_path": record.pdf_path,
    }
    try:
        return Proposal.model_validate(payload)
    except ValidationError as error:
        raise ProposalPersistenceError("stored proposal is invalid") from error


def _apply_review_transition(
    session: Session,
    record: ProposalRecord,
    to_status: ProposalStatus,
    actor_id: str,
    reason: str | None,
) -> None:
    """Validate and record one lifecycle transition without editing its snapshot."""

    try:
        from_status = ProposalStatus(record.status)
    except ValueError as error:
        raise ProposalReviewError("stored proposal status is invalid") from error
    allowed = {
        ProposalStatus.RENDERED: {ProposalStatus.IN_REVIEW},
        ProposalStatus.IN_REVIEW: {
            ProposalStatus.CHANGES_REQUESTED,
            ProposalStatus.APPROVED,
        },
    }
    if to_status not in allowed.get(from_status, set()):
        raise ProposalReviewError("proposal cannot move to that review state")
    normalized_reason = None if reason is None else reason.strip()
    if to_status == ProposalStatus.CHANGES_REQUESTED and not normalized_reason:
        raise ProposalReviewError("a change request reason is required")
    if to_status == ProposalStatus.APPROVED:
        _require_approvable_snapshot(session, record)

    record.status = to_status.value
    record.updated_at = datetime.now(UTC)
    session.add(
        _audit_event(
            record.proposal_id,
            from_status,
            to_status,
            actor_id,
            normalized_reason,
        )
    )


def _require_approvable_snapshot(session: Session, record: ProposalRecord) -> None:
    """Fail closed unless the exact rendered source-backed snapshot is present."""

    if record.needs_input:
        raise ProposalReviewError("proposal has unresolved needs-input items")
    line_records = tuple(
        session.scalars(
            select(ProposalLineItemRecord).where(
                ProposalLineItemRecord.proposal_id == record.proposal_id
            )
        )
    )
    source_records = tuple(
        session.scalars(
            select(SourceReferenceRecord).where(
                SourceReferenceRecord.source_ref_id.in_(record.source_ref_ids)
            )
        )
    )
    try:
        _proposal_from_records(record, line_records, source_records)
    except ProposalPersistenceError as error:
        raise ProposalReviewError("proposal snapshot is not approvable") from error


def _audit_event(
    proposal_id: str,
    from_status: ProposalStatus | None,
    to_status: ProposalStatus,
    actor_id: str,
    reason: str | None = None,
) -> AuditEventRecord:
    return AuditEventRecord(
        audit_event_id=f"audit-{uuid4().hex}",
        proposal_id=proposal_id,
        actor_id=actor_id,
        from_status=None if from_status is None else from_status.value,
        to_status=to_status.value,
        reason=reason,
    )


def _require_source_references(session: Session, proposal: Proposal) -> None:
    expected = {source.source_ref_id for source in proposal.source_refs}
    available = set(
        session.scalars(
            select(SourceReferenceRecord.source_ref_id).where(
                SourceReferenceRecord.source_ref_id.in_(expected)
            )
        )
    )
    if available != expected:
        raise ProposalPersistenceError("proposal references unavailable source data")


def _require_matching_priced_record(record: ProposalRecord, proposal: Proposal) -> None:
    """Reject an artifact update that is not for this exact priced snapshot."""

    if proposal.total is None:
        raise ProposalPersistenceError("rendered proposal total is unavailable")
    expected_source_refs = [source.source_ref_id for source in proposal.source_refs]
    if (
        record.status != ProposalStatus.PRICED.value
        or record.docx_path is not None
        or record.pdf_path is not None
        or record.brief != proposal.brief.model_dump(mode="json")
        or record.region_spec_id != proposal.region_spec_id
        or record.region_spec_version != proposal.region_spec_version
        or record.regional_policy_version != proposal.regional_policy_version
        or record.catalog_version != proposal.catalog_version
        or record.rules_version != proposal.rules_version
        or record.prompt_version != proposal.prompt_version
        or record.llm_model != proposal.llm_model
        or record.locale != proposal.locale
        or record.currency != proposal.currency
        or record.timezone != proposal.timezone
        or record.original_brief_text != proposal.original_brief_text
        or record.total_amount != proposal.total.amount
        or record.source_ref_ids != expected_source_refs
        or record.warnings != list(proposal.warnings)
        or record.needs_input != [item.model_dump() for item in proposal.needs_input]
    ):
        raise ProposalPersistenceError("stored priced proposal does not match render")


def _require_matching_priced_line_items(session: Session, proposal: Proposal) -> None:
    expected = {
        line.line_item_id: (
            line.quantity,
            line.unit,
            line.unit_price.amount,
            line.total.amount,
            line.total.currency,
            line.source_ref.source_ref_id,
        )
        for line in proposal.line_items
    }
    stored = {
        line.line_item_id: (
            line.quantity,
            line.unit,
            line.unit_price,
            line.total,
            line.currency,
            line.source_ref_id,
        )
        for line in session.scalars(
            select(ProposalLineItemRecord).where(
                ProposalLineItemRecord.proposal_id == proposal.proposal_id
            )
        )
    }
    if stored != expected:
        raise ProposalPersistenceError("stored priced proposal does not match render")


def _proposal_record(proposal: Proposal) -> ProposalRecord:
    return ProposalRecord(
        proposal_id=proposal.proposal_id,
        status=proposal.status.value,
        brief=proposal.brief.model_dump(mode="json"),
        region_spec_id=proposal.region_spec_id,
        region_spec_version=proposal.region_spec_version,
        regional_policy_version=proposal.regional_policy_version,
        catalog_version=proposal.catalog_version,
        rules_version=proposal.rules_version,
        prompt_version=proposal.prompt_version,
        llm_model=proposal.llm_model,
        locale=proposal.locale,
        currency=proposal.currency,
        timezone=proposal.timezone,
        original_brief_text=proposal.original_brief_text,
        total_amount=None if proposal.total is None else proposal.total.amount,
        source_ref_ids=[source.source_ref_id for source in proposal.source_refs],
        warnings=list(proposal.warnings),
        needs_input=[item.model_dump() for item in proposal.needs_input],
        docx_path=proposal.docx_path,
        pdf_path=proposal.pdf_path,
    )


def _line_item_records(proposal: Proposal) -> list[ProposalLineItemRecord]:
    return [
        ProposalLineItemRecord(
            line_item_id=line.line_item_id,
            proposal_id=proposal.proposal_id,
            quantity=line.quantity,
            unit=line.unit,
            unit_price=line.unit_price.amount,
            total=line.total.amount,
            currency=line.total.currency,
            source_ref_id=line.source_ref.source_ref_id,
        )
        for line in proposal.line_items
    ]
