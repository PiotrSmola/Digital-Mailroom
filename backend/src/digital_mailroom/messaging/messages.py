"""Message bodies on the broker: JSON documents validated by Pydantic on both ends.

- `StageMessage` (exchange `pipeline` and the `retry.*` exchanges): "run this stage for
  this document". It carries identifiers only; the database holds the document.
- `DocumentEvent` (exchange `events`): "this document changed", for the panel's live
  updates (the API's WebSocket forwards it).

Both are written to the outbox as `model_dump(mode="json")` and published as UTF-8 JSON
(`content_type=application/json`). Readers use `parse_stage_message` /
`parse_document_event`, which raise `pydantic.ValidationError` for a malformed body.
"""

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Final

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from digital_mailroom.db.models import Department
from digital_mailroom.domain.status import DocumentStatus, Stage

JSON_CONTENT_TYPE: Final = "application/json"


class _Message(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    def to_json_bytes(self) -> bytes:
        return self.model_dump_json().encode()


class StageMessage(_Message):
    """Run `stage` for `document_id`. Published with routing key `stage.<stage>`."""

    document_id: uuid.UUID
    stage: Stage
    # 1 for the first delivery; each scheduled retry publishes attempt + 1.
    attempt: Annotated[int, Field(ge=1, le=100)] = 1
    # Ties together every message, stage run and log line of one pass through the
    # pipeline (from intake, or from a manual retry). Bind it to the log context.
    correlation_id: uuid.UUID
    # The document version this message was written for: whoever enqueues a stage
    # message sets it to the version its own (just written) document row has. Intake:
    # 1; the runner: the version after its update (Advance and Retry both bump it); a
    # manual retry or reclassification: the version after that change. Required, so a
    # writer that forgets it fails loudly. The runner skips a message whose version is
    # not the document's current one, so at most one message per document is live and an
    # outdated retry chain dies out.
    version: Annotated[int, Field(ge=1)]

    def retried(self, *, version: int | None = None) -> "StageMessage":
        """The same message for the next attempt (with `version` when the writer bumped it)."""
        update: dict[str, int] = {"attempt": self.attempt + 1}
        if version is not None:
            if version < 1:  # model_copy does not validate
                raise ValueError(f"version must be at least 1, got {version}")
            update["version"] = version
        return self.model_copy(update=update)


class DocumentEventType(StrEnum):
    """Event types; each is also the routing key on the `events` exchange."""

    CREATED = "document.created"
    STATUS_CHANGED = "document.status_changed"


class DocumentEvent(_Message):
    """A document was created or changed status (published on `events`, topic).

    The API's WebSocket (`api/ws.py`) turns it into the panel's message
    (`docs/api/events.md`): `document_id` -> `id`, plus `status`, `department`, `at`,
    `version` and `assignment_version` (camelCase); `previous_department` and
    `uploaded_by` are internal. They let each API instance decide per connection, without
    a database query, whether the user may see the document after the change
    (`status_changed`) or could only see it before (`document.removed`). Build events
    with `messaging.events`, which fills them in.
    """

    type: DocumentEventType
    document_id: uuid.UUID
    status: DocumentStatus
    department: Department | None = None
    at: AwareDatetime
    # The document's `version` after the change (the panel drops events that are not
    # newer than what it has). Optional only so that old outbox rows still parse; every
    # writer sets it, and the WebSocket does not forward an event without it.
    version: Annotated[int, Field(ge=1)] | None = None
    # The document's `assignment_version` after the change: an assignment change keeps
    # `version` and bumps this one. Optional only for old outbox rows, like `version`.
    assignment_version: Annotated[int, Field(ge=1)] | None = None
    # The department the document had right before this change (None: it had none), set
    # even when the change kept it. Classification and reclassification are the changes
    # where it differs from `department`.
    previous_department: str | None = None
    # Who uploaded the document (`documents.uploaded_by`); None for the seed.
    uploaded_by: uuid.UUID | None = None

    @property
    def routing_key(self) -> str:
        return self.type.value


def parse_stage_message(body: bytes | str) -> StageMessage:
    return StageMessage.model_validate_json(body)


def parse_document_event(body: bytes | str) -> DocumentEvent:
    return DocumentEvent.model_validate_json(body)


def utc_now() -> datetime:
    """Timestamp for `DocumentEvent.at` (time-zone aware, UTC)."""
    return datetime.now(UTC)
