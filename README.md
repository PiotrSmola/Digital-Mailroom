# Digital Mailroom

Digital Mailroom takes in the documents a small training company receives: cost invoices
(KSeF FA(3) XML, PDF, scans and phone photos), trainee requests and customer e-mails. It
works out what each document is, extracts its data with a language model that runs on the
same machine, and checks the result in two ways: against business rules, and by finding
every extracted value in text read without the model (the PDF's visible text layer, or
Tesseract OCR for scans and photos). A document that passes every check is approved and routed to its department;
approved invoices are then posted to a Laravel accounting app over a signed webhook.
Everything else waits in a review panel with the reasons it was held. The whole system
runs in Docker on one machine, the model too when it is served by the bundled Ollama
container.

The demo organisation is a fictional training company, "Centrum Szkoleń Zawodowych
Wektra". The documents are Polish; the code and the documentation are English.

## Architecture

```mermaid
flowchart LR
    Panel["Review panel<br/>React + TypeScript"] -->|"REST, GraphQL, WebSocket"| Web[nginx]
    Client["Integrations<br/>bearer token"] -->|REST| Web
    Web --> API["FastAPI<br/>REST + Strawberry GraphQL"]
    API -->|"document and outbox row<br/>in one transaction"| DB[(PostgreSQL)]
    API --> Files[(Document files)]
    DB --> Relay[Outbox relay]
    Relay --> MQ[[RabbitMQ]]
    MQ -->|"text, validate, export"| IO["worker-io<br/>pdfium, Tesseract, rules"]
    MQ -->|"classify, extract"| LLMW[worker-llm]
    LLMW -->|"OpenAI-compatible API<br/>JSON schema output"| Model["Local model<br/>Ollama or LM Studio"]
    IO -->|"HMAC-signed webhook"| Accounting["Accounting app<br/>Laravel"]
    IO --> DB
    LLMW --> DB
    MQ -->|status events| API
```

A document moves through five stages, each a RabbitMQ queue: `text` (text layer or OCR),
`classify`, `extract`, `validate` and, for approved invoices, `export`. KSeF XML and
e-mails are classified without the model, and KSeF XML is also extracted without it.
Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Results

Measured on a synthetic, seeded corpus: the test split has 20 invoices per form, 4 of them
with a deliberate defect, on layouts the model was never shown (one of them was never seen
by the grounding rules either), plus a few trainee requests. Commit `0cdc514`,
2026-12-04, one RTX 5070 Ti 16 GB. Method, corpus, commands and raw reports:
[docs/EVALUATION.md](docs/EVALUATION.md).

| Form | Model | Documents | Invoice field accuracy | Approvals that were correct | Documents needing attention withheld | Correct documents withheld | Seconds per document (p50) |
|---|---|---:|---:|---:|---:|---:|---:|
| KSeF XML | none (parser) | 20 | 100 % | 16/16 | 4/4 | 0/16 | 0.03 |
| PDF | `fake` (manifest answers) | 21 | 100 % | 15/15 | 5/5 | 1/16 | 0.08 |
| Image | `fake` (manifest answers) | 22 | 100 % | 13/13 | 5/5 | 4/17 | 3.1 |
| PDF | Gemma 4 12B (Ollama, GPU) | 21 | 99.8 % | 14/14 | 6/6 | 1/15 | 10.2 |
| Image | Gemma 4 12B (Ollama, GPU) | 22 | 99.2 % | 9/13 | 6/10 | 3/12 | 13.3 |

The `fake` rows replace the model with the corpus's own answers, so they measure the rest
of the pipeline (OCR, grounding, rules, supplier checks); the Gemma rows measure the model
as well. In every run each deliberate defect was withheld and reported by the rule it
breaks. A bank account Gemma misread was caught by its checksum. The 4 wrong approvals on
photos are one-character typographic variants (`m2` for `m²`, `x` for `×`, a missing dot,
another dash) that OCR-tolerant grounding accepts. Image times include Tesseract OCR
(about 3 s). EVALUATION.md also scores the dev split, whose layouts were seen during
development, in a separate, labelled table, and compares OCR with a second reading by the
model.

![Correct documents approved automatically and documents needing attention withheld, per run](docs/evaluation/results.svg)

## Stack

| Area | Used here |
|---|---|
| API | Python 3.13, **FastAPI** (REST, OpenAPI 3.1 contract in [`docs/api/openapi.yaml`](docs/api/openapi.yaml), Swagger UI at `/docs`), **GraphQL** with Strawberry ([`schema.graphql`](docs/api/schema.graphql)), WebSocket notifications |
| Messaging | **RabbitMQ** (aio-pika): one queue per stage, delayed retry queues, a dead-letter queue, a transactional outbox |
| Database | **PostgreSQL** 17, **SQLAlchemy 2** async ORM, **Alembic** migrations |
| Generative AI | A **local** vision-language model through an OpenAI-compatible API: Gemma 4 12B in **Ollama** (Docker, NVIDIA GPU) or LM Studio; answers constrained by a JSON Schema generated from Pydantic models |
| Document reading | pdfium (text layer and page images), Tesseract OCR (Polish), lxml with the official FA(3) XSD for KSeF |
| Accounting side | **PHP 8.4, Laravel 13** (Eloquent, SQLite, PHPUnit): receives approved invoices over a signed webhook |
| Panel | React 19, TypeScript, TanStack Query, React Hook Form + Zod, Tailwind CSS, i18next (Polish and English), light and dark theme |
| Tests and tooling | pytest, mypy, ruff; Vitest, ESLint, Playwright with axe; PHPUnit, Pint; Mock Service Worker for a backend-free panel |
| Runtime | Docker Compose for everything: no Python, Node.js or PHP on the host |

## Quick start

You need [Docker Desktop](https://docs.docker.com/get-docker/) (or Docker Engine with
Compose v2). Nothing else is installed on the host.

```bash
bash scripts/setup.sh                                          # Git Bash, Linux, macOS
```

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1     # Windows PowerShell
```

Setup checks Docker, creates `.env` from `.env.example` with random secrets (an existing
`.env` is never overwritten; only missing keys are added), looks for LM Studio and Ollama
and suggests an `LLM_PROVIDER`, builds the images, starts the stack, waits until every
service is healthy and prints:

- the panel at <http://127.0.0.1:8080/> (the API is behind it: `/docs`, `/health`, `/api`, `/graphql`),
- the RabbitMQ management UI at <http://127.0.0.1:15672/>,
- the accounting app at <http://127.0.0.1:8081/>,
- the demo logins and their password.

The stack starts with `LLM_PROVIDER=fake`, which needs no GPU, and loads a few example
documents. Ports and every other setting live in `.env`; each key is documented in
`.env.example`. Ports are published on `127.0.0.1` only. To open the panel from another
machine, change the `web` port mapping in `compose.yaml` and add the address to
`ALLOWED_ORIGINS` in `.env` (the API rejects unknown `Host` headers, and POST requests and
WebSocket connections from other origins).

## Model options

`LLM_PROVIDER` in `.env` selects the model backend. Apply a change with
`docker compose up -d`. KSeF XML never needs a model; PDFs, scans, photos and trainee
requests do.

| Option | Needs | Use it for |
|---|---|---|
| `fake` (default) | nothing | Answers come from the manifest of the example or generated documents. Lets you run the whole pipeline, the panel and the evaluation without a GPU. Files it does not know go to review. |
| `ollama` in Docker | an NVIDIA GPU with Docker GPU support | The model runs in the `ollama` container of this project. Tested with `gemma4:12b-it-qat` on an RTX 5070 Ti (16 GB). |
| `lmstudio` (or Ollama) on the host | LM Studio or Ollama installed on the host | An alternative when Docker has no GPU access. |

**Ollama in Docker:**

```bash
docker compose --profile ollama up -d ollama
docker compose exec ollama ollama pull gemma4:12b-it-qat
```

Then set in `.env`:

```dotenv
LLM_PROVIDER=ollama
OLLAMA_BASE_URL=http://ollama:11434/v1
LLM_TEXT_MODEL=gemma4:12b-it-qat
LLM_VISION_MODEL=gemma4:12b-it-qat
```

and run `docker compose up -d`. The container loads models with a context of
`OLLAMA_NUM_CTX` tokens (32768 by default); Ollama's API cannot change it per request. On a
machine without an NVIDIA GPU the `ollama` service does not start; use the host option.

**LM Studio on the host:** load `google/gemma-4-12b-qat` (the default `LLM_TEXT_MODEL` and
`LLM_VISION_MODEL`) with a context length of 32768, keep reasoning off
(`LLM_REASONING_EFFORT=none`, the default), enable "Serve on Local Network" so containers
reach it as `host.docker.internal`, and set `LLM_PROVIDER=lmstudio`. Ollama on the host works
the same way with `OLLAMA_HOST=0.0.0.0` and `OLLAMA_CONTEXT_LENGTH=32768`.

`scripts/doctor` checks from inside a container that the model server answers, that the
configured models exist, and how many tokens per second it generates (below
`LLM_MIN_TOKENS_PER_SECOND` it warns that the model probably runs partly on the CPU).
Every model and OCR setting is listed with its default in `.env.example`.

## Review panel

The panel is in Polish and English, with a light and a dark theme. Reviewers sign in and
see the documents of their own department; administrators see everything.

The screenshots come from the real stack at commit `0cdc514` with the demo data and the
`fake` provider, plus five generated KSeF invoices uploaded through the API (two earlier
invoices of two suppliers, then three that break a rule). They are in English and follow
your GitHub light or dark theme.

**Inbox.** Upload by button or drag and drop, status tabs, filters for "my reviews" and
"overdue", live updates over WebSocket. The exported invoices passed every check and were
approved without a person.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/inbox-dark.png">
  <img src="docs/screenshots/inbox-light.png" width="1280" alt="Inbox with invoices awaiting review and exported invoices">
</picture>

**Invoice detail.** The source document next to the extracted fields. Each field shows
whether it was confirmed in the text, confirmed by a rule, unconfirmed or failed a check.
This invoice comes from a known supplier but names another bank account, so
`bank_account_changed` holds it; the review is assigned to Anna Nowak with a due date.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/invoice-dark.png">
  <img src="docs/screenshots/invoice-light.png" width="1280" alt="Invoice held because its bank account differs from the supplier's earlier approved invoices">
</picture>

**Trainee request.** The fields of a PDF request form checked against the trainee roster:
here the trainee is not enrolled in the course the request names.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/trainee-dark.png">
  <img src="docs/screenshots/trainee-light.png" width="1280" alt="Trainee request held because the trainee is not enrolled in the course">
</picture>

**Statistics.** Throughput, automatic approval and manual review rates, failure rate, time
to decision and stage durations; CSV and XML export of approved invoices.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/stats-dark.png">
  <img src="docs/screenshots/stats-light.png" width="1280" alt="Statistics page with throughput and approval rates">
</picture>

A reviewer can approve, approve with corrections (the server re-runs the rules on the
corrected data before saving), reject with a reason, change the document type, or retry a
failed stage. Every action is checked against the document version the reviewer saw, so
two people cannot overwrite each other's decision.

## Design notes

**Grounding against text read without the model.** A model can return a plausible value
that is not on the page. So after extraction every value is looked up in the source text:
the PDF's visible text layer, or for scans and photos the Tesseract OCR text, searched
with OCR tolerance. A value found there is `confirmed`; a value not found is `uncertain`
and keeps the document from automatic approval. Being printed somewhere is not enough,
because an invoice prints several dates, amounts, tax numbers (NIP) and accounts. Each
value is tied to its role: a line's quantity and price must sit in the row of that line's
name, a date after its own label, the seller's NIP and name in the seller's section, and
the invoice number never right after another document's label such as "Nr zamówienia" or
"Proforma nr". A value found only in another role's place counts as contradicted. Short values such
as a quantity of `1` count only near their label or row. Implementation:
[`extraction/grounding.py`](backend/src/digital_mailroom/extraction/grounding.py).

**Hidden text in PDFs.** A PDF's text layer can contain text a reader never sees, which
would let a forged file "confirm" its own values. Each page is rendered twice, as it is
and with all text made invisible; a character is kept only if the two renders differ
inside its box and it is large enough to read (text of 1 to 3 pt, or text squashed to a
hairline, is dropped). A scanned page, a searchable scan's hidden layer and a page where
text is drawn over other text are read by OCR instead. In a PDF that mixes both kinds of
page, each part of the text is marked, so text-layer parts are matched exactly and OCR
parts with OCR tolerance. Implementation:
[`extraction/pdf_layer.py`](backend/src/digital_mailroom/extraction/pdf_layer.py).

**Outbox and retries.** The API never publishes to RabbitMQ directly. It writes the
document and its first stage message to PostgreSQL in one transaction; a relay publishes
outbox rows with publisher confirms. Workers update a document only if its status and
version still match the message, so a duplicate or outdated message is skipped. Transient
failures (model unreachable, timeouts) go through delay queues of 5, 30 and 120 seconds;
after the fourth attempt, or on a permanent error, the document becomes `FAILED` with the
stage and reason recorded, and a person can retry it from the panel.

**Supplier account checks.** Changing the bank account on an otherwise genuine-looking
invoice is a common fraud. Every approved or exported invoice, including automatic
approvals, becomes part of its seller's history (trust on first use). A seller's first
invoice records its account (`new_supplier_account`, informational). A later invoice with
another account fails `bank_account_changed`. An account already used by a seller with a
different NIP fails `bank_account_other_seller`, and a known seller's name on a new NIP
fails `seller_name_other_nip` (names are compared after folding case, diacritics and
Polish legal-form spellings). Implementation:
[`review/bank_history.py`](backend/src/digital_mailroom/review/bank_history.py).

**Human review with assignments.** A held document can be assigned to a reviewer with a
due date. While it is assigned, other reviewers cannot approve, reject, retry or
reclassify it (`403 review_assigned_elsewhere`); administrators can. Assignments have
their own version counter, so assigning a document never conflicts with a decision being
sent at the same moment. Every human action is written to a numbered per-document journal
with the before and after values of what it changed.

**Signed webhook to Laravel.** An approved invoice is posted to the accounting app with an
HMAC-SHA256 signature over a timestamp and the raw body. The receiver checks the signature
in constant time, refuses timestamps more than 300 seconds off, and uses the delivery id,
which stays the same across retries, to write each invoice once. Server errors and
timeouts are retried; an HTTP 422 from the receiver sends the invoice back to a person for
correction. Contract: [docs/webhook.md](docs/webhook.md).

## Evaluation

`tools/synth` generates a seeded corpus of invoices (each rendered as KSeF XML, PDF and a
degraded scan or photo), trainee requests and e-mails, with a manifest of the correct
values and labelled defects. `tools/eval` submits one split and one form through normal
intake in a fresh Compose project and compares the results with the manifest. It reports
field accuracy, three approval policies (extraction only, plus rules, plus grounding),
which defects each rule caught, and time per stage.

- [docs/EVALUATION.md](docs/EVALUATION.md): corpus, metrics, results and how to reproduce them.
- [Evaluator instructions](backend/src/digital_mailroom/tools/eval/README.md) and
  [generator reference](backend/src/digital_mailroom/tools/synth/README.md).

## Testing and quality gate

```bash
bash scripts/check.sh          # fast gate
bash scripts/check.sh --all    # everything, including slow tests and the e2e suite
```

`scripts/check` runs in throwaway containers and removes them afterwards:

- backend: ruff, mypy, Alembic upgrade and model check, pytest (unit and integration tests
  against PostgreSQL and RabbitMQ);
- panel: the API contract fixtures, generated GraphQL types up to date, ESLint, `tsc`,
  Vitest, a production build without mocks;
- accounting app: `composer validate`, Pint, PHPUnit;
- with `--all`: also the slow backend tests and the Playwright suite (with axe
  accessibility checks) against the panel on the mock API.

The REST and GraphQL contract in [`docs/api/`](docs/api/README.md) is checked from both
sides: backend tests compare the endpoints with `openapi.yaml`, and the panel's mocks
execute every query against `schema.graphql`. A shared test vector checks that the Python
sender and the Laravel receiver compute the same webhook signature.

A smoke test against the real API (production panel, PostgreSQL, RabbitMQ, workers on the
`fake` model) covers sign-in, upload, live status updates and sign-out:

```bash
docker compose --env-file frontend/e2e/real.env -f compose.yaml -f compose.e2e.real.yaml run --build --rm e2e-real
docker compose --env-file frontend/e2e/real.env -f compose.yaml -f compose.e2e.real.yaml down --volumes
```

### Everyday commands

Run them as `bash scripts/<name>.sh` or
`powershell -ExecutionPolicy Bypass -File scripts\<name>.ps1`.

| Command | What it does |
|---|---|
| `scripts/setup` | First start, or restart, of the stack (above). |
| `scripts/dev` | The stack with live reload: uvicorn `--reload` for the backend, Vite HMR for the panel. Extra arguments go to `docker compose up`, e.g. `-d`. |
| `scripts/check` | The quality gate (above). |
| `scripts/dev-panel` | The panel alone on a mock API at <http://127.0.0.1:8090/>: Mock Service Worker answers `/api`, `/graphql` and `/ws` from the contract fixtures. Sign in as `admin@wektra.example` or `accounting@wektra.example`, password `demo`. |
| `scripts/e2e` | The Playwright suite on the mock API; `--screenshots` (`-Screenshots` in PowerShell) also saves screenshots to `frontend/test-results/screenshots/`. |
| `scripts/doctor` | Diagnoses the setup: Docker versions, port conflicts, model server reachability and speed, GPU memory. |
| `scripts/reset` | Stops the stack and deletes its volumes after a confirmation (`-y` / `-Force` skips it). |
| `docker compose down` | Stops the stack and keeps the data. |

To generate your own test documents:

```bash
docker compose --profile tools run --rm tools python -m digital_mailroom.tools.synth --count 30 --clean
```

The files land in `datasets/generated/` (not committed; the same seed gives the same data).
Every XML file is validated against the official FA(3) schema, offline. The files are
structurally valid but have never been through the real KSeF (no KSeF number, no UPO). On
Linux set `TOOLS_UID` and `TOOLS_GID` in `.env` to your `id -u` / `id -g` so the container
can write to `./datasets`.

### What setup cannot do for you

- Install Docker Desktop (on Windows, also enable WSL 2 when the installer asks).
- Enable GPU support in Docker for the `ollama` container (an NVIDIA GPU and its driver on
  the host).
- Install LM Studio or Ollama on the host, if you use that option, download a model and
  start its server.

## Project structure

```text
backend/                Python: API, pipeline, workers, generator and evaluator
  src/digital_mailroom/
    api/                FastAPI app: REST, GraphQL, WebSocket, auth, department scope
    intake/             upload, file type detection, deduplication by SHA-256
    messaging/          outbox, relay, RabbitMQ topology, events
    pipeline/           stage runner, workers, stages (text, classify, extract, validate, export)
    extraction/         PDF text layer, OCR, grounding, KSeF FA(3) parser
    llm/                model providers (OpenAI-compatible, fake), prompts, JSON schemas
    domain/             document types, statuses, business rules
    review/             review actions, assignments, journal, supplier account checks
    export/             webhook client, CSV and XML exports
    tools/              synth (corpus generator), eval (evaluator), seed
  alembic/              database migrations
  tests/                unit and integration tests
frontend/               React review panel, Playwright e2e tests, MSW mocks
accounting-mock/        Laravel app that receives approved invoices
docs/                   architecture, API contract, webhook contract, evaluation
datasets/examples/      a few committed example documents with their manifest
scripts/                setup, dev, check, e2e, doctor, reset (bash and PowerShell)
compose*.yaml           the stack, dev, test, mock, e2e and evaluation overlays
```

## License

[MIT](LICENSE)
