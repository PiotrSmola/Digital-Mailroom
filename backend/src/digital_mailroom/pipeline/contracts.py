"""Types shared by intake, the stage runner and the stage handlers (see README.md).

A stage handler is a coroutine `handle(ctx, document) -> StageResult`. It reads the file
and the `DocumentSnapshot`, does its work (parsing, a model call, rules) and *returns*
what should happen. It never opens a database session and never touches the broker:
the runner turns the result into one transaction (document update, stage run, findings,
outbox messages) and acknowledges the message after the commit.

Handlers run on the worker's event loop: blocking or CPU-heavy work (PDF parsing, image
processing, OCR) goes through `await asyncio.to_thread(...)`, or the whole worker stalls
and the stage timeout fires.

The result types check themselves when they are built (`__post_init__`): codes are
snake_case and at most 64 characters, `params` and the JSON columns hold only JSON values
(a Decimal or a date must already be a string) and no text contains a NUL character
(PostgreSQL refuses it) or a lone surrogate (not valid UTF-8; the driver cannot encode
it). A violation raises `ValueError` inside the handler, which the runner treats like
any exception: retried, then FAILED. It never loops. The one exception is NUL in
`DocumentUpdates.source_text`: extracted text often contains it, so the runner strips it
there instead of refusing it.

Blocking work that may hang or crash in native code (pdfium; OCR in stage 3) runs in a
child process via `pipeline.isolation.run_isolated`, which kills it on timeout.
"""

import dataclasses
import math
import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Final, Protocol, runtime_checkable
from zoneinfo import ZoneInfo

from digital_mailroom.config import Settings
from digital_mailroom.db.models import CODE_LENGTH, Department, Document
from digital_mailroom.domain.document import ContentKind, DocType, FieldState
from digital_mailroom.domain.rules.trainee_request import TraineeEnrolment
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.domain.types.invoice import Invoice

# ------------------------------------------------------------------------------- codes
# Stable snake_case codes (at most 64 characters), stored in the database and returned
# by the API; the panel translates them. Stage-specific codes are defined by the stage.

# Runner: the handler raised instead of returning a result (retryable).
UNEXPECTED_ERROR: Final = "unexpected_error"
# Runner: the handler did not finish within the stage timeout (retryable).
STAGE_TIMEOUT: Final = "stage_timeout"
# Runner: the handler returned a status its stage may not produce, or a result the
# database refused (a bug; not retryable).
INVALID_STAGE_RESULT: Final = "invalid_stage_result"
# Review reasons (`Finding(code=..., passed=False)` with an Advance to NEEDS_REVIEW).
UNKNOWN_DOC_TYPE: Final = "unknown_doc_type"
FAKE_PROVIDER_UNKNOWN_FILE: Final = "fake_provider_unknown_file"
UNSUPPORTED_VARIANT: Final = "unsupported_variant"
# A document type without an extractor yet (trainee requests, e-mails until stage 6).
NO_EXTRACTOR_FOR_TYPE: Final = "no_extractor_for_type"
# One aggregated finding per extracted field: `field` is the path, `field_state` the
# state, by precedence rule_failed > uncertain > confirmed.
FIELD_STATE: Final = "field_state"
# Seller and account history (`review/bank_history.py`, approved invoices): the seller
# has other accounts, none yet (passed, informational), the account belongs to another
# NIP, the seller's name to another NIP.
BANK_ACCOUNT_CHANGED: Final = "bank_account_changed"
NEW_SUPPLIER_ACCOUNT: Final = "new_supplier_account"
BANK_ACCOUNT_OTHER_SELLER: Final = "bank_account_other_seller"
SELLER_NAME_OTHER_NIP: Final = "seller_name_other_nip"

# ------------------------------------------------------------------------- validation

_CODE_PATTERN: Final = re.compile(r"[a-z][a-z0-9_]*")
# `validation_results.field` is VARCHAR(256), `stage_runs.model` VARCHAR(200).
MAX_FIELD_PATH_LENGTH: Final = 256
MAX_MODEL_LENGTH: Final = 200


def check_code(value: str, what: str = "code") -> None:
    """Raise ValueError unless `value` is a snake_case code of at most 64 characters."""
    if len(value) > CODE_LENGTH or not _CODE_PATTERN.fullmatch(value):
        raise ValueError(f"{what} must be snake_case, at most {CODE_LENGTH} characters: {value!r}")


def check_encodable(value: str, what: str) -> None:
    """Raise ValueError unless `value` is valid UTF-8 text: no lone surrogate (e.g. a
    `\\udcXX` left by `surrogateescape` decoding), which the driver cannot send."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"{what} contains a lone surrogate (not valid UTF-8)") from None


def check_text(value: str, what: str) -> None:
    """Raise ValueError if `value` contains a NUL character or a lone surrogate."""
    if "\x00" in value:
        raise ValueError(f"{what} contains a NUL character")
    check_encodable(value, what)


def check_json(value: object, what: str) -> None:
    """Raise ValueError unless `value` is plain JSON data PostgreSQL's JSONB accepts.

    Allowed: None, bool, int, finite float, str without NUL, lists or tuples and mappings
    with string keys of those. A Decimal, a date or a UUID must already be a string.
    """
    if value is None or isinstance(value, bool | int | str):
        if isinstance(value, str):
            check_text(value, what)
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{what} contains a non-finite number")
        return
    if isinstance(value, list | tuple):
        for item in value:
            check_json(item, what)
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{what} has a non-string key {key!r}")
            check_text(key, what)
            check_json(item, what)
        return
    raise ValueError(f"{what} contains a {type(value).__name__}, not a JSON value")


# ---------------------------------------------------------------------- file storage

DOCUMENTS_DIR: Final = "documents"


def stored_path_for(sha256: str, extension: str) -> str:
    """Where intake stores a file, relative to DATA_DIR: `documents/<sha[:2]>/<sha><ext>`.

    `extension` is lower-case with its dot (`.pdf`, `.xml`, `.jpg`, `.eml`) or empty.
    """
    if len(sha256) != 64 or not all(c in "0123456789abcdef" for c in sha256):
        raise ValueError("sha256 must be 64 lower-case hex digits")
    if extension and (not extension.startswith(".") or not extension[1:].isalnum()):
        raise ValueError(f"invalid extension {extension!r}")
    return f"{DOCUMENTS_DIR}/{sha256[:2]}/{sha256}{extension.lower()}"


def resolve_stored_path(data_dir: Path, stored_path: str) -> Path:
    """The path of a stored file under `data_dir`; refuses paths that leave `data_dir`.

    Checked twice: lexically (absolute paths and `..` are refused), and after resolving
    symbolic links, so a link inside DATA_DIR cannot point a stored path outside it.
    The file itself need not exist yet (intake asks before writing it).
    """
    relative = PurePosixPath(stored_path)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ValueError(f"invalid stored path {stored_path!r}")
    path = data_dir.joinpath(*relative.parts)
    if not path.resolve(strict=False).is_relative_to(data_dir.resolve(strict=False)):
        raise ValueError(f"stored path {stored_path!r} leaves the data directory")
    return path


# -------------------------------------------------------------------- reference date

# The organisation's time zone: "today" for the rules is the intake date there.
BUSINESS_TIME_ZONE: Final = ZoneInfo("Europe/Warsaw")


def intake_reference_date(now: datetime) -> date:
    """The reference date of a document received at `now` (an aware datetime)."""
    if now.tzinfo is None:
        raise ValueError("now must be time-zone aware")
    return now.astimezone(BUSINESS_TIME_ZONE).date()


# ------------------------------------------------------------------ handler input


@dataclasses.dataclass(frozen=True, slots=True)
class DocumentSnapshot:
    """The document as the runner read it before calling the handler (read-only)."""

    id: uuid.UUID
    sha256: str
    original_filename: str
    stored_path: str
    content_type: str
    size_bytes: int
    content_kind: ContentKind | None
    doc_type: DocType | None
    department: Department | None
    status: DocumentStatus
    source_text: str | None
    extracted: Mapping[str, Any] | None
    final: Mapping[str, Any] | None
    reference_date: date
    version: int
    created_at: datetime
    page_count: int | None = None

    @classmethod
    def from_model(cls, document: Document) -> "DocumentSnapshot":
        return cls(
            id=document.id,
            sha256=document.sha256,
            original_filename=document.original_filename,
            stored_path=document.stored_path,
            content_type=document.content_type,
            size_bytes=document.size_bytes,
            content_kind=document.content_kind,
            doc_type=document.doc_type,
            department=document.department,
            status=document.status,
            source_text=document.source_text,
            extracted=document.extracted,
            final=document.final,
            reference_date=document.reference_date,
            version=document.version,
            created_at=document.created_at,
            page_count=document.page_count,
        )

    def file_path(self, data_dir: Path) -> Path:
        return resolve_stored_path(data_dir, self.stored_path)


class DocumentLookups(Protocol):
    """Read-only queries a handler may need; the runner implements them on the database."""

    async def invoice_duplicates(
        self, *, seller_nip: str, number: str, exclude: uuid.UUID
    ) -> Sequence[uuid.UUID]:
        """Other invoices (not REJECTED) with this seller NIP (digits only) and number.

        Compared on `coalesce(final, extracted)`: `seller.nip` and `number`.
        """
        ...

    async def trainee_enrolments(self, *, trainee_number: str) -> Sequence[TraineeEnrolment]:
        """The `trainees` rows of this trainee number (exact match), one per course."""
        ...

    async def invoice_supplier_findings(
        self, invoice: Invoice, *, exclude: uuid.UUID
    ) -> "Sequence[Finding]":
        """The seller and account findings against the approved invoices
        (`review.bank_history`): `new_supplier_account` (passed), `bank_account_changed`,
        `bank_account_other_seller`, `seller_name_other_nip` (failed); empty when none
        applies."""
        ...

    async def course_known(self, *, course_code: str) -> bool:
        """Whether any `trainees` row has this course code (exact match)."""
        ...


@dataclasses.dataclass(frozen=True, slots=True)
class Approval:
    approved_at: datetime
    approved_by: str | None


@runtime_checkable
class ApprovalLookups(Protocol):
    """The read-only query of the `export` stage; the runner's lookups implement it too.

    Separate from `DocumentLookups`, so the lookup stubs of the other stages' tests need
    not implement it; the export stage checks for it at run time.
    """

    async def approval(self, document_id: uuid.UUID) -> Approval:
        """When and by whom the document was approved (the `export` stage sends it).

        `approved_at`: when it was queued for export, i.e. the transaction that wrote
        APPROVED (`exports.created_at`); for a row without one, the review time or the
        last successful `validate` run, else the last change. `approved_by`: the
        reviewer's e-mail, None for an automatic approval. Raises LookupError for a
        document that does not exist.
        """
        ...


@dataclasses.dataclass(frozen=True, slots=True)
class StageContext:
    stage: Stage
    attempt: int  # 1 for the first try (StageMessage.attempt)
    correlation_id: uuid.UUID
    settings: Settings
    lookups: DocumentLookups

    @property
    def data_dir(self) -> Path:
        return self.settings.data_dir


# ----------------------------------------------------------------- handler output


def _check_model(model: str | None) -> None:
    if model is not None:
        check_text(model, "model")
        if not model or len(model) > MAX_MODEL_LENGTH:
            raise ValueError(f"model must be 1 to {MAX_MODEL_LENGTH} characters")


def _check_http_status(http_status: int | None) -> None:
    if http_status is not None and (
        isinstance(http_status, bool)
        or not isinstance(http_status, int)
        or not 100 <= http_status <= 599
    ):
        raise ValueError(f"http_status must be an HTTP status code, got {http_status!r}")


def _check_error(error_code: str, message: str, model: str | None, http_status: int | None) -> None:
    check_code(error_code, "error_code")
    check_text(message, "message")
    _check_model(model)
    _check_http_status(http_status)


@dataclasses.dataclass(frozen=True, slots=True)
class Finding:
    """One row of `validation_results`: a rule result, a field state or a review reason."""

    code: str
    passed: bool
    kind: str | None = None  # a snake_case code too, e.g. a `ProblemKind`
    field: str | None = None  # path into the extracted data, e.g. `lines[0].net_value`
    params: Mapping[str, Any] = dataclasses.field(default_factory=dict)  # JSON values
    field_state: FieldState | None = None

    def __post_init__(self) -> None:
        check_code(self.code)
        if self.kind is not None:
            check_code(self.kind, "kind")
        if self.field is not None:
            check_text(self.field, "field")
            if not self.field or len(self.field) > MAX_FIELD_PATH_LENGTH:
                raise ValueError(f"field must be 1 to {MAX_FIELD_PATH_LENGTH} characters")
        if not isinstance(self.params, Mapping):
            raise ValueError("params must be a mapping")
        check_json(self.params, "params")
        if self.field_state is not None and not isinstance(self.field_state, FieldState):
            raise ValueError(f"field_state must be a FieldState, got {self.field_state!r}")


@dataclasses.dataclass(frozen=True, slots=True)
class DocumentUpdates:
    """Columns a handler sets on the document; None leaves a column unchanged.

    `source_text` may contain NUL characters (the runner strips them) but no lone
    surrogate; `extracted` and `final` must be JSON data (`check_json`).
    """

    content_kind: ContentKind | None = None
    doc_type: DocType | None = None
    department: Department | None = None
    source_text: str | None = None
    extracted: Mapping[str, Any] | None = None  # JSON-compatible (Decimal as string)
    final: Mapping[str, Any] | None = None
    page_count: int | None = None

    def __post_init__(self) -> None:
        if self.page_count is not None and (
            type(self.page_count) is not int or self.page_count < 0
        ):
            raise ValueError("page_count must be a non-negative integer")
        for name, kind in (
            ("content_kind", ContentKind),
            ("doc_type", DocType),
            ("department", Department),
        ):
            value = getattr(self, name)
            if value is not None and not isinstance(value, kind):
                raise ValueError(f"{name} must be a {kind.__name__}, got {value!r}")
        if self.source_text is not None:
            if not isinstance(self.source_text, str):
                raise ValueError("source_text must be a string")
            check_encodable(self.source_text, "source_text")
        for name in ("extracted", "final"):
            value = getattr(self, name)
            if value is not None:
                if not isinstance(value, Mapping):
                    raise ValueError(f"{name} must be a mapping")
                check_json(value, name)

    def values(self) -> dict[str, Any]:
        """The columns to write, for `update(Document).values(**updates.values())`."""
        result: dict[str, Any] = {}
        for field in dataclasses.fields(self):
            value = getattr(self, field.name)
            if value is not None:
                result[field.name] = dict(value) if isinstance(value, Mapping) else value
        return result


@dataclasses.dataclass(frozen=True, slots=True)
class Advance:
    """Success: move the document to `status` (one of `STAGE_SUCCESS[stage]`)."""

    status: DocumentStatus
    updates: DocumentUpdates = DocumentUpdates()
    # Replace the findings of this stage and of every later stage (stale after a re-run)
    # with these; an empty tuple just clears them.
    findings: tuple[Finding, ...] = ()
    model: str | None = None  # the language model used, for `stage_runs.model`
    # The answer of the HTTP call the stage made, if any (export: `exports.http_status`).
    http_status: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, DocumentStatus):
            raise ValueError(f"status must be a DocumentStatus, got {self.status!r}")
        if not isinstance(self.updates, DocumentUpdates):
            raise ValueError("updates must be a DocumentUpdates")
        if not all(isinstance(finding, Finding) for finding in self.findings):
            raise ValueError("findings must be Finding objects")
        _check_model(self.model)
        _check_http_status(self.http_status)


@dataclasses.dataclass(frozen=True, slots=True)
class Retry:
    """A transient error (timeout, model unavailable): try again later, up to the limit."""

    error_code: str
    message: str
    model: str | None = None
    http_status: int | None = None  # the answer of the stage's HTTP call, if any
    # Wait at least this many seconds before the next attempt (an HTTP `Retry-After`).
    # The runner picks the first retry delay that is long enough, at most the longest
    # one; the attempt still counts against the limit.
    retry_after: float | None = None

    def __post_init__(self) -> None:
        _check_error(self.error_code, self.message, self.model, self.http_status)
        if self.retry_after is not None and (
            isinstance(self.retry_after, bool)
            or not isinstance(self.retry_after, int | float)
            or not math.isfinite(self.retry_after)
            or self.retry_after < 0
        ):
            raise ValueError(f"retry_after must be a number of seconds, got {self.retry_after!r}")


@dataclasses.dataclass(frozen=True, slots=True)
class Fail:
    """A permanent error (corrupt file, unsupported format): FAILED at once, no retry."""

    error_code: str
    message: str
    model: str | None = None
    http_status: int | None = None  # the answer of the stage's HTTP call, if any

    def __post_init__(self) -> None:
        _check_error(self.error_code, self.message, self.model, self.http_status)


StageResult = Advance | Retry | Fail


class StageInterrupted(Exception):
    """Raised by a handler that gave a message up unfinished because the worker is
    stopping (`begin_shutdown`), before it changed anything: the runner hands the
    message back to the queue at once, without recording a run or an attempt."""


class StageHandler(Protocol):
    async def __call__(self, ctx: StageContext, document: DocumentSnapshot) -> StageResult: ...
