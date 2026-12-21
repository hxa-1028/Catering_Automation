"""Authenticated server-rendered routes for the internal proposal portal."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import parse_qs
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from catering_agent.agent.draft_generation import (
    DraftGenerationError,
    DraftGenerationResult,
    generate_draft,
)
from catering_agent.agent.pipeline import PipelineRequest
from catering_agent.api.auth import (
    csrf_token,
    require_authenticated_identity,
    require_reviewer,
    validate_csrf_token,
)
from catering_agent.catalog.resolution import (
    CatalogResolutionError,
    CatalogSnapshot,
    load_active_catalog_snapshot,
)
from catering_agent.config import Settings
from catering_agent.db.engine import get_engine
from catering_agent.domain.models import Proposal, ProposalStatus
from catering_agent.intake.extraction import ExtractionContext
from catering_agent.integrations.identity import AuthenticatedIdentity
from catering_agent.llm.providers.base import LLMConfigurationError
from catering_agent.llm.providers.factory import create_brief_extraction_provider
from catering_agent.proposal.persistence import (
    ProposalAuditEvent,
    ProposalPersistenceError,
    ProposalReviewError,
    ProposalSummary,
    list_proposal_audit_events,
    list_proposal_summaries,
    load_proposal,
    transition_proposal,
)

_TEMPLATES = Jinja2Templates(
    directory=str(Path(__file__).parents[1] / "ui" / "templates")
)
_SAFE_PROPOSAL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_CONTEXT_KEY_SEPARATOR = "|"


@dataclass(frozen=True)
class RegionalContextOption:
    """One explicit, approved context selectable by an internal salesperson."""

    region_spec_id: str
    region_spec_version: str
    preferred_language: str

    @property
    def key(self) -> str:
        """The form value: the context's own IDs, never its list position."""

        return _CONTEXT_KEY_SEPARATOR.join(
            (self.region_spec_id, self.region_spec_version, self.preferred_language)
        )


class DraftSubmission(BaseModel):
    """The form data accepted by the protected draft-request endpoint."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    csrf_token: str | None = None
    brief_text: str
    context_key: Annotated[str, Field(min_length=1, max_length=400)]


class ReviewActionSubmission(BaseModel):
    """One protected lifecycle action from the internal review page."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    csrf_token: str | None = None
    action: Literal["start_review", "request_changes", "approve"]
    reason: str | None = None


def create_portal_router() -> APIRouter:
    """Create the authenticated, localhost-only internal portal routes."""

    router = APIRouter(prefix="/portal", tags=["internal portal"])

    @router.get("")
    def portal_home(
        request: Request,
        identity: Annotated[
            AuthenticatedIdentity, Depends(require_authenticated_identity)
        ],
    ) -> Response:
        snapshot = _active_snapshot(_database_url(request))
        return _render(
            request,
            "portal_home.html",
            identity=identity,
            contexts=_regional_contexts(snapshot),
            proposals=_proposal_summaries(_database_url(request)),
        )

    @router.post("/drafts")
    async def request_draft(
        request: Request,
        identity: Annotated[
            AuthenticatedIdentity, Depends(require_authenticated_identity)
        ],
    ) -> Response:
        submission = _submission_from_request(request, await request.body())
        validate_csrf_token(request, submission.csrf_token)
        if not submission.brief_text.strip():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="event brief is required",
            )

        # Draft generation calls the LLM and the document converter, which can
        # take minutes. Run it in a worker thread so one slow draft cannot block
        # every other request (including health checks) on the event loop.
        result = await run_in_threadpool(
            _generate_draft_for_submission,
            _settings(request),
            _database_url(request),
            submission,
        )

        if result.proposal is not None:
            return RedirectResponse(
                url=f"/portal/proposals/{result.proposal.proposal_id}",
                status_code=status.HTTP_303_SEE_OTHER,
            )
        return _render(
            request,
            "clarification.html",
            identity=identity,
            result=result.pipeline_result,
        )

    @router.get("/proposals/{proposal_id}")
    def proposal_review(
        proposal_id: str,
        request: Request,
        identity: Annotated[
            AuthenticatedIdentity, Depends(require_authenticated_identity)
        ],
    ) -> Response:
        proposal = _proposal_or_not_found(proposal_id, _database_url(request))
        return _render(
            request,
            "proposal_review.html",
            identity=identity,
            proposal=proposal,
            audit_events=_proposal_audit_events(
                proposal.proposal_id, _database_url(request)
            ),
            is_reviewer=_settings(request).is_reviewer(identity.username),
        )

    @router.post("/proposals/{proposal_id}/review")
    async def review_action(
        proposal_id: str,
        request: Request,
        identity: Annotated[
            AuthenticatedIdentity, Depends(require_authenticated_identity)
        ],
    ) -> RedirectResponse:
        submission = _review_submission_from_request(request, await request.body())
        validate_csrf_token(request, submission.csrf_token)
        to_status = {
            "start_review": ProposalStatus.IN_REVIEW,
            "request_changes": ProposalStatus.CHANGES_REQUESTED,
            "approve": ProposalStatus.APPROVED,
        }[submission.action]
        if to_status == ProposalStatus.CHANGES_REQUESTED and not (
            submission.reason and submission.reason.strip()
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="a change request reason is required",
            )
        if to_status == ProposalStatus.APPROVED:
            require_reviewer(request)
        try:
            await run_in_threadpool(
                transition_proposal,
                proposal_id=proposal_id,
                to_status=to_status,
                actor_id=identity.username,
                reason=submission.reason,
                database_url=_database_url(request),
            )
        except ProposalReviewError as error:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="proposal review action was rejected",
            ) from error
        except ProposalPersistenceError as error:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="proposal review data is unavailable",
            ) from error
        return RedirectResponse(
            url=f"/portal/proposals/{proposal_id}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @router.get("/proposals/{proposal_id}/artifacts/{artifact}")
    def proposal_artifact(
        proposal_id: str,
        artifact: str,
        _: Annotated[AuthenticatedIdentity, Depends(require_authenticated_identity)],
        request: Request,
    ) -> FileResponse:
        proposal = _proposal_or_not_found(proposal_id, _database_url(request))
        if artifact == "docx":
            recorded_path = proposal.docx_path
            media_type = (
                "application/vnd.openxmlformats-officedocument."
                "wordprocessingml.document"
            )
        elif artifact == "pdf":
            recorded_path = proposal.pdf_path
            media_type = "application/pdf"
        else:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        path = _safe_artifact_path(
            _settings(request).docstore_directory,
            proposal.proposal_id,
            artifact,
            recorded_path,
        )
        return FileResponse(
            path,
            media_type=media_type,
            filename=path.name,
            content_disposition_type="attachment",
        )

    return router


def _generate_draft_for_submission(
    settings: Settings, database_url: str, submission: DraftSubmission
) -> DraftGenerationResult:
    """Run the blocking draft workflow; called from a worker thread."""

    snapshot = _active_snapshot(database_url)
    context = _context_for_key(_regional_contexts(snapshot), submission.context_key)
    try:
        return generate_draft(
            create_brief_extraction_provider(settings),
            snapshot,
            PipelineRequest(
                brief_text=submission.brief_text,
                context=ExtractionContext(
                    region_spec_id=context.region_spec_id,
                    region_spec_version=context.region_spec_version,
                    preferred_language=context.preferred_language,
                ),
            ),
            f"proposal-{uuid4().hex}",
            database_url,
            settings.template_directory,
            settings.docstore_directory,
            settings.gotenberg_url,
        )
    except LLMConfigurationError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="draft generation is not configured",
        ) from error
    except DraftGenerationError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="draft generation could not be completed",
        ) from error


def _render(request: Request, template_name: str, **context: object) -> Response:
    return _TEMPLATES.TemplateResponse(
        request=request,
        name=template_name,
        context={"csrf_token": csrf_token(request), **context},
    )


def _settings(request: Request) -> Settings:
    settings = getattr(request.app.state, "settings", None)
    if not isinstance(settings, Settings):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="portal configuration is unavailable",
        )
    return settings


def _database_url(request: Request) -> str:
    database_url = _settings(request).resolved_database_url()
    if database_url is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="portal data is unavailable",
        )
    return database_url


def _active_snapshot(database_url: str) -> CatalogSnapshot:
    engine = get_engine(database_url)
    try:
        with Session(engine) as session:
            return load_active_catalog_snapshot(session)
    except (CatalogResolutionError, SQLAlchemyError) as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="approved catalog is unavailable",
        ) from error


def _regional_contexts(snapshot: CatalogSnapshot) -> tuple[RegionalContextOption, ...]:
    return tuple(
        RegionalContextOption(
            region_spec_id=specification.region_spec_id,
            region_spec_version=specification.version,
            preferred_language=language,
        )
        for specification in sorted(
            snapshot.regional_specifications,
            key=lambda item: (item.region_spec_id, item.version),
        )
        for language in specification.supported_document_languages
    )


def _context_for_key(
    contexts: tuple[RegionalContextOption, ...], context_key: str
) -> RegionalContextOption:
    """Match the submitted IDs exactly against the currently approved contexts.

    If the active catalog changed after the form was loaded and the submitted
    context no longer exists, the request is rejected rather than silently
    mapped to a different region.
    """

    for context in contexts:
        if context.key == context_key:
            return context
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail="approved regional context is invalid",
    )


def _submission_from_request(request: Request, body: bytes) -> DraftSubmission:
    values = _form_values(request, body, "draft")
    try:
        return DraftSubmission.model_validate(values)
    except ValidationError as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="draft form is invalid",
        ) from error


def _review_submission_from_request(
    request: Request, body: bytes
) -> ReviewActionSubmission:
    values = _form_values(request, body, "review")
    try:
        return ReviewActionSubmission.model_validate(values)
    except ValidationError as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="review form is invalid",
        ) from error


def _form_values(request: Request, body: bytes, form_name: str) -> dict[str, str]:
    content_type = request.headers.get("content-type", "").split(";", 1)[0]
    if content_type != "application/x-www-form-urlencoded":
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"{form_name} form encoding is invalid",
        )
    try:
        values = parse_qs(
            body.decode("utf-8"), keep_blank_values=True, strict_parsing=True
        )
    except (UnicodeDecodeError, ValueError) as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"{form_name} form is invalid",
        ) from error
    if any(len(value) != 1 for value in values.values()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"{form_name} form is invalid",
        )
    return {key: value[0] for key, value in values.items()}


def _proposal_summaries(database_url: str) -> tuple[ProposalSummary, ...]:
    try:
        return list_proposal_summaries(database_url)
    except ProposalPersistenceError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="proposal records are unavailable",
        ) from error


def _proposal_audit_events(
    proposal_id: str, database_url: str
) -> tuple[ProposalAuditEvent, ...]:
    try:
        return list_proposal_audit_events(proposal_id, database_url)
    except ProposalPersistenceError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="proposal audit history is unavailable",
        ) from error


def _proposal_or_not_found(proposal_id: str, database_url: str) -> Proposal:
    try:
        proposal = load_proposal(proposal_id, database_url)
    except ProposalPersistenceError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="proposal is unavailable",
        ) from error
    if proposal is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return proposal


def _safe_artifact_path(
    docstore_directory: Path,
    proposal_id: str,
    artifact: str,
    recorded_path: str | None,
) -> Path:
    if _SAFE_PROPOSAL_ID.fullmatch(proposal_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    expected_path = (
        docstore_directory / proposal_id / f"proposal.{artifact}"
    ).resolve()
    if recorded_path is None or Path(recorded_path).resolve() != expected_path:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    if not expected_path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return expected_path
