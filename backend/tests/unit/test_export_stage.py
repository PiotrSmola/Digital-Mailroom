"""The `export` stage handler without a database or broker: what each answer becomes."""

import json
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department
from digital_mailroom.domain.document import ContentKind, DocType
from digital_mailroom.domain.registry import INVOICE_SPEC, REGISTRY, Exporter
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.export import EXPORTABLE_TYPES, has_exporter
from digital_mailroom.export.schedule import delivery_id_for
from digital_mailroom.export.webhook import (
    WEBHOOK_REJECTED,
    WEBHOOK_SERVER_ERROR,
    WEBHOOK_UNEXPECTED_RESPONSE,
    WEBHOOK_UNREACHABLE,
    WebhookSender,
)
from digital_mailroom.pipeline.contracts import (
    Advance,
    Approval,
    DocumentSnapshot,
    Fail,
    Retry,
    StageContext,
)
from digital_mailroom.pipeline.stages import build_handlers
from digital_mailroom.pipeline.stages.export import (
    EXPORT_INVALID_DATA,
    NO_EXPORTER_FOR_TYPE,
    ExportStage,
)

SECRET = "s" * 40
APPROVED_AT = datetime(2026, 11, 20, 8, 16, 40, tzinfo=UTC)

INVOICE: dict[str, Any] = {
    "number": "FV/7/2026",
    "issue_date": "2026-11-18",
    "sale_date": "2026-11-18",
    "seller": {"name": "Biuro Serwis Sp. z o.o.", "nip": "7792433421", "address_line1": "ul. A 1"},
    "buyer": {"name": "Wektra", "nip": "5832741092", "address_line1": "ul. B 2"},
    "lines": [{"position": 1, "name": "Papier", "net_value": "100.00", "vat_rate": "23"}],
    "rate_totals": [{"rate": "23", "net": "100.00", "vat": "23.00"}],
    "total_net": "100.00",
    "total_vat": "23.00",
    "total_gross": "123.00",
    "payment": {},
}


class Lookups:
    def __init__(self, approved_by: str | None = None) -> None:
        self.approved_by = approved_by
        self.asked: list[uuid.UUID] = []

    async def invoice_duplicates(
        self, *, seller_nip: str, number: str, exclude: uuid.UUID
    ) -> Sequence[uuid.UUID]:
        return []

    async def approval(self, document_id: uuid.UUID) -> Approval:
        self.asked.append(document_id)
        return Approval(approved_at=APPROVED_AT, approved_by=self.approved_by)


def settings(tmp_path: Path) -> Settings:
    return Settings(
        postgres_password=SecretStr("x"),
        rabbitmq_password=SecretStr("x"),
        jwt_secret=SecretStr("j" * 32),
        webhook_hmac_secret=SecretStr(SECRET),
        data_dir=tmp_path,
    )


def snapshot(**changes: Any) -> DocumentSnapshot:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "sha256": "a" * 64,
        "original_filename": "fv.xml",
        "stored_path": f"documents/aa/{'a' * 64}.xml",
        "content_type": "application/xml",
        "size_bytes": 10,
        "content_kind": ContentKind.XML,
        "doc_type": DocType.INVOICE,
        "department": Department.ACCOUNTING,
        "status": DocumentStatus.APPROVED,
        "source_text": None,
        "extracted": INVOICE,
        "final": INVOICE,
        "reference_date": date(2026, 11, 20),
        "version": 6,
        "created_at": datetime(2026, 11, 20, 8, 15, tzinfo=UTC),
    }
    values.update(changes)
    return DocumentSnapshot(**values)


def context(tmp_path: Path, lookups: Any) -> StageContext:
    return StageContext(
        stage=Stage.EXPORT,
        attempt=1,
        correlation_id=uuid.uuid4(),
        settings=settings(tmp_path),
        lookups=lookups,
    )


def stage(*answers: httpx.Response | Exception) -> tuple[ExportStage, list[httpx.Request]]:
    requests: list[httpx.Request] = []
    queue = list(answers)

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    sender = WebhookSender(
        url="http://receiver.test/api/invoices",
        secret=SECRET,
        timeout=2,
        transport=httpx.MockTransport(handle),
    )
    return ExportStage(sender), requests


async def test_2xx_exports_the_document(tmp_path: Path) -> None:
    handler, requests = stage(httpx.Response(201, json={"status": "accepted", "invoiceId": 1}))
    document = snapshot()
    lookups = Lookups(approved_by="anna.nowak@wektra.example")
    result = await handler(context(tmp_path, lookups), document)

    assert result == Advance(DocumentStatus.EXPORTED, http_status=201)
    assert lookups.asked == [document.id]
    [request] = requests
    assert request.headers["x-mailroom-delivery"] == str(delivery_id_for(document.id))
    body = json.loads(request.content)
    assert body["documentId"] == str(document.id)
    assert body["approvedBy"] == "anna.nowak@wektra.example"
    assert body["approvedAt"] == "2026-11-20T08:16:40.000Z"
    assert body["receivedAt"] == "2026-11-20T08:15:00.000Z"
    assert body["invoice"]["totalGross"] == "123.00"


async def test_final_is_sent_rather_than_extracted(tmp_path: Path) -> None:
    handler, requests = stage(httpx.Response(200, json={"status": "duplicate_delivery"}))
    corrected = {**INVOICE, "number": "FV/7/2026/KOREKTA"}
    result = await handler(context(tmp_path, Lookups()), snapshot(final=corrected))
    assert isinstance(result, Advance)
    assert json.loads(requests[0].content)["invoice"]["number"] == "FV/7/2026/KOREKTA"


async def test_extracted_is_used_without_final(tmp_path: Path) -> None:
    handler, requests = stage(httpx.Response(201, json={"status": "accepted", "invoiceId": 2}))
    result = await handler(context(tmp_path, Lookups()), snapshot(final=None))
    assert isinstance(result, Advance)
    assert json.loads(requests[0].content)["invoice"]["number"] == "FV/7/2026"


async def test_a_2xx_without_a_known_status_fails(tmp_path: Path) -> None:
    handler, _ = stage(httpx.Response(200, text="<html>Default page</html>"))
    result = await handler(context(tmp_path, Lookups()), snapshot())
    assert result == Fail(
        WEBHOOK_UNEXPECTED_RESPONSE,
        "unexpected answer from the receiver: HTTP 200 with no known status",
        http_status=200,
    )


async def test_5xx_is_retried_with_its_status(tmp_path: Path) -> None:
    handler, _ = stage(
        httpx.Response(503, headers={"retry-after": "60"}, json={"code": "server_error"})
    )
    result = await handler(context(tmp_path, Lookups()), snapshot())
    assert isinstance(result, Retry)
    assert (result.error_code, result.http_status, result.retry_after) == (
        WEBHOOK_SERVER_ERROR,
        503,
        60.0,
    )


async def test_connection_error_is_retried_without_a_status(tmp_path: Path) -> None:
    handler, _ = stage(httpx.ConnectError("refused"))
    result = await handler(context(tmp_path, Lookups()), snapshot())
    assert isinstance(result, Retry)
    assert (result.error_code, result.http_status) == (WEBHOOK_UNREACHABLE, None)


async def test_4xx_fails_with_status_and_receiver_code(tmp_path: Path) -> None:
    handler, _ = stage(httpx.Response(401, json={"code": "signature_invalid"}))
    result = await handler(context(tmp_path, Lookups()), snapshot())
    assert result == Fail(
        WEBHOOK_REJECTED,
        "the receiver refused the invoice: HTTP 401 signature_invalid",
        http_status=401,
    )


@pytest.mark.parametrize("doc_type", [DocType.TRAINEE_REQUEST, DocType.CUSTOMER_EMAIL, None])
async def test_a_type_without_exporter_fails_without_a_request(
    tmp_path: Path, doc_type: DocType | None
) -> None:
    handler, requests = stage(httpx.Response(201))
    result = await handler(context(tmp_path, Lookups()), snapshot(doc_type=doc_type))
    assert isinstance(result, Fail)
    assert result.error_code == NO_EXPORTER_FOR_TYPE
    assert requests == []


async def test_invalid_approved_data_fails_without_a_request(tmp_path: Path) -> None:
    handler, requests = stage(httpx.Response(201))
    result = await handler(
        context(tmp_path, Lookups()), snapshot(final={"number": "x"}, extracted=None)
    )
    assert isinstance(result, Fail)
    assert result.error_code == EXPORT_INVALID_DATA
    assert requests == []


async def test_lookups_without_approval_are_a_bug(tmp_path: Path) -> None:
    class Plain:
        async def invoice_duplicates(
            self, *, seller_nip: str, number: str, exclude: uuid.UUID
        ) -> Sequence[uuid.UUID]:
            return []

    handler, requests = stage(httpx.Response(201))
    with pytest.raises(TypeError, match="ApprovalLookups"):
        await handler(context(tmp_path, Plain()), snapshot())
    assert requests == []


def test_only_invoices_have_an_exporter() -> None:
    assert frozenset({DocType.INVOICE}) == EXPORTABLE_TYPES
    assert INVOICE_SPEC.exporter is Exporter.WEBHOOK
    for doc_type, spec in REGISTRY.items():
        assert has_exporter(doc_type) is (spec.exporter is not None)
    assert has_exporter(DocType.INVOICE)
    assert not has_exporter(DocType.UNKNOWN)
    assert not has_exporter(None)


def test_build_handlers_registers_export(tmp_path: Path) -> None:
    handlers = build_handlers(settings(tmp_path))
    assert isinstance(handlers[Stage.EXPORT], ExportStage)
    assert set(handlers) == set(Stage)


@pytest.mark.parametrize(
    "make",
    [
        lambda: Advance(DocumentStatus.EXPORTED, http_status=99),
        lambda: Retry("x", "m", http_status=600),
        lambda: Fail("x", "m", http_status=True),
        lambda: Retry("x", "m", retry_after=-1),
        lambda: Retry("x", "m", retry_after=float("inf")),
    ],
)
def test_results_check_http_status_and_retry_after(make: Any) -> None:
    with pytest.raises(ValueError):
        make()
