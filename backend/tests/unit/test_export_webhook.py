"""The invoice webhook client: payload, signature, classification of every answer.

The signature is checked against the formula of docs/webhook.md written out here
independently: hex(HMAC-SHA256(key=secret, msg=timestamp + "." + raw body)).
"""

import asyncio
import hashlib
import hmac
import json
import os
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.export.data import rfc3339
from digital_mailroom.export.schedule import DELIVERY_NAMESPACE, delivery_id_for
from digital_mailroom.export.webhook import (
    DELIVERED_STATUSES,
    WEBHOOK_BUSY,
    WEBHOOK_REJECTED,
    WEBHOOK_SERVER_ERROR,
    WEBHOOK_TIMEOUT,
    WEBHOOK_UNEXPECTED_RESPONSE,
    WEBHOOK_UNEXPECTED_STATUS,
    WEBHOOK_UNREACHABLE,
    DeliveryOutcome,
    WebhookDelivery,
    WebhookSender,
    build_payload,
    classify_response,
    encode_body,
    parse_retry_after,
    receiver_code,
    sign,
)

SECRET = "test-webhook-secret-not-for-production-0123456789"  # noqa: S105
URL = "http://accounting-mock:8080/api/invoices"
NOW = 1_795_852_800
DOCUMENT_ID = uuid.UUID("0f1d7c1e-58a4-4b8e-9d1a-6c3b2f9e4a10")

INVOICE: dict[str, Any] = {
    "number": "FV/2026/11/0153",
    "issue_date": "2026-11-18",
    "sale_date": "2026-11-18",
    "place_of_issue": "Poznań",
    "seller": {
        "name": "Biuro Serwis Sp. z o.o.",
        "nip": "7792433421",
        "address_line1": "ul. Głogowska 12",
        "address_line2": "60-101 Poznań",
    },
    "buyer": {
        "name": "Centrum Szkoleń Zawodowych Wektra",
        "nip": "5832741092",
        "address_line1": "ul. Wektorowa 12",
        "address_line2": "90-361 Łódź",
    },
    "lines": [
        {
            "position": 1,
            "name": "Papier ksero A4, karton",
            "unit": "szt.",
            "quantity": "4",
            "unit_net_price": "112.50",
            "net_value": "450.00",
            "vat_rate": "23",
        }
    ],
    "rate_totals": [{"rate": "23", "net": "450.00", "vat": "103.50"}],
    "total_net": "450.00",
    "total_vat": "103.50",
    "total_gross": "553.50",
    "payment": {
        "due_date": "2026-12-02",
        "form": "6",
        "bank_account": "61109010140000071219812874",
        "paid": False,
    },
}


def delivery(**changes: Any) -> WebhookDelivery:
    values: dict[str, Any] = {
        "document_id": DOCUMENT_ID,
        "delivery_id": delivery_id_for(DOCUMENT_ID),
        "received_at": datetime(2026, 11, 20, 8, 15, 2, tzinfo=UTC),
        "approved_at": datetime(
            2026, 11, 20, 8, 16, 40, 512000, tzinfo=timezone(timedelta(hours=1))
        ),
        "approved_by": "anna.nowak@wektra.example",
        "invoice": Invoice.model_validate(INVOICE),
    }
    values.update(changes)
    return WebhookDelivery(**values)


def expected_signature(timestamp: str, body: bytes, secret: str = SECRET) -> str:
    message = timestamp.encode() + b"." + body
    return "sha256=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


class Recorder:
    """An httpx transport that records requests and answers from a script."""

    def __init__(self, *answers: httpx.Response | Exception) -> None:
        self.requests: list[httpx.Request] = []
        self._answers = list(answers)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self._answers.pop(0) if len(self._answers) > 1 else self._answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def sender(
    transport: httpx.AsyncBaseTransport,
    *,
    clock: Callable[[], float] = lambda: NOW,
    timeout: float = 5.0,
) -> WebhookSender:
    return WebhookSender(url=URL, secret=SECRET, timeout=timeout, transport=transport, clock=clock)


# ------------------------------------------------------------------------- payload


def test_payload_follows_the_contract() -> None:
    payload = build_payload(delivery())
    assert list(payload) == [
        "event",
        "documentId",
        "receivedAt",
        "approvedAt",
        "approvedBy",
        "invoice",
    ]
    assert payload["event"] == "invoice.approved"
    assert payload["documentId"] == str(DOCUMENT_ID)
    assert payload["receivedAt"] == "2026-11-20T08:15:02.000Z"
    assert payload["approvedAt"] == "2026-11-20T07:16:40.512Z"  # +01:00 -> UTC
    assert payload["approvedBy"] == "anna.nowak@wektra.example"
    invoice = payload["invoice"]
    assert invoice == {
        "number": "FV/2026/11/0153",
        "issueDate": "2026-11-18",
        "saleDate": "2026-11-18",
        "placeOfIssue": "Poznań",
        "currency": "PLN",
        "seller": {
            "name": "Biuro Serwis Sp. z o.o.",
            "nip": "7792433421",
            "addressLine1": "ul. Głogowska 12",
            "addressLine2": "60-101 Poznań",
            "countryCode": "PL",
        },
        "buyer": {
            "name": "Centrum Szkoleń Zawodowych Wektra",
            "nip": "5832741092",
            "addressLine1": "ul. Wektorowa 12",
            "addressLine2": "90-361 Łódź",
            "countryCode": "PL",
        },
        "lines": [
            {
                "position": 1,
                "name": "Papier ksero A4, karton",
                "unit": "szt.",
                "quantity": "4",
                "unitNetPrice": "112.50",
                "netValue": "450.00",
                "vatRate": "23",
            }
        ],
        "rateTotals": [{"rate": "23", "net": "450.00", "vat": "103.50"}],
        "totalNet": "450.00",
        "totalVat": "103.50",
        "totalGross": "553.50",
        "payment": {
            "dueDate": "2026-12-02",
            "form": "6",
            "bankAccount": "61109010140000071219812874",
            "paid": False,
            "paymentDate": None,
        },
        "exemptionBasis": None,
    }


def test_amounts_are_strings_never_json_numbers() -> None:
    def walk(value: object) -> None:
        assert not isinstance(value, float)
        if isinstance(value, dict):
            for item in value.values():
                walk(item)
        if isinstance(value, list):
            for item in value:
                walk(item)

    payload = build_payload(delivery())
    walk(payload)
    assert isinstance(payload["invoice"]["lines"][0]["position"], int)


def test_small_unit_prices_use_fixed_decimal_notation() -> None:
    line = {**INVOICE["lines"][0], "unit_net_price": "0.00000001"}
    invoice = Invoice.model_validate({**INVOICE, "lines": [line]})
    payload = build_payload(delivery(invoice=invoice))
    assert payload["invoice"]["lines"][0]["unitNetPrice"] == "0.00000001"


def test_automatic_approval_has_no_reviewer() -> None:
    assert build_payload(delivery(approved_by=None))["approvedBy"] is None


def test_body_is_compact_utf8_json_and_byte_stable() -> None:
    body = encode_body(build_payload(delivery()))
    # The serialisation of the contract's sender sketch.
    sketch = json.dumps(build_payload(delivery()), ensure_ascii=False, separators=(",", ":"))
    assert body == sketch.encode()
    assert b"\n" not in body and b'":' in body and b'": ' not in body
    assert "Łódź".encode() in body  # ensure_ascii=False
    assert json.loads(body) == build_payload(delivery())
    assert encode_body(build_payload(delivery())) == body


def test_naive_datetimes_are_refused() -> None:
    with pytest.raises(ValueError, match="time-zone aware"):
        delivery(approved_at=datetime(2026, 11, 20, 8, 0))


def test_rfc3339_is_utc_with_milliseconds() -> None:
    assert rfc3339(datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)) == "2026-01-02T03:04:05.678Z"


# ----------------------------------------------------------------------- signature


def test_signature_matches_the_contract_formula() -> None:
    body = b'{"event":"invoice.approved"}'
    assert sign(SECRET, "1795852800", body) == expected_signature("1795852800", body)
    assert sign(SECRET, "1795852800", body) != sign(SECRET, "1795852801", body)
    assert sign(SECRET, "1795852800", body) != sign(SECRET + "x", "1795852800", body)


def test_signature_of_a_known_vector() -> None:
    # Computed outside Python: printf '%s' '1700000000.{}' | openssl dgst -sha256 -hmac key
    assert sign("key", "1700000000", b"{}") == (
        "sha256=9d713ed406bb7076d4123f0dc2c39d2df5c654ed4b0cd56b52c8b4c940bd63ae"
    )
    assert len(sign("key", "1", b"")) == len("sha256=") + 64


# The vector shared with the receiver's PHPUnit suite (accounting-mock/tests/Fixtures): the
# sender must produce exactly this body and signature, and the receiver must accept them.
# compose.test.yaml mounts it at /webhook-fixtures; a checkout has it next to backend/.
SHARED_VECTOR_CANDIDATES = (
    Path(os.environ.get("WEBHOOK_FIXTURES", "/webhook-fixtures")) / "webhook-signature-v1.json",
    Path(__file__).resolve().parents[3]
    / "accounting-mock"
    / "tests"
    / "Fixtures"
    / "webhook-signature-v1.json",
)
SHARED_VECTOR = next((path for path in SHARED_VECTOR_CANDIDATES if path.is_file()), None)


@pytest.mark.skipif(SHARED_VECTOR is None, reason="the shared webhook fixture is not mounted")
async def test_the_sender_produces_the_vector_shared_with_the_receiver() -> None:
    assert SHARED_VECTOR is not None
    vector = json.loads(SHARED_VECTOR.read_text(encoding="utf-8"))
    given = vector["delivery"]
    shared = WebhookDelivery(
        document_id=uuid.UUID(given["documentId"]),
        delivery_id=uuid.UUID(given["deliveryId"]),
        received_at=datetime.fromisoformat(given["receivedAt"]),
        approved_at=datetime.fromisoformat(given["approvedAt"]),
        approved_by=given["approvedBy"],
        invoice=Invoice.model_validate(given["invoice"]),
    )
    recorder = Recorder(httpx.Response(201, json={"status": "accepted", "invoiceId": 1}))
    client = WebhookSender(
        url=URL,
        secret=vector["secret"],
        timeout=5,
        transport=recorder.transport(),
        clock=lambda: int(vector["timestamp"]),
    )

    assert (await client.send(shared)).outcome is DeliveryOutcome.DELIVERED
    [request] = recorder.requests
    assert request.content == vector["body"].encode("utf-8")
    assert request.headers["x-mailroom-timestamp"] == vector["timestamp"]
    assert request.headers["x-mailroom-delivery"] == vector["deliveryId"]
    assert request.headers["x-mailroom-signature"] == vector["signature"]
    body = vector["body"].encode("utf-8")
    assert sign(vector["secret"], vector["timestamp"], body) == vector["signature"]
    assert expected_signature(vector["timestamp"], body, vector["secret"]) == vector["signature"]


async def test_request_headers_and_signature() -> None:
    recorder = Recorder(httpx.Response(201, json={"status": "accepted", "invoiceId": 12}))
    result = await sender(recorder.transport()).send(delivery())

    assert result.outcome is DeliveryOutcome.DELIVERED
    assert result.http_status == 201
    [request] = recorder.requests
    assert request.method == "POST"
    assert str(request.url) == URL
    assert request.headers["content-type"] == "application/json"
    assert request.headers["x-mailroom-delivery"] == str(delivery_id_for(DOCUMENT_ID))
    assert request.headers["x-mailroom-timestamp"] == str(NOW)
    body = request.content
    assert request.headers["x-mailroom-signature"] == expected_signature(str(NOW), body)
    assert json.loads(body) == build_payload(delivery())


async def test_every_attempt_has_the_same_delivery_and_body_but_a_fresh_signature() -> None:
    times = iter([NOW, NOW + 35])
    recorder = Recorder(
        httpx.Response(503), httpx.Response(200, json={"status": "duplicate_delivery"})
    )
    client = sender(recorder.transport(), clock=lambda: next(times))
    first = await client.send(delivery())
    second = await client.send(delivery())

    assert first.outcome is DeliveryOutcome.RETRY
    assert second.outcome is DeliveryOutcome.DELIVERED
    one, two = recorder.requests
    assert one.headers["x-mailroom-delivery"] == two.headers["x-mailroom-delivery"]
    assert one.content == two.content
    assert one.headers["x-mailroom-timestamp"] == str(NOW)
    assert two.headers["x-mailroom-timestamp"] == str(NOW + 35)
    assert one.headers["x-mailroom-signature"] != two.headers["x-mailroom-signature"]
    assert two.headers["x-mailroom-signature"] == expected_signature(str(NOW + 35), two.content)


def test_delivery_id_is_stable_and_per_document() -> None:
    other = uuid.uuid4()
    assert delivery_id_for(DOCUMENT_ID) == delivery_id_for(DOCUMENT_ID)
    assert delivery_id_for(DOCUMENT_ID) != delivery_id_for(other)
    assert delivery_id_for(DOCUMENT_ID) == uuid.uuid5(DELIVERY_NAMESPACE, str(DOCUMENT_ID))
    assert delivery_id_for(DOCUMENT_ID).version == 5


# ------------------------------------------------------------------ classification


@pytest.mark.parametrize("status", [200, 201, 202, 299])
@pytest.mark.parametrize("answer", ["accepted", "duplicate_delivery", "duplicate_document"])
def test_a_2xx_with_a_known_status_is_delivered(status: int, answer: str) -> None:
    body = json.dumps({"status": answer, "invoiceId": 12}).encode()
    result = classify_response(status, {}, body)
    assert result.outcome is DeliveryOutcome.DELIVERED
    assert (result.http_status, result.error_code) == (status, None)


@pytest.mark.parametrize(
    ("status", "body", "shown"),
    [
        (200, b"", "no known status"),
        (204, b"", "no known status"),
        (200, b"<html>OK</html>", "no known status"),
        (200, b'{"invoiceId": 12}', "no known status"),
        (200, b'["accepted"]', "no known status"),
        (200, b'{"status": "ACCEPTED"}', "no known status"),
        (201, b'{"status": "queued"}', "status queued"),
        (200, b'{"status": "rejected", "secret": "x"}', "status rejected"),
    ],
)
def test_a_2xx_without_a_known_status_is_a_permanent_misconfiguration(
    status: int, body: bytes, shown: str
) -> None:
    result = classify_response(status, {}, body)
    assert result.outcome is DeliveryOutcome.REJECTED
    assert (result.http_status, result.error_code) == (status, WEBHOOK_UNEXPECTED_RESPONSE)
    assert result.message == f"unexpected answer from the receiver: HTTP {status} with {shown}"


def test_the_delivered_statuses_are_those_of_the_contract() -> None:
    assert frozenset({"accepted", "duplicate_delivery", "duplicate_document"}) == (
        DELIVERED_STATUSES
    )


async def test_a_2xx_answer_body_decides_over_the_network() -> None:
    recorder = Recorder(httpx.Response(200, text="Welcome to nginx!"))
    result = await sender(recorder.transport()).send(delivery())
    assert result.outcome is DeliveryOutcome.REJECTED
    assert result.error_code == WEBHOOK_UNEXPECTED_RESPONSE
    assert result.http_status == 200


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (500, WEBHOOK_SERVER_ERROR),
        (502, WEBHOOK_SERVER_ERROR),
        (503, WEBHOOK_SERVER_ERROR),
        (504, WEBHOOK_SERVER_ERROR),
        (599, WEBHOOK_SERVER_ERROR),
        (408, WEBHOOK_BUSY),
        (425, WEBHOOK_BUSY),
        (429, WEBHOOK_BUSY),
    ],
)
def test_retryable_answers(status: int, code: str) -> None:
    result = classify_response(status, {}, b'{"code":"server_error"}')
    assert result.outcome is DeliveryOutcome.RETRY
    assert (result.http_status, result.error_code) == (status, code)


@pytest.mark.parametrize("status", [400, 401, 403, 404, 405, 409, 413, 415, 422, 451, 499])
def test_other_4xx_are_permanent(status: int) -> None:
    result = classify_response(status, {}, b'{"code":"signature_invalid"}')
    assert result.outcome is DeliveryOutcome.REJECTED
    assert (result.http_status, result.error_code) == (status, WEBHOOK_REJECTED)
    assert result.message == f"the receiver refused the invoice: HTTP {status} signature_invalid"


@pytest.mark.parametrize("status", [100, 301, 302, 307, 308])
def test_redirects_and_informational_answers_are_permanent(status: int) -> None:
    result = classify_response(status, {}, b"")
    assert result.outcome is DeliveryOutcome.REJECTED
    assert result.error_code == WEBHOOK_UNEXPECTED_STATUS


@pytest.mark.parametrize(
    ("status", "header", "expected"),
    [
        (429, "120", 120.0),
        (503, "7", 7.0),
        (503, " 30 ", 30.0),
        (429, "999999", 3600.0),
        (500, "60", None),  # only 429 and 503 carry it
        (429, "Wed, 21 Oct 2026 07:28:00 GMT", None),
        (429, "-5", None),
        (429, None, None),
    ],
)
def test_retry_after(status: int, header: str | None, expected: float | None) -> None:
    headers = {} if header is None else {"retry-after": header}
    assert classify_response(status, headers, b"").retry_after == expected


def test_parse_retry_after() -> None:
    assert parse_retry_after("0") == 0.0
    assert parse_retry_after("") is None
    assert parse_retry_after("1.5") is None
    assert parse_retry_after("²") is None
    assert parse_retry_after("9" * 5000) == 3600.0
    assert parse_retry_after("0" * 5000 + "60") == 60.0


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (b'{"code":"signature_invalid"}', "signature_invalid"),
        (b'{"code":"invalid_payload","details":{"errors":[]}}', "invalid_payload"),
        (b'{"code":"Not A Code <script>"}', None),
        (b'{"code": 12}', None),
        (b"[1, 2]", None),
        (b"<html>Bad Gateway</html>", None),
        (b"\xff\xfe", None),
        (b"", None),
    ],
)
def test_receiver_code_is_used_only_when_it_looks_like_one(body: bytes, code: str | None) -> None:
    assert receiver_code(body) == code


def test_an_error_message_never_echoes_the_body() -> None:
    body = b'{"code":"invalid_payload","details":{"errors":[{"path":"invoice.seller.nip"}]}}'
    result = classify_response(422, {}, body)
    assert result.message == "the receiver refused the invoice: HTTP 422 invalid_payload"
    assert "seller" not in result.message


# --------------------------------------------------------------- network failures


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (httpx.ConnectError("refused"), WEBHOOK_UNREACHABLE),
        (httpx.ReadError("reset"), WEBHOOK_UNREACHABLE),
        (httpx.RemoteProtocolError("broken"), WEBHOOK_UNREACHABLE),
        (httpx.ConnectTimeout("slow"), WEBHOOK_TIMEOUT),
        (httpx.ReadTimeout("slow"), WEBHOOK_TIMEOUT),
    ],
)
async def test_network_errors_are_retried(error: Exception, code: str) -> None:
    result = await sender(Recorder(error).transport()).send(delivery())
    assert result.outcome is DeliveryOutcome.RETRY
    assert result.error_code == code
    assert result.http_status is None


async def test_a_receiver_slower_than_the_timeout_is_a_timeout() -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(201)

    started = asyncio.get_running_loop().time()
    result = await sender(httpx.MockTransport(slow), timeout=0.2).send(delivery())
    assert asyncio.get_running_loop().time() - started < 2
    assert result.outcome is DeliveryOutcome.RETRY
    assert result.error_code == WEBHOOK_TIMEOUT
    assert "0.2 s" in result.message


async def test_redirects_are_not_followed() -> None:
    recorder = Recorder(httpx.Response(307, headers={"location": "http://elsewhere.example/x"}))
    result = await sender(recorder.transport()).send(delivery())
    assert result.outcome is DeliveryOutcome.REJECTED
    assert len(recorder.requests) == 1


async def test_a_huge_error_body_is_read_only_partly() -> None:
    recorder = Recorder(httpx.Response(400, content=b'{"code":"x"' + b" " * (1024 * 1024) + b"}"))
    result = await sender(recorder.transport()).send(delivery())
    assert result.outcome is DeliveryOutcome.REJECTED
    assert result.message == "the receiver refused the invoice: HTTP 400"


def test_sender_refuses_bad_configuration() -> None:
    with pytest.raises(ValueError, match="timeout"):
        WebhookSender(url=URL, secret=SECRET, timeout=0)
    with pytest.raises(ValueError, match="secret"):
        WebhookSender(url=URL, secret="", timeout=1)
