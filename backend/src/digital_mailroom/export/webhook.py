"""The invoice webhook: one signed HTTP POST of an approved invoice (docs/webhook.md, v1).

    POST <WEBHOOK_URL>                      (default http://accounting-mock:8080/api/invoices)
    Content-Type: application/json
    X-Mailroom-Delivery: <delivery id>       the same for every attempt of one document
    X-Mailroom-Timestamp: <unix seconds>     fresh for every attempt
    X-Mailroom-Signature: sha256=<hex HMAC-SHA256(WEBHOOK_HMAC_SECRET, "<timestamp>.<raw body>")>

The body is serialised once per attempt from the same data (`encode_body`: compact JSON,
UTF-8, keys in a fixed order), so every attempt of one delivery sends byte-identical
bytes; only the timestamp and the signature change.

`WebhookSender.send` never raises for what the receiver or the network does; it returns
a `DeliveryResult` classified as the contract's "Retries (sender)" table says:

| What happened | Outcome | Code |
|---|---|---|
| 2xx with `status` `accepted`, `duplicate_delivery` or `duplicate_document` | delivered | |
| any other 2xx (no JSON, no `status`, another one) | rejected | `webhook_unexpected_response` |
| no answer within `WEBHOOK_TIMEOUT` | retry | `webhook_timeout` |
| connection refused or reset, DNS failure, broken answer | retry | `webhook_unreachable` |
| 408, 425, 429 | retry | `webhook_busy` |
| any 5xx | retry | `webhook_server_error` |
| any other 4xx | rejected (permanent) | `webhook_rejected` |
| 1xx, 3xx (redirects are not followed) | rejected (permanent) | `webhook_unexpected_status` |

On 429 and 503 a `Retry-After` header in seconds is passed on (`retry_after`); the stage
runner then waits at least that long when one of its retry delays allows it. A permanent
error's message carries the HTTP status and the receiver's error `code` (or the `status`
of an unexpected 2xx), never the rest of its body.
"""

import asyncio
import dataclasses
import enum
import hashlib
import hmac
import json
import re
import time
import uuid
from collections.abc import Callable, Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any, Final

import httpx

from digital_mailroom import __version__
from digital_mailroom.config import Settings
from digital_mailroom.domain.types.invoice import Invoice, Party
from digital_mailroom.export.data import rfc3339

EVENT: Final = "invoice.approved"
CONTENT_TYPE: Final = "application/json"
DELIVERY_HEADER: Final = "X-Mailroom-Delivery"
TIMESTAMP_HEADER: Final = "X-Mailroom-Timestamp"
SIGNATURE_HEADER: Final = "X-Mailroom-Signature"
SIGNATURE_PREFIX: Final = "sha256="
USER_AGENT: Final = f"digital-mailroom/{__version__}"

# 4xx answers that mean "not now" rather than "never" (the contract's retry list).
RETRYABLE_CLIENT_STATUSES: Final = frozenset({408, 425, 429})
# Answers whose Retry-After header is honoured.
RETRY_AFTER_STATUSES: Final = frozenset({429, 503})
# The longest Retry-After taken into account, in seconds (longer values are capped).
MAX_RETRY_AFTER_SECONDS: Final = 3600

# Error codes (documents.last_error_code, stage_runs.error_code, exports.last_error_code).
WEBHOOK_TIMEOUT: Final = "webhook_timeout"
WEBHOOK_UNREACHABLE: Final = "webhook_unreachable"
WEBHOOK_BUSY: Final = "webhook_busy"
WEBHOOK_SERVER_ERROR: Final = "webhook_server_error"
WEBHOOK_REJECTED: Final = "webhook_rejected"
_REJECTION_MESSAGE: Final = "the receiver refused the invoice: "
INVALID_PAYLOAD_MESSAGE: Final = _REJECTION_MESSAGE + "HTTP 422"
WEBHOOK_UNEXPECTED_STATUS: Final = "webhook_unexpected_status"
WEBHOOK_UNEXPECTED_RESPONSE: Final = "webhook_unexpected_response"

# The `status` of a 2xx answer that confirms the delivery (docs/webhook.md, "Responses").
DELIVERED_STATUSES: Final = frozenset({"accepted", "duplicate_delivery", "duplicate_document"})

# A receiver error code is shown only when it looks like one (snake_case, short).
_RECEIVER_CODE: Final = re.compile(r"[a-z][a-z0-9_]{0,63}")
# Read at most this much of an answer (to find its `code` or `status`).
_MAX_ANSWER_BODY_BYTES: Final = 64 * 1024


# --------------------------------------------------------------------------- payload


@dataclasses.dataclass(frozen=True, slots=True)
class WebhookDelivery:
    """Everything one delivery sends: the approved invoice and when and by whom."""

    document_id: uuid.UUID
    delivery_id: uuid.UUID
    received_at: datetime  # documents.created_at
    approved_at: datetime
    approved_by: str | None  # the reviewer's e-mail; None for an automatic approval
    invoice: Invoice

    def __post_init__(self) -> None:
        for name in ("received_at", "approved_at"):
            if getattr(self, name).tzinfo is None:
                raise ValueError(f"{name} must be time-zone aware")


def _party(party: Party) -> dict[str, Any]:
    return {
        "name": party.name,
        "nip": party.nip,
        "addressLine1": party.address_line1,
        "addressLine2": party.address_line2,
        "countryCode": party.country_code,
    }


def _text(value: object | None) -> str | None:
    return None if value is None else str(value)


def _decimal_text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def invoice_payload(invoice: Invoice) -> dict[str, Any]:
    """The contract's `invoice` object: camelCase, amounts and dates as strings."""
    payment = invoice.payment
    return {
        "number": invoice.number,
        "issueDate": invoice.issue_date.isoformat(),
        "saleDate": invoice.sale_date.isoformat(),
        "placeOfIssue": invoice.place_of_issue,
        "currency": invoice.currency,
        "seller": _party(invoice.seller),
        "buyer": _party(invoice.buyer),
        "lines": [
            {
                "position": line.position,
                "name": line.name,
                "unit": line.unit,
                "quantity": _decimal_text(line.quantity),
                "unitNetPrice": _decimal_text(line.unit_net_price),
                "netValue": str(line.net_value),
                "vatRate": line.vat_rate.value,
            }
            for line in invoice.lines
        ],
        "rateTotals": [
            {"rate": total.rate.value, "net": str(total.net), "vat": str(total.vat)}
            for total in invoice.rate_totals
        ],
        "totalNet": str(invoice.total_net),
        "totalVat": str(invoice.total_vat),
        "totalGross": str(invoice.total_gross),
        "payment": {
            "dueDate": _text(payment.due_date),
            "form": payment.form.value if payment.form is not None else None,
            "bankAccount": payment.bank_account,
            "paid": payment.paid,
            "paymentDate": _text(payment.payment_date),
        },
        "exemptionBasis": invoice.exemption_basis,
    }


def build_payload(delivery: WebhookDelivery) -> dict[str, Any]:
    """The JSON body of a delivery (contract v1, "Body")."""
    return {
        "event": EVENT,
        "documentId": str(delivery.document_id),
        "receivedAt": rfc3339(delivery.received_at),
        "approvedAt": rfc3339(delivery.approved_at),
        "approvedBy": delivery.approved_by,
        "invoice": invoice_payload(delivery.invoice),
    }


def encode_body(payload: Mapping[str, Any]) -> bytes:
    """The raw body: compact UTF-8 JSON, keys in the given order (deterministic)."""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def sign(secret: str, timestamp: str, body: bytes) -> str:
    """`sha256=` + lower-case hex HMAC-SHA256 of `<timestamp>.<body>` under `secret`."""
    digest = hmac.new(
        secret.encode("utf-8"), timestamp.encode("ascii") + b"." + body, hashlib.sha256
    ).hexdigest()
    return SIGNATURE_PREFIX + digest


def signed_headers(
    *, secret: str, delivery_id: uuid.UUID, timestamp: int, body: bytes
) -> dict[str, str]:
    """The request headers of one attempt."""
    stamp = str(timestamp)
    return {
        "Content-Type": CONTENT_TYPE,
        "Accept": CONTENT_TYPE,
        "User-Agent": USER_AGENT,
        DELIVERY_HEADER: str(delivery_id),
        TIMESTAMP_HEADER: stamp,
        SIGNATURE_HEADER: sign(secret, stamp, body),
    }


# ---------------------------------------------------------------------- classification


class DeliveryOutcome(enum.Enum):
    DELIVERED = "delivered"
    RETRY = "retry"  # worth another attempt later
    REJECTED = "rejected"  # permanent: the same request would be refused again


@dataclasses.dataclass(frozen=True, slots=True)
class DeliveryResult:
    outcome: DeliveryOutcome
    http_status: int | None = None  # None: no answer
    error_code: str | None = None  # None when delivered
    message: str = ""
    retry_after: float | None = None  # seconds, from Retry-After (429, 503)


def parse_retry_after(value: str | None) -> float | None:
    """Seconds from a `Retry-After: <seconds>` header; None for absent or other forms."""
    digits = value.strip() if value is not None else ""
    if not digits.isascii() or not digits.isdecimal():
        return None
    digits = digits.lstrip("0")
    if len(digits) > len(str(MAX_RETRY_AFTER_SECONDS)):
        return float(MAX_RETRY_AFTER_SECONDS)
    return float(min(int(digits or "0"), MAX_RETRY_AFTER_SECONDS))


def _answer_field(body: bytes, name: str) -> str | None:
    """A snake_case string field of a JSON object answer, if there is a usable one."""
    try:
        data = json.loads(body[:_MAX_ANSWER_BODY_BYTES])
    except (ValueError, UnicodeDecodeError):
        return None
    value = data.get(name) if isinstance(data, dict) else None
    if isinstance(value, str) and _RECEIVER_CODE.fullmatch(value):
        return value
    return None


def receiver_code(body: bytes) -> str | None:
    """The `code` of an error answer (`{"code": "signature_invalid", ...}`), if usable."""
    return _answer_field(body, "code")


def receiver_status(body: bytes) -> str | None:
    """The `status` of a 2xx answer (`{"status": "accepted", ...}`), if usable."""
    return _answer_field(body, "status")


def classify_response(
    status: int, headers: Mapping[str, str] | httpx.Headers, body: bytes
) -> DeliveryResult:
    """What an HTTP answer means for the delivery (see the module docstring)."""
    if 200 <= status <= 299:
        answered = receiver_status(body)
        if answered in DELIVERED_STATUSES:
            return DeliveryResult(DeliveryOutcome.DELIVERED, http_status=status)
        # Not the receiver of the contract (a proxy page, another app at the URL): a
        # misconfiguration that another attempt would not fix.
        shown = f"status {answered}" if answered else "no known status"
        return DeliveryResult(
            DeliveryOutcome.REJECTED,
            http_status=status,
            error_code=WEBHOOK_UNEXPECTED_RESPONSE,
            message=f"unexpected answer from the receiver: HTTP {status} with {shown}",
        )
    code = receiver_code(body)
    described = f"HTTP {status}" + (f" {code}" if code else "")
    retry_after = (
        parse_retry_after(headers.get("retry-after")) if status in RETRY_AFTER_STATUSES else None
    )
    if 500 <= status <= 599:
        return DeliveryResult(
            DeliveryOutcome.RETRY,
            http_status=status,
            error_code=WEBHOOK_SERVER_ERROR,
            message=f"the receiver failed: {described}",
            retry_after=retry_after,
        )
    if status in RETRYABLE_CLIENT_STATUSES:
        return DeliveryResult(
            DeliveryOutcome.RETRY,
            http_status=status,
            error_code=WEBHOOK_BUSY,
            message=f"the receiver asked to try later: {described}",
            retry_after=retry_after,
        )
    if 400 <= status <= 499:
        return DeliveryResult(
            DeliveryOutcome.REJECTED,
            http_status=status,
            error_code=WEBHOOK_REJECTED,
            message=_REJECTION_MESSAGE + described,
        )
    return DeliveryResult(
        DeliveryOutcome.REJECTED,
        http_status=status,
        error_code=WEBHOOK_UNEXPECTED_STATUS,
        message=f"unexpected answer from the receiver: {described}",
    )


# --------------------------------------------------------------------------- sending


class WebhookSender:
    """Posts deliveries to one URL. Builds a short-lived HTTP client per attempt.

    `transport` replaces the network in tests (`httpx.MockTransport`); `clock` gives the
    Unix time for `X-Mailroom-Timestamp`. Proxy variables of the environment are ignored
    (`trust_env=False`): the receiver is a service on the same network, and a proxy would
    see the invoice.
    """

    def __init__(
        self,
        *,
        url: str,
        secret: str,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        if len(secret) == 0:
            raise ValueError("the webhook secret must not be empty")
        self._url = url
        self._secret = secret
        self._timeout = timeout
        self._transport = transport
        self._clock = clock

    @classmethod
    def from_settings(
        cls, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> "WebhookSender":
        return cls(
            url=str(settings.webhook_url),
            secret=settings.webhook_hmac_secret.get_secret_value(),
            timeout=settings.webhook_timeout,
            transport=transport,
        )

    @property
    def url(self) -> str:
        return self._url

    async def send(self, delivery: WebhookDelivery) -> DeliveryResult:
        """Make one attempt; classify what happened (never raises for network errors)."""
        body = encode_body(build_payload(delivery))
        headers = signed_headers(
            secret=self._secret,
            delivery_id=delivery.delivery_id,
            timestamp=int(self._clock()),
            body=body,
        )
        try:
            # The client timeout bounds each phase; the outer one the whole attempt, so a
            # receiver that drips its answer cannot hold the stage for long.
            async with asyncio.timeout(self._timeout):
                return await self._post(body, headers)
        except (TimeoutError, httpx.TimeoutException):
            return DeliveryResult(
                DeliveryOutcome.RETRY,
                error_code=WEBHOOK_TIMEOUT,
                message=f"no answer from the receiver within {self._timeout:g} s",
            )
        except httpx.TransportError as exc:  # refused, reset, DNS, broken answer
            return DeliveryResult(
                DeliveryOutcome.RETRY,
                error_code=WEBHOOK_UNREACHABLE,
                message=f"the receiver could not be reached ({type(exc).__name__})",
            )

    async def _post(self, body: bytes, headers: Mapping[str, str]) -> DeliveryResult:
        async with (
            httpx.AsyncClient(
                transport=self._transport,
                timeout=httpx.Timeout(self._timeout),
                follow_redirects=False,
                trust_env=False,
            ) as client,
            client.stream("POST", self._url, content=body, headers=headers) as answer,
        ):
            # The body decides too: a 2xx must carry a known `status`, an error its `code`.
            content = bytearray()
            async for chunk in answer.aiter_bytes():
                content += chunk
                if len(content) >= _MAX_ANSWER_BODY_BYTES:
                    break
            return classify_response(answer.status_code, answer.headers, bytes(content))
