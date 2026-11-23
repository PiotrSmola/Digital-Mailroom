# Synthetic document generator (`digital_mailroom.tools.synth`)

The generator creates a ground-truth record per invoice and renders it into several forms
(KSeF FA(3) XML, PDF with a text layer, scanned/photographed image), so every generated file
has a known correct extraction result. This file fixes the interfaces between the parts, so
they can be built independently.

Code, names and comments are English; the document content is Polish (it is data).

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
| `records.py` | foundation | done: record model, arithmetic, `generate_invoice_records`, `with_number` |
| `catalogue.py` | foundation | done: seller kinds, items, legal forms, number styles (data only) |
| `manifest.py` | foundation | done: `ManifestEntry`, JSONL read/write |
| `ksef_xml.py` + `digital_mailroom/extraction/ksef/` | KSeF agent | contract below |
| `render_pdf.py` + `templates/` | PDF agent | contract below |
| `degrade.py` | image agent | contract below |
| `__main__.py` (CLI) | integration step | later: `python -m digital_mailroom.tools.synth` |

## The record (`records.py`)

`InvoiceRecord` is a frozen pydantic model and the only input of every renderer.
Field by field (FA(3) element in brackets):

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
- `rate_totals: tuple[RateTotal(rate, net, vat), ...]`, one per rate present, in `VatRate`
  order (23, 8, 5, zw). `rate.net_field` / `rate.vat_field` give the FA(3) element names
  (`P_13_1`/`P_14_1`, `P_13_2`/`P_14_2`, `P_13_3`/`P_14_3`, `P_13_7`/None). For `zw` the
  `vat` is `0.00` and there is no VAT element.
- `total_net`, `total_vat`, `total_gross` [`P_15` = `total_gross`]
- `payment: Payment(due_date, form, bank_account)` [`Platnosc/TerminPlatnosci/Termin`,
  `FormaPlatnosci` code `"6"` = transfer, `RachunekBankowy/NrRB` = 26 digits]. Stage 1
  always generates transfers with an account.
- `exemption_basis: str | None`: set exactly when a line is `zw`, e.g.
  `"art. 43 ust. 1 pkt 37 ustawy o VAT"` [`Adnotacje/Zwolnienie/P_19A`].
- `defects: tuple[str, ...]`: empty in stage 1; stage 7 lists deliberate defects. Listing a
  `ConsistencyCheck` value switches off that one self-check.

Canonical values, so `str(value)` is already the right text for XML:
amounts are `Decimal` with exactly 2 places (`"1950.00"`), unit prices at least 2 places,
quantities without trailing zeros (`"650"`, `"2.5"`), text fields whitespace-collapsed.
Arithmetic: `net_value = round_half_up(quantity * unit_net_price, 2)`; per rate
`vat = round_half_up(net * rate / 100, 2)` on the per-rate net sum; totals are sums. The
model validator rejects any record that breaks this, a due date before the issue date,
bad NIP/NRB checksums or a missing/extra exemption basis, so renderers never re-check the
arithmetic and never compute amounts themselves: they print the record's values.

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
2. **No network.** Nothing is fetched (WeasyPrint `url_fetcher` refuses remote URLs; lxml
   parsers use `no_network=True`).
3. **Errors.** An unknown `layout` / `profile` raises `ValueError` naming the valid ones.
   A renderer never returns partial output; failures raise.
4. **Read-only input.** Never mutate or re-create the record; render what it holds.
5. **Stay in your files.** Do not edit `records.py`, `catalogue.py`, `manifest.py`,
   `pyproject.toml`, the Dockerfile or Compose files. If a change there is needed, report it
   instead (the three renderers are built in parallel).
6. **Tests** go in `backend/tests/unit/test_<module>.py` and run in the `dev` image.

## `ksef_xml.py` (KSeF agent)

```python
def render_ksef_xml(record: InvoiceRecord) -> bytes: ...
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
- Every output must pass `validate_fa3`.

Validator, part of the runtime package because the stage-2 pipeline parses KSeF too
(only `lxml`, no `synth` dependencies):

```python
# digital_mailroom/extraction/ksef/__init__.py (+ validate.py or similar)
def validate_fa3(xml: bytes) -> list[str]: ...
```

- The XSD closure is copied into `digital_mailroom/extraction/ksef/xsd/` (entry point
  `schemat.xsd`, `schemaLocation` rewritten to local files, as in the bundle's `xsd/`),
  together with a short `SOURCES.md` (origin URLs and SHA-256).
- Returns an empty list for a valid document and one message per problem otherwise
  (`"line N: message"`). Malformed XML is reported in the list, not raised. The schema is
  loaded once per process; a remote reference fails loudly instead of being fetched.

## `render_pdf.py` (PDF agent)

```python
PDF_LAYOUTS: tuple[str, ...] = ("basic",)


def render_invoice_pdf(record: InvoiceRecord, layout: str = "basic") -> bytes: ...
```

- HTML/Jinja2 → WeasyPrint. Templates in `tools/synth/templates/` (e.g.
  `invoice_basic.html.j2` + CSS), loaded with `PackageLoader` or a path next to the module,
  `autoescape=True`, `undefined=StrictUndefined`. Stage 7 adds layouts; keep layout-specific
  markup in templates and the formatting in shared filters.
- A4, one page for up to 6 lines, a real text layer (no text as images), one of the
  bundled fonts.
- Shows every field of the record a reader needs: "Faktura VAT" and the number, issue date,
  sale date, place of issue, seller and buyer (name, address lines, NIP), the line table
  (Lp., name, unit, quantity, unit net price, net value, VAT rate), the per-rate summary
  (net, VAT, gross per rate), totals, payment form ("przelew"), due date, bank account and,
  if set, the exemption basis.
- Polish formatting is the renderer's choice and may vary between layouts (e.g.
  `1 234,50 zł`, `15.11.2026`, NIP `583-274-10-92`, rate `23%` / `zw`), but the printed
  values must be the record's values.
- WeasyPrint output was checked to be byte-identical across processes for identical HTML;
  keep it that way (no dates in metadata, no random ids).

## `degrade.py` (image agent)

```python
IMAGE_PROFILES: tuple[str, ...] = ("scan", "phone")


def pdf_to_image(pdf: bytes, *, seed: int, profile: str = "scan") -> bytes: ...
```

- Rasterises page 1 with `pypdfium2`, then degrades it with Pillow and returns JPEG bytes.
  Raises `ValueError` for a PDF with no pages or more than one page.
- `scan`: flatbed look, e.g. ~200 dpi, slight rotation (≤ 1.5°), mild blur, grain, slightly
  grey paper. `phone`: photo look, e.g. stronger rotation and perspective, uneven lighting,
  more noise and blur, lower JPEG quality. Text must stay readable for OCR and a vision
  model.
- Deterministic: same `(pdf, seed, profile)`, same bytes. All randomness from
  `random.Random(seed)`. Do not use `Image.effect_noise` (unseeded C RNG); build noise from
  the seeded generator. Save with fixed parameters (quality, subsampling, no EXIF).
- Only runtime dependencies (`pypdfium2`, `pillow`), so the pipeline can reuse it.

## Manifest (`manifest.py`) and output layout

One `ManifestEntry` per generated file: `path` (POSIX, relative to the manifest's
directory), `sha256`, `doc_type` (`invoice`), `form` (`ksef_xml` | `pdf` | `image`),
`layout` (`fa3` for XML, the PDF layout for PDFs and images), `profile` (images only),
`split` (`dev` | `test`), `seed`, `expected` (`record_to_json` of the file's record) and
`defects`. `invoice_entry(...)` builds one from the bytes and the record;
`write_manifest` / `read_manifest` handle `manifest.jsonl` (UTF-8, LF, one object per line).

Output: the full set goes to `datasets/generated/` (gitignored, reproducible from the
seed); the committed manifest and a few examples go to `datasets/` later.

The CLI (integration step) gives each rendered file its own number with `with_number`
before rendering, so the XML, PDF and image of one record are not duplicates of each other.
