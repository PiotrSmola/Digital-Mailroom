# Webhook contract v1: approved invoices to the accounting system

This file is the source of truth for the invoice webhook. The sender is the `export`
stage of the Digital Mailroom pipeline (Python, stage 6); the receiver is the accounting
system of Centrum Szkoleń Zawodowych Wektra, played in this repository by the Laravel
app in `accounting-mock/`. Both sides implement exactly what is written here; a change
to this file lands together with the matching change on both sides.

## Request

```
POST /api/invoices HTTP/1.1
Host: accounting-mock:8080
Content-Type: application/json
X-Mailroom-Delivery: 7d0f8a52-3c1e-4b7a-9a43-0f6c2a1e5b90
X-Mailroom-Timestamp: 1795852800
X-Mailroom-Signature: sha256=5c1f0e...(64 hex digits)

{"event":"invoice.approved","documentId":"...", ...}
```

Inside the Compose network the URL is `http://accounting-mock:8080/api/invoices`; from
the host it is `http://127.0.0.1:${ACCOUNTING_PORT:-8081}/api/invoices`.

### Headers

| Header | Value |
|---|---|
| `Content-Type` | `application/json` (UTF-8). |
| `X-Mailroom-Delivery` | A UUID that identifies one delivery. The sender creates it once per invoice export and **keeps it for every retry** of that export. The receiver uses it for idempotency. |
| `X-Mailroom-Timestamp` | The time of this attempt as Unix seconds (decimal digits only). A fresh value for every attempt. |
| `X-Mailroom-Signature` | `sha256=` followed by the lowercase hex HMAC-SHA256 of the signed content (below). |

### Signature

```
signed_content = X-Mailroom-Timestamp + "." + raw_body
signature      = "sha256=" + lowercase_hex(HMAC_SHA256(key = WEBHOOK_SECRET, message = signed_content))
```

- `raw_body` is the exact bytes sent on the wire. The sender serialises the JSON once
  and signs those bytes; the receiver verifies against the bytes it received, before
  parsing them.
- The key is the UTF-8 bytes of `WEBHOOK_SECRET` from `.env` (at least 32 characters;
  `scripts/setup` generates it). Both sides read the same value. An `.env` from before
  stage 6 has only `WEBHOOK_HMAC_SECRET`; both sides then use that.
- The receiver compares signatures in constant time (`hash_equals`).
- The receiver accepts a timestamp at most **300 seconds** away from its own clock, in
  either direction. A captured request therefore cannot be replayed later, and within
  the window a replay with the same delivery id or the same `documentId` writes nothing
  (see "Idempotency").
- The delivery id is not part of the signed content. A replay that swaps it is still
  caught by the `documentId` rule.

Python sender sketch:

```python
body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
timestamp = str(int(time.time()))
digest = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
headers = {
    "Content-Type": "application/json",
    "X-Mailroom-Delivery": str(delivery_id),
    "X-Mailroom-Timestamp": timestamp,
    "X-Mailroom-Signature": f"sha256={digest}",
}
```

### Body

A JSON object, at most 1 MiB, camelCase keys. The `invoice` object is the approved
invoice (`final`) exactly as `InvoiceInput` in `docs/api/openapi.yaml`: amounts are
decimal **strings** with a dot (`"1234.50"`), never JSON numbers, and dates are
`YYYY-MM-DD`.

| Field | Type | Notes |
|---|---|---|
| `event` | `"invoice.approved"` | The only event in v1. |
| `documentId` | UUID | The Digital Mailroom document id. |
| `receivedAt` | RFC 3339 date-time | When the document arrived in the mailroom (`Z` or an offset; fractional seconds allowed). |
| `approvedAt` | RFC 3339 date-time | When it was approved. |
| `approvedBy` | string or `null` | Reviewer e-mail; `null` when it was approved automatically. |
| `invoice.number` | text (1-256) | |
| `invoice.issueDate`, `invoice.saleDate` | date | |
| `invoice.placeOfIssue` | text or `null` | |
| `invoice.currency` | `"PLN"` | Optional, defaults to `PLN`. |
| `invoice.seller`, `invoice.buyer` | party | `name` (1-512), `nip` (10 digits, valid checksum), `addressLine1` (1-512), `addressLine2` (or `null`), `countryCode` (two capital letters, default `PL`). |
| `invoice.lines[]` | at least one | `position` (integer from 1, unique), `name` (1-512), `unit` (or `null`), `quantity` (decimal string up to 6 places, > 0, or `null`), `unitNetPrice` (decimal string up to 8 places, or `null`), `netValue` (money), `vatRate`. |
| `invoice.rateTotals[]` | at least one | `rate` (`vatRate`, unique), `net`, `vat` (money). |
| `invoice.totalNet`, `invoice.totalVat`, `invoice.totalGross` | money | |
| `invoice.payment` | object | `dueDate` (date or `null`), `form` (`"1"`..`"7"`, FA(3) `FormaPlatnosci`, or `null`), `bankAccount` (26 digits or `null`), `paid` (boolean, default `false`), `paymentDate` (date or `null`). May be `{}`. |
| `invoice.exemptionBasis` | text or `null` | |

Text fields have no leading or trailing whitespace. Money: `^-?(0|[1-9][0-9]{0,15})(\.[0-9]{1,2})?$`.
`vatRate` is one of `"23"`, `"8"`, `"5"`, `"0 KR"`, `"zw"`.

Unknown fields are ignored, so the sender may add optional fields without breaking the
receiver (additive change, same major version). The receiver does not re-run the
mailroom's business rules (sums, dates): the invoice was approved, possibly by a person
who accepted a remark, and the accounting system books what was approved.

Example (`accounting-mock/resources/examples/` has three complete ones, generated from
`datasets/examples/manifest.jsonl`):

```json
{
  "event": "invoice.approved",
  "documentId": "5b2e9f40-1c7d-4e36-8a55-93d0c4b7e2f1",
  "receivedAt": "2026-09-30T10:05:44Z",
  "approvedAt": "2026-09-30T13:18:02.512+02:00",
  "approvedBy": "accounting@wektra.example",
  "invoice": {
    "number": "096/09/26",
    "issueDate": "2026-09-16",
    "saleDate": "2026-09-16",
    "placeOfIssue": "Wałcz",
    "currency": "PLN",
    "seller": {"name": "Bistro Kluczyk i Sadowy sp. z o.o.", "nip": "7897881342", "addressLine1": "pl. Kosynierów 01", "addressLine2": "85-714 Wałcz", "countryCode": "PL"},
    "buyer": {"name": "Centrum Szkoleń Zawodowych Wektra", "nip": "5832741092", "addressLine1": "ul. Wektorowa 12", "addressLine2": "90-361 Łódź", "countryCode": "PL"},
    "lines": [
      {"position": 1, "name": "Usługa cateringowa – szkolenie stacjonarne", "unit": "usł.", "quantity": "1", "unitNetPrice": "710.00", "netValue": "710.00", "vatRate": "8"},
      {"position": 2, "name": "Serwis kawowy (kawa, herbata, ciastka)", "unit": "os.", "quantity": "29", "unitNetPrice": "17.00", "netValue": "493.00", "vatRate": "8"}
    ],
    "rateTotals": [{"rate": "8", "net": "1203.00", "vat": "96.24"}],
    "totalNet": "1203.00",
    "totalVat": "96.24",
    "totalGross": "1299.24",
    "payment": {"dueDate": "2026-10-07", "form": "6", "bankAccount": "02277029866615655736513897", "paid": false, "paymentDate": null},
    "exemptionBasis": null
  }
}
```

## Responses

Every response body is JSON. Errors use the API's error shape: `{"code": "...",
"details": {...}}` with machine-readable codes only.

| Status | Body | Meaning |
|---|---|---|
| `201` | `{"status": "accepted", "invoiceId": 12}` | First delivery: the invoice and its lines are stored. |
| `200` | `{"status": "duplicate_delivery", "invoiceId": 12}` | This delivery id was processed before. Nothing is written; the answer repeats the first outcome. |
| `200` | `{"status": "duplicate_document", "invoiceId": 12}` | A new delivery id for a `documentId` that is already booked. The delivery is recorded, the invoice is not written again (the first booking wins). |
| `400` | `{"code": "delivery_id_invalid"}` | `X-Mailroom-Delivery` is missing or not a UUID (checked after the signature). |
| `401` | `{"code": "signature_missing"}` | `X-Mailroom-Signature` is missing or not `sha256=<64 hex>`. |
| `401` | `{"code": "timestamp_invalid"}` | `X-Mailroom-Timestamp` is missing or not decimal digits. |
| `401` | `{"code": "signature_invalid"}` | The HMAC does not match (wrong secret, changed body, or a timestamp other than the signed one). |
| `401` | `{"code": "timestamp_out_of_tolerance"}` | The signature matches but the timestamp is more than 300 s away from the receiver's clock. |
| `413` | `{"code": "payload_too_large", "details": {"maxBytes": 1048576}}` | Body over 1 MiB. |
| `422` | `{"code": "invalid_payload", "details": {"errors": [{"path": "invoice.lines[0].netValue", "type": "regex"}]}}` | The signature is valid but the body is not a valid payload (including malformed JSON or a missing `Content-Type: application/json`). `path` uses 0-based indexes; `type` is the failed rule (`required`, `regex`, `in`, `date_format`, `nip`, ...). |
| `5xx` | `{"code": "server_error"}` | Receiver failure (database, misconfiguration such as an empty secret). |
| `404`, `405` | `{"code": "not_found"}`, `{"code": "method_not_allowed"}` | Wrong path or method. |

The checks run in this order: size, signature headers, signature, timestamp window,
delivery id header, body validation, then (in one transaction) the delivery id lookup,
the `documentId` lookup and the write. An unauthenticated caller learns nothing about
the body rules. Retries carry the byte-identical body, so a repeated delivery passes
validation exactly as the first one did.

## Idempotency

- The receiver stores every processed delivery id with its outcome, in the same
  database transaction as the invoice. Writes are serialised (SQLite `BEGIN
  IMMEDIATE`), so two concurrent attempts with the same delivery id produce one
  invoice and one `201`; the other gets `200 duplicate_delivery`.
- The receiver keeps one invoice per `documentId` (unique), so a replay with a swapped
  delivery id, or a second export of the same document, does not book it twice.
- Rejected requests (`4xx`) are not recorded and change nothing, so the sender may fix
  the problem and send the same delivery again.

## Retries (sender)

The sender treats every `2xx` (including both `duplicate_*` answers) as delivered.

| Outcome | Sender |
|---|---|
| `2xx` | Delivered: the export is recorded as sent (`exports` row), the document becomes `EXPORTED`. |
| Connection refused or reset, DNS failure, no response within 10 s | Retry. |
| `408`, `425`, `429`, any `5xx` | Retry. On `429` and `503` a `Retry-After` header (seconds) is honoured when it is longer than the next scheduled delay. |
| `400`, `401`, `403`, `404`, `405`, `413`, `415`, `422`, any other `4xx` | Permanent: no retry. The export stage fails with the status and `code` in the error, so it shows in the panel's failures view, where "Ponów" starts again after the cause is fixed (for example a corrected secret). |

- A retry sends the **same delivery id and the byte-identical body**, with a fresh
  `X-Mailroom-Timestamp` and a new signature, so a retry never hits the 300 s window.
- Schedule: the pipeline's stage retry policy (`backend/src/digital_mailroom/pipeline/README.md`,
  "Retry policy"): four attempts in total, waiting 5 s, 30 s and 120 s between them.
  After the fourth failed attempt the document is `FAILED` with `failed_stage=export`.
- A manual "Ponów" reuses the delivery id of the export, so a delivery that in fact
  arrived (but whose answer was lost) is answered `200 duplicate_delivery`.
- The receiver must answer within 10 s; booking an invoice is a single small
  transaction.
