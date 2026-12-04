# Synthetic document generator (`digital_mailroom.tools.synth`)

The generator creates a ground-truth record per invoice and renders it into several forms
(KSeF FA(3) XML, PDF with a text layer, scanned/photographed image), so every generated file
has a known correct extraction result. This file describes how to run it, what it writes and
the interfaces between its parts.

## Usage

```bash
docker compose --profile tools run --rm tools python -m digital_mailroom.tools.synth
docker compose --profile tools run --rm tools python -m digital_mailroom.tools.synth --count 30 --clean
docker compose --profile tools run --rm tools python -m digital_mailroom.tools.synth --examples
docker compose --profile tools run --rm tools python -m digital_mailroom.tools.synth \
  --out datasets/generated --clean --count 80 --trainee-requests 15 --emails 15 \
  --vary-invoice-layouts --invoice-defects --image-profiles scan,phone,phone_hard
```

The last command is the evaluation corpus (about 270 files). It writes to
`datasets/generated`, the directory `compose.eval.yaml` mounts for the `fake` provider, so
the evaluator reads `datasets/generated/manifest.jsonl` (see `tools/eval/README.md`).

Add `--build` to `run` after changing the code (the `tools` image contains the sources).

| Option | Default | Meaning |
|---|---|---|
| `--seed N` | `20261115` (`DEFAULT_SEED`; `20261101`, `EXAMPLES_SEED`, with `--examples`) | seed of the whole data set |
| `--count N` | 30 (3 with `--examples`) | number of records; each gives one file per form |
| `--out DIR` | `datasets/generated` (`datasets/examples` with `--examples`) | output directory, relative to `/app`, where `./datasets` of the repository is mounted |
| `--forms LIST` | `ksef_xml,pdf,image,eml` | comma-separated subset of the forms; each type renders the forms it has (invoices `ksef_xml,pdf,image`, trainee requests `pdf,image`, e-mails `eml`) |
| `--image-profiles LIST` | `scan,phone` | image profiles used in turn by record index, from `scan`, `phone`, `phone_hard` (the evaluation corpus uses all three); a repeated name weights it; an unknown name is a usage error (exit 2) |
| `--vary-invoice-layouts` | off | use separate PDF and image layout pools for the dev and test splits; incompatible with `--examples` |
| `--reference-date YYYY-MM-DD` | `2026-11-15` (`REFERENCE_DATE`) | issue dates fall within 60 days before it; with `ksef_xml` in `--forms` it must lie in 2025-10-31..2049-12-02 (FA(3) dates an invoice's creation, derived from the issue date, from 2025-09-01 and accepts no date after 2050-01-01), otherwise a usage error (exit 2) |
| `--clean` | off | delete the output directory first; refused outside `datasets/` and for `datasets/` itself |
| `--trainee-requests N` | 20 (3 with `--examples`) | trainee requests: one file each, PDF and scanned image in turn (of `--forms`); 0 for none |
| `--emails N` | 20 (3 with `--examples`) | customer e-mails, one `.eml` each (needs `eml` in `--forms`); 0 for none |
| `--invoice-defects` | off | labels about one invoice record in five of each split with one defect and lets about one test record in five come from a returning dev seller (see "Defects and returning sellers"); the same record is rendered in all forms |
| `--examples` | off | the small committed preset: 3 invoice records, 3 trainee requests and 3 e-mails of their own seed (`EXAMPLES_SEED`) into `datasets/examples/`, cleaned first; the trainee requests and e-mails follow a fixed defect plan (`EXAMPLES_TRAINEE_DEFECTS`, `EXAMPLES_EMAIL_DEFECTS`, `EXAMPLES_EMAIL_HTML` in `cli.py`) |

Without `--clean`, files of an earlier, larger run stay next to the new ones (only the
manifest lists what this run wrote). The run ends with exit code 1 and no manifest when a
record cannot be rendered or numbered (for example a record FA(3) cannot express; the
message names the record and the file) or the output is not usable (not writable, or a
file where a directory should be). On Linux set `TOOLS_UID` and
`TOOLS_GID` in `.env` (see `.env.example`) so the container user owns `./datasets`.

### Output

```
<out>/
  manifest.jsonl                  one JSON object per file, in record order
  invoice/ksef_xml/0000.xml       FA(3) XML, schema-valid
  invoice/pdf/0000.pdf            PDF, real text layer (layout "basic", or by split, below)
  invoice/image/0000-scan.jpg     degraded JPEG (profile in the name: scan, phone, phone_hard)
  invoice/ksef_xml/0001.xml ...   file name = record index, 4 digits
```

For record `i` (all derived from `(seed, i)`, independent of `--count` and `--forms`):

- **Numbers.** The forms of one record are different invoices of the same seller: the XML
  keeps the record's number, the PDF and the image continue the seller's running number in
  the same style (`sibling_numbers`: `FV/12/11/2026`, `FV/13/11/2026`, `FV/14/11/2026`), so
  the duplicate rule never pairs them. Each manifest entry's `expected` carries its file's
  number. The image is rendered from a PDF with the image's own number (not the PDF file).
- **Image profile** is `--image-profiles[i % n]` (by default `scan`, `phone`, `scan`, ...);
  the image seed is a hash of `(seed, i)`, independent of the profile, so a `phone_hard`
  run shows the same scenes (desk, light direction, ...) as the `phone` images of the same
  seed, with stronger values. The entry's `degradation` records the values drawn.
- **Split** `dev` / `test` from a hash of `(seed, i)`, about 70/30; all forms of a record
  share it.
- **Invoice layout.** With `--vary-invoice-layouts`, records within each split rotate in
  manifest order through their layout pool. Dev uses `basic`, `ledger` (stacked parties
  and a compact table) and `service` (party cards and a full-width VAT summary). Test
  uses `date_grid` (date headings and values on separate rows), `party_columns` (party
  cards with explicit name and address labels) and `itemized` (a seller letterhead, the
  buyer in one framed row, every line item as a labelled block instead of a table row, a
  transposed VAT summary with a column per rate, and its own wording and structure for
  the amount due, the payment terms, the VAT exemption and the signatures; it shares only
  the page skeleton and the formatting filters, none of the invoice macros). The PDF and image of a record share a
  layout, while KSeF XML uses `fa3`. Regular runs and `--examples` use `basic` for
  rendered invoices.

  How "held out" each test layout is (`render_pdf.HELD_OUT_PDF_LAYOUTS`,
  `UNSEEN_PDF_LAYOUTS`):

  | Layout | Model | Grounding rules and OCR |
  |---|---|---|
  | `date_grid`, `party_columns` | never shown (no prompt or example uses them) | seen: the grounding of stacked date labels and labelled party columns was developed on them |
  | `itemized` | never shown | never seen: added for the evaluation only, never used to develop or tune anything |

  So `date_grid` and `party_columns` measure how the model generalises; only `itemized`
  measures how the whole pipeline handles an unknown layout. Keep it that way: do not tune
  grounding or OCR on `itemized`. A layout used for tuning moves to the first row, and a
  new never-seen layout replaces it.

### Defects and returning sellers (`--invoice-defects`)

`cli.invoice_plan` decides per record, from its position within its split: one record in
five of each split carries one defect, cycling through the split's list; another one test
record in five comes from a returning seller. The anchor of a returning seller is the
latest clean dev record before it; the evaluator runs the dev split's clean invoices of
the evaluated sellers through the pipeline first, so they are approved before the test
invoices arrive (`tools/eval/README.md`).

| Defect | Split | What the record does | Rule it breaks (`DEFECT_RULES`) |
|---|---|---|---|
| `bank_account_changed` | test | the anchor's seller with another valid account | `bank_account_changed` |
| `duplicate_number` | test | the anchor's seller, number (per form), dates and payment terms, other lines | `duplicate` |
| `totals` | both | gross 1.00 above net + VAT | `totals` |
| `future_issue_date` | both | issue date 1-14 days after the reference date (sale and due dates and the number's month follow) | `issue_date` |
| `seller_nip` | both | last NIP digit changed (checksum fails) | `seller_nip` |
| `due_date` | both | due date 1-10 days before the issue date | `due_date` |
| `foreign_buyer_nip` | both | a valid NIP that is not the organisation's | `buyer_organization` |

The test split starts its cycle with the two defects that need an anchor (and uses
`totals` while there is none yet); a returning seller without a defect keeps the anchor's
account, so its invoice should pass. Every defect breaks exactly its own rule
(`tests/unit/test_synth_defect_plan.py`). With 80 records the test split holds about 24
per form, about five of them defective, so roughly the first five defects of the cycle
appear there; a larger `--count` covers more.

### Determinism

The same arguments give the same records, numbers, splits, XML bytes and manifest: a
second run writes a byte-identical `manifest.jsonl`, SHA-256 values included, **within the
same `tools` image build**. The bytes of PDFs and JPEGs (and so their SHA-256) depend on
the fonts and on the WeasyPrint, Pango, pypdfium2, Pillow and libjpeg versions in the
image, so a rebuilt image may change them; the XML does not. Consumers that need to
recognise a file, such as the stage-2 `fake` model provider, should key on the invoice
number in the file's `expected` record, not on the file hash. The seller NIP and number are
unique per file within a data set, and also between the default data set and the committed
examples: `--examples` has a seed of its own (`EXAMPLES_SEED`), because with the default
seed the examples would be records 0-2 of every default set (record `i` does not depend on
`--count`), byte-identical files that the pipeline would refuse as duplicates.

Code, names and comments are English; the document content is Polish (it is data).

### Trainee requests and customer e-mails (stage 6)

```
<out>/
  trainee_request/pdf/0000.pdf          the trainee office's form (layout "form"), text layer
  trainee_request/image/0001-scan.jpg   the same form scanned (profiles as for invoices)
  customer_email/eml/0000.eml           RFC 5322, CRLF, UTF-8 quoted-printable
```

- **Trainee requests** (`trainee_requests.py`): a trainee of the demo roster
  (`trainees.py`, the same rows `tools/seed.py` loads into the `trainees` table) asks for
  one of `RequestKind` (ticked box) with a Polish justification. The printed form number
  (`WK/<year>/<5 digits>`, a block of numbers per seed) is the entry's `key`, by which the
  `fake` model provider finds the file whatever its bytes. About 25 % carry one defect
  (`TraineeDefect`): `trainee_number_format` (a digit missing or extra),
  `unknown_trainee`, `unknown_course` (one digit off a real code),
  `trainee_course_mismatch`. `record_problems` checks every record against the roster.
- **E-mails** (`emails.py`): a scenario per category (enrolment, payments, platform,
  certificates, complaint, other) with its urgency and Polish summary (the expected
  `model_judgement` values), from a trainee or a prospective customer (Faker names at
  `.example` domains); about 40 % carry an HTML alternative (no attachments), about 15 %
  the defect `invalid_sender_address` (the top-level domain left off, or a dot for the
  `@`). Headers: Return-Path, Received, Message-ID, Date, From, To, Subject, User-Agent.
  The bytes depend on the standard library only, so the `fake` provider finds an e-mail
  by its SHA-256.
- Splits and image seeds hash the type with `(seed, index)`; invoices keep their values.

## Where things run

| Image | Has | Used for |
|---|---|---|
| `tools` (`docker compose --profile tools run --rm tools python -m ...`) | runtime deps + `synth` group (Faker, Jinja2, WeasyPrint), Pango/HarfBuzz, fonts | running the generator; `./datasets` is mounted at `/app/datasets` |
| `dev` (`scripts/check`, `compose.test.yaml`) | everything, incl. the `tools` system libraries and fonts | tests, ruff, mypy |
| `runtime` (api, workers) | runtime deps only: `lxml`, `pypdfium2`, `pillow`, ... | the pipeline; it must never import `faker`, `jinja2` or `weasyprint` |

Fonts available to WeasyPrint (all with full Polish glyph coverage): `DejaVu Sans`,
`DejaVu Serif`, `DejaVu Sans Mono`, `Liberation Sans`, `Liberation Serif`,
`Liberation Mono`, `Carlito`. Name them explicitly in CSS; do not rely on generic fallbacks.

`lxml`, `pypdfium2` and `weasyprint` ship no type information; mypy is configured to treat
them as `Any` (`pyproject.toml`). Keep their calls behind small typed functions.

## Modules

| Module | Owner | Status |
|---|---|---|
| `records.py` | foundation | done: `InvoiceRecord`, `Defect`, `DEFECT_RULES`, `generate_invoice_records`, `with_number`, `with_defect`, `with_seller_of`, `sibling_numbers` |
| `domain/types/invoice.py` | foundation | done: lenient `Invoice` (shared target schema) and its parts |
| `domain/rules/amounts.py`, `domain/rules/consistency.py` | foundation | done: arithmetic, `consistency_problems` |
| `catalogue.py` | foundation | done: seller kinds, items, legal forms, number styles (data only) |
| `manifest.py` | foundation | done: `ManifestEntry`, JSONL read/write |
| `ksef_xml.py` + `digital_mailroom/extraction/ksef/` | KSeF agent | done: contract below |
| `render_pdf.py` + `templates/` | PDF agent | done: contract below |
| `degrade.py` | image agent | done: contract below |
| `cli.py` + `__main__.py` | integration step | done: `python -m digital_mailroom.tools.synth` |

## The record (`records.py`)

`InvoiceRecord` is a frozen pydantic model and the only input of every renderer. It
extends the domain model `Invoice` (`digital_mailroom/domain/types/invoice.py`), the target
schema shared with the KSeF parser and the language-model extraction. `Invoice` checks
types and formats only, so it can hold what a defective document says, and leaves optional
what a legally valid invoice may omit: `place_of_issue`, `Party.address_line2`, a line's
`unit`, `quantity` and `unit_net_price`, and every payment detail (`Payment` itself is
always there). `InvoiceRecord` makes those required again through its parts
(`RecordParty`, `RecordLine`, `RecordPayment`, which also accept and re-validate the
lenient parts), is never paid, adds `defects` and refuses every consistency problem it
does not declare. Renderers take an `Invoice` and only read attributes; for generated
records every field below is present. Field by field (FA(3) element in brackets):

- `number` [`P_2`], `issue_date` [`P_1`], `sale_date` [`P_6`], `place_of_issue` [`P_1M`],
  `currency` = `"PLN"` [`KodWaluty`]
- `seller` [`Podmiot1`], `buyer` [`Podmiot2`]: `Party(name, nip, address_line1,
  address_line2, country_code)`; `nip` = 10 digits, no separators [`NIP`]; `address_line1`
  [`AdresL1`] = street and number, `address_line2` [`AdresL2`] = postal code and city,
  `country_code` [`KodKraju`]. The buyer is always the organisation
  (`organization_party()`, built from `domain/organization.py`).
- `lines: tuple[InvoiceLine, ...]` [`FaWiersz`], 1..6 lines: `position` [`NrWierszaFa`],
  `name` [`P_7`], `unit` [`P_8A`], `quantity` [`P_8B`], `unit_net_price` [`P_9A`],
  `net_value` [`P_11`], `vat_rate: VatRate` [`P_12`]
- `rate_totals: tuple[RateTotal(rate, net, vat), ...]`, one per rate present; the generator
  writes them in `VatRate` order (23, 8, 5, 0 KR, zw), the rules accept any order and ignore
  a row of zeros for a rate without lines. `rate.net_field` / `rate.vat_field` give the FA(3) element
  names (`P_13_1`/`P_14_1`, `P_13_2`/`P_14_2`, `P_13_3`/`P_14_3`, `P_13_6_1`/None,
  `P_13_7`/None). For `0 KR` and `zw` the `vat` is `0.00` and there is no VAT element.
  The generator does not produce `0 KR` (a training company's suppliers do not use it);
  the model, the renderers and the rules support it.
- `total_net`, `total_vat`, `total_gross` [`P_15` = `total_gross`]
- `payment: Payment(due_date, form, bank_account, paid, payment_date)`
  [`Platnosc/TerminPlatnosci/Termin`, `FormaPlatnosci` code `"6"` = transfer,
  `RachunekBankowy/NrRB` = 26 digits, `Zaplacono`, `DataZaplaty`]. Stage 1 always
  generates unpaid transfers with an account (`paid` is always false in a record).
- `exemption_basis: str | None`: set exactly when a line is `zw`, e.g.
  `"art. 43 ust. 1 pkt 37 ustawy o VAT"` [`Adnotacje/Zwolnienie/P_19A`].
- `defects: tuple[Defect, ...]`: empty in stage 1; stage 7 lists deliberate defects. Names
  outside the `Defect` enum are rejected. Listing a `ConsistencyCheck` code allows exactly
  that check to fail, and the record must really fail it, so `defects` always describes
  the record. `duplicate_number`, `foreign_buyer_nip` (verified: the buyer is not the
  organisation), `future_issue_date` and `bank_account_changed` are defects no
  self-check can see. `DEFECT_RULES` names the validation finding each defect breaks.

Canonical values, so `str(value)` is already the right text for XML:
amounts are `Decimal` with exactly 2 places (`"1950.00"`), unit prices at least 2 places
and no other trailing zeros (`"12.50"`, `"0.125"`),
quantities without trailing zeros (`"650"`, `"2.5"`), text fields whitespace-collapsed.
Floats are refused; in JSON and in the JSON Schema amounts are strings with a pattern
(FA(3) `TKwotowy` style), so a schema-constrained model emits `"1234.50"`. The schema and
the model accept the same values (at most 16 integer digits, a quantity above zero, a unit
price of zero or more, non-blank text); the model also accepts other spellings of them (a
JSON integer, `1e2`, `+1`, surrounding spaces) and normalises them. Values too large for
FA(3) (`"1" * 30`, `"1e30"`) are a `ValidationError`. `nip` follows `etd:TNrNIP`, so a
broken seller NIP can only break the checksum, never the XSD. The schema is written for
constrained decoding: strings with patterns, enums as local `$ref`s (an optional enum
inline), `anyOf` only of a primitive and `null`, and descriptions that map printed words
to codes (`PaymentForm`: 1 gotówka ... 6 przelew, 7 mobilna; `VatRate`: a printed "0%" is
`0 KR`, `zw` is exempt).

Arithmetic (`domain/rules/amounts.py`): `net_value = round_half_up(quantity *
unit_net_price, 2)`; per rate `vat = round_half_up(net * rate / 100, 2)` on the per-rate
net sum; totals are sums, computed in a local decimal context wide enough for any value
the model accepts. `consistency_problems(invoice, *, tolerance=Decimal("0.01"))`
(`domain/rules/consistency.py`) reports what breaks this, a due date before the issue date,
bad NIP/NRB checksums, a paid state without its payment date (or the other way round) or a
missing/extra exemption basis, as `Problem(code, kind, field, message, params)` (table
below). `InvoiceRecord` runs it with zero tolerance, the stage-2 rules with the default 1
grosz (per line for a rate's VAT). Renderers never re-check the arithmetic and never
compute amounts themselves: they print the record's values.

### Consistency problems

`code` is the `ConsistencyCheck` value (also the defect name), `kind` the `ProblemKind`
value: the panel picks its sentence by `(code, kind)`, fills it from `params` (all strings)
and marks `field` as `rule_failed`. `field` is a path into the invoice with 0-based list
indexes (`lines[0]` is the first line, whatever its `position`). `message` is English, for
logs only. Codes come in the order of the table, and so do the kinds of every code except
`rate_totals`: its problems are reported row by row (the kinds of one row in table order,
`duplicate_rate` and `unexpected_rate` end a row's checks), then every `missing_rate` last,
in `VatRate` order.

| `code` | `kind` | `field` | `params` | When |
|---|---|---|---|---|
| `line_positions` | `not_sequential` | `lines` | `positions` (comma-separated) | positions are not 1, 2, ... |
| `line_net_value` | `mismatch` | `lines[i].net_value` | `position`, `value`, `expected` | net value != quantity x unit price; lines without either are skipped |
| `rate_totals` | `duplicate_rate` | `rate_totals[i]` | `rate` | a rate's row repeated (the first one is checked) |
| `rate_totals` | `unexpected_rate` | `rate_totals[i]` | `rate`, `net`, `vat` | a non-zero row for a rate no line has (a row of zeros is ignored) |
| `rate_totals` | `net_mismatch` | `rate_totals[i].net` | `rate`, `value`, `expected` | row net != sum of its lines |
| `rate_totals` | `vat_mismatch` | `rate_totals[i].vat` | `rate`, `value`, `expected` | row VAT != net x rate (tolerance per line of the rate) |
| `rate_totals` | `missing_rate` | `rate_totals` | `rate`, `expected` (its lines' net sum) | lines of a rate with a non-zero sum but no row |
| `totals` | `net_mismatch` | `total_net` | `value`, `expected` | total net != sum of the rows' net |
| `totals` | `vat_mismatch` | `total_vat` | `value`, `expected` | total VAT != sum of the rows' VAT |
| `totals` | `gross_mismatch` | `total_gross` | `value`, `expected` | gross != total net + total VAT |
| `due_date` | `before_issue_date` | `payment.due_date` | `due_date`, `issue_date` | unpaid, and due before the issue date |
| `payment` | `paid_without_date` | `payment.payment_date` | (none) | paid, but no payment date |
| `payment` | `date_without_paid` | `payment.paid` | `payment_date` | a payment date, but not paid |
| `seller_nip` | `checksum` | `seller.nip` | `nip` | NIP checksum fails |
| `buyer_nip` | `checksum` | `buyer.nip` | `nip` | NIP checksum fails |
| `bank_account` | `missing` | `payment.bank_account` | (none) | an unpaid transfer without an account |
| `bank_account` | `checksum` | `payment.bank_account` | `bank_account` | the account fails mod 97, paid or not |
| `exemption_basis` | `missing` | `exemption_basis` | (none) | an exempt (`zw`) line, no basis |
| `exemption_basis` | `unexpected` | `exemption_basis` | `exemption_basis` | a basis, but no exempt line |

`paid` means nothing is left to pay (the document states the full amount was paid); a
partial payment, "Zapłacono: 0,00" or "Pozostało do zapłaty" above zero is `paid` = false.
A paid invoice (`payment.paid`) is not checked for its due date or for a missing account;
an account it prints is still checked (mod 97).

Invoices with annex-15 goods (laptops, `Item.annex_15` in `catalogue.py`) are kept at or
below `MPP_THRESHOLD` (15 000 PLN gross), so no generated invoice requires split payment.

Other helpers: `generate_invoice_records(seed, count, reference_date)` (deterministic;
record `i` does not depend on `count`), `with_number(record, number)`,
`record_to_json` / `record_from_json`, `DEFAULT_SEED`, `REFERENCE_DATE` (2026-11-15; never
use the system clock). Identifier helpers for formatting live in the domain layer:
`domain.rules.nip.format_nip` (`583-274-10-92`) and `domain.rules.bank_account.format_nrb`
(`61 1090 1014 0000 0712 1981 2874`).

## Rules for every renderer

1. **Pure and deterministic.** Output depends only on the arguments. Same arguments, same
   bytes, across processes and runs: no system clock, no `uuid4`, no unseeded randomness, no
   global `random`, no environment-dependent paths in the output. Randomness comes only from
   `random.Random(seed)` (or a value derived from the arguments).
2. **No network.** Nothing is fetched (the WeasyPrint `url_fetcher` refuses every URL;
   lxml parsers use `no_network=True`).
3. **Errors.** An unknown `layout` / `profile` raises `ValueError` naming the valid ones.
   A renderer never returns partial output; failures raise.
4. **Read-only input.** Never mutate or re-create the record; render what it holds.
5. **Take an `Invoice`.** Type hints use the lenient domain model; the record's
   attributes keep their names, so a renderer works for any `Invoice`.
6. **Tests** go in `backend/tests/unit/test_<module>.py` and run in the `dev` image.

## `ksef_xml.py` (KSeF agent)

```python
def render_ksef_xml(record: Invoice) -> bytes: ...
```

- Returns a UTF-8 FA(3) document (`<?xml version="1.0" encoding="UTF-8"?>`), schema
  `1-0E`, namespace `http://crd.gov.pl/wzor/2025/06/25/13775/` as the default namespace,
  following the FA(3) reference bundle (`FIELD_MAP.md`): `RodzajFaktury` = `VAT`,
  `Podmiot2/JST` = `2` and `GV` = `2`, the plain `Adnotacje` block, element order as in the
  XSD.
- `Naglowek/DataWytworzeniaFa` is derived from the record, not the clock:
  `f"{record.issue_date.isoformat()}T09:00:00Z"`. `SystemInfo` = `Digital-Mailroom synth`.
- `P_6` only when `sale_date != issue_date`. Summary fields via `VatRate.net_field` /
  `vat_field`. With an exemption basis: `Zwolnienie` = `P_19`=1 + `P_19A`=basis, otherwise
  `P_19N`=1.
- Optional values that are None leave their element out; an element is never written
  empty. No `place_of_issue`: no `P_1M`. No `address_line2`: no `AdresL2`. A line without
  `unit`, `quantity` or `unit_net_price`: no `P_8A`, `P_8B` or `P_9A` (FA(3) needs none of
  them; `P_11`, the line net value, is always written). `Platnosc`, children in XSD order:
  a paid invoice gets `Zaplacono`=1 + `DataZaplaty` first; no `due_date`: no
  `TerminPlatnosci`; no `form`: no `FormaPlatnosci`; no `bank_account`: no
  `RachunekBankowy`; and a payment without any of them (unpaid, no details, like official
  sample 26) leaves out `Platnosc` itself.
- Every output passes `validate_fa3`: the renderer validates its own output and never
  returns an invalid document. The lenient `Invoice` can hold values FA(3) cannot express;
  for those it raises `ValueError` naming the problem: a rate listed twice in
  `rate_totals` and a paid invoice without a `payment_date` or a `payment_date` on an
  unpaid one (FA(3) has `DataZaplaty` only together with `Zaplacono`), all checked up
  front, and through the validator's messages an issue date before 2025-09-01
  (`DataWytworzeniaFa` is derived from it), an amount with more than 16 integer digits
  (which the `Invoice` model itself already refuses) or a country code outside the
  schema's list. The generator's records never hit these (they are complete and never
  paid, so their XML is unchanged by the optional-field handling); the command line turns
  such an error into exit code 1.

Validator and parser, part of the runtime package because the stage-2 pipeline parses
KSeF too (only `lxml`, no `synth` dependencies):

```python
# digital_mailroom/extraction/ksef/__init__.py (implemented in schema.py)
def parse_fa3(xml: bytes) -> tuple[etree._Element | None, list[str]]: ...
def validate_fa3(xml: bytes) -> list[str]: ...  # parse_fa3(xml)[1]
```

- `parse_fa3` is the only way to read an invoice; the stage-2 extractor takes the tree from
  it and never builds a parser of its own. Its parser fetches nothing, expands no entities
  and loads no DTD. `root` is None for malformed XML and for a document with a DOCTYPE; a
  well-formed but schema-invalid document still gives its root.
- Both return an empty problem list for a valid document and one `"line N: message"` per
  problem otherwise. Malformed XML is reported in the list, not raised.
- The XSD closure is copied into `digital_mailroom/extraction/ksef/xsd/` (entry point
  `schemat.xsd`, `schemaLocation` rewritten to local files, as in the bundle's `xsd/`),
  together with a short `SOURCES.md` (origin URLs and SHA-256). The schema is loaded once
  per process; a remote reference in it raises `RemoteResourceError` naming the URL, and
  nothing is fetched.
- The schema facts shared by readers and writers live in `extraction.ksef` too:
  `FA3_NAMESPACE`, `FA3_SCHEMA_VERSION`, `FA3_FORM_CODE`, `FA3_SYSTEM_CODE`,
  `FA3_FORM_VARIANT` and `SUMMARY_NET_FIELDS` (the `P_13_x` net-sum fields in XSD order).

## `render_pdf.py` (PDF agent)

```python
DEV_PDF_LAYOUTS = ("basic", "ledger", "service")
HELD_OUT_PDF_LAYOUTS = ("date_grid", "party_columns")
UNSEEN_PDF_LAYOUTS = ("itemized",)
TEST_PDF_LAYOUTS = HELD_OUT_PDF_LAYOUTS + UNSEEN_PDF_LAYOUTS
PDF_LAYOUTS = DEV_PDF_LAYOUTS + TEST_PDF_LAYOUTS


def render_invoice_pdf(record: Invoice, layout: str = "basic") -> bytes: ...
def render_invoice_html(record: Invoice, layout: str = "basic") -> str: ...  # debugging
```

- HTML/Jinja2 → WeasyPrint. Templates in `tools/synth/templates/`: one
  `invoice_<layout>.html.j2` per layout extending `_base.html.j2`, shared macros in
  `_invoice.html.j2`, CSS in `common.css` + `<layout>.css`; loaded from the directory next
  to the module with `autoescape=True`, `undefined=StrictUndefined`. CSS is inserted raw
  through the `stylesheet()` global. Layout-specific markup stays in templates and
  formatting stays in shared filters.
- A4, one page for up to 6 lines, a real text layer (no text as images), one of the
  bundled fonts.
- Shows every field of the record a reader needs: "Faktura VAT" and the number, issue date,
  sale date, place of issue, seller and buyer (name, address lines, NIP), the line table
  (Lp., name, unit, quantity, unit net price, net value, VAT rate), the per-rate summary
  (net, VAT, gross per rate), totals, payment form ("przelew"), due date, bank account and,
  if set, the exemption basis.
- Optional fields of a lenient `Invoice`: no `place_of_issue` leaves out the "Miejsce
  wystawienia" row; no `address_line2` leaves out that address line (a foreign country code
  then gets a line of its own); a line without `unit`, `quantity` or `unit_net_price`
  prints "—" in those cells; no `form`, `due_date` or `bank_account` leaves out its row,
  and a payment without any detail (unpaid) leaves out the whole payment table. A paid
  invoice prints "Zapłacono: <payment date>" instead of the due date, and below the
  summary "Razem brutto: <gross> PLN" instead of "Razem do zapłaty". "Słownie" spells the
  gross either way and directly follows the line that prints it; a paid invoice then adds
  "Do zapłaty: 0,00 PLN".
- Polish formatting is the renderer's choice and may vary between layouts (e.g.
  `1 234,50 zł`, `15.11.2026`, NIP `583-274-10-92`, rate `23%` / `zw`), but the printed
  values must be the record's values. A None that reaches the output prints as a dash:
  every filter takes None (the text filters return "—", the formatting filters pass it on
  to Jinja's `finalize`), so a None never prints "None" and never raises.
- Text layer: record text and the amount in words go through the `text` filter (the
  invoice number through `nobreak`), which puts a WORD JOINER (U+2060) around every `-`,
  `/` and dash inside a word, so words wrap only at spaces (`nobreak`: not at all) and the
  text layer gives back the record's exact values: no U+FFFE for a line-end hyphen, no
  halves of `Kowalska-Nowakowska`, `FV/12/11/2026` or `50/100` joined by a space.
  WeasyPrint draws no glyph for U+2060. Only a word wider than its cell still breaks, as a
  last resort (`overflow-wrap: anywhere`, class `text`).
- Byte-identical output for the same record and layout within one `tools` image build (no
  dates or ids in the templates or metadata, `pdf_identifier=False`); keep it that way.
  Across builds the bytes may change: the WeasyPrint version is the PDF `/Producer`, and
  layout and font embedding depend on Pango, HarfBuzz, fontconfig and the fonts from apt
  and on the packages pinned in `uv.lock`.

## `degrade.py` (image agent)

```python
IMAGE_PROFILES: tuple[str, ...] = ("scan", "phone", "phone_hard")

type Params = dict[str, str | float | bool]


def pdf_to_image(pdf: bytes, *, seed: int, profile: str = "scan") -> bytes: ...
def pdf_to_image_with_params(
    pdf: bytes, *, seed: int, profile: str = "scan"
) -> tuple[bytes, Params]: ...
```

- Rasterises page 1 with `pypdfium2`, then degrades it with Pillow and returns JPEG bytes.
  `pdf` must be `bytes`, `bytearray` or `memoryview` (`TypeError` otherwise; a `str` or
  `Path` is never read from disk); `seed` must be an `int` >= 0 (`ValueError` for a
  negative one, since `random.Random(-n)` equals `random.Random(n)`). `ValueError` also
  for an unknown profile, unreadable data, a page count other than one, a page whose
  bitmap would exceed 40 MP or be under 16 px on a side, and a render error in PDFium.
- `pdf_to_image_with_params` returns the same bytes plus the values drawn for that image:
  a flat, JSON-safe dict with a fixed key set per profile kind (an effect that was not
  applied keeps its key with `False` / `0.0` / `"none"`). Both kinds: `profile`,
  `jpeg_quality`, `width`, `height`, rotation, paper colour, ink level, gamma, blur, noise.
  Scan adds dpi, edge shadow (on/off, edge, width, strength) and dust specks. Phone adds
  page fill and scale, keystone, offset, page corners on the canvas, desk (and its grain
  axis), drop shadow (strength, offset), vignette, light gradient, direction and gains, hand
  shadow (on/off, strength), exposure and chroma noise. Angles are degrees,
  counter-clockwise. Stored in the manifest as the image entry's `degradation`.
- Profiles, and the mean (worst seed) of 29 key tokens that Tesseract `-l pol` reads
  exactly, seeds 1-12 / 1-72 (clean render 29/29). These calibration figures were measured
  on the A4 invoice page of the unit tests, not on a generated `invoice_basic` PDF:

  | profile | look | Tesseract (unit-test page) |
  |---|---|---|
  | `scan` | flatbed, 200 dpi, rotation ≤ 1.5°, mild blur, grain, tinted paper | 28.3 (28) / 28.4 (27) |
  | `phone` | everyday photo on a desk: rotation ≤ 2°, keystone ≤ 2 %, uneven warm light, phone sharpening, JPEG q80 | 26.8 (25) / 26.3 (21) |
  | `phone_hard` | careless photo for stage 7: rotation ≤ 4°, keystone ≤ 5 %, more blur and noise, q78 | 21.3 (13) / 18.8 (0) |

  The misses are mostly whole cells of the ruled item table; the text stays readable for a
  person and a vision model. Fields Tesseract loses are expected to become `uncertain`.

  On the real `invoice_basic` layout plain Tesseract (`--psm 3` on the image as it is)
  reads the header fields reliably but the ruled tables poorly (on `scan` images about 18
  of 30 line net values came back exactly). The pipeline's OCR (`extraction.ocr`: the page
  evened out and straightened, table rules removed, tables read row by row, plus a plain
  second reading) does much better. Measured on 60 generated invoices (seeds 20261115 and
  20261207, 10 invoices per seed and profile), amounts printed exactly in the OCR text:

  | profile | line net values | VAT summary and totals | invoice number |
  |---|---|---|---|
  | `scan` | 55/55 | 108/108 | 20/20 |
  | `phone` | 53/55 | 106/108 | 20/20 |
  | `phone_hard` | 43/55 | 98/108 | 20/20 |

  About 3.8 s per page on one CPU core. A value OCR misses is not in the source text, so
  its field becomes `uncertain` and a person checks it; the degradation profiles are not
  tuned to the OCR.
- Deterministic: same `(pdf, seed, profile)`, same bytes, but only for the same `uv.lock`,
  base image and CPU architecture (PDFium rasteriser, Pillow resampling, the bundled
  libjpeg-turbo and libm all take part). All randomness from `random.Random(seed)`, drawn
  in a fixed order: adding, removing or reordering a draw changes every later image. Do
  not use `Image.effect_noise` (unseeded C RNG). Save with fixed parameters (quality,
  subsampling, no EXIF).
- Only runtime dependencies (`pypdfium2`, `pillow`), so the pipeline can reuse it.

## Manifest (`manifest.py`) and output layout

One `ManifestEntry` per generated file: `path` (POSIX, relative to the manifest's
directory), `sha256`, `doc_type` (`invoice`), `form` (`ksef_xml` | `pdf` | `image`),
`layout` (`fa3` for XML, the PDF layout for PDFs and images), `profile` (images only),
`degradation` (images only: the flat dict of values `pdf_to_image_with_params` drew for
that image, str / float / int / bool values, its `profile` key equal to the entry's),
`split` (`dev` | `test`), `seed`, `expected` (`record_to_json` of the file's record) and
`defects`. An image entry must have `profile` and `degradation`; an XML or PDF entry must
have neither (`null`). `path` must name a file: `.`, `..`, absolute, backslash and drive
paths (`C:/x`) are rejected. `invoice_entry(...)` builds one from the bytes and the record;
`write_manifest` / `read_manifest` handle `manifest.jsonl` (UTF-8, LF, one object per line).
Manifests written before `degradation` existed fail validation on their image entries;
regenerate them.

The full set goes to `datasets/generated/` (gitignored, reproducible from the seed).
`datasets/examples/` (3 records x 3 forms of `EXAMPLES_SEED`, about 1.6 MB, with its own
manifest) is committed for the seed data and end-to-end tests, which use it as it is rather
than regenerating it. `datasets/.gitattributes` (`-text` for its `*.xml` and `*.jsonl`;
PDFs and JPEGs are binary anyway) and `datasets/.editorconfig` keep git and editors from
touching its bytes, so the SHA-256 values in its manifest hold in every checkout; they sit
in `datasets/` because `--examples` deletes and recreates `datasets/examples/`.
