"""Grounding: is an extracted value actually written in the document's source text?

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

Everything is deterministic and offline: the same value and text always give the same
answer.
"""

import dataclasses
import functools
import re
from collections.abc import Iterator, Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Final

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
    PAID = "paid"  # "Zapłacono" vs "Termin płatności" / "do zapłaty"
    JUDGEMENT = "judgement"  # not in the text by nature: never grounded


# Kinds that are always treated as short (their printed form is a few characters).
_ALWAYS_SHORT: Final = frozenset({FieldKind.POSITION, FieldKind.VAT_RATE})


@dataclasses.dataclass(frozen=True, slots=True)
class FieldSpec:
    """How to ground one field.

    `labels`: printed labels a short value must follow (within `LABEL_WINDOW`).
    `anchor`: a sibling field (name relative to the same parent, e.g. `name` for
    `lines[2].quantity`) whose occurrence marks the row; a short value must lie after it
    (or just before it with `before_anchor`) and before the next sibling's anchor.
    """

    kind: FieldKind
    labels: tuple[str, ...] = ()
    anchor: str | None = None
    before_anchor: bool = False

    @property
    def groundable(self) -> bool:
        return self.kind is not FieldKind.JUDGEMENT


_TOTAL_LABELS: Final = ("razem", "suma", "ogółem")
_LINE = functools.partial(FieldSpec, anchor="name")

# Generic paths (`[*]` for any list index) of `domain.types.invoice.Invoice`.
INVOICE_FIELDS: Final[Mapping[str, FieldSpec]] = MappingProxyType(
    {
        "number": FieldSpec(FieldKind.IDENTIFIER, labels=("nr", "numer", "faktura")),
        "issue_date": FieldSpec(FieldKind.DATE, labels=("data wystawienia", "wystawiono")),
        "sale_date": FieldSpec(
            FieldKind.DATE, labels=("data sprzedaży", "data dostawy", "data wykonania")
        ),
        "place_of_issue": FieldSpec(FieldKind.TEXT, labels=("miejsce wystawienia",)),
        "currency": FieldSpec(FieldKind.CURRENCY),
        **{
            f"{party}.{field}": spec
            for party in ("seller", "buyer")
            for field, spec in (
                ("name", FieldSpec(FieldKind.NAME)),
                ("nip", FieldSpec(FieldKind.NIP)),
                ("address_line1", FieldSpec(FieldKind.TEXT)),
                ("address_line2", FieldSpec(FieldKind.TEXT)),
                ("country_code", FieldSpec(FieldKind.COUNTRY)),
            )
        },
        "lines[*].position": _LINE(FieldKind.POSITION, before_anchor=True),
        "lines[*].name": FieldSpec(FieldKind.TEXT),
        # A table cell's label is its column header, rows away: the row's own name is
        # the context of its short values.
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
        "payment.due_date": FieldSpec(
            FieldKind.DATE, labels=("termin płatności", "termin zapłaty", "płatne do")
        ),
        "payment.form": FieldSpec(
            FieldKind.PAYMENT_FORM, labels=("forma płatności", "sposób płatności")
        ),
        "payment.bank_account": FieldSpec(FieldKind.NRB),
        "payment.paid": FieldSpec(FieldKind.PAID),
        "payment.payment_date": FieldSpec(
            FieldKind.DATE, labels=("zapłacono", "data zapłaty", "data płatności")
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

    def find(self, pattern: str) -> tuple[Span, ...]:
        """Spans (in the normalised text) of every non-overlapping match."""
        spans = self._found.get(pattern)
        if spans is None:
            spans = tuple(match.span() for match in _compiled(pattern).finditer(self.text))
            self._found[pattern] = spans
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
_CURRENCY_SIGNS: Final = r"|[\u20ac$\u00a3]"
# A row number (`2`, `2.`, `2 |`) just before the next row's anchor.
_ROW_NUMBER_END: Final = re.compile(r"(?<![\w,.])\d{1,3}[.)|]?[\s|_-]*$")
_POLISH_POSTAL_CODE: Final = re.compile(r"(?<!\d)\d{2}-\d{3}(?!\d)")
_PAID_WORDS: Final = ("zapłacono", "zapłacona", "opłacono", "opłacona")
_UNPAID_WORDS: Final = ("termin płatności", "termin zapłaty", "do zapłaty", "płatne do")


def value_pattern(kind: FieldKind, value: Any, *, ocr: bool) -> str | None:
    """The pattern of every printed form of `value` for a field of `kind` (None: the
    value cannot be searched, e.g. a malformed date)."""
    text = str(value)
    match kind:
        case FieldKind.TEXT | FieldKind.NAME if ocr:
            # Tesseract wraps names around other cells and misreads punctuation.
            return normalizers.words_in_order_pattern(text)
        case FieldKind.TEXT | FieldKind.NAME:
            return normalizers.text_pattern(text)
        case FieldKind.IDENTIFIER:
            return normalizers.identifier_pattern(text, folded=ocr)
        case FieldKind.DATE:
            return normalizers.date_pattern(text, folded=ocr)
        case FieldKind.AMOUNT:
            return normalizers.amount_pattern(text, ocr=ocr)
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


def _within(spans: tuple[Span, ...], windows: list[Span]) -> Span | None:
    for start, end in spans:
        for low, high in windows:
            if start >= low and end <= high:
                return start, end
    return None


class _Grounder:
    def __init__(
        self,
        extracted: Mapping[str, Any],
        source: SourceText | None,
        fields: Mapping[str, FieldSpec],
    ) -> None:
        self.source = source
        self.fields: dict[str, _Field] = {}
        for path, value in leaf_values(extracted):
            # A field the registry does not know is searched as plain text.
            spec = fields.get(generic_path(path)) or FieldSpec(FieldKind.TEXT)
            self.fields[path] = _Field(path, value, spec)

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
            # Long values first: they anchor the short ones.
            for field in ordinary:
                if not field.short:
                    self._ground_anywhere(field)
            for field in ordinary:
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
        )

    def _pattern(self, field: _Field) -> str | None:
        source = self._source
        if field.pattern is None:
            try:
                field.pattern = value_pattern(field.spec.kind, field.value, ocr=source.ocr)
            except (TypeError, ValueError):
                field.pattern = None
        return field.pattern

    def _ground_anywhere(self, field: _Field) -> None:
        source = self._source
        pattern = self._pattern(field)
        if pattern is not None:
            field.spans = source.find(pattern)

    def _ground_near(self, field: _Field) -> None:
        source = self._source
        pattern = self._pattern(field)
        if pattern is None:
            return
        spans = source.find(pattern)
        if not spans:
            return
        found = _within(spans, self._anchor_windows(field)) or _within(
            spans, self._label_windows(field.spec.labels)
        )
        if found is not None:
            field.spans = (found,)

    def _label_windows(self, labels: tuple[str, ...]) -> list[Span]:
        source = self._source
        windows: list[Span] = []
        for label in labels:
            pattern = normalizers.text_pattern(label, folded=source.ocr)
            if pattern is None:
                continue
            for _, end in source.find(pattern):
                windows.append((end, end + LABEL_WINDOW))
        return windows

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

    def _ground_special(self, field: _Field) -> None:
        source = self._source
        kind = field.spec.kind
        if kind is FieldKind.CURRENCY:
            other = _CURRENCY_OTHER if source.ocr else _CURRENCY_OTHER + _CURRENCY_SIGNS
            if str(field.value).upper() == "PLN" and not source.find(other):
                field.spans = source.find(_CURRENCY_PLN)[:1]
        elif kind is FieldKind.PAID:
            words = _PAID_WORDS if field.value is True else _UNPAID_WORDS
            pattern = normalizers.words_pattern(words, folded=source.ocr)
            if pattern is not None:
                field.spans = source.find(pattern)[:1]
        elif kind is FieldKind.COUNTRY:
            field.spans = self._country(field)

    def _country(self, field: _Field) -> tuple[Span, ...]:
        """`PL`: the party's grounded address has a Polish postal code (`90-361`), or the
        text says `Polska`. Another code: the code itself after the party's address."""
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
            pattern = normalizers.words_pattern(("polska", "poland"), folded=source.ocr)
            return source.find(pattern)[:1] if pattern else ()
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
