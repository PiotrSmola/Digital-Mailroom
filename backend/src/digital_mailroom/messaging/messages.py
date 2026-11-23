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

    def retried(self) -> "StageMessage":
        """The same message for the next attempt."""
        return self.model_copy(update={"attempt": self.attempt + 1})


class DocumentEventType(StrEnum):
    """Event types; each is also the routing key on the `events` exchange."""

    CREATED = "document.created"
    STATUS_CHANGED = "document.status_changed"


class DocumentEvent(_Message):
    """A document was created or changed status (published on `events`, topic)."""

    type: DocumentEventType
    document_id: uuid.UUID
    status: DocumentStatus
    department: Department | None = None
    at: AwareDatetime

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
