import uuid
from datetime import UTC, date, datetime
from pathlib import Path

import pydantic
import pytest

from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.messaging.messages import (
    DocumentEvent,
    DocumentEventType,
    StageMessage,
    parse_document_event,
    parse_stage_message,
)
from digital_mailroom.messaging.topology import MAX_ATTEMPTS, retry_exchange_for
from digital_mailroom.pipeline.contracts import (
    DocumentUpdates,
    intake_reference_date,
    resolve_stored_path,
    stored_path_for,
)

SHA = "ab" + "0" * 62


def test_stage_message_round_trips_as_json() -> None:
    message = StageMessage(
        version=1, document_id=uuid.uuid4(), stage=Stage.TEXT, correlation_id=uuid.uuid4()
    )

    parsed = parse_stage_message(message.to_json_bytes())

    assert parsed == message
    assert parsed.attempt == 1
    assert parsed.retried().attempt == 2


def test_stage_message_rejects_unknown_fields_and_stages() -> None:
    body = {
        "document_id": str(uuid.uuid4()),
        "stage": "text",
        "attempt": 1,
        "correlation_id": str(uuid.uuid4()),
    }
    with pytest.raises(pydantic.ValidationError):
        StageMessage.model_validate({**body, "extra": 1})
    with pytest.raises(pydantic.ValidationError):
        StageMessage.model_validate({**body, "stage": "ocr"})


def test_document_event_round_trips_and_routes_by_type() -> None:
    event = DocumentEvent(
        type=DocumentEventType.STATUS_CHANGED,
        document_id=uuid.uuid4(),
        status=DocumentStatus.APPROVED,
        at=datetime(2026, 11, 23, 12, 0, tzinfo=UTC),
    )

    assert parse_document_event(event.to_json_bytes()) == event
    assert event.routing_key == "document.status_changed"


def test_retry_exchanges_then_exhaustion() -> None:
    assert [retry_exchange_for(n) for n in range(1, MAX_ATTEMPTS + 1)] == [
        "retry.5s",
        "retry.30s",
        "retry.120s",
        None,
    ]


def test_stored_paths_are_sharded_by_digest_prefix_and_stay_inside_data_dir() -> None:
    assert stored_path_for(SHA, ".PDF") == f"documents/ab/{SHA}.pdf"
    assert resolve_stored_path(Path("/data"), f"documents/ab/{SHA}.pdf") == Path(
        "/data/documents/ab", f"{SHA}.pdf"
    )
    for bad in ("../etc/passwd", "/etc/passwd", ""):
        with pytest.raises(ValueError, match="invalid stored path"):
            resolve_stored_path(Path("/data"), bad)


def test_reference_date_is_the_intake_date_in_warsaw() -> None:
    # 23:30 UTC on 31 Dec is already 1 Jan in Warsaw (UTC+1 in winter).
    assert intake_reference_date(datetime(2026, 12, 31, 23, 30, tzinfo=UTC)) == date(2027, 1, 1)


def test_document_updates_only_name_the_columns_that_change() -> None:
    assert DocumentUpdates(source_text="x", extracted={"a": 1}).values() == {
        "source_text": "x",
        "extracted": {"a": 1},
    }
