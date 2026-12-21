from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from catering_agent.agent.draft_generation import DraftGenerationResult
from catering_agent.agent.pipeline import PipelineResult
from catering_agent.api import portal
from catering_agent.api.main import create_app
from catering_agent.catalog.ingestion import parse_catalog_manifest
from catering_agent.catalog.resolution import CatalogSnapshot
from catering_agent.config import Settings
from catering_agent.domain.models import (
    EventBrief,
    Money,
    NeedInput,
    Proposal,
    ProposalLineItem,
    ProposalStatus,
    SourceLocation,
    SourceRef,
)
from catering_agent.integrations.identity import (
    AuthenticatedIdentity,
    IdentityAuthenticationError,
    SignInRequest,
)
from catering_agent.integrations.local_source import SourceDocument

ROOT = Path(__file__).parents[3]
SAMPLE_CONTEXT = "sample-us-west|1|en-US"


class FakeIdentityProvider:
    def __init__(self, username: str = "reviewer@example.test") -> None:
        self.username = username

    def start_sign_in(self) -> SignInRequest:
        return SignInRequest(
            authorization_url="https://identity.example.test/authorize",
            flow={"state": "expected-state"},
        )

    def complete_sign_in(
        self, flow: Mapping[str, object], response: Mapping[str, str]
    ) -> AuthenticatedIdentity:
        if flow.get("state") != response.get("state") or response.get("code") != "ok":
            raise IdentityAuthenticationError("invalid fake identity response")
        return AuthenticatedIdentity(
            subject="test-subject",
            username=self.username,
            display_name="Test Reviewer",
        )


def test_portal_requires_an_authenticated_session(tmp_path: Path) -> None:
    client = TestClient(_app(tmp_path))

    assert client.get("/portal").status_code == 401
    assert client.get("/portal/proposals/proposal-001/artifacts/pdf").status_code == 401


def test_portal_shows_only_approved_contexts_and_persisted_summaries(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.setattr(portal, "_active_snapshot", lambda _: _snapshot())
    monkeypatch.setattr(portal, "_proposal_summaries", lambda _: ())
    client = _authenticated_client(tmp_path)

    response = client.get("/portal")

    assert response.status_code == 200
    assert "sample-us-west" in response.text
    assert "sample-garden-room" not in response.text
    assert "Create internal draft" in response.text


def test_draft_request_requires_a_valid_csrf_token(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.setattr(portal, "_active_snapshot", lambda _: _snapshot())
    client = _authenticated_client(tmp_path)

    response = client.post(
        "/portal/drafts",
        data={"brief_text": "Sanitized event brief", "context_key": SAMPLE_CONTEXT},
    )

    assert response.status_code == 403


def test_portal_form_submits_context_ids_not_list_positions(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.setattr(portal, "_active_snapshot", lambda _: _snapshot())
    monkeypatch.setattr(portal, "_proposal_summaries", lambda _: ())
    client = _authenticated_client(tmp_path)

    response = client.get("/portal")

    assert f'value="{SAMPLE_CONTEXT}"' in response.text


def test_stale_or_positional_context_key_is_rejected(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.setattr(portal, "_active_snapshot", lambda _: _snapshot())
    monkeypatch.setattr(portal, "create_brief_extraction_provider", lambda _: object())
    generated: list[object] = []
    monkeypatch.setattr(
        portal, "generate_draft", lambda *_, **__: generated.append(True)
    )
    client = _authenticated_client(tmp_path)
    token = client.get("/auth/me").json()["csrf_token"]

    responses = [
        client.post(
            "/portal/drafts",
            data={"csrf_token": token, "brief_text": "Sanitized", "context_key": key},
        )
        for key in ("0", "sample-us-west|retired-version|en-US")
    ]

    assert [response.status_code for response in responses] == [422, 422]
    assert generated == []


def test_draft_request_displays_needs_input_without_persisting_a_proposal(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.setattr(portal, "_active_snapshot", lambda _: _snapshot())
    monkeypatch.setattr(portal, "create_brief_extraction_provider", lambda _: object())
    generated: list[object] = []

    def generate(*_: object, **__: object) -> DraftGenerationResult:
        # Draft generation must run in a worker thread, never on the event loop.
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        generated.append(True)
        return DraftGenerationResult(
            pipeline_result=PipelineResult(
                status="NEEDS_CLARIFICATION",
                brief=EventBrief(),
                needs_input=(
                    NeedInput(field="event_date", reason="in_past"),
                    NeedInput(field="venue", reason="not_in_regional_catalog"),
                ),
            )
        )

    monkeypatch.setattr(portal, "generate_draft", generate)
    client = _authenticated_client(tmp_path)
    csrf_token = client.get("/auth/me").json()["csrf_token"]

    response = client.post(
        "/portal/drafts",
        data={
            "csrf_token": csrf_token,
            "brief_text": "Sanitized event brief",
            "context_key": SAMPLE_CONTEXT,
        },
    )

    assert response.status_code == 200
    assert generated == [True]
    assert "Draft needs input" in response.text
    assert "No proposal draft was created" in response.text
    assert "This date is in the past" in response.text
    assert "not in the selected regional catalog" in response.text


def test_review_page_and_artifact_download_use_persisted_proposal_only(
    tmp_path: Path, monkeypatch: object
) -> None:
    docstore = tmp_path / "docstore"
    artifact_directory = docstore / "proposal-001"
    artifact_directory.mkdir(parents=True)
    pdf_path = artifact_directory / "proposal.pdf"
    pdf_path.write_bytes(b"%PDF-sanitized")
    docx_path = artifact_directory / "proposal.docx"
    docx_path.write_bytes(b"sanitized")
    proposal_record = _rendered_proposal(docx_path, pdf_path)
    monkeypatch.setattr(portal, "_proposal_or_not_found", lambda *_: proposal_record)
    monkeypatch.setattr(portal, "_proposal_audit_events", lambda *_: ())
    client = _authenticated_client(tmp_path, docstore=docstore)

    review = client.get("/portal/proposals/proposal-001")
    artifact = client.get("/portal/proposals/proposal-001/artifacts/pdf")

    assert review.status_code == 200
    assert "source-001" in review.text
    assert "USD 20.00" in review.text
    assert artifact.status_code == 200
    assert artifact.content == b"%PDF-sanitized"


def test_review_actions_are_csrf_protected_and_pass_the_signed_in_actor(
    tmp_path: Path, monkeypatch: object
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        portal,
        "transition_proposal",
        lambda **kwargs: calls.append(kwargs),
    )
    client = _authenticated_client(tmp_path)
    token = client.get("/auth/me").json()["csrf_token"]

    missing_csrf = client.post(
        "/portal/proposals/proposal-001/review", data={"action": "start_review"}
    )
    started = client.post(
        "/portal/proposals/proposal-001/review",
        data={"csrf_token": token, "action": "start_review"},
    )
    missing_reason = client.post(
        "/portal/proposals/proposal-001/review",
        data={"csrf_token": token, "action": "request_changes"},
    )

    assert missing_csrf.status_code == 403
    assert started.status_code == 303
    assert calls == [
        {
            "proposal_id": "proposal-001",
            "to_status": ProposalStatus.IN_REVIEW,
            "actor_id": "reviewer@example.test",
            "reason": None,
            "database_url": "postgresql+psycopg://unused",
        }
    ]
    assert missing_reason.status_code == 422


def test_non_reviewer_cannot_call_approval_action(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.setattr(portal, "transition_proposal", lambda **_: None)
    client = _authenticated_client(tmp_path, username="sales@example.test")
    token = client.get("/auth/me").json()["csrf_token"]

    response = client.post(
        "/portal/proposals/proposal-001/review",
        data={"csrf_token": token, "action": "approve"},
    )

    assert response.status_code == 403


def test_artifact_path_outside_docstore_is_not_served(
    tmp_path: Path, monkeypatch: object
) -> None:
    proposal_record = _rendered_proposal(
        tmp_path / "outside.docx", tmp_path / "outside.pdf"
    )
    monkeypatch.setattr(portal, "_proposal_or_not_found", lambda *_: proposal_record)
    client = _authenticated_client(tmp_path, docstore=tmp_path / "docstore")

    assert client.get("/portal/proposals/proposal-001/artifacts/pdf").status_code == 404


def _app(
    tmp_path: Path,
    username: str = "reviewer@example.test",
    docstore: Path | None = None,
):
    session_secret = tmp_path / "auth_session_secret"
    session_secret.write_text("sanitized-session-signing-secret", encoding="utf-8")
    return create_app(
        Settings(
            _env_file=None,
            database_url="postgresql+psycopg://unused",
            auth_session_secret_file=session_secret,
            reviewer_allowlist=("reviewer@example.test",),
            docstore_directory=docstore or tmp_path / "docstore",
        ),
        identity_provider=FakeIdentityProvider(username),
    )


def _authenticated_client(
    tmp_path: Path,
    username: str = "reviewer@example.test",
    docstore: Path | None = None,
) -> TestClient:
    client = TestClient(_app(tmp_path, username, docstore), follow_redirects=False)
    client.get("/auth/login")
    callback = client.post(
        "/auth/callback", data={"code": "ok", "state": "expected-state"}
    )
    assert callback.status_code == 303
    return client


def _snapshot() -> CatalogSnapshot:
    path = ROOT / "data" / "samples" / "catalog.json"
    content = path.read_bytes()
    return CatalogSnapshot.from_bundle(
        parse_catalog_manifest(
            SourceDocument(
                provider="local_filesystem",
                provider_source_id="catalog.json",
                content_hash=sha256(content).hexdigest(),
                content=content,
            )
        )
    )


def _rendered_proposal(docx_path: Path, pdf_path: Path) -> Proposal:
    source = SourceRef(
        source_ref_id="source-001",
        provider="local_filesystem",
        provider_source_id="catalog.json",
        content_hash="0" * 64,
        location=SourceLocation(section="sanitized"),
        catalog_version="catalog-001",
        region_spec_id="region-001",
        region_spec_version="1",
    )
    line = ProposalLineItem(
        line_item_id="item-001",
        quantity=Decimal("1"),
        unit="flat",
        unit_price=Money(amount=Decimal("20.00"), currency="USD"),
        total=Money(amount=Decimal("20.00"), currency="USD"),
        source_ref=source,
    )
    return Proposal(
        proposal_id="proposal-001",
        status=ProposalStatus.RENDERED,
        brief=EventBrief(
            client_name="Sanitized Client",
            event_date=date(2027, 1, 1),
            venue_id="venue-001",
            guest_count=1,
            event_type="corporate",
            service_styles=("buffet",),
        ),
        region_spec_id="region-001",
        region_spec_version="1",
        regional_policy_version="policy-001",
        catalog_version="catalog-001",
        rules_version="rules-001",
        locale="en-US",
        currency="USD",
        timezone="America/Los_Angeles",
        original_brief_text="Sanitized event brief",
        line_items=(line,),
        total=Money(amount=Decimal("20.00"), currency="USD"),
        source_refs=(source,),
        docx_path=str(docx_path),
        pdf_path=str(pdf_path),
    )
