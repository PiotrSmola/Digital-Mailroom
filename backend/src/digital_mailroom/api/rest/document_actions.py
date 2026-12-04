"""The review actions on one document: approve, validate, reject, retry, reclassify.

`docs/api/openapi.yaml` (`approveDocument`, `validateDocumentData`, `rejectDocument`,
`retryDocument`, `reclassifyDocument`). The logic lives in `review.actions` (shared with
GraphQL); this module parses the bodies, commits, and turns a refused action
(`review.errors.ReviewError`) into the contract's error. The Origin check of these POSTs
runs centrally (`api/origin.py`).
"""

from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Body, status
from pydantic import Field, field_validator

from digital_mailroom.api.deps import CurrentUserDep, SessionDep
from digital_mailroom.api.errors import ApiError, field_errors
from digital_mailroom.api.rest.document_files import DocumentIdParam
from digital_mailroom.api.schemas import CamelModel
from digital_mailroom.db.models import Department
from digital_mailroom.domain.document import DocType, FieldState
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.review import actions
from digital_mailroom.review.codes import RejectionReason
from digital_mailroom.review.errors import InvalidDocumentData, ReviewError
from digital_mailroom.review.findings import FieldStateView, FindingView, ResultView

router = APIRouter(tags=["documents"])

ExpectedVersion = Annotated[
    int | None,
    Field(
        ge=1,
        description="The `Document.version` the user acted on; `409 "
        "document_version_conflict` if it changed. Integrations may omit it.",
    ),
]
NOTE_MAX_LENGTH = 2000


# --------------------------------------------------------------------------- bodies


class ApproveRequest(CamelModel):
    version: ExpectedVersion = None
    # The whole corrected invoice (`InvoiceInput`, camelCase). Checked by the invoice
    # model after the status checks, so its problems are `invalid_document_data`.
    data: dict[str, Any] | None = None


class ValidateRequest(CamelModel):
    data: dict[str, Any]


class RejectRequest(CamelModel):
    version: ExpectedVersion = None
    reason: RejectionReason
    note: Annotated[str | None, Field(max_length=NOTE_MAX_LENGTH)] = None


class RetryRequest(CamelModel):
    version: ExpectedVersion = None


# A type a person can choose (`KnownDocType`): `unknown` cannot be chosen.
KnownDocType = Literal[DocType.INVOICE, DocType.TRAINEE_REQUEST, DocType.CUSTOMER_EMAIL]


class ReclassifyRequest(CamelModel):
    version: ExpectedVersion = None
    doc_type: KnownDocType


class ReviewAssignmentRequest(CamelModel):
    # `Document.assignmentVersion` the user saw; the document's `version` plays no part.
    assignment_version: Annotated[int, Field(ge=1, strict=True)]
    assignee_id: UUID | None
    due_on: date | None

    @field_validator("due_on", mode="before")
    @classmethod
    def calendar_day(cls, value: object) -> date | None:
        if value is None:
            return None
        if isinstance(value, str):
            day = date.fromisoformat(value)
            if day.isoformat() == value:
                return day
        raise ValueError("a date in YYYY-MM-DD format is required")


class ActionResult(CamelModel):
    id: str
    status: DocumentStatus
    version: int
    assignment_version: int
    department: Department | None
    resumed_stage: Stage | None


class RuleFinding(CamelModel):
    code: str
    kind: str | None
    field: str | None
    passed: bool
    params: dict[str, Any]
    stage: Stage


class RuleFieldState(CamelModel):
    path: str
    state: FieldState
    basis: str | None = None
    start: int | None = None
    end: int | None = None
    rule: str | None = None
    findings: list[RuleFinding]


class ValidationResult(CamelModel):
    findings: list[RuleFinding]
    field_states: list[RuleFieldState]


# ------------------------------------------------------------------------- helpers


def _api_error(error: ReviewError) -> ApiError:
    if isinstance(error, InvalidDocumentData):
        return ApiError(error.http_status, error.code, errors=field_errors(error.errors))
    return ApiError(error.http_status, error.code, **error.details)


def _result(outcome: actions.ActionOutcome) -> ActionResult:
    return ActionResult(
        id=str(outcome.document_id),
        status=outcome.status,
        version=outcome.version,
        assignment_version=outcome.assignment_version,
        department=outcome.department,
        resumed_stage=outcome.resumed_stage,
    )


def _finding(view: FindingView) -> RuleFinding:
    return RuleFinding(
        code=view.code,
        kind=view.kind,
        field=view.field,
        passed=view.passed,
        params=view.params,
        stage=view.stage,
    )


def _field_state(view: FieldStateView) -> RuleFieldState:
    return RuleFieldState(
        path=view.path,
        state=view.state,
        basis=view.basis,
        start=view.start,
        end=view.end,
        rule=view.rule,
        findings=[_finding(finding) for finding in view.findings],
    )


def _validation_result(view: ResultView) -> ValidationResult:
    return ValidationResult(
        findings=[_finding(finding) for finding in view.findings],
        field_states=[_field_state(state) for state in view.field_states],
    )


_DOCUMENT_ERRORS: dict[int | str, dict[str, Any]] = {
    status.HTTP_401_UNAUTHORIZED: {"description": "`not_authenticated`."},
    status.HTTP_403_FORBIDDEN: {"description": "`origin_not_allowed`."},
    status.HTTP_404_NOT_FOUND: {"description": "`document_not_found`."},
}
# The decisions a pending review's assignment gates (`review.assignments.assigned_elsewhere`).
_DECISION_ERRORS: dict[int | str, dict[str, Any]] = {
    **_DOCUMENT_ERRORS,
    status.HTTP_403_FORBIDDEN: {
        "description": "`review_assigned_elsewhere` or `origin_not_allowed`."
    },
}


# ------------------------------------------------------------------------ endpoints


@router.post(
    "/{id}/assignment",
    response_model=ActionResult,
    summary="Assign a pending review and set its due date",
    responses={
        **_DOCUMENT_ERRORS,
        status.HTTP_403_FORBIDDEN: {"description": "`forbidden` or `origin_not_allowed`."},
        status.HTTP_409_CONFLICT: {
            "description": "`document_not_reviewable` or `assignment_version_conflict`."
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "`invalid_request` or `invalid_review_assignee`."
        },
    },
)
async def assign_document_review(
    document_id: DocumentIdParam,
    user: CurrentUserDep,
    session: SessionDep,
    body: ReviewAssignmentRequest,
) -> ActionResult:
    try:
        outcome = await actions.assign_review(
            session,
            user,
            document_id,
            expected_assignment_version=body.assignment_version,
            assignee_id=body.assignee_id,
            due_on=body.due_on,
        )
    except ReviewError as error:
        raise _api_error(error) from None
    await session.commit()
    return _result(outcome)


@router.post(
    "/{id}/approve",
    response_model=ActionResult,
    summary="Approve a document in NEEDS_REVIEW",
    responses={
        **_DECISION_ERRORS,
        status.HTTP_409_CONFLICT: {
            "description": "`document_not_reviewable`, `document_type_required` or "
            "`document_version_conflict`."
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "`invalid_request`, `invalid_document_data`, "
            "`document_data_required` or `document_data_not_supported`."
        },
    },
)
async def approve_document(
    document_id: DocumentIdParam,
    user: CurrentUserDep,
    session: SessionDep,
    body: Annotated[ApproveRequest | None, Body()] = None,
) -> ActionResult:
    """`NEEDS_REVIEW -> APPROVED`, as extracted or with the whole corrected invoice in
    `data` (the rules are re-run on it and stored as `finalFindings`)."""
    request = body or ApproveRequest()
    try:
        outcome = await actions.approve(
            session, user, document_id, expected_version=request.version, data=request.data
        )
    except ReviewError as error:
        raise _api_error(error) from None
    await session.commit()
    return _result(outcome)


@router.post(
    "/{id}/validate",
    response_model=ValidationResult,
    summary="Check corrected invoice data without saving it",
    responses={
        **_DOCUMENT_ERRORS,
        status.HTTP_409_CONFLICT: {
            "description": "`document_not_reviewable` or `document_type_required`."
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "`invalid_request`, `invalid_document_data` or "
            "`document_data_not_supported`."
        },
    },
)
async def validate_document_data(
    document_id: DocumentIdParam, body: ValidateRequest, user: CurrentUserDep, session: SessionDep
) -> ValidationResult:
    """The findings and field states the rules give for `data`; nothing is changed."""
    try:
        view = await actions.validate(session, user, document_id, body.data)
    except ReviewError as error:
        raise _api_error(error) from None
    finally:
        await session.rollback()  # read only: end the transaction at once
    return _validation_result(view)


@router.post(
    "/{id}/reject",
    response_model=ActionResult,
    summary="Reject a document",
    responses={
        **_DECISION_ERRORS,
        status.HTTP_409_CONFLICT: {
            "description": "`document_not_rejectable` or `document_version_conflict`."
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "`invalid_request` or `note_required`."
        },
    },
)
async def reject_document(
    document_id: DocumentIdParam, body: RejectRequest, user: CurrentUserDep, session: SessionDep
) -> ActionResult:
    """`NEEDS_REVIEW -> REJECTED` or `FAILED -> REJECTED` with a reason (and a note,
    required for `other`)."""
    try:
        outcome = await actions.reject(
            session,
            user,
            document_id,
            reason=body.reason,
            note=body.note,
            expected_version=body.version,
        )
    except ReviewError as error:
        raise _api_error(error) from None
    await session.commit()
    return _result(outcome)


@router.post(
    "/{id}/retry",
    response_model=ActionResult,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry a FAILED or stuck document",
    responses={
        **_DECISION_ERRORS,
        status.HTTP_409_CONFLICT: {
            "description": "`document_not_retryable`, `document_not_stuck` or "
            "`document_version_conflict`."
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"description": "`invalid_request`."},
    },
)
async def retry_document(
    document_id: DocumentIdParam,
    user: CurrentUserDep,
    session: SessionDep,
    body: Annotated[RetryRequest | None, Body()] = None,
) -> ActionResult:
    """Resume a FAILED document from its failed stage, or (admins) queue again the stage
    of a document stuck in a processing status for more than 15 minutes."""
    request = body or RetryRequest()
    try:
        outcome = await actions.retry(session, user, document_id, expected_version=request.version)
    except ReviewError as error:
        raise _api_error(error) from None
    await session.commit()
    return _result(outcome)


@router.post(
    "/{id}/reclassify",
    response_model=ActionResult,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Pick the type of a document in NEEDS_REVIEW",
    responses={
        **_DECISION_ERRORS,
        status.HTTP_409_CONFLICT: {
            "description": "`document_not_reclassifiable` or `document_version_conflict`."
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"description": "`invalid_request`."},
    },
)
async def reclassify_document(
    document_id: DocumentIdParam, body: ReclassifyRequest, user: CurrentUserDep, session: SessionDep
) -> ActionResult:
    """Set the type a person chose; extraction runs again (`resumedStage: extract`)."""
    try:
        outcome = await actions.reclassify(
            session, user, document_id, doc_type=body.doc_type, expected_version=body.version
        )
    except ReviewError as error:
        raise _api_error(error) from None
    await session.commit()
    return _result(outcome)
