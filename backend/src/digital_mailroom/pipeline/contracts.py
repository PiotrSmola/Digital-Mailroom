"""Types shared by intake, the stage runner and the stage handlers (see README.md).

A stage handler is a coroutine `handle(ctx, document) -> StageResult`. It reads the file
and the `DocumentSnapshot`, does its work (parsing, a model call, rules) and *returns*
what should happen. It never opens a database session and never touches the broker:
the runner turns the result into one transaction (document update, stage run, findings,
outbox messages) and acknowledges the message after the commit.
"""

import dataclasses
import uuid
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Final, Protocol
from zoneinfo import ZoneInfo

from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department, Document
from digital_mailroom.domain.document import ContentKind, DocType, FieldState
from digital_mailroom.domain.status import DocumentStatus, Stage

# ------------------------------------------------------------------------------- codes
# Stable snake_case codes (at most 64 characters), stored in the database and returned
# by the API; the panel translates them. Stage-specific codes are defined by the stage.

# Runner: the handler raised instead of returning a result (retryable).
UNEXPECTED_ERROR: Final = "unexpected_error"
# Runner: the handler returned a status its stage may not produce (a bug; not retryable).
INVALID_STAGE_RESULT: Final = "invalid_stage_result"
# Review reasons (`Finding(code=..., passed=False)` with an Advance to NEEDS_REVIEW).
UNKNOWN_DOC_TYPE: Final = "unknown_doc_type"
FAKE_PROVIDER_UNKNOWN_FILE: Final = "fake_provider_unknown_file"
UNSUPPORTED_VARIANT: Final = "unsupported_variant"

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
    """The absolute path of a stored file; refuses paths that leave `data_dir`."""
    relative = PurePosixPath(stored_path)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ValueError(f"invalid stored path {stored_path!r}")
    return data_dir.joinpath(*relative.parts)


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


@dataclasses.dataclass(frozen=True, slots=True)
class Finding:
    """One row of `validation_results`: a rule result, a field state or a review reason."""

    code: str
    passed: bool
    kind: str | None = None
    field: str | None = None  # path into the extracted data, e.g. `lines[0].net_value`
    params: Mapping[str, Any] = dataclasses.field(default_factory=dict)  # JSON values
    field_state: FieldState | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class DocumentUpdates:
    """Columns a handler sets on the document; None leaves a column unchanged."""

    content_kind: ContentKind | None = None
    doc_type: DocType | None = None
    department: Department | None = None
    source_text: str | None = None
    extracted: Mapping[str, Any] | None = None  # JSON-compatible (Decimal as string)
    final: Mapping[str, Any] | None = None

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
    # Replace this stage's findings with these (an empty tuple clears them).
    findings: tuple[Finding, ...] = ()
    model: str | None = None  # the language model used, for `stage_runs.model`


@dataclasses.dataclass(frozen=True, slots=True)
class Retry:
    """A transient error (timeout, model unavailable): try again later, up to the limit."""

    error_code: str
    message: str
    model: str | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Fail:
    """A permanent error (corrupt file, unsupported format): FAILED at once, no retry."""

    error_code: str
    message: str
    model: str | None = None


StageResult = Advance | Retry | Fail


class StageHandler(Protocol):
    async def __call__(self, ctx: StageContext, document: DocumentSnapshot) -> StageResult: ...
