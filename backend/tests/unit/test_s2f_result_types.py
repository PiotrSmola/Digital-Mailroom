"""Stage 2 foundation, QA: the self-validating handler result types and code constants."""

import math
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from digital_mailroom.db.models import CODE_LENGTH, Department
from digital_mailroom.domain.document import ContentKind, DocType, FieldState
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.pipeline import contracts
from digital_mailroom.pipeline.contracts import (
    Advance,
    DocumentUpdates,
    Fail,
    Finding,
    Retry,
    check_code,
    check_json,
)

CODE_CONSTANTS = [
    "UNEXPECTED_ERROR",
    "STAGE_TIMEOUT",
    "INVALID_STAGE_RESULT",
    "UNKNOWN_DOC_TYPE",
    "FAKE_PROVIDER_UNKNOWN_FILE",
    "UNSUPPORTED_VARIANT",
    "NO_EXTRACTOR_FOR_TYPE",
    "FIELD_STATE",
]


@pytest.mark.parametrize("name", CODE_CONSTANTS)
def test_every_code_constant_is_a_valid_code(name: str) -> None:
    value = getattr(contracts, name)
    check_code(value)
    assert value == name.lower()


GOOD_CODES = ["a", "totals", "seller_nip", "rule_2", "a" * CODE_LENGTH]
BAD_CODES = [
    "",
    "A",
    "Totals",
    "1abc",
    "_x",
    "a-b",
    "a b",
    "a.b",
    "zażółć",
    "a\n",
    "a" * (CODE_LENGTH + 1),
]


@pytest.mark.parametrize("code", GOOD_CODES)
def test_good_codes(code: str) -> None:
    check_code(code)
    Finding(code=code, passed=True)
    Retry(error_code=code, message="m")
    Fail(error_code=code, message="m")


@pytest.mark.parametrize("code", BAD_CODES, ids=repr)
def test_bad_codes_are_refused_everywhere(code: str) -> None:
    with pytest.raises(ValueError, match="snake_case"):
        check_code(code)
    with pytest.raises(ValueError):
        Finding(code=code, passed=True)
    with pytest.raises(ValueError):
        Finding(code="ok", passed=True, kind=code)
    with pytest.raises(ValueError):
        Retry(error_code=code, message="m")
    with pytest.raises(ValueError):
        Fail(error_code=code, message="m")


def test_finding_defaults_and_field_rules() -> None:
    finding = Finding(code="totals", passed=False)
    assert (finding.kind, finding.field, dict(finding.params), finding.field_state) == (
        None,
        None,
        {},
        None,
    )
    Finding(code="x", passed=True, field="lines[0].net_value", field_state=FieldState.CONFIRMED)
    Finding(code="x", passed=True, field="f" * 256)
    for bad in ("", "f" * 257, "a\x00b"):
        with pytest.raises(ValueError, match="field"):
            Finding(code="x", passed=True, field=bad)
    with pytest.raises(ValueError, match="field_state"):
        Finding(code="x", passed=True, field_state="confirmed")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="mapping"):
        Finding(code="x", passed=True, params=[1])  # type: ignore[arg-type]


GOOD_JSON: list[Any] = [
    None,
    True,
    1,
    -3,
    2**62,
    1.5,
    "zażółć",
    [],
    [1, "a", None, [2, {"k": 1.0}]],
    (1, 2),
    {},
    {"a": {"b": [1, 2, {"c": None}]}, "": 1},
]
BAD_JSON: list[Any] = [
    Decimal("1.10"),
    date(2026, 1, 1),
    {1: "int key"},
    {"a": {"b": Decimal(1)}},
    [1, object()],
    {"k": "nul\x00"},
    {"nul\x00": 1},
    math.nan,
    math.inf,
    -math.inf,
    {"x": [math.nan]},
    b"bytes",
    {1, 2},
]


@pytest.mark.parametrize("value", GOOD_JSON, ids=repr)
def test_check_json_accepts_plain_json(value: Any) -> None:
    check_json(value, "v")
    Finding(code="x", passed=True, params={"v": value})
    DocumentUpdates(extracted={"v": value}, final={"v": value})


@pytest.mark.parametrize("value", BAD_JSON, ids=repr)
def test_check_json_refuses_non_json_values(value: Any) -> None:
    with pytest.raises(ValueError):
        check_json(value, "v")
    with pytest.raises(ValueError):
        Finding(code="x", passed=True, params={"v": value})
    with pytest.raises(ValueError):
        DocumentUpdates(extracted={"v": value})
    with pytest.raises(ValueError):
        DocumentUpdates(final={"v": value})


def test_check_json_error_names_the_field() -> None:
    with pytest.raises(ValueError, match="params"):
        Finding(code="x", passed=True, params={"v": Decimal(1)})
    with pytest.raises(ValueError, match="extracted"):
        DocumentUpdates(extracted={"v": Decimal(1)})


@pytest.mark.parametrize("cls", [Retry, Fail])
def test_error_results_validate_message_and_model(cls: type[Retry] | type[Fail]) -> None:
    ok = cls(error_code="timeout", message="took too long", model="google/gemma-4-12b-qat")
    assert ok.model == "google/gemma-4-12b-qat"
    cls(error_code="timeout", message="")  # an empty message is allowed
    with pytest.raises(ValueError, match="NUL"):
        cls(error_code="timeout", message="a\x00b")
    for bad_model in ("", "m" * 201, "a\x00"):
        with pytest.raises(ValueError):
            cls(error_code="timeout", message="m", model=bad_model)
    cls(error_code="timeout", message="m", model="m" * 200)


def test_document_updates_type_checks() -> None:
    updates = DocumentUpdates(
        content_kind=ContentKind.XML,
        doc_type=DocType.INVOICE,
        department=Department.ACCOUNTING,
        source_text="x",
        extracted={"a": 1},
        final={"b": 2},
    )
    assert set(updates.values()) == {
        "content_kind",
        "doc_type",
        "department",
        "source_text",
        "extracted",
        "final",
    }
    assert DocumentUpdates().values() == {}
    for kwargs in (
        {"content_kind": "xml"},
        {"doc_type": "invoice"},
        {"department": "accounting"},
        {"source_text": 5},
        {"extracted": [1]},
        {"final": "x"},
    ):
        with pytest.raises(ValueError):
            DocumentUpdates(**kwargs)


def test_source_text_may_contain_nul_because_the_runner_strips_it() -> None:
    assert DocumentUpdates(source_text="a\x00b").values() == {"source_text": "a\x00b"}


def test_values_returns_independent_copies_of_the_json_columns() -> None:
    extracted = {"a": 1}
    values = DocumentUpdates(extracted=extracted).values()
    assert values["extracted"] == extracted
    assert values["extracted"] is not extracted


def test_advance_type_checks() -> None:
    Advance(status=DocumentStatus.TEXT_READY)
    Advance(status=DocumentStatus.CLASSIFIED, findings=(Finding(code="x", passed=True),), model="m")
    with pytest.raises(ValueError):
        Advance(status="TEXT_READY")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Advance(status=DocumentStatus.TEXT_READY, updates={"doc_type": "invoice"})  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Advance(status=DocumentStatus.TEXT_READY, findings=({"code": "x"},))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Advance(status=DocumentStatus.TEXT_READY, model="")
