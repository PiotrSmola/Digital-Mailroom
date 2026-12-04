"""SQLAlchemy ORM models.

Enumerations are stored as English codes in VARCHAR columns guarded by CHECK constraints
rather than native PostgreSQL enums, so adding a value later is a plain migration.
"""

import enum
import uuid
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    func,
    literal_column,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, column_property, mapped_column
from sqlalchemy.sql.elements import ColumnElement

from digital_mailroom.domain.document import ContentKind, DocType, FieldState, FindingTarget
from digital_mailroom.domain.status import DocumentStatus, Stage, StageOutcome

# Deterministic constraint names, so Alembic migrations stay reproducible.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class UserRole(enum.StrEnum):
    ADMIN = "admin"
    REVIEWER = "reviewer"


class Department(enum.StrEnum):
    ACCOUNTING = "accounting"
    TRAINEE_OFFICE = "trainee_office"
    CUSTOMER_SERVICE = "customer_service"


def _enum_values(enum_class: type[enum.StrEnum]) -> list[str]:
    return [member.value for member in enum_class]


def _code_enum(enum_class: type[enum.StrEnum], name: str) -> Enum:
    """A StrEnum stored as its values in VARCHAR(32) with a CHECK constraint."""
    return Enum(
        enum_class,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=32,
        values_callable=_enum_values,
        validate_strings=True,
    )


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "role <> 'reviewer' OR department IS NOT NULL",
            name="reviewer_has_department",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[UserRole] = mapped_column(
        Enum(
            UserRole,
            name="user_role",
            native_enum=False,
            create_constraint=True,
            length=32,
            values_callable=_enum_values,
            validate_strings=True,
        )
    )
    department: Mapped[Department | None] = mapped_column(
        Enum(
            Department,
            name="department",
            native_enum=False,
            create_constraint=True,
            length=32,
            values_callable=_enum_values,
            validate_strings=True,
        )
    )
    display_name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return f"User(id={self.id!s}, email={self.email!r}, role={self.role.value!r})"


# Length limits shared by the pipeline tables.
SHA256_HEX_LENGTH = 64
CODE_LENGTH = 64  # error, rule and review codes (snake_case English)


# The data a document's invoice rules look at: as approved, else as extracted.
_INVOICE_DATA = "coalesce(final, extracted)"
# Indexes on expressions: Alembic cannot compare them with the database, so
# `alembic/env.py` leaves them out of autogenerate; the migrations create them by hand.
EXPRESSION_INDEXES: frozenset[str] = frozenset({"ix_documents_invoice_duplicate_key"})


def invoice_seller_nip() -> ColumnElement[str]:
    """`coalesce(final, extracted) -> 'seller' ->> 'nip'`, as the duplicate index has it.

    Literal keys (not bound parameters), so every plan of the query, generic ones
    included, can use `ix_documents_invoice_duplicate_key`.
    """
    return literal_column(f"({_INVOICE_DATA} -> 'seller' ->> 'nip')", String)


def invoice_number() -> ColumnElement[str]:
    """`coalesce(final, extracted) ->> 'number'`, as the duplicate index has it."""
    return literal_column(f"({_INVOICE_DATA} ->> 'number')", String)


class Document(Base):
    """One received file and everything the pipeline learned about it.

    The status is the source of truth for where the document is. Every change is checked
    with `domain.status.can_transition` and written with a guarded
    `UPDATE ... WHERE id = :id AND status = :expected AND version = :seen` that also
    increments `version`; zero updated rows means someone else got there first.
    """

    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint("size_bytes >= 0", name="size_not_negative"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("assignment_version >= 1", name="assignment_version_positive"),
        CheckConstraint("page_count >= 0", name="page_count_not_negative"),
        CheckConstraint(
            "(status = 'FAILED') = (failed_stage IS NOT NULL)",
            name="failed_stage_iff_failed",
        ),
        # Panel lists: by status or department, newest first.
        Index("ix_documents_status_created_at", "status", "created_at"),
        Index("ix_documents_department_created_at", "department", "created_at"),
        # A reviewer's inbox: their department, filtered by status, newest first.
        Index("ix_documents_department_status_created_at", "department", "status", "created_at"),
        Index("ix_documents_created_at", "created_at"),
        Index("ix_documents_review_assignee_id", "review_assignee_id"),
        Index("ix_documents_review_due_on", "review_due_on"),
        # A reviewer's own uploads that have no department yet (`api/scope.py`).
        Index(
            "ix_documents_uploaded_by_no_department",
            "uploaded_by",
            postgresql_where=text("department IS NULL"),
        ),
        # The `duplicate` rule's lookup (`pipeline/runner.py`, `invoice_duplicates`): the
        # same expressions as `invoice_seller_nip()` and `invoice_number()`.
        Index(
            "ix_documents_invoice_duplicate_key",
            text(f"({_INVOICE_DATA} -> 'seller' ->> 'nip')"),
            text(f"({_INVOICE_DATA} ->> 'number')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    # Lower-case hex digest of the file; a second upload of the same bytes is a 409.
    sha256: Mapped[str] = mapped_column(String(SHA256_HEX_LENGTH), unique=True)
    original_filename: Mapped[str] = mapped_column(String(255))
    # POSIX path relative to DATA_DIR, e.g. `documents/ab/ab12...ef.pdf`.
    stored_path: Mapped[str] = mapped_column(String(512))
    content_type: Mapped[str] = mapped_column(String(255))
    size_bytes: Mapped[int] = mapped_column(BigInteger)

    content_kind: Mapped[ContentKind | None] = mapped_column(
        _code_enum(ContentKind, "content_kind")
    )
    doc_type: Mapped[DocType | None] = mapped_column(_code_enum(DocType, "doc_type"))
    department: Mapped[Department | None] = mapped_column(_code_enum(Department, "department"))

    status: Mapped[DocumentStatus] = mapped_column(
        _code_enum(DocumentStatus, "status"),
        default=DocumentStatus.RECEIVED,
        server_default=DocumentStatus.RECEIVED.value,
    )
    # Set exactly when the status is FAILED: the stage that "retry" resumes from.
    failed_stage: Mapped[Stage | None] = mapped_column(_code_enum(Stage, "failed_stage"))
    # Code and English (log-level) message of the last stage error. Kept after a
    # successful retry for the history, overwritten by the next error.
    last_error_code: Mapped[str | None] = mapped_column(String(CODE_LENGTH))
    last_error: Mapped[str | None] = mapped_column(Text)

    # What the document says as text: the PDF text layer, the e-mail body or OCR output.
    source_text: Mapped[str | None] = mapped_column(Text)
    # What extraction produced (JSON of the type's schema, e.g. `Invoice`), and the data
    # as approved (automatically, or by a person with corrections).
    extracted: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    final: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    # The "today" of every rule: the intake date (fixed in tests and the evaluation).
    reference_date: Mapped[date] = mapped_column(Date)

    # Who uploaded the file through the API; NULL for the seed and older rows. A reviewer
    # sees their own uploads while they have no department yet (`api/scope.py`).
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    # Number of page previews (`/api/documents/{id}/pages/{n}.png`) for PDFs and images,
    # set by the text stage; NULL until then and for XML and e-mails.
    page_count: Mapped[int | None] = mapped_column(Integer)

    review_assignee_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", name="fk_documents_review_assignee_id_users", ondelete="SET NULL")
    )
    review_due_on: Mapped[date | None] = mapped_column(Date)
    # The assignment's own optimistic-concurrency counter: bumped by every change of
    # `review_assignee_id` / `review_due_on`, which leave `version` and `updated_at` alone.
    assignment_version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    reviewer_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Code of the reason a person rejected the document, and an optional free-text note.
    rejection_reason: Mapped[str | None] = mapped_column(String(CODE_LENGTH))
    review_note: Mapped[str | None] = mapped_column(Text)

    version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    if TYPE_CHECKING:
        # HTTP status of a refused export (`exports.http_status` while the export is
        # `failed`), loaded with every document; mapped below `Export`.
        export_http_status: int | None

    def __repr__(self) -> str:
        return f"Document(id={self.id!s}, status={self.status.value!r})"


class ReviewChange(Base):
    """One human action: its place in the document's journal and the version after it.

    `sequence` numbers a document's entries 1, 2, ... (written under the document's row
    lock). `version` is the document's version after the action; an assignment keeps it,
    so several entries may share one version.
    """

    __tablename__ = "review_changes"

    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    sequence: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column()
    actor_id: Mapped[uuid.UUID] = mapped_column()
    actor_name: Mapped[str] = mapped_column(String(200))
    action: Mapped[str] = mapped_column(String(CODE_LENGTH))
    changes: Mapped[list[dict[str, str | None]]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )


class StageRun(Base):
    """One finished run of one stage for one document (the history in the panel)."""

    __tablename__ = "stage_runs"
    __table_args__ = (
        CheckConstraint("attempt >= 1", name="attempt_positive"),
        CheckConstraint("finished_at >= started_at", name="finished_after_started"),
        Index("ix_stage_runs_document_id_started_at", "document_id", "started_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    stage: Mapped[Stage] = mapped_column(_code_enum(Stage, "stage"))
    # 1 for the first delivery, +1 for each scheduled retry (StageMessage.attempt).
    attempt: Mapped[int] = mapped_column(Integer)
    correlation_id: Mapped[uuid.UUID | None]
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[StageOutcome] = mapped_column(_code_enum(StageOutcome, "outcome"))
    error_code: Mapped[str | None] = mapped_column(String(CODE_LENGTH))
    error_message: Mapped[str | None] = mapped_column(Text)
    # The language model the stage called, if any (e.g. `fake`, `google/gemma-4-12b-qat`).
    model: Mapped[str | None] = mapped_column(String(200))


class ValidationResult(Base):
    """One finding about a document: a rule result, a field state or a review reason.

    `code` is a stable rule or reason code (`seller_nip`, `totals`,
    `fake_provider_unknown_file`), `kind` the case of that code (e.g. a `ProblemKind`),
    `field` a path into the extracted data (`lines[0].net_value`) or NULL for the whole
    document. The panel turns (code, kind, params) into a sentence in the user's language.
    A stage that runs again replaces its own rows (`stage`) of target `extracted`.

    `target` says which data the row describes: `extracted` (the pipeline's findings) or
    `final` (the validate-stage rules re-run on data a person approved with corrections;
    paths then address `final`). The pipeline never touches `final` rows.
    """

    __tablename__ = "validation_results"
    __table_args__ = (
        Index("ix_validation_results_document_id_target_stage", "document_id", "target", "stage"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    target: Mapped[FindingTarget] = mapped_column(
        _code_enum(FindingTarget, "target"),
        default=FindingTarget.EXTRACTED,
        server_default=FindingTarget.EXTRACTED.value,
    )
    stage: Mapped[Stage] = mapped_column(_code_enum(Stage, "stage"))
    code: Mapped[str] = mapped_column(String(CODE_LENGTH))
    kind: Mapped[str | None] = mapped_column(String(CODE_LENGTH))
    field: Mapped[str | None] = mapped_column(String(256))
    # True for a rule that held (it may confirm `field`); False for a problem or a reason
    # to hand the document to a person.
    passed: Mapped[bool]
    params: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    field_state: Mapped[FieldState | None] = mapped_column(_code_enum(FieldState, "field_state"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ExportStatus(enum.StrEnum):
    """Where the delivery of one document to the accounting system is (`exports.status`)."""

    PENDING = "pending"  # queued for the `export` stage, not attempted yet
    RETRYING = "retrying"  # the last attempt failed in a way worth retrying
    DELIVERED = "delivered"  # the receiver accepted it (the document is EXPORTED)
    FAILED = "failed"  # refused for good, or retries exhausted (the document is FAILED)


class Export(Base):
    """The webhook delivery of one document to the accounting system, and its attempts.

    One row per document, created when the document is queued for `export` (`pending`)
    and updated in the stage runner's transaction after every attempt. `delivery_id` is
    the `X-Mailroom-Delivery` header: the same for every attempt (scheduled retries and a
    manual "retry" alike), so the receiver can tell a repeat from a new invoice.
    """

    __tablename__ = "exports"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="attempts_not_negative"),
        CheckConstraint(
            "http_status IS NULL OR http_status BETWEEN 100 AND 599", name="http_status_range"
        ),
        CheckConstraint(
            "(status = 'delivered') = (delivered_at IS NOT NULL)",
            name="delivered_at_iff_delivered",
        ),
        Index("ix_exports_status_updated_at", "status", "updated_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), unique=True
    )
    delivery_id: Mapped[uuid.UUID] = mapped_column(unique=True)
    status: Mapped[ExportStatus] = mapped_column(
        _code_enum(ExportStatus, "status"),
        default=ExportStatus.PENDING,
        server_default=ExportStatus.PENDING.value,
    )
    # HTTP status of the last answer; NULL before the first attempt and when the last
    # attempt got no answer (timeout, connection refused).
    http_status: Mapped[int | None] = mapped_column(Integer)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    last_error_code: Mapped[str | None] = mapped_column(String(CODE_LENGTH))
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# The receiver's HTTP status of a document's failed export (None otherwise). A 422 means
# the receiver refused the data itself, which a person may correct and resubmit
# (`review.assignments.can_correct_export`). One indexed lookup per loaded document.
Document.export_http_status = column_property(  # type: ignore[assignment]
    select(Export.http_status)
    .where(Export.document_id == Document.id, Export.status == ExportStatus.FAILED)
    .correlate_except(Export)
    .scalar_subquery(),
    deferred=False,
)


class OutboxMessage(Base):
    """A message to publish, written in the same transaction as the change it announces.

    Rows are only inserted through `messaging.outbox`. The relay publishes unpublished
    rows in `id` order (`SELECT ... FOR UPDATE SKIP LOCKED`, publisher confirms) and then
    sets `published_at`; a failed publish increments `attempts` and keeps `last_error`.
    """

    __tablename__ = "outbox"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="attempts_not_negative"),
        # The relay's work list: unpublished rows only, oldest first.
        Index("ix_outbox_unpublished", "id", postgresql_where=text("published_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    exchange: Mapped[str] = mapped_column(String(255))
    routing_key: Mapped[str] = mapped_column(String(255))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    headers: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    last_error: Mapped[str | None] = mapped_column(Text)


class LoginFailure(Base):
    """One failed sign-in attempt, for the rate limit of `api/ratelimit.py`.

    Rows older than the limit's window are useless and are deleted as new failures come
    in. `email` is the normalised address that was tried (it need not exist), `address`
    the client IP the API saw.
    """

    __tablename__ = "login_failures"
    __table_args__ = (
        Index("ix_login_failures_email_attempted_at", "email", "attempted_at"),
        Index("ix_login_failures_address_attempted_at", "address", "attempted_at"),
        Index("ix_login_failures_attempted_at", "attempted_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    email: Mapped[str] = mapped_column(String(320))
    address: Mapped[str] = mapped_column(String(64))
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
