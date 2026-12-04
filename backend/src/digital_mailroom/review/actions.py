"""The review actions: approve, validate, reject, retry, reclassify, and which are allowed.

Shared by REST (`api/rest/document_actions.py`) and GraphQL (`availableActions`). Each
action works in the caller's session and transaction and never commits; the caller
commits on success (a refused action raises a `review.errors.ReviewError` and has written
nothing). Every state change is written with a guarded `UPDATE ... WHERE status = ...
AND version = ...` that bumps `version`, together with its outbox rows (the
`document.status_changed` event, a stage message where processing resumes), so the change
and its messages commit or roll back as one.

Order of the checks, as the contract lists them: the document must exist and be in the
caller's scope (`document_not_found` otherwise, like a missing one), then the version the
person acted on (`document_version_conflict`), then the review assignment (a pending
review assigned to another reviewer: `review_assigned_elsewhere`), then the status, then
the type and data.

The review assignment (`assign_review`) is the exception to the version rule: it has its
own counter, `assignment_version`, and leaves `version` and `updated_at` alone, so an
assignment never invalidates a decision someone is about to send.

    async with session_factory() as session:
        outcome = await approve(session, user, document_id, expected_version=3)
        await session.commit()
"""

import dataclasses
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.api.auth import CurrentUser
from digital_mailroom.api.scope import can_see, scope_documents
from digital_mailroom.db.models import (
    Department,
    Document,
    Export,
    ExportStatus,
    User,
    ValidationResult,
    invoice_number,
    invoice_seller_nip,
)
from digital_mailroom.domain.document import DocType, FindingTarget
from digital_mailroom.domain.status import DocumentStatus, Stage, can_transition
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.export.schedule import enqueue_export_after_approval
from digital_mailroom.messaging.events import status_changed
from digital_mailroom.messaging.outbox import enqueue_event
from digital_mailroom.pipeline import actions as pipeline_actions
from digital_mailroom.pipeline.actions import PROCESSING_STATUSES
from digital_mailroom.pipeline.contracts import Finding
from digital_mailroom.pipeline.stages.classify import DEPARTMENTS
from digital_mailroom.review.assignments import (
    assigned_elsewhere,
    can_correct_export,
    can_edit_assignment,
    eligible_assignees,
    review_pending,
    visible_assignee,
)
from digital_mailroom.review.bank_history import invoice_account_warning
from digital_mailroom.review.codes import DocumentAction, RejectionReason, ReviewAction
from digital_mailroom.review.data import parse_invoice_input
from digital_mailroom.review.errors import (
    AssignmentForbidden,
    AssignmentVersionConflict,
    DocumentDataNotSupported,
    DocumentDataRequired,
    DocumentNotFound,
    DocumentNotReclassifiable,
    DocumentNotRejectable,
    DocumentNotRetryable,
    DocumentNotReviewable,
    DocumentNotStuck,
    DocumentTypeRequired,
    DocumentVersionConflict,
    InvalidReviewAssignee,
    NoteRequired,
    ReviewAssignedElsewhere,
)
from digital_mailroom.review.findings import ResultView, final_findings, result_view
from digital_mailroom.review.journal import assignee_value, record_review_change

# A document in a processing status unchanged for longer than this lost its stage
# message (e.g. a broker outage); an admin may queue its stage again.
STUCK_AFTER: Final = timedelta(minutes=15)
REJECTABLE_STATUSES: Final = frozenset({DocumentStatus.NEEDS_REVIEW, DocumentStatus.FAILED})


@dataclasses.dataclass(frozen=True, slots=True)
class ActionOutcome:
    """The document right after an action (REST `ActionResult`)."""

    document_id: uuid.UUID
    status: DocumentStatus
    version: int
    assignment_version: int
    department: Department | None
    resumed_stage: Stage | None  # the stage queued by retry or reclassify


def _utc_now() -> datetime:
    return datetime.now(UTC)


# ------------------------------------------------------------------- availability


def is_stuck(document: Document, *, now: datetime | None = None) -> bool:
    """A processing status (RECEIVED..EXTRACTED) unchanged for more than `STUCK_AFTER`."""
    moment = now or _utc_now()
    return document.status in PROCESSING_STATUSES and document.updated_at < moment - STUCK_AFTER


def available_actions(
    document: Document,
    user: CurrentUser,
    *,
    now: datetime | None = None,
    assignee_id: uuid.UUID | None = None,
) -> list[DocumentAction]:
    """What `user` may do with `document` now (GraphQL `Document.availableActions`).

    Exactly the calls the actions below accept (`docs/api/README.md`, "Roles and
    department scope"), in `DocumentAction` order; empty outside the user's scope and
    for a pending review assigned to someone else. `assignee_id` is the visible assignee
    (`review.assignments.visible_assignee`), None when unassigned.
    """
    if not can_see(document, user) or assigned_elsewhere(document, user, assignee_id):
        return []
    status = document.status
    actions: set[DocumentAction] = set()
    if status is DocumentStatus.NEEDS_REVIEW:
        actions |= {DocumentAction.REJECT, DocumentAction.RECLASSIFY}
        if document.doc_type is DocType.INVOICE:
            actions.add(DocumentAction.APPROVE_WITH_CORRECTIONS)
            if document.extracted is not None:
                actions.add(DocumentAction.APPROVE)
        elif document.doc_type is not None and document.doc_type is not DocType.UNKNOWN:
            actions.add(DocumentAction.APPROVE)
    elif status is DocumentStatus.FAILED:
        actions |= {DocumentAction.RETRY, DocumentAction.REJECT}
        if can_correct_export(document):
            actions.add(DocumentAction.APPROVE_WITH_CORRECTIONS)
    elif user.is_admin and is_stuck(document, now=now):
        actions.add(DocumentAction.RETRY)
    return [action for action in DocumentAction if action in actions]


# -------------------------------------------------------------------------- loading


def parse_document_id(value: uuid.UUID | str) -> uuid.UUID:
    """The id of a path parameter; a malformed one is `DocumentNotFound`."""
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(value)
    except ValueError:
        raise DocumentNotFound() from None


async def load_document(
    session: AsyncSession, user: CurrentUser, document_id: uuid.UUID | str, *, lock: bool = False
) -> Document:
    """The document if `user` may see it, else `DocumentNotFound` (also for a bad id).

    `lock=True` takes the row lock (`SELECT ... FOR UPDATE`) for the rest of the
    transaction, so the checks of an action hold until it commits.
    """
    statement = scope_documents(
        select(Document).where(Document.id == parse_document_id(document_id)), user
    ).execution_options(populate_existing=True)
    if lock:
        statement = statement.with_for_update()
    document = await session.scalar(statement)
    if document is None:
        raise DocumentNotFound()
    return document


def _check_version(document: Document, expected: int | None) -> None:
    if expected is not None and expected != document.version:
        raise DocumentVersionConflict(document.status, document.version)


async def _stored_assignee(session: AsyncSession, document: Document) -> User | None:
    if document.review_assignee_id is None:
        return None
    return await session.get(User, document.review_assignee_id)


async def _check_assignment(session: AsyncSession, document: Document, user: CurrentUser) -> None:
    """`ReviewAssignedElsewhere` when a pending review is another reviewer's."""
    if user.is_admin or document.review_assignee_id in (None, user.id):
        return
    owner = visible_assignee(document, await _stored_assignee(session, document))
    if assigned_elsewhere(document, user, owner.id if owner is not None else None):
        raise ReviewAssignedElsewhere()


def _check_reviewable(document: Document, *, correcting: bool = False) -> DocType:
    """The known document type when review or export correction is allowed."""
    if correcting and can_correct_export(document):
        return DocType.INVOICE
    if document.status is not DocumentStatus.NEEDS_REVIEW:
        raise DocumentNotReviewable(document.status)
    if document.doc_type is None or document.doc_type is DocType.UNKNOWN:
        raise DocumentTypeRequired()
    return document.doc_type


# ------------------------------------------------------------------ rule re-runs


async def invoice_duplicates(
    session: AsyncSession, invoice: Invoice, *, exclude: uuid.UUID
) -> Sequence[uuid.UUID]:
    """Other invoices (not REJECTED) with the same seller NIP and number, oldest first.

    The same lookup as the validate stage (`pipeline.runner.DatabaseLookups`), in the
    caller's transaction.
    """
    rows = await session.scalars(
        select(Document.id)
        .where(
            Document.id != exclude,
            Document.doc_type == DocType.INVOICE,
            Document.status != DocumentStatus.REJECTED,
            invoice_seller_nip() == invoice.seller.nip,
            invoice_number() == invoice.number,
        )
        .order_by(Document.created_at, Document.id)
    )
    return list(rows)


async def _rule_results(
    session: AsyncSession,
    document: Document,
    invoice: Invoice,
    *,
    additional_findings: Sequence[Finding] = (),
) -> list[Finding]:
    duplicates = await invoice_duplicates(session, invoice, exclude=document.id)
    rules, states = final_findings(
        invoice,
        reference_date=document.reference_date,
        duplicates=duplicates,
        additional_findings=additional_findings,
    )
    return [*rules, *states]


async def _corrected_rule_results(
    session: AsyncSession, document: Document, invoice: Invoice
) -> list[Finding]:
    """The rules of the validate stage on corrected data, the supplier-account check
    included: what `validate` shows and `approve` stores."""
    account = await invoice_account_warning(session, invoice, exclude=document.id)
    return await _rule_results(
        session, document, invoice, additional_findings=(account,) if account is not None else ()
    )


def _corrected_invoice(doc_type: DocType, data: Mapping[str, Any]) -> Invoice:
    if doc_type is not DocType.INVOICE:
        raise DocumentDataNotSupported()
    return parse_invoice_input(data)


# -------------------------------------------------------------------------- actions


async def assign_review(
    session: AsyncSession,
    user: CurrentUser,
    document_id: uuid.UUID | str,
    *,
    expected_assignment_version: int,
    assignee_id: uuid.UUID | None,
    due_on: date | None,
) -> ActionOutcome:
    """Change the pending review's assignee and due date under the document's row lock.

    Guarded by `assignment_version` (`AssignmentVersionConflict`), which it bumps; the
    document's `version` and `updated_at` stay. Sends `document.status_changed` with the
    unchanged status and writes a journal entry. The current assignee and due date sent
    again change nothing: no write, no event, no entry.
    """
    document = await load_document(session, user, document_id, lock=True)
    if expected_assignment_version != document.assignment_version:
        raise AssignmentVersionConflict(document.assignment_version)
    if not review_pending(document):
        raise DocumentNotReviewable(document.status)
    stored_owner = await _stored_assignee(session, document)
    owner = visible_assignee(document, stored_owner)
    owner_id = owner.id if owner is not None else None
    if not can_edit_assignment(document, user, owner_id) or (
        not user.is_admin and owner_id is None and assignee_id is None
    ):
        raise AssignmentForbidden()
    if not user.is_admin and assignee_id not in (None, user.id):
        raise InvalidReviewAssignee()
    assignee = owner if assignee_id is not None else None
    if assignee_id is not None and assignee_id != owner_id:
        assignee = await session.scalar(
            eligible_assignees(document, user)
            .where(User.id == assignee_id)
            .with_for_update(read=True)
        )
        if assignee is None:
            raise InvalidReviewAssignee()
    if assignee_id == document.review_assignee_id and due_on == document.review_due_on:
        return _outcome(document, document.status, _written(document))
    row = (
        await session.execute(
            update(Document)
            .where(
                Document.id == document.id,
                Document.assignment_version == document.assignment_version,
            )
            .values(
                review_assignee_id=assignee_id,
                review_due_on=due_on,
                assignment_version=Document.assignment_version + 1,
                updated_at=Document.updated_at,  # not a change of the document itself
            )
            .returning(*_RETURNED)
            .execution_options(synchronize_session=False)
        )
    ).one_or_none()
    if row is None:  # pragma: no cover (the row lock rules it out)
        raise AssignmentVersionConflict(document.assignment_version)
    written = _Written(
        version=row.version,
        department=row.department,
        uploaded_by=row.uploaded_by,
        assignment_version=row.assignment_version,
    )
    await record_review_change(
        session,
        document,
        user,
        written.version,
        ReviewAction.ASSIGN,
        before={"assignee": assignee_value(stored_owner), "due_on": document.review_due_on},
        after={"assignee": assignee_value(assignee), "due_on": due_on},
    )
    return await _announce(session, document, document.status, written)


async def validate(
    session: AsyncSession,
    user: CurrentUser,
    document_id: uuid.UUID | str,
    data: Mapping[str, Any],
) -> ResultView:
    """The findings and field states the rules give for corrected `data`; writes nothing."""
    document = await load_document(session, user, document_id)
    doc_type = _check_reviewable(document, correcting=True)
    invoice = _corrected_invoice(doc_type, data)
    findings = await _corrected_rule_results(session, document, invoice)
    return result_view((finding, Stage.VALIDATE) for finding in findings)


async def approve(
    session: AsyncSession,
    user: CurrentUser,
    document_id: uuid.UUID | str,
    *,
    expected_version: int | None = None,
    data: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> ActionOutcome:
    """Approve a document in review, or correct and resubmit a refused invoice.

    Without `data`: an invoice keeps its extracted data (`final` = `extracted`;
    `DocumentDataRequired` when nothing was extracted), another known type is approved
    with `final` = None. With `data` (invoices only): it becomes `final` and the
    validate-stage rules re-run on it (with the supplier-account check, exactly what
    `validate` shows) are stored as findings with target `final` (replacing earlier
    ones). Failed findings never block the approval. A corrected invoice whose export
    was refused goes back to `export`; its `exports` row starts over as `pending`.
    """
    moment = now or _utc_now()
    document = await load_document(session, user, document_id, lock=True)
    _check_version(document, expected_version)
    await _check_assignment(session, document, user)
    doc_type = _check_reviewable(document, correcting=data is not None)

    final: dict[str, Any] | None
    final_rows: list[Finding] | None = None
    if data is not None:
        invoice = _corrected_invoice(doc_type, data)
        final = invoice.model_dump(mode="json")
        final_rows = await _corrected_rule_results(session, document, invoice)
    elif doc_type is DocType.INVOICE:
        if document.extracted is None:
            raise DocumentDataRequired()
        final = dict(document.extracted)
    else:
        final = None

    status = DocumentStatus.APPROVED
    if not can_transition(document.status, status):  # pragma: no cover (status checked)
        raise DocumentNotReviewable(document.status)
    row = await _guarded_update(
        session,
        document,
        status=status,
        failed_stage=None,
        final=final,
        reviewer_id=user.id,
        reviewed_at=moment,
        rejection_reason=None,
        review_note=None,
    )
    await session.execute(
        delete(ValidationResult).where(
            ValidationResult.document_id == document.id,
            ValidationResult.target == FindingTarget.FINAL,
        )
    )
    if final_rows:
        session.add_all(
            ValidationResult(
                document_id=document.id,
                target=FindingTarget.FINAL,
                stage=Stage.VALIDATE,
                code=finding.code,
                kind=finding.kind,
                field=finding.field,
                passed=finding.passed,
                params=dict(finding.params),
                field_state=finding.field_state,
            )
            for finding in final_rows
        )
        await session.flush()
    if document.status is DocumentStatus.FAILED:
        # The refused export (and its error) belongs to the data before the correction.
        await session.execute(
            update(Export)
            .where(Export.document_id == document.id, Export.status != ExportStatus.DELIVERED)
            .values(
                status=ExportStatus.PENDING,
                http_status=None,
                last_error_code=None,
                last_error=None,
                updated_at=func.now(),
            )
        )
    await enqueue_export_after_approval(
        session, document_id=document.id, doc_type=doc_type, version=row.version
    )
    await record_review_change(
        session,
        document,
        user,
        row.version,
        ReviewAction.APPROVE,
        before={
            "status": document.status,
            "invoice": (document.final or document.extracted)
            if doc_type is DocType.INVOICE
            else None,
        },
        after={"status": status, "invoice": final},
    )
    return await _announce(session, document, status, row)


async def reject(
    session: AsyncSession,
    user: CurrentUser,
    document_id: uuid.UUID | str,
    *,
    reason: RejectionReason,
    note: str | None = None,
    expected_version: int | None = None,
    now: datetime | None = None,
) -> ActionOutcome:
    """NEEDS_REVIEW or FAILED -> REJECTED, with a reason code and an optional note.

    The note's whitespace is collapsed and a blank note is none; reason `other` needs
    one (`NoteRequired`).
    """
    cleaned = " ".join(note.split()) if note is not None else ""
    if reason is RejectionReason.OTHER and not cleaned:
        raise NoteRequired()
    moment = now or _utc_now()
    document = await load_document(session, user, document_id, lock=True)
    _check_version(document, expected_version)
    await _check_assignment(session, document, user)
    status = DocumentStatus.REJECTED
    if document.status not in REJECTABLE_STATUSES or not can_transition(document.status, status):
        raise DocumentNotRejectable(document.status)
    row = await _guarded_update(
        session,
        document,
        status=status,
        failed_stage=None,
        reviewer_id=user.id,
        reviewed_at=moment,
        rejection_reason=reason.value,
        review_note=cleaned or None,
    )
    await record_review_change(
        session,
        document,
        user,
        row.version,
        ReviewAction.REJECT,
        before={
            "status": document.status,
            "reason": document.rejection_reason,
            "note": document.review_note,
        },
        after={"status": status, "reason": reason.value, "note": cleaned or None},
    )
    return await _announce(session, document, status, row)


async def retry(
    session: AsyncSession,
    user: CurrentUser,
    document_id: uuid.UUID | str,
    *,
    expected_version: int | None = None,
    now: datetime | None = None,
) -> ActionOutcome:
    """Resume a FAILED document from its failed stage, or (admins) a stuck one.

    FAILED: `pipeline.actions.retry_document`. A processing status: only an admin, and
    only when it is stuck (`STUCK_AFTER`), `pipeline.actions.requeue_stuck_document`;
    otherwise `DocumentNotStuck`. Any other status: `DocumentNotRetryable`.
    """
    moment = now or _utc_now()
    document = await load_document(session, user, document_id, lock=True)
    _check_version(document, expected_version)
    await _check_assignment(session, document, user)
    try:
        if document.status is DocumentStatus.FAILED:
            resumed = await pipeline_actions.retry_document(
                session, document.id, expected_version=document.version
            )
        elif document.status in PROCESSING_STATUSES:
            if not user.is_admin or not is_stuck(document, now=moment):
                raise DocumentNotStuck(document.status)
            resumed = await pipeline_actions.requeue_stuck_document(
                session,
                document.id,
                stuck_before=moment - STUCK_AFTER,
                expected_version=document.version,
            )
        else:
            raise DocumentNotRetryable(document.status)
    except pipeline_actions.DocumentNotStuckError:
        raise DocumentNotStuck(document.status) from None
    except pipeline_actions.DocumentNotRetryableError:
        raise DocumentNotRetryable(document.status) from None
    await record_review_change(
        session,
        document,
        user,
        resumed.version,
        ReviewAction.RETRY,
        before={"status": document.status},
        after={"status": resumed.status, "stage": resumed.stage},
    )
    return _resumed_outcome(resumed)


async def reclassify(
    session: AsyncSession,
    user: CurrentUser,
    document_id: uuid.UUID | str,
    *,
    doc_type: DocType,
    expected_version: int | None = None,
) -> ActionOutcome:
    """Set the type a person chose (NEEDS_REVIEW -> CLASSIFIED) and resume at `extract`.

    The department follows from the type; the extracted and approved data and every
    finding from classification on are cleared (`pipeline.actions.reclassify_document`).
    A move to another department clears the review assignee and the due date too.
    """
    if doc_type is DocType.UNKNOWN:
        raise ValueError("a document cannot be reclassified as unknown")
    document = await load_document(session, user, document_id, lock=True)
    _check_version(document, expected_version)
    await _check_assignment(session, document, user)
    if document.status is not DocumentStatus.NEEDS_REVIEW:
        raise DocumentNotReclassifiable(document.status)
    try:
        resumed = await pipeline_actions.reclassify_document(
            session,
            document.id,
            doc_type,
            DEPARTMENTS[doc_type],
            expected_version=document.version,
        )
    except pipeline_actions.DocumentNotReclassifiableError:
        raise DocumentNotReclassifiable(document.status) from None
    before: dict[str, object] = {
        "status": document.status,
        "doc_type": document.doc_type,
        "department": document.department,
    }
    if document.department != resumed.department:  # the move cleared the assignment
        before["assignee"] = assignee_value(await _stored_assignee(session, document))
        before["due_on"] = document.review_due_on
    await record_review_change(
        session,
        document,
        user,
        resumed.version,
        ReviewAction.RECLASSIFY,
        before=before,
        after={"status": resumed.status, "doc_type": doc_type, "department": resumed.department},
    )
    return _resumed_outcome(resumed)


# -------------------------------------------------------------------------- writing


@dataclasses.dataclass(frozen=True, slots=True)
class _Written:
    version: int
    department: Department | None
    uploaded_by: uuid.UUID | None
    assignment_version: int


# What every guarded update returns (the outcome and the event need all of it).
_RETURNED = (
    Document.version,
    Document.department,
    Document.uploaded_by,
    Document.assignment_version,
)


def _written(document: Document) -> _Written:
    """The document as it is (an action that wrote nothing)."""
    return _Written(
        version=document.version,
        department=document.department,
        uploaded_by=document.uploaded_by,
        assignment_version=document.assignment_version,
    )


async def _guarded_update(session: AsyncSession, document: Document, **values: Any) -> _Written:
    """`UPDATE ... WHERE status = <seen> AND version = <seen>`, version + 1.

    The row is locked (`load_document(lock=True)`), so it always matches; a miss would
    mean the lock was not taken, reported as a version conflict.
    """
    row = (
        await session.execute(
            update(Document)
            .where(
                Document.id == document.id,
                Document.status == document.status,
                Document.version == document.version,
            )
            .values(**values, version=Document.version + 1)
            .returning(*_RETURNED)
            .execution_options(synchronize_session=False)
        )
    ).one_or_none()
    if row is None:  # pragma: no cover (the row lock rules it out)
        raise DocumentVersionConflict(document.status, document.version)
    return _Written(
        version=row.version,
        department=row.department,
        uploaded_by=row.uploaded_by,
        assignment_version=row.assignment_version,
    )


def _outcome(document: Document, status: DocumentStatus, row: _Written) -> ActionOutcome:
    return ActionOutcome(
        document_id=document.id,
        status=status,
        version=row.version,
        assignment_version=row.assignment_version,
        department=row.department,
        resumed_stage=None,
    )


def _resumed_outcome(resumed: pipeline_actions.ProcessingResumed) -> ActionOutcome:
    return ActionOutcome(
        document_id=resumed.document_id,
        status=resumed.status,
        version=resumed.version,
        assignment_version=resumed.assignment_version,
        department=resumed.department,
        resumed_stage=resumed.stage,
    )


async def _announce(
    session: AsyncSession, document: Document, status: DocumentStatus, row: _Written
) -> ActionOutcome:
    """Queue the status event for the new version (or the new assignment version)."""
    await enqueue_event(
        session,
        status_changed(
            document.id,
            status=status,
            version=row.version,
            department=row.department,
            previous_department=document.department,
            uploaded_by=row.uploaded_by,
            assignment_version=row.assignment_version,
        ),
    )
    return _outcome(document, status, row)
