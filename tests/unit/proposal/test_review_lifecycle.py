import pytest

from catering_agent.db.models import ProposalRecord
from catering_agent.domain.models import ProposalStatus
from catering_agent.proposal.persistence import (
    ProposalReviewError,
    _apply_review_transition,
    _audit_event,
)


class RecordingSession:
    def __init__(self) -> None:
        self.added: list[object] = []

    def add(self, record: object) -> None:
        self.added.append(record)


def test_starting_review_records_an_append_only_audit_event() -> None:
    session = RecordingSession()
    proposal = _proposal("RENDERED")

    _apply_review_transition(
        session,  # type: ignore[arg-type]
        proposal,
        ProposalStatus.IN_REVIEW,
        "reviewer@example.test",
        None,
    )

    assert proposal.status == "IN_REVIEW"
    event = session.added[0]
    assert event.from_status == "RENDERED"
    assert event.to_status == "IN_REVIEW"
    assert event.actor_id == "reviewer@example.test"


def test_system_lifecycle_events_have_explicit_transition_metadata() -> None:
    event = _audit_event("proposal-001", None, ProposalStatus.PRICED, "system")

    assert event.proposal_id == "proposal-001"
    assert event.from_status is None
    assert event.to_status == "PRICED"
    assert event.actor_id == "system"


def test_change_request_requires_a_reason_and_never_changes_line_items() -> None:
    session = RecordingSession()
    proposal = _proposal("IN_REVIEW")

    with pytest.raises(ProposalReviewError, match="reason"):
        _apply_review_transition(
            session,  # type: ignore[arg-type]
            proposal,
            ProposalStatus.CHANGES_REQUESTED,
            "sales@example.test",
            "  ",
        )

    assert proposal.status == "IN_REVIEW"
    assert session.added == []


def test_approval_checks_the_persisted_snapshot_before_transition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = RecordingSession()
    proposal = _proposal("IN_REVIEW")
    checked: list[object] = []
    monkeypatch.setattr(
        "catering_agent.proposal.persistence._require_approvable_snapshot",
        lambda current_session, current_proposal: checked.append(
            (current_session, current_proposal)
        ),
    )

    _apply_review_transition(
        session,  # type: ignore[arg-type]
        proposal,
        ProposalStatus.APPROVED,
        "reviewer@example.test",
        None,
    )

    assert proposal.status == "APPROVED"
    assert checked == [(session, proposal)]


def test_review_actions_reject_invalid_lifecycle_moves() -> None:
    with pytest.raises(ProposalReviewError, match="cannot move"):
        _apply_review_transition(
            RecordingSession(),  # type: ignore[arg-type]
            _proposal("APPROVED"),
            ProposalStatus.IN_REVIEW,
            "reviewer@example.test",
            None,
        )


def _proposal(status: str) -> ProposalRecord:
    return ProposalRecord(
        proposal_id="proposal-001",
        status=status,
        needs_input=[],
    )
