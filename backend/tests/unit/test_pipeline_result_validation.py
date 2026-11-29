"""Stage results check themselves, so a bad result fails in the handler, not in a loop."""

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from digital_mailroom.domain.document import ContentKind, FieldState
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.messaging.messages import StageMessage
from digital_mailroom.pipeline.contracts import (
    Advance,
    DocumentUpdates,
    Fail,
    Finding,
    Retry,
    check_json,
)


def test_valid_results_are_accepted() -> None:
    finding = Finding(
        code="totals",
        passed=False,
        kind="gross_mismatch",
        field="lines[0].net_value",
        params={"expected": "12.30", "lines": [1, 2], "ok": None, "ratio": 0.5},
        field_state=FieldState.RULE_FAILED,
    )
    updates = DocumentUpdates(
        content_kind=ContentKind.TEXT,
        source_text="text with a NUL \x00 is stripped by the runner",
        extracted={"number": "FV/1", "lines": [{"net": "1.00"}]},
    )
    Advance(DocumentStatus.TEXT_READY, updates=updates, findings=(finding,), model="fake")
    Retry("llm_provider_unavailable", "connection refused")
    Fail("corrupt_file", "broken PDF")


@pytest.mark.parametrize("code", ["", "Totals", "seller-nip", "1st", "a b", "x" * 65, "kod_ą"])
def test_codes_must_be_short_snake_case(code: str) -> None:
    with pytest.raises(ValueError, match="snake_case"):
        Finding(code=code, passed=True)
    with pytest.raises(ValueError, match="snake_case"):
        Retry(code, "message")
    with pytest.raises(ValueError, match="snake_case"):
        Finding(code="totals", passed=True, kind=code)


@pytest.mark.parametrize(
    "value",
    [
        Decimal("1.23"),
        date(2026, 1, 1),
        uuid.uuid4(),
        float("nan"),
        float("inf"),
        {1: "non-string key"},
        "NUL \x00 inside",
        {"nested": ["ok", {"deep": b"bytes"}]},
        {"key\x00": 1},
        "lone surrogate \ud800",
        {"key\udcff": 1},
        ["ok", {"deep": "x\udfff"}],
    ],
)
def test_json_values_only(value: Any) -> None:
    with pytest.raises(ValueError):
        check_json(value, "params")
    with pytest.raises(ValueError):
        Finding(code="totals", passed=True, params={"value": value})
    with pytest.raises(ValueError):
        DocumentUpdates(extracted={"value": value})


def test_text_fields_refuse_nul() -> None:
    with pytest.raises(ValueError, match="NUL"):
        Retry("model_timeout", "bad \x00 message")
    with pytest.raises(ValueError, match="NUL"):
        Fail("corrupt_file", "ok", model="fa\x00ke")
    with pytest.raises(ValueError, match="NUL"):
        Finding(code="totals", passed=True, field="lines[0]\x00")


def test_text_fields_refuse_lone_surrogates() -> None:
    """Not valid UTF-8: the driver cannot send it, so it fails in the handler."""
    with pytest.raises(ValueError, match="surrogate"):
        Retry("model_timeout", "bad \ud800 message")
    with pytest.raises(ValueError, match="surrogate"):
        Fail("corrupt_file", "ok", model="fa\udcffke")
    with pytest.raises(ValueError, match="surrogate"):
        Finding(code="totals", passed=True, field="lines[0]\udc80")
    with pytest.raises(ValueError, match="surrogate"):
        DocumentUpdates(source_text="ab\ud800cd")
    # A valid pair of code units is one astral character, not a lone surrogate.
    DocumentUpdates(source_text="emoji \U0001f600")


def test_wrong_types_are_refused() -> None:
    bad: Any = "accounting"
    with pytest.raises(ValueError, match="Department"):
        DocumentUpdates(department=bad)
    with pytest.raises(ValueError, match="DocumentStatus"):
        Advance(bad)
    with pytest.raises(ValueError, match="Finding"):
        Advance(DocumentStatus.APPROVED, findings=(bad,))
    with pytest.raises(ValueError, match="field must be"):
        Finding(code="totals", passed=True, field="x" * 257)
    with pytest.raises(ValueError, match="model must be"):
        Retry("model_timeout", "slow", model="m" * 201)


def test_stage_messages_carry_the_document_version() -> None:
    fields = {
        "document_id": str(uuid.uuid4()),
        "stage": "text",
        "correlation_id": str(uuid.uuid4()),
    }
    with pytest.raises(ValueError, match="version"):  # required: no silent default
        StageMessage.model_validate(fields)
    with pytest.raises(ValueError, match="version"):
        StageMessage.model_validate({**fields, "version": 0})
    message = StageMessage.model_validate({**fields, "version": 1})
    retried = message.retried(version=2)
    assert (retried.attempt, retried.version) == (2, 2)
    assert message.retried().version == 1
    with pytest.raises(ValueError, match="version"):
        message.retried(version=0)
