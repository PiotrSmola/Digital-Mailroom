"""Grounding: is an extracted value actually written in the document's source text, and
written where its role puts it?

The source text is the PDF text layer, the e-mail body, or for images and scanned PDFs
the Tesseract OCR text (`extraction.ocr`); Tesseract is another mechanism than the
language model, so a value it also read is an independent confirmation. Validation turns
the result into field states (`pipeline/stages/validate.py`): grounded -> `confirmed`,
not grounded -> `uncertain`, unless a rule decides.

A registry per document type (`INVOICE_FIELDS`) gives every field a kind; the kind's
normaliser (`extraction.normalizers`) turns the value into a pattern of every way it may
be printed (dates `2026-03-12` = `12.03.2026` = `12 marca 2026`; amounts `1234.50` =
`1 234,50` = `1.234,50`; NIP with or without dashes or `PL`; company names with the legal
form spelled out or abbreviated), searched in the normalised source text.

Short values (fewer than `SHORT_VALUE_LENGTH` letters and digits: a quantity `1`, a rate
`23`, an amount `0,00`) would be found by chance anywhere, so they count only in a window
near their field's label (`total_vat` after "Razem") or their row's anchor (a line's
quantity, unit, price and rate after the line's own name; a summary row's rate before
its net amount). Fields not in the text by nature (a category, a summary) have the kind
`JUDGEMENT`: never grounded, shown as `model_judgement`.

A value printed somewhere is not yet the right value: invoices print several dates,
amounts, NIPs and accounts, so a value read off the wrong place would still be found.
The registry therefore binds values to their role:

- row: a line's unit, quantity, price and net value lie in the row of the line's own name
  (`row_bound`), when that name is found;
- label: a date follows its own label ("Termin płatności"), and the label's window ends
  at the next date label; without its label, it lies outside the other dates' windows
  (`label_bound`);
- party: the seller's and the buyer's name, NIP and address lie in their own section of
  the text (`party`), when the text has one (see `_Grounder._regions`);
- account: with more than one valid account number in the text, the payment account is
  the first one after an account label ("Numer rachunku").

A long value found in the text but not where its role puts it is `contradicted`: not
grounded, and no rule may vouch for it (`pipeline.stages.validate`).

Everything is deterministic and offline: the same value and text always give the same
answer.
"""

import bisect
import dataclasses
import functools
import itertools
import re
from collections.abc import Iterator, Mapping
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Final, Literal

from digital_mailroom.domain.rules.bank_account import NRB_LENGTH, is_valid_nrb
from digital_mailroom.extraction import normalizers

# Fewer letters and digits than this: grounded only near a label or the row's anchor.
SHORT_VALUE_LENGTH: Final = 4
# How far after the end of a label a short value may start (normalised characters).
LABEL_WINDOW: Final = 60
# How far after its row's anchor (a line's name) a short value may lie (counted from the
# anchor's end; the window starts at the anchor's start), and how far before it a value
# printed before the anchor (the line number).
ANCHOR_WINDOW_AFTER: Final = 160
ANCHOR_WINDOW_BEFORE: Final = 12
# OCR: an amount with this many digits may lack its decimal separator anywhere
# (`1025400` for `10254.00`); a shorter one never (`2026` is a year more often than
# `20.26`), and may have it read as a space (`20 26`) only near its label or in its row.
OCR_JOINED_AMOUNT_DIGITS: Final = 5
# A party's section in a sequential text: from its header ("Sprzedawca") to the next
# party header, at most this many characters.
PARTY_SECTION_LENGTH: Final = 250
# Two columns side by side (OCR of a two-column layout): the lines after the line that
# holds both headers ("SPRZEDAWCA NABYWCA").
PARTY_COLUMN_LINES: Final = 6
# "Do zapłaty" / "Zapłacono" and the amount or date that belongs to it: at most this many
# characters apart, with no digit between them.
PAID_WINDOW: Final = 40

type Party = Literal["seller", "buyer"]


class FieldKind(StrEnum):
    TEXT = "text"  # free text: case, whitespace and dashes do not matter
    NAME = "name"  # a company or person: text with the legal forms unified
    IDENTIFIER = "identifier"  # an invoice number: a whole token, not part of a longer one
    DATE = "date"
    AMOUNT = "amount"
    QUANTITY = "quantity"
    POSITION = "position"  # a line number
    NIP = "nip"
    NRB = "nrb"
    VAT_RATE = "vat_rate"
    PAYMENT_FORM = "payment_form"  # an FA(3) code, printed as a word ("przelew")
    CURRENCY = "currency"  # PLN: "PLN" or "zł" and no other currency
    COUNTRY = "country"  # PL: a Polish postal code in the party's address, or "Polska"
    PAID = "paid"  # "Do zapłaty: 0,00" vs "Do zapłaty: <amount>" (see `_Grounder._paid`)
    JUDGEMENT = "judgement"  # not in the text by nature: never grounded


# Kinds that are always treated as short (their printed form is a few characters).
_ALWAYS_SHORT: Final = frozenset({FieldKind.POSITION, FieldKind.VAT_RATE})
# Kinds decided by their own rule (`_Grounder._ground_special`), not by a value pattern.
_SPECIAL: Final = frozenset({FieldKind.CURRENCY, FieldKind.PAID, FieldKind.COUNTRY})


@dataclasses.dataclass(frozen=True, slots=True)
class FieldSpec:
    """How to ground one field.

    `labels`: printed labels a short value must follow (within `LABEL_WINDOW`).
    `anchor`: a sibling field (name relative to the same parent, e.g. `name` for
    `lines[2].quantity`) whose occurrence marks the row; a short value must lie after it
    (or just before it with `before_anchor`) and before the next sibling's anchor.
    `row_bound`: with the anchor found, a long value too must lie in the anchor's row.
    `label_bound`: the value must follow one of its `labels` when one is printed, and
    the label's window ends at the next label of another `label_bound` field of the same
    kind; with none printed, the value must lie outside those fields' windows.
    `party`: the value must lie in that party's section when the text has one.
    """

    kind: FieldKind
    labels: tuple[str, ...] = ()
    anchor: str | None = None
    before_anchor: bool = False
    row_bound: bool = False
    label_bound: bool = False
    party: Party | None = None

    @property
    def groundable(self) -> bool:
        return self.kind is not FieldKind.JUDGEMENT


_TOTAL_LABELS: Final = ("razem", "suma", "ogółem")
_DUE_DATE_LABELS: Final = (
    "termin płatności",
    "termin zapłaty",
    "płatne do",
    "płatność do",
    "zapłata do",
)
_ACCOUNT_LABELS: Final = (
    "nr rachunku",
    "numer rachunku",
    "nr konta",
    "numer konta",
    "konto",
    "rachunek bankowy",
    "iban",
)
_LINE = functools.partial(FieldSpec, anchor="name", row_bound=True)
_DATE = functools.partial(FieldSpec, FieldKind.DATE, label_bound=True)


def _party_fields(party: Party) -> dict[str, FieldSpec]:
    return {
        f"{party}.name": FieldSpec(FieldKind.NAME, party=party),
        f"{party}.nip": FieldSpec(FieldKind.NIP, party=party),
        f"{party}.address_line1": FieldSpec(FieldKind.TEXT, party=party),
        f"{party}.address_line2": FieldSpec(FieldKind.TEXT, party=party),
        f"{party}.country_code": FieldSpec(FieldKind.COUNTRY, party=party),
    }


# Generic paths (`[*]` for any list index) of `domain.types.invoice.Invoice`.
INVOICE_FIELDS: Final[Mapping[str, FieldSpec]] = MappingProxyType(
    {
        "number": FieldSpec(FieldKind.IDENTIFIER, labels=("nr", "numer", "faktura")),
        "issue_date": _DATE(
            labels=(
                "data wystawienia",
                "data wyst.",
                "wystawiono",
                "data sprzedaży/wystawienia",
                "data sprzedaży i wystawienia",
            )
        ),
        "sale_date": _DATE(
            labels=(
                "data sprzedaży",
                "data dostawy",
                "data wykonania",
                "data zakończenia dostawy",
                "data wystawienia/sprzedaży",
                "data wystawienia i sprzedaży",
            )
        ),
        "place_of_issue": FieldSpec(FieldKind.TEXT, labels=("miejsce wystawienia",)),
        "currency": FieldSpec(FieldKind.CURRENCY),
        **_party_fields("seller"),
        **_party_fields("buyer"),
        "lines[*].position": FieldSpec(FieldKind.POSITION, anchor="name", before_anchor=True),
        "lines[*].name": FieldSpec(FieldKind.TEXT),
        # A table cell's label is its column header, rows away: the row's own name is
        # the context of its values.
        "lines[*].unit": _LINE(FieldKind.TEXT),
        "lines[*].quantity": _LINE(FieldKind.QUANTITY),
        "lines[*].unit_net_price": _LINE(FieldKind.AMOUNT),
        "lines[*].net_value": _LINE(FieldKind.AMOUNT),
        "lines[*].vat_rate": _LINE(FieldKind.VAT_RATE),
        "rate_totals[*].rate": FieldSpec(FieldKind.VAT_RATE, anchor="net", before_anchor=True),
        "rate_totals[*].net": FieldSpec(FieldKind.AMOUNT, labels=("netto",)),
        "rate_totals[*].vat": FieldSpec(FieldKind.AMOUNT, anchor="net"),
        "total_net": FieldSpec(FieldKind.AMOUNT, labels=(*_TOTAL_LABELS, "netto")),
        "total_vat": FieldSpec(FieldKind.AMOUNT, labels=(*_TOTAL_LABELS, "vat", "podatek")),
        "total_gross": FieldSpec(
            FieldKind.AMOUNT, labels=(*_TOTAL_LABELS, "brutto", "do zapłaty", "należność")
        ),
        "payment.due_date": _DATE(labels=_DUE_DATE_LABELS),
        "payment.form": FieldSpec(
            FieldKind.PAYMENT_FORM, labels=("forma płatności", "sposób płatności")
        ),
        "payment.bank_account": FieldSpec(FieldKind.NRB, labels=_ACCOUNT_LABELS),
        "payment.paid": FieldSpec(FieldKind.PAID),
        "payment.payment_date": _DATE(
            labels=("data zapłaty", "data płatności", "zapłacono", "data zapłacenia")
        ),
        "exemption_basis": FieldSpec(FieldKind.TEXT),
    }
)

_INDEX: Final = re.compile(r"\[\d+\]")


def generic_path(path: str) -> str:
    """`lines[2].quantity` -> `lines[*].quantity`."""
    return _INDEX.sub("[*]", path)


def leaf_values(value: Any, prefix: str = "") -> Iterator[tuple[str, Any]]:
    """`(path, value)` of the non-null leaves of JSON data: `number`, `lines[0].name`."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield from leaf_values(item, f"{prefix}.{key}" if prefix else str(key))
    elif isinstance(value, list | tuple):
        for index, item in enumerate(value):
            yield from leaf_values(item, f"{prefix}[{index}]")
    elif value is not None:
        yield prefix, value


def _sibling(path: str, name: str) -> str:
    parent, _, _ = path.rpartition(".")
    return f"{parent}.{name}" if parent else name


# ------------------------------------------------------------------------ results


@dataclasses.dataclass(frozen=True, slots=True)
class Evidence:
    """Where a value was found: `[start, end)` of the original source text."""

    start: int
    end: int
    text: str


@dataclasses.dataclass(frozen=True, slots=True)
class Grounding:
    field: str
    groundable: bool
    grounded: bool
    # Short values need a label or an anchor; a rule may still vouch for them.
    short: bool = False
    evidence: Evidence | None = None
    # Printed, but not where the field's role puts it (another row, another party's
    # section, another date's label): not grounded, and no rule may vouch for it.
    contradicted: bool = False


# ---------------------------------------------------------------------- source text

type Span = tuple[int, int]


class SourceText:
    """The normalised source text and the searches on it."""

    def __init__(self, text: str, *, ocr: bool) -> None:
        self.original = text
        self.ocr = ocr
        self._normalized = normalizers.normalize(text, folded=ocr)
        self.text = self._normalized.text
        self._found: dict[str, tuple[Span, ...]] = {}
        self._words: dict[tuple[str, ...], tuple[Span, ...]] = {}

    def find(self, pattern: str) -> tuple[Span, ...]:
        """Spans (in the normalised text) of every non-overlapping match."""
        spans = self._found.get(pattern)
        if spans is None:
            spans = tuple(match.span() for match in _compiled(pattern).finditer(self.text))
            self._found[pattern] = spans
        return spans

    def words(self, value: str) -> tuple[Span, ...]:
        """Spans where the words of `value` occur in order (OCR text values, see
        `normalizers.words_in_order_spans`)."""
        words = normalizers.ocr_words(value, folded=self.ocr)
        spans = self._words.get(words)
        if spans is None:
            spans = normalizers.words_in_order_spans(words, self.text)
            self._words[words] = spans
        return spans

    def evidence(self, span: Span) -> Evidence:
        start, end = self._normalized.span(*span)
        return Evidence(start, end, self.original[start:end])


@functools.lru_cache(maxsize=4096)
def _compiled(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


# ------------------------------------------------------------------------ patterns

_CURRENCY_PLN: Final = r"(?<!\w)(?:pln|zł|zl|złot\w*|zlot\w*)(?!\w)"
_CURRENCY_OTHER: Final = r"(?<!\w)(?:eur|usd|gbp|chf|czk|uah|sek|nok|dkk|jpy)(?!\w)"
# Currency signs count only in a text layer: Tesseract makes `$` out of table noise.
_CURRENCY_SIGNS: Final = r"|[€$£]"
# A row number (`2`, `2.`, `2 |`) just before the next row's anchor.
_ROW_NUMBER_END: Final = re.compile(r"(?<![\w,.])\d{1,3}[.)|]?[\s|_-]*$")
_POLISH_POSTAL_CODE: Final = re.compile(r"(?<!\d)\d{2}-\d{3}(?!\d)")
_COUNTRY_WORDS: Final = ("polska", "poland")

# Party headers; the other headers only end a party's section.
_PARTY_HEADERS: Final[Mapping[Party, tuple[str, ...]]] = MappingProxyType(
    {"seller": ("sprzedawca", "sprzedający", "wystawca"), "buyer": ("nabywca", "kupujący")}
)
_OTHER_HEADERS: Final = ("odbiorca", "płatnik")
# A section has content when it holds a word of two characters or more.
_CONTENT: Final = re.compile(r"\w{2,}")
# What may precede a left-column value at its line's start: marks, `NIP:`, `PL`.
_LINE_PREFIX: Final = re.compile(r"[\W_]*(?:nip[\W_]*)?(?:pl[\W_]*)?")
# A line of two party blocks side by side: two NIPs or two postal codes on it.
_TWO_PARTIES: Final = re.compile(
    r"(?<!\w)nip(?!\w).*(?<!\w)nip(?!\w)|(?<!\d)\d{2}-\d{3}(?!\d).*(?<!\d)\d{2}-\d{3}(?!\d)"
)

# A run of digit groups (an account number as printed: `61 1090 1014 ...`).
_DIGIT_GROUPS: Final = re.compile(r"\d+(?:[ -]\d+)*")

_PAID_WORDS: Final = ("zapłacono", "zapłacona", "opłacono", "opłacona")
_AMOUNT_DUE: Final = ("do zapłaty",)
# Nothing (left) to pay: `0`, `0,00`, and `000` / `0 00` as Tesseract reads it.
_ZERO: Final = r"(?<![\d,.])0(?:\s?[,.]\s?00?|\s?00)?(?!\d|[,.]\d)"
# An amount above zero (`1 291,50`, `100`), not a date (`12.03.2026`).
_POSITIVE: Final = (
    r"(?<![\d,.])(?!0+(?:\s?[,.]\s?0+)?(?![\d,.]))"
    r"\d{1,3}(?:[ .']?\d{3})*(?:\s?[,.]\s?\d{2})?(?!\d|[,.]\d)"
)
_ANY_DATE: Final = (
    r"(?<!\d)(?:\d{1,2}\s?[.\-/]\s?\d{1,2}\s?[.\-/]\s?\d{2,4}"
    r"|\d{4}\s?[.\-/]\s?\d{1,2}\s?[.\-/]\s?\d{1,2})(?!\d)"
)


def value_pattern(kind: FieldKind, value: Any, *, ocr: bool) -> str | None:
    """The pattern of every printed form of `value` for a field of `kind` (None: the
    value cannot be searched, e.g. a malformed date; OCR text values are searched by
    `SourceText.words` instead). OCR amounts with fewer than `OCR_JOINED_AMOUNT_DIGITS`
    digits keep their decimal separator here (see `_Grounder._loose_spans`)."""
    text = str(value)
    match kind:
        case FieldKind.TEXT | FieldKind.NAME if ocr:
            return None
        case FieldKind.TEXT | FieldKind.NAME:
            return normalizers.text_pattern(text)
        case FieldKind.IDENTIFIER:
            return normalizers.identifier_pattern(text, folded=ocr)
        case FieldKind.DATE:
            return normalizers.date_pattern(text, folded=ocr)
        case FieldKind.AMOUNT:
            joined = ocr and normalizers.amount_digits(text) >= OCR_JOINED_AMOUNT_DIGITS
            return normalizers.amount_pattern(text, ocr=ocr, joined=joined)
        case FieldKind.QUANTITY:
            return normalizers.quantity_pattern(text)
        case FieldKind.POSITION:
            return normalizers.integer_pattern(int(value)) if text.isdigit() else None
        case FieldKind.NIP:
            return normalizers.nip_pattern(text)
        case FieldKind.NRB:
            return normalizers.nrb_pattern(text)
        case FieldKind.VAT_RATE:
            return normalizers.vat_rate_pattern(text)
        case FieldKind.PAYMENT_FORM:
            words = normalizers.PAYMENT_FORM_WORDS.get(text)
            return normalizers.words_pattern(words, folded=ocr) if words else None
        case _:
            return None


def _is_short(kind: FieldKind, value: Any) -> bool:
    if kind in _ALWAYS_SHORT:
        return True
    if kind is FieldKind.PAYMENT_FORM:
        words = normalizers.PAYMENT_FORM_WORDS.get(str(value), ())
        return any(normalizers.significant_length(word) < SHORT_VALUE_LENGTH for word in words)
    return normalizers.significant_length(str(value)) < SHORT_VALUE_LENGTH


# ------------------------------------------------------------------------ grounding


@dataclasses.dataclass(slots=True)
class _Field:
    path: str
    value: Any
    spec: FieldSpec
    pattern: str | None = None
    short: bool = False
    spans: tuple[Span, ...] = ()  # where the value was accepted (normalised text)
    contradicted: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class _Region:
    """A party's part of the text: `[low, high)`. `column`: in two columns side by side,
    a `left` value starts its line, a `right` value does not."""

    low: int
    high: int
    column: Literal["left", "right"] | None = None


def _within(spans: tuple[Span, ...], windows: list[Span]) -> Span | None:
    for start, end in spans:
        for low, high in windows:
            if start >= low and end <= high:
                return start, end
    return None


def _inside(span: Span, windows: list[Span]) -> bool:
    return any(span[0] >= low and span[1] <= high for low, high in windows)


def _starts_in(span: Span, windows: list[Span]) -> bool:
    return any(low <= span[0] < high for low, high in windows)


def _decimal(value: Any) -> Decimal | None:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


class _Grounder:
    def __init__(
        self,
        extracted: Mapping[str, Any],
        source: SourceText | None,
        fields: Mapping[str, FieldSpec],
    ) -> None:
        self.source = source
        self.registry = fields
        self.fields: dict[str, _Field] = {}
        for path, value in leaf_values(extracted):
            # A field the registry does not know is searched as plain text.
            spec = fields.get(generic_path(path)) or FieldSpec(FieldKind.TEXT)
            self.fields[path] = _Field(path, value, spec)
        self._labels: dict[tuple[str, ...], tuple[Span, ...]] = {}
        self._roles: dict[FieldKind, dict[str, list[Span]]] = {}
        self._party_regions: dict[Party, list[_Region]] | None = None
        self._accounts: list[tuple[int, str]] | None = None

    @property
    def _source(self) -> SourceText:
        if self.source is None:
            raise RuntimeError("no source text to search")
        return self.source

    def run(self) -> dict[str, Grounding]:
        ordinary = [f for f in self.fields.values() if f.spec.groundable]
        for field in ordinary:
            field.short = _is_short(field.spec.kind, field.value)
        if self.source is not None:
            searched = [f for f in ordinary if f.spec.kind not in _SPECIAL]
            # Long values first, the unanchored ones before the rest: they anchor rows.
            long = sorted((f for f in searched if not f.short), key=lambda f: bool(f.spec.anchor))
            for field in long:
                self._ground_long(field)
            for field in searched:
                if field.short:
                    self._ground_near(field)
            for field in ordinary:
                self._ground_special(field)
        return {path: self._result(field) for path, field in self.fields.items()}

    def _result(self, field: _Field) -> Grounding:
        groundable = field.spec.groundable
        evidence = None
        if field.spans and self.source is not None:
            evidence = self.source.evidence(field.spans[0])
        return Grounding(
            field=field.path,
            groundable=groundable,
            grounded=bool(field.spans),
            short=field.short,
            evidence=evidence,
            contradicted=field.contradicted and not field.spans,
        )

    # ------------------------------------------------------------------ searching

    def _pattern(self, field: _Field) -> str | None:
        source = self._source
        if field.pattern is None:
            try:
                field.pattern = value_pattern(field.spec.kind, field.value, ocr=source.ocr)
            except (TypeError, ValueError):
                field.pattern = None
        return field.pattern

    def _spans(self, field: _Field) -> tuple[Span, ...]:
        """Every occurrence of the value in the text, wherever it is."""
        source = self._source
        if source.ocr and field.spec.kind in (FieldKind.TEXT, FieldKind.NAME):
            return source.words(str(field.value))
        pattern = self._pattern(field)
        return source.find(pattern) if pattern is not None else ()

    def _loose_spans(self, field: _Field) -> tuple[Span, ...]:
        """OCR spellings of a short amount (the decimal separator read as a space,
        `20 26`) that only count near a label or in the row; () for other fields. The
        separator lost altogether (`2026`) is not accepted for a short amount at all: a
        year, a quantity or a postal code would match it by chance."""
        source = self._source
        if not source.ocr or field.spec.kind is not FieldKind.AMOUNT:
            return ()
        text = str(field.value)
        if normalizers.amount_digits(text) >= OCR_JOINED_AMOUNT_DIGITS:
            return ()  # `_spans` already has them
        pattern = normalizers.amount_pattern(text, ocr=True, joined=False, spaced=True)
        return source.find(pattern) if pattern is not None else ()

    def _near_windows(self, field: _Field) -> list[Span]:
        """Where a value that needs context may be: its row, else after its labels."""
        windows = self._anchor_windows(field)
        if field.spec.row_bound and windows:
            return windows
        return windows + self._label_windows(field.spec.labels)

    def _ground_long(self, field: _Field) -> None:
        found = self._spans(field)
        accepted = self._placed(field, found)
        if not accepted:
            windows = self._near_windows(field)
            loose = tuple(span for span in self._loose_spans(field) if _inside(span, windows))
            accepted = self._placed(field, loose)
        field.spans = accepted
        field.contradicted = bool(found) and not accepted

    def _ground_near(self, field: _Field) -> None:
        spans = self._spans(field) + self._loose_spans(field)
        if not spans:
            return
        anchors = self._anchor_windows(field)
        found = _within(spans, anchors)
        if found is None and not (field.spec.row_bound and anchors):
            found = _within(spans, self._label_windows(field.spec.labels))
        if found is not None:
            field.spans = (found,)

    # ------------------------------------------------------------------- windows

    def _label_spans(self, labels: tuple[str, ...]) -> tuple[Span, ...]:
        spans = self._labels.get(labels)
        if spans is None:
            source = self._source
            found: list[Span] = []
            for label in labels:
                pattern = normalizers.text_pattern(label, folded=source.ocr)
                if pattern is not None:
                    found.extend(source.find(pattern))
            spans = tuple(sorted(set(found)))
            self._labels[labels] = spans
        return spans

    def _label_windows(self, labels: tuple[str, ...]) -> list[Span]:
        return [(end, end + LABEL_WINDOW) for _, end in self._label_spans(labels)]

    def _anchor_windows(self, field: _Field) -> list[Span]:
        source = self._source
        spec = field.spec
        if spec.anchor is None:
            return []
        anchor = self.fields.get(_sibling(field.path, spec.anchor))
        if anchor is None or not anchor.spans:
            return []
        # Where the anchors of the sibling rows start: a row's window ends at the next.
        anchor_generic = generic_path(anchor.path)
        others = sorted(
            span[0]
            for other in self.fields.values()
            if other is not anchor and generic_path(other.path) == anchor_generic
            for span in other.spans
        )
        windows: list[Span] = []
        for start, end in anchor.spans:
            if spec.before_anchor:
                windows.append((max(0, start - ANCHOR_WINDOW_BEFORE), start))
            else:
                limit = next((other for other in others if other >= end), None)
                high = end + ANCHOR_WINDOW_AFTER
                if limit is not None and limit < high:
                    # The next row starts with its own number: not part of this row.
                    head = _ROW_NUMBER_END.search(source.text, max(end, limit - 8), limit)
                    high = head.start() if head else limit
                # From the anchor's start: OCR may read a wrapped name's second line
                # after the row's other cells, so the anchor's match ends past them.
                windows.append((start, high))
        return windows

    # --------------------------------------------------------------------- roles

    def _placed(self, field: _Field, spans: tuple[Span, ...]) -> tuple[Span, ...]:
        """The occurrences that lie where the field's role puts them."""
        spec = field.spec
        if not spans:
            return spans
        if spec.row_bound and (rows := self._anchor_windows(field)):
            spans = tuple(span for span in spans if _inside(span, rows))
        if spec.label_bound:
            spans = self._by_label(field, spans)
        if spec.party is not None:
            spans = self._in_party(spec.party, spans)
        accounts = self._valid_accounts() if spec.kind is FieldKind.NRB else []
        if len({digits for _, digits in accounts}) > 1:
            # Which of several accounts is the payment account: the first one after an
            # account label.
            labelled: set[int] = set()
            for low, high in self._label_windows(spec.labels):
                first = next((start for start, _ in accounts if low <= start < high), None)
                if first is not None:
                    labelled.add(first)
            spans = tuple(
                span for span in spans if any(span[0] <= start < span[1] for start in labelled)
            )
        return spans

    def _role_windows(self, kind: FieldKind) -> dict[str, list[Span]]:
        """Per generic path of a `label_bound` field of `kind`: the windows after its
        printed labels, each ending at the next such label of any of these fields."""
        windows = self._roles.get(kind)
        if windows is None:
            occurrences = [
                (start, end, generic)
                for generic, spec in self.registry.items()
                if spec.label_bound and spec.kind is kind
                for start, end in self._label_spans(spec.labels)
            ]
            starts = sorted(start for start, _, _ in occurrences)
            windows = {}
            for _, end, generic in occurrences:
                high = end + LABEL_WINDOW
                index = bisect.bisect_left(starts, end)
                if index < len(starts):
                    high = min(high, starts[index])
                windows.setdefault(generic, []).append((end, high))
            self._roles[kind] = windows
        return windows

    def _by_label(self, field: _Field, spans: tuple[Span, ...]) -> tuple[Span, ...]:
        roles = self._role_windows(field.spec.kind)
        generic = generic_path(field.path)
        own = roles.get(generic)
        if own:
            return tuple(span for span in spans if _inside(span, own))
        others = [window for name, list_ in roles.items() if name != generic for window in list_]
        return tuple(span for span in spans if not _starts_in(span, others))

    def _regions(self) -> dict[Party, list[_Region]]:
        """Each party's parts of the text.

        A sequential text (a PDF text layer, one reading of an OCR text) has a section
        per party: from its header to the next header, at most `PARTY_SECTION_LENGTH`.
        A section without content, and the section after it, do not count: stacked
        headers ("SPRZEDAWCA\\n\\nNABYWCA" followed by both blocks) say nothing about
        which block is whose. An OCR reading of two columns side by side has the headers
        above the parties' lines interleaved (recognised by a line with two NIPs or two
        postal codes among the next `PARTY_COLUMN_LINES` lines): there the left party
        (whose header comes first on the line, or starts it) owns the start of each
        line, the right party the rest."""
        if self._party_regions is not None:
            return self._party_regions
        source = self._source
        text = source.text
        heads: list[tuple[int, int, Party | None]] = []
        groups: list[tuple[Party | None, tuple[str, ...]]] = [
            *_PARTY_HEADERS.items(),
            (None, _OTHER_HEADERS),
        ]
        for party, words in groups:
            pattern = normalizers.words_pattern(words, folded=source.ocr)
            if pattern is not None:
                heads.extend((start, end, party) for start, end in source.find(pattern))
        heads.sort()
        lines = text.split("\n")
        line_starts = list(itertools.accumulate((len(line) + 1 for line in lines[:-1]), initial=0))
        two_parties = [_TWO_PARTIES.search(line) is not None for line in lines]
        regions: dict[Party, list[_Region]] = {"seller": [], "buyer": []}

        def line_of(position: int) -> int:
            return bisect.bisect_right(line_starts, position) - 1

        def offset(line: int) -> int:
            return line_starts[line] if line < len(line_starts) else len(text)

        by_line: dict[int, list[Party]] = {}
        for start, _, party in heads:
            if party is not None:
                by_line.setdefault(line_of(start), []).append(party)
        sections: list[tuple[Party | None, int, int, bool]] = []
        for index, (start, end, party) in enumerate(heads):
            following = heads[index + 1][0] if index + 1 < len(heads) else len(text)
            high = min(end + PARTY_SECTION_LENGTH, following)
            empty = _CONTENT.search(text, end, high) is None
            line = line_of(start)
            below = range(line + 1, min(line + 1 + PARTY_COLUMN_LINES, len(lines)))
            if party is not None and any(two_parties[number] for number in below):
                # A column header: both parties' lines follow, interleaved. The party
                # whose header comes first on the line is on the left; a header alone
                # on its line says nothing about its side.
                on_line = by_line[line]
                side: bool | None = None
                if "seller" in on_line and "buyer" in on_line:
                    side = on_line[0] == party
                elif _LINE_PREFIX.fullmatch(text, line_starts[line], start) is None:
                    side = False  # after another (misread) header
                elif _CONTENT.search(text, end, offset(line + 1)) is not None:
                    side = True  # before another (misread) header
                if side is not None:
                    column: Literal["left", "right"] = "left" if side else "right"
                    low, high = offset(below.start), offset(below.stop)
                    regions[party].append(_Region(low, high, column))
                party = None  # not the start of a section
            sections.append((party, end, high, empty))
        for index, (party, low, high, empty) in enumerate(sections):
            stacked = index > 0 and sections[index - 1][3]
            if party is not None and not empty and not stacked:
                regions[party].append(_Region(low, high))
        self._party_regions = regions
        return regions

    def _in_region(self, span: Span, region: _Region) -> bool:
        start = span[0]
        if not region.low <= start < region.high:
            return False
        if region.column is None:
            return True
        text = self._source.text
        line_start = text.rfind("\n", 0, start) + 1
        at_line_start = _LINE_PREFIX.fullmatch(text, line_start, start) is not None
        if region.column == "left" or not at_line_start:
            return at_line_start == (region.column == "left")
        # A value alone on its line (the other column has no line there) is either's.
        line_end = text.find("\n", span[1])
        line_end = len(text) if line_end < 0 else line_end
        return _CONTENT.search(text, span[1], line_end) is None

    def _in_party(self, party: Party, spans: tuple[Span, ...]) -> tuple[Span, ...]:
        regions = self._regions()[party]
        if not regions:
            return spans  # no party sections in this text: nothing to check
        return tuple(
            span for span in spans if any(self._in_region(span, region) for region in regions)
        )

    def _valid_accounts(self) -> list[tuple[int, str]]:
        """`(start, digits)` of the valid NRBs printed in the text, in order: digit
        groups in a row that make 26 digits and pass the checksum."""
        if self._accounts is None:
            accounts: list[tuple[int, str]] = []
            for match in _DIGIT_GROUPS.finditer(self._source.text):
                position = match.start()
                groups = re.split(r"[ -]", match.group())
                starts = list(itertools.accumulate((len(g) + 1 for g in groups), initial=0))
                for first in range(len(groups)):
                    digits = ""
                    for group in groups[first:]:
                        digits += group
                        if len(digits) >= NRB_LENGTH:
                            break
                    if len(digits) == NRB_LENGTH and is_valid_nrb(digits):
                        accounts.append((position + starts[first], digits))
            self._accounts = accounts
        return self._accounts

    # ------------------------------------------------------------- special kinds

    def _ground_special(self, field: _Field) -> None:
        source = self._source
        kind = field.spec.kind
        if kind is FieldKind.CURRENCY:
            other = _CURRENCY_OTHER if source.ocr else _CURRENCY_OTHER + _CURRENCY_SIGNS
            if str(field.value).upper() == "PLN" and not source.find(other):
                field.spans = source.find(_CURRENCY_PLN)[:1]
        elif kind is FieldKind.PAID:
            self._paid(field)
        elif kind is FieldKind.COUNTRY:
            field.spans = self._country(field)

    def _after(self, words: tuple[str, ...], value: str) -> tuple[Span, ...]:
        """Occurrences of one of `words` followed by `value` within `PAID_WINDOW`
        characters with no digit between (the first number after the words)."""
        source = self._source
        pattern = normalizers.words_pattern(words, folded=source.ocr)
        if pattern is None:
            return ()
        return source.find(rf"(?:{pattern})\D{{0,{PAID_WINDOW}}}?(?:{value})")

    def _paid(self, field: _Field) -> None:
        """`paid`: nothing is left to pay. Printed words alone ("Zapłacono", "do
        zapłaty") are on paid and unpaid invoices alike, so the amount after them
        decides:

        - paid: "Do zapłaty" followed by 0, or "Zapłacono" followed by the gross;
        - unpaid: "Do zapłaty" followed by an amount above 0, or a due-date label
          followed by a date.

        `true` needs paid evidence and no amount left to pay; `false` needs unpaid
        evidence, no paid evidence, and no "Zapłacono" followed by anything but 0 (a
        payment date: the invoice was paid)."""
        source = self._source
        gross_field = self.fields.get("total_gross")
        gross = _decimal(gross_field.value) if gross_field is not None else None
        gross_pattern = None
        if gross is not None and gross > 0:
            gross_pattern = normalizers.amount_pattern(str(gross), ocr=source.ocr)
        open_amount = _POSITIVE if gross_pattern is None else f"{gross_pattern}|{_POSITIVE}"
        left_to_pay = self._after(_AMOUNT_DUE, open_amount)
        paid = self._after(_AMOUNT_DUE, _ZERO)
        if gross_pattern is not None:
            paid = tuple(sorted(paid + self._after(_PAID_WORDS, gross_pattern)))
        if field.value is True:
            if paid and not left_to_pay:
                field.spans = paid[:1]
            field.contradicted = bool(left_to_pay)
            return
        unpaid = tuple(sorted(left_to_pay + self._after(_DUE_DATE_LABELS, _ANY_DATE)))
        paid_otherwise = len(self._after(_PAID_WORDS, "")) > len(self._after(_PAID_WORDS, _ZERO))
        if unpaid and not paid and not paid_otherwise:
            field.spans = unpaid[:1]
        field.contradicted = bool(paid) or paid_otherwise

    def _country(self, field: _Field) -> tuple[Span, ...]:
        """`PL`: the party's grounded address has a Polish postal code (`90-361`), or
        `Polska` is printed in the party's section. Another code: the code itself after
        the party's address."""
        source = self._source
        code = str(field.value).upper()
        addresses = [
            address
            for name in ("address_line2", "address_line1")
            if (address := self.fields.get(_sibling(field.path, name))) is not None
            and address.spans
        ]
        if code == "PL":
            for address in addresses:
                if _POLISH_POSTAL_CODE.search(str(address.value)):
                    return address.spans[:1]
            pattern = normalizers.words_pattern(_COUNTRY_WORDS, folded=source.ocr)
            if pattern is None:
                return ()
            spans = source.find(pattern)
            party = field.spec.party
            if party is not None:
                if not self._regions()[party]:
                    return ()  # whose country it is cannot be told
                spans = self._in_party(party, spans)
            return spans[:1]
        pattern = normalizers.text_pattern(code, folded=source.ocr)
        if pattern is None:
            return ()
        windows = [(end, end + LABEL_WINDOW) for a in addresses for _, end in a.spans]
        found = _within(source.find(pattern), windows)
        return (found,) if found else ()


def ground_fields(
    extracted: Mapping[str, Any],
    source_text: str | None,
    *,
    ocr: bool,
    fields: Mapping[str, FieldSpec] = INVOICE_FIELDS,
) -> dict[str, Grounding]:
    """One `Grounding` per non-null leaf of `extracted` (path -> result), in the order
    of the data. `ocr`: the source text is Tesseract output (diacritics folded, amounts
    also without a decimal separator). Without source text nothing is grounded."""
    source = SourceText(source_text, ocr=ocr) if source_text and source_text.strip() else None
    return _Grounder(extracted, source, fields).run()
