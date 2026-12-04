"""Rules give the same result whatever the system date.

The only "today" a rule sees is `DocumentSnapshot.reference_date` (the intake date in
Europe/Warsaw). Two checks: nothing in the rules, the stage handlers, the extractors or
the fake provider reads the clock (AST scan; freezegun is not installed), and the
validate handler's verdict depends on `reference_date` alone.
"""

import ast
import dataclasses
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from digital_mailroom.config import Settings
from digital_mailroom.domain.document import ContentKind, DocType
from digital_mailroom.domain.rules.trainee_request import TraineeEnrolment
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.pipeline.contracts import (
    DocumentSnapshot,
    StageContext,
    intake_reference_date,
)
from digital_mailroom.pipeline.stages.validate import ValidateStage

SRC = Path(__file__).parents[2] / "src" / "digital_mailroom"
# Packages whose code must be a pure function of its input.
PURE = ("domain", "extraction", "pipeline/stages", "llm")
CLOCK_ATTRIBUTES = {"now", "today", "utcnow", "time", "monotonic", "localtime", "gmtime", "ctime"}
# Clock reads that measure a time budget, never a date: the OCR child shares its budget
# across pages and `tesseract` calls (`extraction.ocr`, no event loop there; the async
# code uses the loop's clock instead).
DURATION_READS = {"ocr.py": {"time.monotonic()"}}


def _clock_reads(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner = node.func.value
            name = owner.id if isinstance(owner, ast.Name) else getattr(owner, "attr", "")
            if node.func.attr in CLOCK_ATTRIBUTES and name in {"datetime", "date", "time", "dt"}:
                call = f"{name}.{node.func.attr}()"
                if call not in DURATION_READS.get(path.name, set()):
                    hits.append(f"{path.name}:{node.lineno} {call}")
        if isinstance(node, ast.ImportFrom) and node.module == "time":
            hits.append(f"{path.name}:{node.lineno} from time import ...")
    return hits


def test_no_rule_extractor_stage_or_provider_reads_the_clock() -> None:
    files = [p for part in PURE for p in sorted((SRC / part).rglob("*.py"))]
    assert len(files) > 20
    assert [hit for path in files for hit in _clock_reads(path)] == []


def test_the_clock_is_read_only_where_it_is_expected() -> None:
    """Intake, the runner's timestamps, event times, log lines, the heartbeat, the seed,
    and the API's clock: tokens, the sign-in window, review actions, GraphQL, WebSocket."""
    readers = sorted(
        str(path.relative_to(SRC)).replace("\\", "/")
        for path in SRC.rglob("*.py")
        if "tools/synth" not in str(path).replace("\\", "/") and _clock_reads(path)
    )
    assert readers == [
        "api/auth.py",  # token issue time
        "api/graphql/context.py",
        "api/rest/auth.py",  # sign-in rate-limit window
        "api/rest/documents.py",
        "api/ws.py",
        "liveness.py",
        "log.py",
        "messaging/messages.py",
        "pipeline/runner.py",
        "review/actions.py",
        "review/assignments.py",  # current business date for overdue reviews
        "tools/seed.py",
    ]


# ------------------------------------------------------------ the handler's verdict


class _NoDuplicates:
    async def invoice_supplier_findings(self, invoice: object, *, exclude: uuid.UUID) -> tuple[()]:
        return ()

    async def invoice_duplicates(
        self, *, seller_nip: str, number: str, exclude: uuid.UUID
    ) -> Sequence[uuid.UUID]:
        return []

    async def trainee_enrolments(self, *, trainee_number: str) -> Sequence[TraineeEnrolment]:
        return []

    async def course_known(self, *, course_code: str) -> bool:
        return False


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        postgres_password=SecretStr("x"),
        rabbitmq_password=SecretStr("x"),
        jwt_secret=SecretStr("j" * 32),
        webhook_hmac_secret=SecretStr("w" * 32),
        data_dir=tmp_path,
    )


def _invoice(issue_date: str) -> dict[str, Any]:
    return {
        "number": "FV/1/2026",
        "issue_date": issue_date,
        "sale_date": issue_date,
        "place_of_issue": None,
        "currency": "PLN",
        "seller": {
            "name": "Sprzedawca",
            "nip": "5260250274",
            "address_line1": "ul. A 1",
            "address_line2": "00-001 Warszawa",
            "country_code": "PL",
        },
        "buyer": {
            "name": "Centrum Szkoleń Zawodowych Wektra",
            "nip": "5832741092",
            "address_line1": "ul. Wektorowa 12",
            "address_line2": "90-361 Łódź",
            "country_code": "PL",
        },
        "lines": [
            {
                "position": 1,
                "name": "Usługa",
                "unit": "szt.",
                "quantity": "1",
                "unit_net_price": "100.00",
                "net_value": "100.00",
                "vat_rate": "23",
            }
        ],
        "rate_totals": [{"rate": "23", "net": "100.00", "vat": "23.00"}],
        "total_net": "100.00",
        "total_vat": "23.00",
        "total_gross": "123.00",
        "payment": {
            "due_date": None,
            "form": None,
            "bank_account": None,
            "paid": True,
            "payment_date": issue_date,
        },
        "exemption_basis": None,
    }


def _snapshot(issue_date: str, reference: date, tmp_path: Path) -> DocumentSnapshot:
    return DocumentSnapshot(
        id=uuid.uuid4(),
        sha256="a" * 64,
        original_filename="x.xml",
        stored_path="documents/aa/x.xml",
        content_type="application/xml",
        size_bytes=1,
        content_kind=ContentKind.XML,
        doc_type=DocType.INVOICE,
        department=None,
        status=DocumentStatus.EXTRACTED,
        source_text=None,
        extracted=_invoice(issue_date),
        final=None,
        reference_date=reference,
        version=4,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


async def _verdict(
    snapshot: DocumentSnapshot, tmp_path: Path
) -> tuple[object, list[tuple[Any, ...]]]:
    ctx = StageContext(
        stage=Stage.VALIDATE,
        attempt=1,
        correlation_id=uuid.uuid4(),
        settings=_settings(tmp_path),
        lookups=_NoDuplicates(),
    )
    result = await ValidateStage()(ctx, snapshot)
    findings = [
        (f.code, f.passed, f.kind, f.field, f.params, f.field_state)
        for f in getattr(result, "findings", ())
    ]
    return getattr(result, "status", result), findings


async def test_the_same_snapshot_gives_the_same_verdict_every_time(tmp_path: Path) -> None:
    snapshot = _snapshot("2026-03-10", date(2026, 3, 10), tmp_path)
    first = await _verdict(snapshot, tmp_path)
    assert first[0] is DocumentStatus.APPROVED
    assert await _verdict(snapshot, tmp_path) == first
    assert await _verdict(dataclasses.replace(snapshot, id=uuid.uuid4()), tmp_path) == first


@pytest.mark.parametrize(
    ("issue", "reference", "late"),
    [
        ("2026-03-10", date(2026, 3, 10), False),  # issued on the intake day
        ("2026-03-10", date(2026, 3, 11), False),
        ("2026-03-10", date(2030, 1, 1), False),  # processed years later: still fine
        ("2026-03-10", date(2026, 3, 9), True),  # issued after the intake day
        ("2026-12-31", date(2026, 12, 30), True),
        ("2027-01-01", date(2026, 12, 31), True),  # year boundary
    ],
)
async def test_only_the_reference_date_decides_the_issue_date_rule(
    tmp_path: Path, issue: str, reference: date, late: bool
) -> None:
    status, findings = await _verdict(_snapshot(issue, reference, tmp_path), tmp_path)
    issue_rule = [f for f in findings if f[0] == "issue_date"]
    assert [f[1] for f in issue_rule] == [not late]
    assert (status is DocumentStatus.NEEDS_REVIEW) == late


def test_the_reference_date_is_the_warsaw_calendar_day_of_the_instant() -> None:
    assert intake_reference_date(datetime(2026, 12, 31, 23, 0, tzinfo=UTC)) == date(2027, 1, 1)
    assert intake_reference_date(datetime(2026, 12, 31, 22, 59, 59, tzinfo=UTC)) == date(
        2026, 12, 31
    )
    assert intake_reference_date(datetime(2026, 6, 30, 22, 0, tzinfo=UTC)) == date(2026, 7, 1)
    with pytest.raises(ValueError, match="aware"):
        intake_reference_date(datetime(2026, 1, 1))
