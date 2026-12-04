"""Stage 6: the type registry, the validate routing of the new types, field states and the
stage handlers (text -> validate, fake provider) on the committed examples."""

import dataclasses
import hashlib
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department
from digital_mailroom.domain.document import ContentKind, DocType, FieldState
from digital_mailroom.domain.registry import (
    CUSTOMER_EMAIL_SPEC,
    REGISTRY,
    TRAINEE_REQUEST_SPEC,
    FieldKind,
    spec_for,
)
from digital_mailroom.domain.rules.trainee_request import TraineeEnrolment
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.pipeline.contracts import (
    FIELD_STATE,
    Advance,
    DocumentSnapshot,
    Fail,
    Finding,
    StageContext,
    StageResult,
    stored_path_for,
)
from digital_mailroom.pipeline.stages import build_handlers
from digital_mailroom.pipeline.stages.classify import DEPARTMENTS
from digital_mailroom.pipeline.stages.validate_records import (
    field_state_findings,
    ground_value,
    leaf_values,
    rule_findings,
)
from digital_mailroom.tools.synth.manifest import MANIFEST_NAME, ManifestEntry, read_manifest
from digital_mailroom.tools.synth.trainees import ROSTER_ROWS

EXAMPLES = Path(__file__).resolve().parents[3] / "datasets" / "examples"
needs_examples = pytest.mark.skipif(
    not (EXAMPLES / MANIFEST_NAME).is_file(), reason="datasets/examples is not mounted"
)
REFERENCE = date(2026, 11, 15)


class RosterLookups:
    """`DocumentLookups` answering from the demo roster (as the seeded table would)."""

    async def invoice_supplier_findings(self, invoice: object, *, exclude: uuid.UUID) -> tuple[()]:
        return ()

    async def invoice_duplicates(
        self, *, seller_nip: str, number: str, exclude: uuid.UUID
    ) -> Sequence[uuid.UUID]:
        return []

    async def trainee_enrolments(self, *, trainee_number: str) -> Sequence[TraineeEnrolment]:
        return [
            TraineeEnrolment(row.trainee_number, row.full_name, row.course_code)
            for row in ROSTER_ROWS
            if row.trainee_number == trainee_number
        ]

    async def course_known(self, *, course_code: str) -> bool:
        return any(row.course_code == course_code for row in ROSTER_ROWS)


def settings(tmp_path: Path) -> Settings:
    return Settings(
        postgres_password=SecretStr("x"),
        rabbitmq_password=SecretStr("x"),
        jwt_secret=SecretStr("j" * 32),
        webhook_hmac_secret=SecretStr("w" * 32),
        data_dir=tmp_path,
        examples_dir=EXAMPLES,
        llm_provider="fake",
    )


def context(config: Settings, stage: Stage) -> StageContext:
    return StageContext(
        stage=stage,
        attempt=1,
        correlation_id=uuid.uuid4(),
        settings=config,
        lookups=RosterLookups(),
    )


def snapshot(**fields: Any) -> DocumentSnapshot:
    base: dict[str, Any] = {
        "id": uuid.uuid4(),
        "sha256": "0" * 64,
        "original_filename": "x",
        "stored_path": stored_path_for("0" * 64, ".pdf"),
        "content_type": "application/pdf",
        "size_bytes": 1,
        "content_kind": ContentKind.TEXT,
        "doc_type": None,
        "department": None,
        "status": DocumentStatus.EXTRACTED,
        "source_text": None,
        "extracted": None,
        "final": None,
        "reference_date": REFERENCE,
        "version": 4,
        "created_at": datetime(2026, 11, 15, 10, tzinfo=UTC),
    }
    return DocumentSnapshot(**{**base, **fields})


TRAINEE = {
    "full_name": "Anna Kowalczyk",
    "trainee_number": "K204517",
    "course_code": "KSI-400",
    "request_kind": "fee_refund",
    "justification": "Grupa nie została uruchomiona. Proszę o zwrot opłaty.",
    "request_date": "2026-11-03",
}
FORM_TEXT = (
    "Wniosek kursanta\nImię i nazwisko: Anna Kowalczyk\nNumer kursanta: K204517\n"
    "Kod kursu: KSI-400\n3. Uzasadnienie\nGrupa nie została uruchomiona. Proszę o\n"
    "zwrot opłaty.\nŁódź, dnia 03.11.2026"
)


# ------------------------------------------------------------------ registry


def test_registry_covers_every_field_of_the_new_types() -> None:
    for spec in (TRAINEE_REQUEST_SPEC, CUSTOMER_EMAIL_SPEC):
        assert set(spec.fields) == set(spec.model.model_fields)
        assert spec.exporter is None
        assert spec.auto_approve
        assert spec_for(spec.doc_type) is spec
    judged = {
        path
        for spec in (TRAINEE_REQUEST_SPEC, CUSTOMER_EMAIL_SPEC)
        for path, field in spec.fields.items()
        if field.kind is FieldKind.MODEL_JUDGEMENT
    }
    assert judged == {"request_kind", "category", "urgency", "summary"}
    assert all(
        field.groundable == (field.kind is not FieldKind.MODEL_JUDGEMENT)
        for spec in REGISTRY.values()
        for field in spec.fields.values()
    )
    assert spec_for(DocType.UNKNOWN) is None and spec_for(None) is None


def test_registry_departments_agree_with_classification() -> None:
    assert {t: spec.department for t, spec in REGISTRY.items()} == dict(DEPARTMENTS)
    assert TRAINEE_REQUEST_SPEC.department is Department.TRAINEE_OFFICE
    assert CUSTOMER_EMAIL_SPEC.department is Department.CUSTOMER_SERVICE


# ------------------------------------------------------------------ grounding


@pytest.mark.parametrize(
    ("value", "kind", "text", "found"),
    [
        ("Anna Kowalczyk", FieldKind.NAME, "Nazwisko: KOWALCZYK   Anna", True),
        ("K204517", FieldKind.IDENTIFIER, "nr K204517.", True),
        ("K204517", FieldKind.IDENTIFIER, "nr K2045171", False),
        ("SQL-240", FieldKind.IDENTIFIER, "kurs SQL" + chr(0x2011) + "240 x", True),
        ("2026-11-03", FieldKind.DATE, "dnia 03.11.2026", True),
        ("2026-11-03", FieldKind.DATE, "3 listopada 2026 r.", True),
        ("2026-11-03", FieldKind.DATE, "13.11.2026", False),
        ("a@b.example", FieldKind.EMAIL, "From: A <A@B.example>", True),
        ("a@b.example", FieldKind.EMAIL, "From: xa@b.example", False),
        ("zwrot opłaty", FieldKind.TEXT, "Proszę o\nzwrot   opłaty.", True),
        ("abc", FieldKind.TEXT, "abc", False),  # too short to count
        ("fee_refund", FieldKind.MODEL_JUDGEMENT, "fee_refund", False),
        ("x", FieldKind.TEXT, None, False),
    ],
)
def test_ground_value(value: str, kind: FieldKind, text: str | None, found: bool) -> None:
    assert ground_value(value, kind, text) is found


# -------------------------------------------------------------- field states


def states(findings: list[Finding]) -> dict[str, FieldState | None]:
    return {f.field or "": f.field_state for f in findings if f.code == FIELD_STATE}


def test_field_states_ground_judge_and_fail() -> None:
    rules = rule_findings([], TRAINEE_REQUEST_SPEC.rule_codes)
    found = states(field_state_findings(TRAINEE, rules, TRAINEE_REQUEST_SPEC, FORM_TEXT))
    assert found == {
        "full_name": FieldState.CONFIRMED,
        "trainee_number": FieldState.CONFIRMED,
        "course_code": FieldState.CONFIRMED,
        "request_kind": FieldState.MODEL_JUDGEMENT,
        "justification": FieldState.CONFIRMED,
        "request_date": FieldState.CONFIRMED,
    }


def test_without_text_only_the_registry_rule_confirms() -> None:
    rules = rule_findings([], TRAINEE_REQUEST_SPEC.rule_codes)
    findings = field_state_findings(TRAINEE, rules, TRAINEE_REQUEST_SPEC, None)
    found = states(findings)
    assert found["full_name"] is FieldState.CONFIRMED
    assert found["justification"] is FieldState.UNCERTAIN
    assert found["request_date"] is FieldState.UNCERTAIN
    by_field = {f.field: f for f in findings}
    assert by_field["trainee_number"].params == {"basis": "rule", "rule": "trainee_registry"}
    assert not by_field["justification"].passed


def test_leaf_values_skip_nulls() -> None:
    assert dict(leaf_values({"a": None, "b": [1, {"c": "x"}]})) == {"b[0]": 1, "b[1].c": "x"}


# ------------------------------------------------------------- validate stage


async def validate(tmp_path: Path, **fields: Any) -> StageResult:
    config = settings(tmp_path)
    handler = build_handlers(config)[Stage.VALIDATE]
    document = snapshot(**fields)
    if document.content_kind is ContentKind.EMAIL and document.source_text is not None:
        path = document.file_path(config.data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(document.source_text.encode())
    return await handler(context(config, Stage.VALIDATE), document)


async def test_validate_approves_a_grounded_clean_request(tmp_path: Path) -> None:
    result = await validate(
        tmp_path, doc_type=DocType.TRAINEE_REQUEST, extracted=TRAINEE, source_text=FORM_TEXT
    )
    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.APPROVED
    assert result.updates.final == TRAINEE
    passed = {f.code for f in result.findings if f.passed and f.code != FIELD_STATE}
    assert passed == set(TRAINEE_REQUEST_SPEC.rule_codes)


async def test_validate_reports_rule_codes_and_needs_review(tmp_path: Path) -> None:
    result = await validate(
        tmp_path,
        doc_type=DocType.TRAINEE_REQUEST,
        extracted={**TRAINEE, "course_code": "SQL-240"},
        source_text=FORM_TEXT,
    )
    assert isinstance(result, Advance) and result.status is DocumentStatus.NEEDS_REVIEW
    failed = [f for f in result.findings if not f.passed]
    assert [(f.code, f.kind, f.field) for f in failed if f.code != FIELD_STATE] == [
        ("trainee_registry", "not_enrolled", "course_code")
    ]
    assert states(list(result.findings))["course_code"] is FieldState.RULE_FAILED


async def test_validate_email(tmp_path: Path) -> None:
    extracted = {
        "sender": "jan@poczta",
        "subject": "Pytanie o kurs",
        "category": "other",
        "urgency": "low",
        "summary": "Pytanie.",
    }
    text = "From: Jan <jan@poczta>\nSubject: Pytanie o kurs\n\nTreść"
    result = await validate(
        tmp_path,
        doc_type=DocType.CUSTOMER_EMAIL,
        content_kind=ContentKind.EMAIL,
        extracted=extracted,
        source_text=text,
    )
    assert isinstance(result, Advance) and result.status is DocumentStatus.NEEDS_REVIEW
    found = states(list(result.findings))
    assert found == {
        "sender": FieldState.RULE_FAILED,
        "subject": FieldState.CONFIRMED,
        "category": FieldState.MODEL_JUDGEMENT,
        "urgency": FieldState.MODEL_JUDGEMENT,
        "summary": FieldState.MODEL_JUDGEMENT,
    }


@pytest.mark.parametrize(
    ("sender", "subject", "status"),
    [
        ("jan@example.com", "Pytanie o kurs", DocumentStatus.APPROVED),
        ("recipient@example.com", "Pytanie o kurs", DocumentStatus.NEEDS_REVIEW),
        ("quoted@example.com", "Pytanie o kurs", DocumentStatus.NEEDS_REVIEW),
        ("jan@example.com", "Kurs", DocumentStatus.NEEDS_REVIEW),
        ("jan@example.com", "Stary temat", DocumentStatus.NEEDS_REVIEW),
        ("jan@example.com", None, DocumentStatus.NEEDS_REVIEW),
    ],
)
async def test_validate_email_uses_the_original_headers(
    tmp_path: Path, sender: str, subject: str | None, status: DocumentStatus
) -> None:
    result = await validate(
        tmp_path,
        doc_type=DocType.CUSTOMER_EMAIL,
        content_kind=ContentKind.EMAIL,
        extracted={
            "sender": sender,
            "subject": subject,
            "category": "other",
            "urgency": "low",
            "summary": "Pytanie.",
        },
        source_text=(
            "From: Jan <jan@example.com>\nTo: recipient@example.com\n"
            "Subject: Pytanie\n o kurs\n\nFrom: quoted@example.com\nSubject: Stary temat"
        ),
    )
    assert isinstance(result, Advance) and result.status is status


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ("", DocumentStatus.APPROVED),
        ("Subject: Pierwszy\nSubject: Drugi\n", DocumentStatus.NEEDS_REVIEW),
    ],
)
async def test_validate_email_handles_absent_and_ambiguous_subject_headers(
    tmp_path: Path, headers: str, status: DocumentStatus
) -> None:
    result = await validate(
        tmp_path,
        doc_type=DocType.CUSTOMER_EMAIL,
        content_kind=ContentKind.EMAIL,
        extracted={
            "sender": "jan@example.com",
            "subject": None,
            "category": "other",
            "urgency": "low",
            "summary": "Pytanie.",
        },
        source_text=f"From: Jan <jan@example.com>\n{headers}\nTreść",
    )
    assert isinstance(result, Advance) and result.status is status


async def test_validate_refuses_data_that_is_not_the_type(tmp_path: Path) -> None:
    result = await validate(
        tmp_path, doc_type=DocType.TRAINEE_REQUEST, extracted={"number": "FV/1"}
    )
    assert isinstance(result, Fail) and result.error_code == "invalid_stage_input"


# ---------------------------------------------------- the examples, handler by handler

PIPELINE = (Stage.TEXT, Stage.CLASSIFY, Stage.EXTRACT, Stage.VALIDATE)
CONTENT_TYPES = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".eml": "message/rfc822"}
# (rule, kind) of the failed rule findings each defect gives.
DEFECT_FINDINGS: dict[str, set[tuple[str, str]]] = {
    "trainee_number_format": {
        ("trainee_number_format", "invalid_format"),
        ("trainee_registry", "unknown_trainee"),
    },
    "unknown_trainee": {("trainee_registry", "unknown_trainee")},
    "unknown_course": {("trainee_registry", "unknown_course")},
    "trainee_course_mismatch": {("trainee_registry", "not_enrolled")},
    "invalid_sender_address": {("sender_address", "invalid_address")},
}


def new_type_entries() -> list[ManifestEntry]:
    if not (EXAMPLES / MANIFEST_NAME).is_file():
        return []
    return [e for e in read_manifest(EXAMPLES / MANIFEST_NAME) if e.doc_type.value != "invoice"]


async def run_handlers(config: Settings, entry: ManifestEntry) -> tuple[DocumentSnapshot, Advance]:
    data = (EXAMPLES / entry.path).read_bytes()
    extension = Path(entry.path).suffix
    sha = hashlib.sha256(data).hexdigest()
    stored = stored_path_for(sha, extension)
    (config.data_dir / stored).parent.mkdir(parents=True, exist_ok=True)
    (config.data_dir / stored).write_bytes(data)
    document = snapshot(
        sha256=sha,
        stored_path=stored,
        content_type=CONTENT_TYPES[extension],
        size_bytes=len(data),
        content_kind=None,
        status=DocumentStatus.RECEIVED,
        version=1,
    )
    handlers = build_handlers(config)
    for stage in PIPELINE:
        result = await handlers[stage](context(config, stage), document)
        assert isinstance(result, Advance), (stage, result)
        document = dataclasses.replace(document, status=result.status, **result.updates.values())
        if stage is Stage.VALIDATE:
            return document, result
    raise AssertionError("unreachable")


@needs_examples
@pytest.mark.parametrize("entry", new_type_entries(), ids=lambda e: e.path)
async def test_examples_through_the_handlers(tmp_path: Path, entry: ManifestEntry) -> None:
    config = settings(tmp_path)
    document, result = await run_handlers(config, entry)
    assert document.doc_type is DocType(entry.doc_type.value)
    expected = {k: v for k, v in entry.expected.items() if k != "defects"}
    assert document.extracted == expected
    failed = {(f.code, f.kind) for f in result.findings if not f.passed and f.code != FIELD_STATE}
    wanted = set().union(*(DEFECT_FINDINGS[d] for d in entry.defects)) if entry.defects else set()
    assert failed == wanted
    if entry.defects:
        assert document.status is DocumentStatus.NEEDS_REVIEW
    elif entry.form.value == "image":
        # No OCR before stage 3: the fields no rule vouches for stay uncertain.
        assert document.status is DocumentStatus.NEEDS_REVIEW
    else:
        assert document.status is DocumentStatus.APPROVED
        assert document.final == document.extracted
