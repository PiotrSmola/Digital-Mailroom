"""Acceptance tests for the export fixes of the 08 review round.

- `render_xml` always produces a file that validates against docs/export-xml.xsd, however
  many duplicate line positions or duplicate documents the input holds (a seeded,
  property-style sweep);
- every exported timestamp (CSV `approved_at`, XML `approved-at`, webhook `approvedAt` and
  `receivedAt`) is RFC 3339 in UTC with milliseconds and a `Z`;
- a 2xx webhook answer with an unknown `status` is a permanent `webhook_unexpected_response`
  (also through the export stage);
- an invoice of 1000 lines is accepted, one of 1001 is refused.
"""

import copy
import csv
import io
import os
import random
import re
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

import httpx
import pydantic
import pytest
from lxml import etree

from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department
from digital_mailroom.domain.document import ContentKind, DocType
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.domain.types.invoice import MAX_LINES, Invoice
from digital_mailroom.export.csv import COLUMNS, render_csv
from digital_mailroom.export.data import ExportedInvoice, build_export, rfc3339
from digital_mailroom.export.webhook import (
    WEBHOOK_UNEXPECTED_RESPONSE,
    DeliveryOutcome,
    WebhookDelivery,
    WebhookSender,
    build_payload,
)
from digital_mailroom.export.xml import NAMESPACE, export_xml, render_xml
from digital_mailroom.pipeline.contracts import (
    Approval,
    DocumentLookups,
    DocumentSnapshot,
    Fail,
    StageContext,
)
from digital_mailroom.pipeline.stages.export import ExportStage

XSD_CANDIDATES = (
    Path(os.environ.get("EXPORT_XSD", "/docs/export-xml.xsd")),
    Path(__file__).resolve().parents[3] / "docs" / "export-xml.xsd",
)
XSD_PATH = next((path for path in XSD_CANDIDATES if path.is_file()), None)
needs_xsd = pytest.mark.skipif(
    XSD_PATH is None, reason="docs/export-xml.xsd is not mounted (expected at /docs)"
)

# The one timestamp format of every export.
RFC3339_MS_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
RANGE = {"date_from": date(2026, 3, 1), "date_to": date(2026, 3, 31)}

SELLER = {
    "name": "Biuro Serwis Sp. z o.o.",
    "nip": "7792433421",
    "address_line1": "ul. Głogowska 12",
    "address_line2": "60-101 Poznań",
    "country_code": "PL",
}
BUYER = {
    "name": "Centrum Szkoleń Zawodowych Wektra",
    "nip": "5832741092",
    "address_line1": "ul. Wektorowa 12",
    "address_line2": "90-361 Łódź",
    "country_code": "PL",
}


def line(position: int, net: str = "100.00") -> dict[str, Any]:
    return {
        "position": position,
        "name": f"Pozycja {position}",
        "unit": "szt.",
        "quantity": "1",
        "unit_net_price": net,
        "net_value": net,
        "vat_rate": "23",
    }


def invoice_data(positions: Sequence[int] = (1,), **changes: Any) -> dict[str, Any]:
    """A valid invoice with one line per entry of `positions` (repeats allowed)."""
    count = len(positions)
    net = f"{100 * count}.00"
    vat = f"{23 * count}.00"
    gross = f"{123 * count}.00"
    data: dict[str, Any] = {
        "number": "FV/2026/03/0153",
        "issue_date": "2026-03-12",
        "sale_date": "2026-03-10",
        "place_of_issue": "Poznań",
        "currency": "PLN",
        "seller": copy.deepcopy(SELLER),
        "buyer": copy.deepcopy(BUYER),
        "lines": [line(position) for position in positions],
        "rate_totals": [{"rate": "23", "net": net, "vat": vat}],
        "total_net": net,
        "total_vat": vat,
        "total_gross": gross,
        "payment": {
            "due_date": "2026-03-26",
            "form": "6",
            "bank_account": "61109010140000071219812874",
            "paid": False,
            "payment_date": None,
        },
        "exemption_basis": None,
    }
    data.update(changes)
    return data


def exported(
    document_id: uuid.UUID,
    *,
    received_at: datetime = datetime(2026, 3, 16, 9, tzinfo=UTC),
    approved_at: datetime | None = None,
    approved_by: str | None = None,
    positions: Sequence[int] = (1,),
    **changes: Any,
) -> ExportedInvoice:
    return ExportedInvoice(
        document_id=document_id,
        invoice=Invoice.model_validate(invoice_data(positions, **changes)),
        received_date=received_at.date(),
        received_at=received_at,
        approved_at=approved_at or received_at,
        approved_by=approved_by,
    )


def xsd() -> etree.XMLSchema:
    assert XSD_PATH is not None
    return etree.XMLSchema(etree.parse(str(XSD_PATH)))


def assert_valid(document: bytes) -> etree._Element:
    root = etree.fromstring(document)
    schema = xsd()
    assert schema.validate(root), str(schema.error_log)
    return root


def exported_ids(root: etree._Element) -> list[str]:
    return [node.get("document-id") or "" for node in root.iter(f"{{{NAMESPACE}}}invoice")]


# ------------------------------------------------------------------- XML and the XSD


@needs_xsd
@pytest.mark.parametrize("seed", range(60))
def test_xml_always_validates_with_duplicate_positions_and_documents(seed: int) -> None:
    """Random invoices, many with repeated line positions, with document ids drawn from a
    small pool (so the same document appears several times): the file is valid, each
    document appears once, every invoice in it has unique positions, and no document that
    had a usable invoice is lost."""
    rng = random.Random(seed)
    pool = [uuid.UUID(int=0x1000 + index, version=4) for index in range(rng.randint(1, 6))]
    items: list[ExportedInvoice] = []
    for index in range(rng.randint(0, 12)):
        positions = [rng.randint(1, 4) for _ in range(rng.randint(1, 6))]
        items.append(
            exported(
                rng.choice(pool),
                received_at=datetime(
                    2026, 3, 1 + rng.randint(0, 29), rng.randint(0, 23), tzinfo=UTC
                )
                + timedelta(seconds=index),
                positions=positions,
                number=f"FV/{seed}/{index}",
            )
        )

    root = assert_valid(render_xml(items, **RANGE))

    exported_list = exported_ids(root)
    assert len(exported_list) == len(set(exported_list)), "a document is in the file twice"
    for node in root.iter(f"{{{NAMESPACE}}}invoice"):
        positions = [p.text for p in node.iter(f"{{{NAMESPACE}}}position")]
        assert len(positions) == len(set(positions)), "an invoice repeats a line position"
    usable = {
        str(item.document_id)
        for item in items
        if len({row.position for row in item.invoice.lines}) == len(item.invoice.lines)
    }
    assert usable <= set(exported_list), "a document with a valid invoice was dropped"
    assert set(exported_list) <= {str(item.document_id) for item in items}


@needs_xsd
def test_xml_with_only_unusable_invoices_is_an_empty_valid_file() -> None:
    items = [exported(uuid.UUID(int=index + 1), positions=(1, 1)) for index in range(3)]

    root = assert_valid(render_xml(items, **RANGE))

    assert exported_ids(root) == []


@needs_xsd
def test_xml_of_an_empty_export_validates() -> None:
    assert_valid(render_xml([], **RANGE))


@needs_xsd
def test_xml_keeps_a_valid_copy_of_a_document_after_an_unusable_one() -> None:
    document_id = uuid.UUID(int=77)
    broken = exported(document_id, positions=(2, 2), received_at=datetime(2026, 3, 5, tzinfo=UTC))
    good = exported(
        document_id, positions=(1, 2), received_at=datetime(2026, 3, 6, tzinfo=UTC), number="OK/1"
    )

    root = assert_valid(render_xml([good, broken], **RANGE))

    assert exported_ids(root) == [str(document_id)]
    assert [n.text for n in root.iter(f"{{{NAMESPACE}}}number")] == ["OK/1"]


@needs_xsd
def test_xml_with_hostile_text_and_large_invoices_validates() -> None:
    hostile = exported(
        uuid.UUID(int=5),
        approved_by="reviewer\x07@wektra.example",
        seller={**SELLER, "name": "Firma ￾ <&> \"cytat\" 'apostrof'"},
        number="FV/\u00a01&2",
        positions=tuple(range(1, MAX_LINES + 1)),
    )
    root = assert_valid(render_xml([hostile], **RANGE))
    assert len(list(root.iter(f"{{{NAMESPACE}}}line"))) == MAX_LINES


@needs_xsd
def test_export_xml_of_a_whole_export_validates_and_reports_what_it_left_out() -> None:
    items = [
        exported(uuid.UUID(int=1), positions=(1, 2, 3)),
        exported(uuid.UUID(int=2), positions=(4, 4)),
    ]

    document = export_xml(build_export(items, **RANGE))

    assert exported_ids(assert_valid(document)) == [str(uuid.UUID(int=1))]


# --------------------------------------------------------------------- timestamps

MOMENTS = [
    datetime(2026, 3, 16, 9, tzinfo=UTC),
    datetime(2026, 3, 16, 9, 0, 0, 123456, tzinfo=UTC),
    datetime(2026, 3, 16, 9, 0, 0, 999999, tzinfo=UTC),
    datetime(2026, 3, 16, 9, 0, 0, 1, tzinfo=UTC),
    datetime(2026, 3, 16, 11, 30, 5, 5000, tzinfo=timezone(timedelta(hours=2))),
    datetime(2026, 3, 16, 3, 30, tzinfo=timezone(timedelta(hours=-5, minutes=-30))),
    datetime(2026, 7, 1, 0, 0, 0, tzinfo=ZoneInfo("Europe/Warsaw")),
    datetime(2026, 12, 31, 23, 59, 59, 999000, tzinfo=ZoneInfo("Pacific/Auckland")),
]


@pytest.mark.parametrize("moment", MOMENTS, ids=lambda moment: moment.isoformat())
def test_every_exported_timestamp_has_one_format(moment: datetime) -> None:
    item = exported(uuid.UUID(int=9), received_at=moment, approved_at=moment, approved_by="a@b.pl")
    received_date = date(2026, 3, 16)
    item = ExportedInvoice(
        document_id=item.document_id,
        invoice=item.invoice,
        received_date=received_date,
        received_at=moment,
        approved_at=moment,
        approved_by="a@b.pl",
    )

    rows = list(csv.reader(io.StringIO(render_csv([item]).decode("utf-8"), newline="")))
    cell = dict(zip(COLUMNS, rows[1], strict=True))["approved_at"]
    assert RFC3339_MS_Z.match(cell), cell

    root = etree.fromstring(
        render_xml([item], date_from=date(2026, 1, 1), date_to=date(2026, 12, 31))
    )
    attribute = next(root.iter(f"{{{NAMESPACE}}}invoice")).get("approved-at") or ""
    assert RFC3339_MS_Z.match(attribute), attribute

    payload = build_payload(
        WebhookDelivery(
            document_id=item.document_id,
            delivery_id=uuid.uuid4(),
            received_at=moment,
            approved_at=moment,
            approved_by="a@b.pl",
            invoice=item.invoice,
        )
    )
    assert RFC3339_MS_Z.match(payload["approvedAt"]), payload["approvedAt"]
    assert RFC3339_MS_Z.match(payload["receivedAt"]), payload["receivedAt"]
    # The same instant in every format.
    assert cell == attribute == payload["approvedAt"] == rfc3339(moment)
    assert datetime.fromisoformat(cell) == moment.replace(
        microsecond=moment.microsecond // 1000 * 1000
    )


def test_a_naive_timestamp_is_refused() -> None:
    with pytest.raises(ValueError, match="time-zone aware"):
        rfc3339(datetime(2026, 3, 16, 9))


@needs_xsd
def test_the_xml_attribute_of_every_moment_satisfies_the_schema() -> None:
    items = [
        exported(uuid.UUID(int=index + 1), received_at=moment, approved_at=moment)
        for index, moment in enumerate(MOMENTS)
    ]
    items = [
        ExportedInvoice(
            document_id=item.document_id,
            invoice=item.invoice,
            received_date=date(2026, 3, 16),
            received_at=item.received_at,
            approved_at=item.approved_at,
        )
        for item in items
    ]

    assert_valid(render_xml(items, date_from=date(2026, 1, 1), date_to=date(2026, 12, 31)))


# ------------------------------------------------------------------------- webhook

SECRET = "test-webhook-secret-not-for-production-0123456789"  # noqa: S105
URL = "http://accounting-mock:8080/api/invoices"
DOCUMENT_ID = uuid.UUID("0f1d7c1e-58a4-4b8e-9d1a-6c3b2f9e4a10")


def webhook_delivery() -> WebhookDelivery:
    return WebhookDelivery(
        document_id=DOCUMENT_ID,
        delivery_id=uuid.uuid4(),
        received_at=datetime(2026, 11, 20, 8, 15, 2, tzinfo=UTC),
        approved_at=datetime(2026, 11, 20, 8, 16, 40, tzinfo=UTC),
        approved_by=None,
        invoice=Invoice.model_validate(invoice_data()),
    )


def sender_answering(answer: httpx.Response) -> WebhookSender:
    transport = httpx.MockTransport(lambda request: answer)
    return WebhookSender(url=URL, secret=SECRET, timeout=5.0, transport=transport)


UNKNOWN_ANSWERS = [
    httpx.Response(200, json={"status": "queued"}),
    httpx.Response(200, json={"status": "ACCEPTED"}),
    httpx.Response(201, json={"status": "created"}),
    httpx.Response(202, json={"status": "pending"}),
    httpx.Response(200, json={"status": ""}),
    httpx.Response(200, json={"status": 1}),
    httpx.Response(200, json={"status": None}),
    httpx.Response(200, json={"ok": True}),
    httpx.Response(200, json=["accepted"]),
    httpx.Response(200, content=b"<html>login</html>", headers={"content-type": "text/html"}),
    httpx.Response(204),
    httpx.Response(200, content=b""),
]


@pytest.mark.parametrize(
    "answer", UNKNOWN_ANSWERS, ids=lambda a: f"{a.status_code}-{a.content[:20]!r}"
)
async def test_a_2xx_answer_with_an_unknown_status_is_a_permanent_rejection(
    answer: httpx.Response,
) -> None:
    result = await sender_answering(answer).send(webhook_delivery())

    assert result.outcome is DeliveryOutcome.REJECTED
    assert result.error_code == WEBHOOK_UNEXPECTED_RESPONSE == "webhook_unexpected_response"
    assert result.http_status == answer.status_code


@pytest.mark.parametrize("status", ["accepted", "duplicate_delivery", "duplicate_document"])
async def test_a_2xx_answer_with_a_known_status_is_delivered(status: str) -> None:
    result = await sender_answering(httpx.Response(200, json={"status": status})).send(
        webhook_delivery()
    )

    assert result.outcome is DeliveryOutcome.DELIVERED
    assert result.error_code is None


class _Lookups:
    async def approval(self, document_id: uuid.UUID) -> Approval:
        return Approval(approved_at=datetime(2026, 11, 20, 8, 16, 40, tzinfo=UTC), approved_by=None)


def snapshot() -> DocumentSnapshot:
    return DocumentSnapshot(
        id=DOCUMENT_ID,
        sha256="a" * 64,
        original_filename="invoice.xml",
        stored_path="documents/aa/" + "a" * 64 + ".xml",
        content_type="application/xml",
        size_bytes=1,
        content_kind=ContentKind.XML,
        doc_type=DocType.INVOICE,
        department=Department.ACCOUNTING,
        status=DocumentStatus.APPROVED,
        source_text=None,
        extracted=invoice_data(),
        final=invoice_data(),
        reference_date=date(2026, 11, 20),
        version=3,
        created_at=datetime(2026, 11, 20, 8, 15, 2, tzinfo=UTC),
    )


async def test_the_export_stage_fails_at_once_on_an_unknown_2xx_status(settings: Settings) -> None:
    stage = ExportStage(sender_answering(httpx.Response(200, json={"status": "weird"})))
    context = StageContext(
        stage=Stage.EXPORT,
        attempt=1,
        correlation_id=uuid.uuid4(),
        settings=settings,
        lookups=cast("DocumentLookups", _Lookups()),
    )

    result = await stage(context, snapshot())

    assert isinstance(result, Fail), result
    assert result.error_code == "webhook_unexpected_response"
    assert result.http_status == 200


# --------------------------------------------------------------------- 1000 lines


def test_an_invoice_of_exactly_1000_lines_is_accepted() -> None:
    invoice = Invoice.model_validate(invoice_data(tuple(range(1, 1001))))

    assert len(invoice.lines) == 1000 == MAX_LINES


def test_an_invoice_of_1001_lines_is_refused() -> None:
    with pytest.raises(pydantic.ValidationError, match="at most 1000 lines"):
        Invoice.model_validate(invoice_data(tuple(range(1, 1002))))


@needs_xsd
def test_a_1000_line_invoice_survives_the_xml_export() -> None:
    item = exported(uuid.UUID(int=3), positions=tuple(range(1, 1001)))

    root = assert_valid(render_xml([item], **RANGE))

    assert len(list(root.iter(f"{{{NAMESPACE}}}line"))) == 1000
