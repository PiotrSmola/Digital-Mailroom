# accounting-mock

The accounting system of Centrum Szkoleń Zawodowych Wektra, as a small Laravel app. It
receives invoices that Digital Mailroom approved, over a signed webhook, books them in
SQLite and lists them on a Polish page. It exists so the demo shows the end of the
pipeline: an invoice that arrived by e-mail ends up booked in another system.

- Laravel 13 on PHP 8.4, served by FrankenPHP; SQLite with Eloquent; PHPUnit; Pint.
- The webhook contract is [`docs/webhook.md`](../docs/webhook.md) in the repository root.
- Everything runs in Docker; no PHP is needed on the host.

## Running it

It is part of the main stack (`scripts/setup` starts it). The list is at
<http://127.0.0.1:8081/> (`ACCOUNTING_PORT` in `.env`), the healthcheck at `/health`.
It verifies signatures with `WEBHOOK_SECRET` from `.env` (or the older
`WEBHOOK_HMAC_SECRET`), the same key the backend signs with.

To send the example invoices without the rest of the pipeline:

```sh
docker compose exec accounting-mock php artisan webhook:send resources/examples/invoice-0000.json
docker compose exec accounting-mock php artisan webhook:send resources/examples/invoice-0001.json --repeat
```

`--repeat` sends the same delivery twice; the second answer is `200 duplicate_delivery`
and nothing is written. The examples are built from `datasets/examples/manifest.jsonl`.

Development (code mounted, `vendor/` in a named volume): `scripts/dev`. Checks
(`composer validate`, `pint --test`, PHPUnit): `scripts/check`, or on their own
`docker compose -f compose.test.yaml run --rm php-tests`.

## How it is built

| Piece | Where |
|---|---|
| Route `POST /api/invoices` | `routes/api.php` |
| HMAC-SHA256 signature, timestamp window (300 s), delivery id header | `app/Http/Middleware/VerifyWebhookSignature.php` |
| A known delivery id answered `200 duplicate_delivery` before the body is validated | `app/Http/Middleware/AnswerKnownDelivery.php` |
| Body validation (patterns of `InvoiceInput` in the API contract, NIP checksum) and 422 with field paths | `app/Http/Requests/ReceiveInvoiceRequest.php`, `app/Rules/Nip.php` |
| Booking in one transaction, idempotent per delivery id and per document | `app/Actions/BookInvoice.php` |
| Models: invoices, their lines, processed deliveries | `app/Models/`, `database/migrations/` |
| Money as integer grosze, exposed as decimal strings | `app/Casts/MoneyCast.php`, `app/Support/Money.php` |
| List and detail pages (Blade components, plain CSS, light and dark) | `resources/views/`, `public/css/app.css` |
| Demo sender | `app/Console/Commands/SendWebhook.php` |
| Signature vector shared with the Python sender's tests | `tests/Fixtures/webhook-signature-v1.json`, `tests/Feature/SharedSignatureFixtureTest.php` |

Choices worth knowing:

- Idempotency: every processed delivery id is stored with its outcome in the same
  transaction as the invoice, and `document_id` is unique. SQLite transactions start
  with `BEGIN IMMEDIATE`, so concurrent deliveries are serialised instead of racing.
- The signature is checked against the raw body before anything parses it, and the
  `api` routes skip Laravel's string trimming, so the booked values are exactly the
  signed ones.
- The pages are anonymous and read-only, so the `web` group runs without sessions,
  cookies or CSRF and the app needs no `APP_KEY`.
- The runtime image runs as an unprivileged user; the code belongs to root and only
  `storage/` and `bootstrap/cache/` are writable. The database lives in the
  `accounting_data` volume and is migrated on start.
