"""Object types of `docs/api/schema.graphql` and how documents map onto them.

`DocumentNode` wraps one loaded `documents` row (without `source_text`, which no field
needs). What it nests comes from the request's DataLoaders (`context.Loaders`): stage
runs, findings and field states, users. So a page of documents costs one statement per
nested kind, whatever its size.

Findings and field states are turned into the API's shape by `review.findings.result_view`
(the one place shared with REST `POST /validate`, which reads the contract-1.2 evidence
`basis`/`start`/`end`/`rule` from the field-state row's `params`); this module only
converts its codes into the GraphQL enums. A stored code the contract does not know (a
bug, or a code from a newer backend) is logged and dropped, so one unexpected row never
fails a whole document.
"""

import dataclasses
import uuid
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Annotated, Any

import strawberry
from strawberry import Info

from digital_mailroom.api.graphql import enums
from digital_mailroom.api.graphql.context import GraphQLContext
from digital_mailroom.api.graphql.scalars import (
    JSON,
    Date,
    DateTime,
    Decimal,
    PaymentForm,
    VatRate,
)
from digital_mailroom.api.schemas import camel_path
from digital_mailroom.db.models import Document, StageRun, User, ValidationResult
from digital_mailroom.domain.document import DocType, FindingTarget
from digital_mailroom.domain.status import DocumentStatus, StageOutcome
from digital_mailroom.domain.types.customer_email import CustomerEmail
from digital_mailroom.domain.types.trainee_request import TraineeRequest
from digital_mailroom.log import get_logger
from digital_mailroom.review.actions import available_actions
from digital_mailroom.review.assignments import (
    assignee_scope,
    can_edit_assignment,
    review_pending,
    visible_assignee,
)
from digital_mailroom.review.data import corrected_fields
from digital_mailroom.review.findings import FieldStateView, FindingView, result_view

logger = get_logger(__name__)

type GraphQLInfo = Info[GraphQLContext, None]


def _unknown_code(kind: str, value: object, **context: object) -> None:
    logger.warning("graphql_unknown_code", code_family=kind, code=str(value), **context)


def _date(value: object) -> date:
    """A stored `YYYY-MM-DD` value as a date (document data is JSON)."""
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def _optional_date(value: object) -> date | None:
    return None if value is None else _date(value)


def _optional_str(value: object) -> str | None:
    return None if value is None else str(value)


# ------------------------------------------------------------------------------ users


@strawberry.type(name="User")
class UserNode:
    id: strawberry.ID
    email: str
    display_name: str
    role: enums.UserRole
    department: enums.Department | None

    @classmethod
    def build(
        cls, *, id: uuid.UUID, email: str, display_name: str, role: str, department: str | None
    ) -> "UserNode":
        return cls(
            id=strawberry.ID(str(id)),
            email=email,
            display_name=display_name,
            role=enums.UserRole(str(role)),
            department=enums.from_backend(enums.Department, department),
        )

    @classmethod
    def from_row(cls, user: User) -> "UserNode":
        return cls.build(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            role=user.role,
            department=user.department,
        )


# ---------------------------------------------------------------------------- invoice


@strawberry.type(name="Party")
class PartyNode:
    name: str
    nip: str
    address_line1: str
    address_line2: str | None
    country_code: str

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> "PartyNode":
        return cls(
            name=str(data["name"]),
            nip=str(data["nip"]),
            address_line1=str(data["address_line1"]),
            address_line2=_optional_str(data.get("address_line2")),
            country_code=str(data["country_code"]),
        )


@strawberry.type(name="InvoiceLine")
class InvoiceLineNode:
    position: int
    name: str
    unit: str | None
    quantity: Decimal | None
    unit_net_price: Decimal | None
    net_value: Decimal
    vat_rate: VatRate

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> "InvoiceLineNode":
        quantity = data.get("quantity")
        unit_net_price = data.get("unit_net_price")
        return cls(
            position=int(data["position"]),
            name=str(data["name"]),
            unit=_optional_str(data.get("unit")),
            quantity=Decimal(str(quantity)) if quantity is not None else None,
            unit_net_price=Decimal(str(unit_net_price)) if unit_net_price is not None else None,
            net_value=Decimal(str(data["net_value"])),
            vat_rate=VatRate(str(data["vat_rate"])),
        )


@strawberry.type(name="RateTotal")
class RateTotalNode:
    rate: VatRate
    net: Decimal
    vat: Decimal

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> "RateTotalNode":
        return cls(
            rate=VatRate(str(data["rate"])),
            net=Decimal(str(data["net"])),
            vat=Decimal(str(data["vat"])),
        )


@strawberry.type(name="Payment")
class PaymentNode:
    due_date: Date | None
    form: PaymentForm | None
    bank_account: str | None
    paid: bool
    payment_date: Date | None

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> "PaymentNode":
        due_date = _optional_date(data.get("due_date"))
        payment_date = _optional_date(data.get("payment_date"))
        form = data.get("form")
        return cls(
            due_date=Date(due_date) if due_date is not None else None,
            form=PaymentForm(str(form)) if form is not None else None,
            bank_account=_optional_str(data.get("bank_account")),
            paid=bool(data.get("paid", False)),
            payment_date=Date(payment_date) if payment_date is not None else None,
        )


@strawberry.type(name="Invoice")
class InvoiceNode:
    number: str
    issue_date: Date
    sale_date: Date
    place_of_issue: str | None
    currency: str
    seller: PartyNode
    buyer: PartyNode
    lines: list[InvoiceLineNode]
    rate_totals: list[RateTotalNode]
    total_net: Decimal
    total_vat: Decimal
    total_gross: Decimal
    payment: PaymentNode
    exemption_basis: str | None

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> "InvoiceNode":
        """The stored invoice JSON (snake_case keys, `Invoice.model_dump(mode="json")`)."""
        return cls(
            number=str(data["number"]),
            issue_date=Date(_date(data["issue_date"])),
            sale_date=Date(_date(data["sale_date"])),
            place_of_issue=_optional_str(data.get("place_of_issue")),
            currency=str(data["currency"]),
            seller=PartyNode.from_data(data["seller"]),
            buyer=PartyNode.from_data(data["buyer"]),
            lines=[InvoiceLineNode.from_data(line) for line in data.get("lines") or []],
            rate_totals=[RateTotalNode.from_data(row) for row in data.get("rate_totals") or []],
            total_net=Decimal(str(data["total_net"])),
            total_vat=Decimal(str(data["total_vat"])),
            total_gross=Decimal(str(data["total_gross"])),
            payment=PaymentNode.from_data(data.get("payment") or {}),
            exemption_basis=_optional_str(data.get("exemption_basis")),
        )


@strawberry.type(name="TraineeRequest")
class TraineeRequestNode:
    full_name: str
    trainee_number: str
    course_code: str
    request_kind: str
    justification: str | None
    request_date: Date | None

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> "TraineeRequestNode":
        record = TraineeRequest.model_validate(data)
        return cls(
            full_name=record.full_name,
            trainee_number=record.trainee_number,
            course_code=record.course_code,
            request_kind=record.request_kind,
            justification=record.justification,
            request_date=Date(record.request_date) if record.request_date is not None else None,
        )


@strawberry.type(name="CustomerEmail")
class CustomerEmailNode:
    sender: str
    subject: str | None
    category: str
    urgency: str
    summary: str

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> "CustomerEmailNode":
        record = CustomerEmail.model_validate(data)
        return cls(
            sender=record.sender,
            subject=record.subject,
            category=record.category,
            urgency=record.urgency,
            summary=record.summary,
        )


DocumentData = Annotated[
    InvoiceNode | TraineeRequestNode | CustomerEmailNode, strawberry.union("DocumentData")
]


@strawberry.type(name="DocumentSummary")
class DocumentSummaryNode:
    reference: str | None
    counterparty_name: str | None
    counterparty_nip: str | None
    total_gross: Decimal | None
    currency: str | None
    issue_date: Date | None

    @classmethod
    def from_invoice(cls, invoice: InvoiceNode) -> "DocumentSummaryNode":
        return cls(
            reference=invoice.number,
            counterparty_name=invoice.seller.name,
            counterparty_nip=invoice.seller.nip,
            total_gross=invoice.total_gross,
            currency=invoice.currency,
            issue_date=invoice.issue_date,
        )


# --------------------------------------------------------------- findings and states


@strawberry.type(name="Finding")
class FindingNode:
    code: enums.FindingCode
    kind: enums.FindingKind | None
    field: str | None
    passed: bool
    params: JSON
    stage: enums.Stage


@strawberry.type(name="FieldStateEntry")
class FieldStateEntryNode:
    path: str
    state: enums.FieldState
    basis: enums.FieldStateBasis | None
    start: int | None
    end: int | None
    rule: enums.FindingCode | None
    findings: list[FindingNode]


def finding_node(view: FindingView, document_id: uuid.UUID) -> FindingNode | None:
    code = enums.from_backend(enums.FindingCode, view.code)
    if code is None:
        _unknown_code("finding_code", view.code, document_id=str(document_id))
        return None
    kind = enums.from_backend(enums.FindingKind, view.kind)
    if kind is None and view.kind is not None:
        _unknown_code("finding_kind", view.kind, document_id=str(document_id))
    return FindingNode(
        code=code,
        kind=kind,
        field=view.field,
        passed=view.passed,
        params=JSON(view.params),
        stage=enums.Stage(view.stage.value),
    )


def field_state_node(view: FieldStateView, document_id: uuid.UUID) -> FieldStateEntryNode:
    """A field state with its evidence checked against the contract's table.

    `start`/`end` only with `source_text` and only as a valid pair; `rule` only with
    basis `rule`; an unknown basis or rule code is dropped (and logged).
    """
    state = enums.FieldState(view.state.value)
    basis = enums.from_backend(enums.FieldStateBasis, view.basis)
    if basis is None and view.basis is not None:
        _unknown_code("field_state_basis", view.basis, document_id=str(document_id))
    start, end = view.start, view.end
    if basis is not enums.FieldStateBasis.source_text or not (
        start is not None and end is not None and 0 <= start < end
    ):
        start = end = None
    rule = enums.from_backend(enums.FindingCode, view.rule)
    if rule is None and view.rule is not None:
        _unknown_code("field_state_rule", view.rule, document_id=str(document_id))
    if basis is not enums.FieldStateBasis.rule:
        rule = None
    findings = [node for item in view.findings if (node := finding_node(item, document_id))]
    return FieldStateEntryNode(
        path=view.path,
        state=state,
        basis=basis,
        start=start,
        end=end,
        rule=rule,
        findings=findings,
    )


@dataclasses.dataclass(frozen=True, slots=True)
class _TargetResults:
    """Findings and field states of one target (internal, not in the schema)."""

    findings: list[FindingNode]
    field_states: list[FieldStateEntryNode]


def _target_results(
    rows: Sequence[ValidationResult], target: FindingTarget, document_id: uuid.UUID
) -> _TargetResults:
    view = result_view((row, row.stage) for row in rows if row.target == target)
    return _TargetResults(
        findings=[node for item in view.findings if (node := finding_node(item, document_id))],
        field_states=[field_state_node(item, document_id) for item in view.field_states],
    )


# ------------------------------------------------------------------------ stage runs


def duration_ms(started_at: datetime, finished_at: datetime) -> int:
    """Milliseconds between the two instants as shown (both cut to milliseconds)."""

    def millis(moment: datetime) -> int:
        return int(moment.timestamp()) * 1000 + moment.microsecond // 1000

    return millis(finished_at) - millis(started_at)


@strawberry.type(name="StageRun")
class StageRunNode:
    id: strawberry.ID
    stage: enums.Stage
    attempt: int
    outcome: enums.StageOutcome
    started_at: DateTime
    finished_at: DateTime
    duration_ms: int
    error_code: enums.StageErrorCode | None
    error_message: str | None
    model: str | None
    correlation_id: strawberry.ID | None

    @classmethod
    def from_row(cls, run: StageRun, *, is_admin: bool) -> "StageRunNode":
        error_code = enums.from_backend(enums.StageErrorCode, run.error_code)
        if error_code is None and run.error_code is not None:
            _unknown_code("stage_error_code", run.error_code, document_id=str(run.document_id))
        return cls(
            id=strawberry.ID(str(run.id)),
            stage=enums.Stage(run.stage.value),
            attempt=run.attempt,
            outcome=enums.StageOutcome(run.outcome.value),
            started_at=DateTime(run.started_at),
            finished_at=DateTime(run.finished_at),
            duration_ms=duration_ms(run.started_at, run.finished_at),
            error_code=error_code,
            # English technical text: admins only (`docs/api/README.md`, "Roles").
            error_message=run.error_message if is_admin else None,
            model=run.model,
            correlation_id=(
                strawberry.ID(str(run.correlation_id)) if run.correlation_id is not None else None
            ),
        )


@strawberry.type(name="DocumentFailure")
class DocumentFailureNode:
    stage: enums.Stage
    error_code: enums.StageErrorCode
    at: DateTime
    attempts: int


def failure_node(document: Document, runs: Sequence[StageRun]) -> DocumentFailureNode | None:
    """The failure of a FAILED document: its failed stage and the run that failed it."""
    if document.status is not DocumentStatus.FAILED or document.failed_stage is None:
        return None
    failing = [
        run
        for run in runs
        if run.outcome is StageOutcome.FAILED and run.stage is document.failed_stage
    ]
    last = max(failing, key=lambda run: (run.finished_at, run.id)) if failing else None
    code_value = document.last_error_code or (last.error_code if last is not None else None)
    error_code = enums.from_backend(enums.StageErrorCode, code_value)
    if error_code is None:
        if code_value is not None:
            _unknown_code("stage_error_code", code_value, document_id=str(document.id))
        error_code = enums.StageErrorCode.unexpected_error
    return DocumentFailureNode(
        stage=enums.Stage(document.failed_stage.value),
        error_code=error_code,
        at=DateTime(last.finished_at if last is not None else document.updated_at),
        attempts=last.attempt if last is not None else 1,
    )


# ---------------------------------------------------------------------------- review


async def _resolve_reviewer(root: "ReviewNode", info: GraphQLInfo) -> UserNode | None:
    if root.reviewer_id is None:
        return None
    user = await info.context.loaders.users.load(root.reviewer_id)
    return UserNode.from_row(user) if user is not None else None


@strawberry.type(name="Review")
class ReviewNode:
    decision: enums.ReviewDecision
    # Declared here (not as a method) to keep the contract's field order.
    reviewer: UserNode | None = strawberry.field(resolver=_resolve_reviewer)
    reviewed_at: DateTime
    rejection_reason: enums.RejectionReason | None
    note: str | None
    corrected_fields: list[str]
    reviewer_id: strawberry.Private[uuid.UUID | None]


def review_node(document: Document) -> ReviewNode | None:
    if document.reviewed_at is None:
        return None
    # As the review actions write it: a rejection sets the reason, an approval does not.
    rejected = document.rejection_reason is not None
    reason = enums.from_backend(enums.RejectionReason, document.rejection_reason)
    if rejected and reason is None:
        _unknown_code("rejection_reason", document.rejection_reason, document_id=str(document.id))
        reason = enums.RejectionReason.other
    return ReviewNode(
        decision=enums.ReviewDecision.rejected if rejected else enums.ReviewDecision.approved,
        reviewed_at=DateTime(document.reviewed_at),
        rejection_reason=reason if rejected else None,
        note=document.review_note,
        corrected_fields=(
            []
            if rejected
            else [camel_path(path) for path in corrected_fields(document.extracted, document.final)]
        ),
        reviewer_id=document.reviewer_id,
    )


# -------------------------------------------------------------------------- document


@strawberry.type(name="DocumentFile")
class DocumentFileNode:
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    url: str
    download_url: str


@strawberry.type(name="DocumentPage")
class DocumentPageNode:
    number: int
    url: str


def file_url(document_id: uuid.UUID) -> str:
    return f"/api/documents/{document_id}/file"


@strawberry.type(name="ReviewAssignee")
class ReviewAssigneeNode:
    id: strawberry.ID
    display_name: str


@strawberry.type(name="ReviewAssignment")
class ReviewAssignmentNode:
    row: strawberry.Private[Document]

    async def _owner(self, info: GraphQLInfo) -> User | None:
        if self.row.review_assignee_id is None:
            return None
        user = await info.context.loaders.users.load(self.row.review_assignee_id)
        return visible_assignee(self.row, user)

    @strawberry.field
    def pending(self) -> bool:
        """The review is pending (`review.assignments.review_pending`)."""
        return review_pending(self.row)

    @strawberry.field
    async def assignee(self, info: GraphQLInfo) -> ReviewAssigneeNode | None:
        user = await self._owner(info)
        if user is None:
            return None
        return ReviewAssigneeNode(id=strawberry.ID(str(user.id)), display_name=user.display_name)

    @strawberry.field
    def due_on(self) -> Date | None:
        return Date(self.row.review_due_on) if self.row.review_due_on is not None else None

    @strawberry.field
    def overdue(self, info: GraphQLInfo) -> bool:
        return (
            review_pending(self.row)
            and self.row.review_due_on is not None
            and self.row.review_due_on < info.context.review_day
        )

    @strawberry.field
    async def assignee_options(self, info: GraphQLInfo) -> list[ReviewAssigneeNode] | None:
        actor = info.context.user
        owner = None if actor.is_admin else await self._owner(info)
        if not can_edit_assignment(self.row, actor, owner.id if owner is not None else None):
            return None
        if not actor.is_admin:
            return [
                ReviewAssigneeNode(id=strawberry.ID(str(actor.id)), display_name=actor.display_name)
            ]
        # Batched per department (or uploader): one statement for a whole page.
        users = await info.context.loaders.assignee_options.load(assignee_scope(self.row))
        return [
            ReviewAssigneeNode(id=strawberry.ID(str(user.id)), display_name=user.display_name)
            for user in users
        ]


@strawberry.type(name="Document")
class DocumentNode:
    row: strawberry.Private[Document]

    @strawberry.field
    def id(self) -> strawberry.ID:
        return strawberry.ID(str(self.row.id))

    @strawberry.field
    def version(self) -> int:
        return self.row.version

    @strawberry.field
    def assignment_version(self) -> int:
        return self.row.assignment_version

    @strawberry.field
    def status(self) -> enums.DocumentStatus:
        return enums.DocumentStatus(self.row.status.value)

    @strawberry.field
    def doc_type(self) -> enums.DocType | None:
        return enums.from_backend(enums.DocType, self.row.doc_type)

    @strawberry.field
    def department(self) -> enums.Department | None:
        return enums.from_backend(enums.Department, self.row.department)

    @strawberry.field
    def content_kind(self) -> enums.ContentKind | None:
        return enums.from_backend(enums.ContentKind, self.row.content_kind)

    @strawberry.field
    def file(self) -> DocumentFileNode:
        row = self.row
        url = file_url(row.id)
        return DocumentFileNode(
            filename=row.original_filename,
            content_type=row.content_type,
            size_bytes=row.size_bytes,
            sha256=row.sha256,
            url=url,
            download_url=f"{url}?download=1",
        )

    @strawberry.field
    def pages(self) -> list[DocumentPageNode]:
        count = self.row.page_count or 0
        return [
            DocumentPageNode(number=n, url=f"/api/documents/{self.row.id}/pages/{n}.png")
            for n in range(1, count + 1)
        ]

    @strawberry.field
    def received_at(self) -> DateTime:
        return DateTime(self.row.created_at)

    @strawberry.field
    def updated_at(self) -> DateTime:
        return DateTime(self.row.updated_at)

    @strawberry.field
    def reference_date(self) -> Date:
        return Date(self.row.reference_date)

    @strawberry.field
    def review_assignment(self) -> ReviewAssignmentNode | None:
        if review_pending(self.row) or self.row.review_assignee_id or self.row.review_due_on:
            return ReviewAssignmentNode(row=self.row)
        return None

    @strawberry.field
    async def uploaded_by(self, info: GraphQLInfo) -> UserNode | None:
        if self.row.uploaded_by is None:
            return None
        user = await info.context.loaders.users.load(self.row.uploaded_by)
        return UserNode.from_row(user) if user is not None else None

    def _data(self, data: Mapping[str, Any] | None) -> DocumentData | None:
        if data is None:
            return None
        match self.row.doc_type:
            case DocType.INVOICE:
                return InvoiceNode.from_data(data)
            case DocType.TRAINEE_REQUEST:
                return TraineeRequestNode.from_data(data)
            case DocType.CUSTOMER_EMAIL:
                return CustomerEmailNode.from_data(data)
            case _:
                return None

    @strawberry.field
    def summary(self) -> DocumentSummaryNode | None:
        data = self._data(self.row.final if self.row.final is not None else self.row.extracted)
        reference: str | None
        match data:
            case InvoiceNode():
                return DocumentSummaryNode.from_invoice(data)
            case TraineeRequestNode():
                reference, name, issued = data.trainee_number, data.full_name, data.request_date
            case CustomerEmailNode():
                reference, name, issued = data.subject, data.sender, None
            case None:
                return None
        return DocumentSummaryNode(
            reference=reference,
            counterparty_name=name,
            counterparty_nip=None,
            total_gross=None,
            currency=None,
            issue_date=issued,
        )

    @strawberry.field
    def extracted(self) -> DocumentData | None:
        return self._data(self.row.extracted)

    @strawberry.field
    def final(self) -> DocumentData | None:
        return self._data(self.row.final)

    async def _results(self, info: GraphQLInfo, target: FindingTarget) -> _TargetResults:
        rows = await info.context.loaders.validation_results.load(self.row.id)
        return _target_results(rows, target, self.row.id)

    @strawberry.field
    async def findings(self, info: GraphQLInfo) -> list[FindingNode]:
        return (await self._results(info, FindingTarget.EXTRACTED)).findings

    @strawberry.field
    async def field_states(self, info: GraphQLInfo) -> list[FieldStateEntryNode]:
        return (await self._results(info, FindingTarget.EXTRACTED)).field_states

    @strawberry.field
    async def final_findings(self, info: GraphQLInfo) -> list[FindingNode]:
        return (await self._results(info, FindingTarget.FINAL)).findings

    @strawberry.field
    async def final_field_states(self, info: GraphQLInfo) -> list[FieldStateEntryNode]:
        return (await self._results(info, FindingTarget.FINAL)).field_states

    @strawberry.field
    async def stage_runs(self, info: GraphQLInfo) -> list[StageRunNode]:
        runs = await info.context.loaders.stage_runs.load(self.row.id)
        is_admin = info.context.user.is_admin
        return [StageRunNode.from_row(run, is_admin=is_admin) for run in runs]

    @strawberry.field
    async def failure(self, info: GraphQLInfo) -> DocumentFailureNode | None:
        if self.row.status is not DocumentStatus.FAILED:
            return None
        runs = await info.context.loaders.stage_runs.load(self.row.id)
        return failure_node(self.row, runs)

    @strawberry.field
    def review(self) -> ReviewNode | None:
        return review_node(self.row)

    @strawberry.field
    async def available_actions(self, info: GraphQLInfo) -> list[enums.DocumentAction]:
        owner = None
        if self.row.review_assignee_id is not None:
            stored = await info.context.loaders.users.load(self.row.review_assignee_id)
            owner = visible_assignee(self.row, stored)
        actions = available_actions(
            self.row,
            info.context.user,
            now=info.context.now,
            assignee_id=owner.id if owner is not None else None,
        )
        return [enums.DocumentAction(action.value) for action in actions]


# ------------------------------------------------------------------------- connection


@strawberry.type(name="PageInfo")
class PageInfoNode:
    has_next_page: bool
    end_cursor: str | None


@strawberry.type(name="StatusCount")
class StatusCountNode:
    status: enums.DocumentStatus
    count: int
