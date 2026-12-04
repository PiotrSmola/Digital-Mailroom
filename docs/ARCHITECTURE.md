# Digital Mailroom architecture

The app receives cost invoices, trainee requests and customer e-mails for a fictional
training centre. Every file is stored, read, classified, extracted and validated; a
document that passes every check is approved and routed to its department, anything else
goes to a person. Approved invoices are delivered to an accounting app.

```mermaid
flowchart LR
    Panel[React review panel] --> Gateway[nginx]
    Gateway --> API[FastAPI and Strawberry GraphQL]
    API --> DB[(PostgreSQL)]
    API --> Files[(Document volume)]
    DB --> Relay[Outbox relay]
    Relay --> Queue[[RabbitMQ]]
    Queue --> IO["worker-io: text, validate, export"]
    Queue --> LLM["worker-llm: classify, extract"]
    IO --> DB
    LLM --> DB
    IO --> Files
    LLM --> Files
    LLM --> Model["Ollama (Docker, GPU) or LM Studio"]
    IO --> Accounting[Laravel accounting app]
    Queue -->|events| API
    API -->|WebSocket| Gateway
```

| Container | Role |
|---|---|
| `web` | nginx: serves the panel and forwards `/api`, `/graphql`, `/ws`, `/docs`, `/health` to the API |
| `api` | FastAPI: REST actions, uploads and file downloads; Strawberry GraphQL for every read of the panel; WebSocket notifications |
| `postgres` | documents, stage runs, findings, review journal, exports, users, the outbox |
| `rabbitmq` | stage queues, delayed retry queues, dead letters, document events |
| `relay` | publishes outbox rows to RabbitMQ |
| `worker-io` | `text` (pdfium, Tesseract), `validate` (rules, grounding, supplier checks), `export` (webhook); ten messages at once |
| `worker-llm` | `classify` and `extract`; one model request at a time |
| `accounting-mock` | Laravel 13 app that receives approved invoices |
| `ollama` (profile `ollama`) | optional model server with the NVIDIA GPU |
| `migrate`, `seed`, `tools` | one-shot: migrations, demo data, generator and evaluator |

## Document life cycle

```mermaid
stateDiagram-v2
    [*] --> RECEIVED: upload
    RECEIVED --> TEXT_READY: text
    TEXT_READY --> CLASSIFIED: classify
    TEXT_READY --> NEEDS_REVIEW: unknown type
    CLASSIFIED --> EXTRACTED: extract
    CLASSIFIED --> NEEDS_REVIEW: no usable data
    EXTRACTED --> APPROVED: every check passed
    EXTRACTED --> NEEDS_REVIEW: a rule failed or a field is uncertain
    NEEDS_REVIEW --> APPROVED: approve
    NEEDS_REVIEW --> REJECTED: reject
    NEEDS_REVIEW --> CLASSIFIED: reclassify
    APPROVED --> EXPORTED: export (invoices)
    APPROVED --> [*]: other types
    EXPORTED --> [*]
    REJECTED --> [*]
```

Any processing stage can also end in `FAILED` (a permanent error, or retries used up),
from where a person can retry the stage or reject the document.

## Intake, outbox and retries

Intake hashes the file while streaming it to disk, detects its format and writes the
document and its first stage message to PostgreSQL in one transaction. The same bytes
uploaded again return `409 duplicate_document` with the existing id.

Nothing publishes to RabbitMQ inside a request. Messages and events go to the `outbox`
table in the same transaction as the change they describe; the relay reads unpublished
rows with `FOR UPDATE SKIP LOCKED`, publishes them with publisher confirms and marks them
published. A crash between the commit and the publish loses nothing.

Every document has a `version`. Each stage message carries the version its writer
produced, and a worker updates the document only with
`WHERE status = <expected> AND version = <message version>`, so a duplicate or overtaken
message is recorded as skipped and acknowledged. A transient error (model unreachable,
timeout, HTTP 5xx or 429) is re-published to a delay queue of 5, 30 or 120 seconds; the
fourth failed attempt, or a permanent error, sets `FAILED` with the stage and the error
code, and copies the message to a dead-letter queue for diagnosis. The database stays the
source of truth.

Native code that may hang or crash (pdfium, image decoding, Tesseract) runs in child
processes with a deadline, so a bad file cannot block a worker.

## Text stage: text layer, OCR and hidden text

- KSeF XML needs no text; it is parsed against the bundled FA(3) XSD.
- `.eml`: the main headers and the plain-text body.
- JPEG and PNG: Tesseract OCR (`pol`). The page is evened out and straightened, table rules
  are removed, tables are read row by row, and a plain second reading is added.
- PDF: decided page by page (`extraction/pdf_layer.py`).

A PDF's text layer may hold text nobody sees on the page, which would let a document
confirm values a reviewer cannot check. Each page is rendered at 72 dpi twice, as it is and
with all its text switched to the invisible render mode. A character is kept only when
both of these hold:

- **Legible size** (the legibility floor): its font size, scaled by every matrix that
  applies, is at least 3.5 pt across the baseline and 3 pt along it, and a letter's or
  digit's glyph box is at least 1.5 px. A 4 pt footer stays; 1 to 3 pt text, text squashed
  to a hairline or by horizontal scaling, and fonts that draw tiny glyphs are dropped.
- **Ink of its own**: the two renders differ on at least 30 % of its box, not counting
  the ink of neighbouring text. That removes invisible, white, transparent, clipped,
  covered and off-page text, text in hidden optional-content layers, and text laid on a
  dot leader, a `----` or `____` line or just above or below a visible line. Text typed
  on a form line keeps its own strokes and stays.

A page is read by OCR instead of its text layer when:

- it is a scan: content ink with fewer than 50 visible characters, or more invisible
  characters than visible ones (the hidden layer of a searchable scan);
- it has no text layer but has ink;
- characters of different text overlap (rule characters such as underscores, dashes and
  dots excepted; the ink rule judges those). Invisible text laid over visible text would
  otherwise pass as visible, so the page's text layer is dropped altogether.

Known limit: the checks trust the font's own account of its glyphs. A font whose
character map lies (a glyph drawn as "1" but mapped to "7") can still put text in the
source text that differs from the page; only OCR of that page would catch it.

A PDF can therefore mix text-layer pages and OCR pages. Its source text then marks every
part with a line such as `[page 1: text layer]` or `[page 2: OCR]`, also when OCR found
nothing (marker lines found in a page's own text are removed first). Grounding searches
the text-layer parts exactly and the OCR parts with OCR tolerance
(`extraction/source_parts.py`), so one scanned page does not loosen the matching for the
rest of the document.

## Classification and extraction

KSeF XML and e-mails are classified from their content type; KSeF XML is extracted by the
parser. Everything else goes to the model through an OpenAI-compatible API:

- PDFs send the visible text with up to three page images; scans and photos send the page
  images with the OCR text;
- `temperature=0` and a fixed seed;
- `response_format` with a JSON Schema generated from the document type's Pydantic model;
- an answer that is not usable JSON is sent back for correction up to
  `LLM_CORRECTION_ATTEMPTS` times, then the document goes to review
  (`invalid_model_answer`). JSON that the Pydantic model refuses becomes
  `invalid_extraction`.

The `fake` provider answers from a manifest (the example documents, or a generated
corpus), finding the file by the invoice number in its text or by its SHA-256. It lets the
whole system run and be evaluated without a GPU.

**Ollama in Docker.** The optional `ollama` service (profile `ollama`, `ollama/ollama`
with an NVIDIA GPU reservation) keeps its models in the `ollama_models` volume and runs
them with a context of `OLLAMA_NUM_CTX` tokens (32768 by default). The workers reach it at
`http://ollama:11434/v1`. `worker-llm` holds one model request at a time, so a single
12B model on a 16 GB GPU serves the whole pipeline. The evaluation overlay
`compose.eval.ollama.yaml` starts its own `ollama` service that mounts the same model
volume read-only.

## Validation

The validate stage runs the document type's rules, grounds every extracted field and, for
invoices, runs the supplier checks. It approves only when every rule passed and no field is
`uncertain`.

**Rules.** Invoices: line and rate arithmetic, totals, NIP and bank account checksums, due
date after issue date, the buyer is the organisation, the issue date is not in the future
(compared with the intake date, never the clock), no duplicate of seller NIP and number.
Trainee requests are checked against the trainee roster; e-mails against their sender
address and the allowed categories.

**Grounding** (`extraction/grounding.py`). Each field gets a state:

- `confirmed`, basis `xml`: read from KSeF XML;
- `confirmed`, basis `source_text`: the value is printed in the source text, in any of its
  usual spellings (dates, amounts, NIP with or without dashes, company legal forms), with
  the character offsets of the evidence;
- `confirmed`, basis `rule`: a passed rule vouches for it (a checksum, or arithmetic tying
  a short value to grounded values of the same row);
- `uncertain`: not found and not vouched for;
- `rule_failed`: a rule failed on it;
- `model_judgement`: a field that is not in the text by nature (an e-mail's category).
  It does not block approval.

A value must also be printed where its role puts it:

- row: a line's unit, quantity, price and net value lie in the row of that line's name;
- label: a date follows its own label, and that label's window ends at the next date label;
- party section: the seller's and the buyer's name, NIP and address lie in their own
  section, or in the block around that party's NIP line (its column when both NIPs share
  a line), and the two parties never share a name;
- invoice number: never right after another document's label ("Nr zamówienia",
  "Proforma nr", "Dotyczy faktury nr") and after its own label when one is printed;
- account: the first account after an account label, never in the buyer's block.

A long value found only in another role's place is contradicted: it stays `uncertain` and
no rule may vouch for it. Short values (fewer than four letters and digits) count only
near their label or their row.

**Supplier checks** (`review/bank_history.py`). The history is every earlier invoice in
`APPROVED` or `EXPORTED` with approved data, whether a person or the pipeline approved it
(trust on first use). For an invoice with a valid seller NIP:

| Finding | Result | When |
|---|---|---|
| `new_supplier_account` | passed, informational | the seller has no approved invoice with an account yet; this one establishes it |
| `bank_account_changed` | failed, `payment.bank_account` | the seller has approved accounts and this one is not among them |
| `bank_account_other_seller` | failed, `payment.bank_account` | the account appears on approved invoices of another NIP |
| `seller_name_other_nip` | failed, `seller.nip` | the seller's normalised name (case, diacritics, punctuation and Polish legal-form spellings folded) belongs to another NIP |

Known gap: the history is what was approved before the invoice was validated. Two first
invoices of a new seller with different accounts validated at the same moment both pass
with `new_supplier_account`.

## Review

Session cookies (or bearer tokens for integrations) and the department scope apply to REST,
GraphQL and the WebSocket alike. A reviewer sees their department's documents and their own
uploads that have no department yet; a document outside the scope behaves as missing. The
server computes `availableActions` for each document, and the panel shows exactly those.

- **Actions**: approve, approve with corrections (the whole corrected invoice; the server
  re-runs the rules on it and stores the result as `finalFindings` next to the pipeline's
  findings), reject with a reason, reclassify, retry a failed stage. Every action takes
  the `version` the person saw (`409 document_version_conflict` otherwise).
- **Assignments**: a pending review can be assigned to a user with a due date. While it is
  assigned, other reviewers cannot approve, reject, retry or reclassify it
  (`403 review_assigned_elsewhere`); the assignee and administrators can. An assignment has
  its own counter, `assignmentVersion`, and does not change `version` or `updatedAt`, so
  assigning never conflicts with a decision being sent. Saving the same assignee and date
  again writes nothing. Reclassifying into another department clears the assignee and the
  due date. A review becomes overdue on the day after its due date (Europe/Warsaw).
- **Journal**: each human action (`assign`, `approve`, `reject`, `retry`, `reclassify`) is
  stored with a per-document sequence number, the actor, the document version after it,
  and the before and after value of every field it changed. The assignee is stored as its
  id and its display name at the time.

## Export and accounting

Approving an invoice queues the `export` stage in the same transaction. The stage posts the
invoice to the accounting app with `X-Mailroom-Signature`, an HMAC-SHA256 over the
timestamp and the raw body. The receiver verifies it in constant time, accepts timestamps
within 300 seconds, and writes each delivery id and each document once. Timeouts, 408,
425, 429 and 5xx are retried (honouring `Retry-After`); an HTTP 422 marks the export failed
and lets a person correct the invoice and approve it again; any other 4xx fails the export.
Accounting reviewers and administrators can also download approved invoices for a range of
received days as CSV or XML.

## Further reading

- [API contract](api/README.md) and [WebSocket events](api/events.md)
- [Pipeline and queue behaviour](../backend/src/digital_mailroom/pipeline/README.md)
- [Webhook contract](webhook.md)
- [Evaluation](EVALUATION.md)
