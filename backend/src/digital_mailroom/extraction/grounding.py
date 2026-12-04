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
form spelled out or abbreviated), searched in the normalised source text. OCR text is
searched with OCR tolerance (diacritics folded, an amount without its decimal
separator); a PDF read partly from its text layer and partly by OCR marks its parts
(`extraction.source_parts`), and its text-layer parts are searched exactly
(`SourceText`).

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
  (`row_bound`), when that name is found (and not only inside a longer line name);
- label: a date follows its own label ("Termin płatności"), and the label's window ends
  at the next date label, known or not ("Data zamówienia", "Termin", "Okres"); labels in
  a row above their values, or stacked on lines above as many date lines, are paired
  with their values by position; without its label, a date lies outside the other
  dates' windows, outside the line rows (a service period) and outside the party
  sections (`label_bound`; the place of issue likewise);
- party: the seller's and the buyer's name, NIP and address lie in their own section of
  the text (`party`), when the text has one, and never in the other party's; with no
  section of its own, a party's values lie in its block around its NIP line (its column
  when both NIPs share the line); and the two parties never share a name (one of the two
  readings is wrong);
- number: the invoice number is not right after another document's label ("Nr
  zamówienia", "WZ", "KSeF", "Klient nr", "Proforma nr", "Faktura zaliczkowa nr",
  "Dotyczy faktury nr") and follows its own label (the title "Faktura VAT nr", "Nr
  faktury", "Nr dokumentu", "Invoice No.") when one is printed;
- account: the payment account is not in the buyer's block, and is the first account
  after an account label ("Numer rachunku"), VAT and foreign-currency accounts left out;
  without a label, only a lone account.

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
from digital_mailroom.extraction import normalizers, source_parts

# Fewer letters and digits than this: grounded only near a label or the row's anchor.
SHORT_VALUE_LENGTH: Final = 4
# How far after the end of a label a short value may start (normalised characters).
LABEL_WINDOW: Final = 60
# How far after an account label ("Numer rachunku") its account may start: a bank's name
# may come first.
ACCOUNT_LABEL_WINDOW: Final = 120
# How far after its row's anchor (a line's name) a short value may lie (counted from the
# anchor's end; the window starts at the anchor's start), and how far before it a value
# printed before the anchor (the line number).
ANCHOR_WINDOW_AFTER: Final = 160
ANCHOR_WINDOW_BEFORE: Final = 12
# OCR: an amount with this many digits may lack its decimal separator anywhere
# (`1025400` for `10254.00`); a shorter one never (`2026` is a year more often than
# `20.26`), and may have it read as a space (`20 26`) only near its label or in its row.
OCR_JOINED_AMOUNT_DIGITS: Final = 5
# A party's section in a sequential text: from its header ("Sprzedawca") to the end of
# the first line with a NIP or the next party header, at most this many characters.
PARTY_SECTION_LENGTH: Final = 250
# Lines after a party's NIP line that still belong to it for an account ("Nr konta: ...").
PARTY_TAIL_LINES: Final = 2
# Two columns side by side (OCR of a two-column layout): the lines after the line that
# holds both headers ("SPRZEDAWCA NABYWCA").
PARTY_COLUMN_LINES: Final = 12
# "Do zapłaty" / "Zapłacono" and the amount or date that belongs to it: at most this many
# characters apart, with no digit between them.
PAID_WINDOW: Final = 40

type Party = Literal["seller", "buyer"]


def _other_party(party: Party) -> Party:
    return "buyer" if party == "seller" else "seller"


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
    "przelew do",
    "przelewem do",
)
# "Data płatności" names the due date on an invoice to be paid later and the payment
# date on one already paid: it is in both fields' labels, and the reading of `paid`
# picks one (`_Grounder._role_labels`); `_Grounder._paid` counts it as a payment-date
# label only.
_PAYMENT_DAY_LABEL: Final = "data płatności"
# A payment date's labels; with a cash, card or mobile payment, a date after them says
# the invoice was paid.
_PAYMENT_DATE_LABELS: Final = ("data zapłaty", _PAYMENT_DAY_LABEL, "zapłacono", "data zapłacenia")
_ACCOUNT_LABELS: Final = (
    "nr rachunku",
    "numer rachunku",
    "nr konta",
    "numer konta",
    "konto",
    "rachunek",
    "rachunek bankowy",
    "na rachunek",
    "rach.",
    "do wpłat",
    "iban",
)
# The invoice's own number labels: its title ("Faktura VAT nr", "Faktura VAT\nnr",
# "Faktura VAT oryginał\n...", "Invoice No."), "Nr faktury", "Nr dokumentu". A bare
# "nr" is no label of its own ("Klient nr", "Proforma nr"): it counts only right after
# the title (`_OWN_NUMBER_GAP`), and in OCR text at the start of a line just after the
# title (`_LINE_START_NUMBER`).
_NUMBER_LABELS: Final = (
    "faktura",
    "faktura vat",
    "fv",
    "invoice",
    "nr faktury",
    "numer faktury",
    "nr dokumentu",
    "numer dokumentu",
)
# Words of an invoice's title between "Faktura" and its number: the kind ("VAT",
# "końcowa", "marża", "RR", "UE", "uproszczona", "wewnętrzna", "MP") and a copy's name
# ("oryginał", "kopia", "duplikat").
_TITLE_WORDS: Final = (
    r"vat|ko[nń]cow[ay]|mar[zż][aey]?|rr|ue|uproszczon[ay]|wewn[eę]trzn[ay]|mp"
    r"|orygina[lł]|kopia|duplikat"
)
# Kinds that name another invoice when they stand elsewhere ("Rozliczenie: faktura
# zaliczkowa nr ..."), and the invoice itself in its title ("Faktura zaliczkowa nr",
# "Faktura korygująca nr" at the start of a line above the parties).
_OWN_OR_FOREIGN_KINDS: Final = r"zaliczkow\w*|koryguj\w*"
_NUMBER_WORD: Final = r"(?:(?:nr|numer|no|number)(?!\w)[\W_]*)?"
# Between an own label and its number: punctuation and title words, then "nr" /
# "numer" / "no."; in the title (`_TITLE_NUMBER_GAP`) the two kinds above too.
_OWN_NUMBER_GAP: Final = re.compile(rf"[\W_]*(?:(?:{_TITLE_WORDS})(?!\w)[\W_]*)*{_NUMBER_WORD}")
_TITLE_NUMBER_GAP: Final = re.compile(
    rf"[\W_]*(?:(?:{_TITLE_WORDS}|{_OWN_OR_FOREIGN_KINDS})(?!\w)[\W_]*)*{_NUMBER_WORD}"
)
# A title "Faktura" starts its line: no word character before it on the line.
_WORD_CHARACTER: Final = re.compile(r"\w")
# OCR: Tesseract reads a two-column header line by line across both columns, so the
# title's "nr X" line may come a few lines after it ("Faktura VAT Data wystawienia:
# ...\nnr X Data sprzedaży ..."). In OCR text a bare "nr" that starts its line (after at
# most one stray character) is an own label when it is the first such line within
# `OCR_TITLE_LINES` lines after an open title (`_OCR_TITLE`, often misread: "aktu ra
# vat"; open: its line holds no "nr <number>" of its own).
_LINE_START_NUMBER: Final = re.compile(r"^(?:[^\w\n]*\w?[^\w\n]+)?(?:nr|numer)(?!\w)", re.MULTILINE)
_OCR_TITLE: Final = re.compile(r"(?<![^\W\d_])(?:f\s?)?aktu|(?<!\w)(?:fv|invoice)(?!\w)")
_TITLE_WITH_NUMBER: Final = re.compile(r"(?<!\w)(?:nr|numer|no)(?!\w)[^\w\n]*[\w/-]*\d")
OCR_TITLE_LINES: Final = 5
# Numbers of other documents: a value right after one of these (and the gap below), or
# a value that starts with one ("ZAM/2026/77"), is not the invoice's: an order, a
# delivery note, a contract, an account, the KSeF number, a client's number, an offer,
# a pro forma, an advance or corrected invoice being settled, a reference.
_FOREIGN_NUMBER_LABEL: Final = re.compile(
    r"(?<!\w)(?:zam[oó]wieni[ae]|zam\.?|wz|umow[ay]|zleceni[ae]|kont[ao]|rachunku|ksef"
    r"|klient[a]?|ofert\w*|pro[\s-]?forma|zaliczkow\w*|korygowan\w*|koryguj\w*|dotyczy"
    r"|ref\.?|referencj\w*)"
    r"(?!\w)"
)
# Between a foreign label and its number: punctuation, the words naming the document
# ("faktury", "dokumentu", the title words) and "nr" / "numer" / "no.".
_FOREIGN_NUMBER_GAP: Final = re.compile(
    rf"[\W_]*(?:(?:faktur\w*|dokument\w*|fv|{_TITLE_WORDS}|{_OWN_OR_FOREIGN_KINDS})(?!\w)"
    r"[\W_]*)*(?:(?:nr|numer|no)(?!\w)[\W_]*)?"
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
        "number": FieldSpec(FieldKind.IDENTIFIER, labels=_NUMBER_LABELS),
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
                "data dokonania dostawy",
                "data dokonania lub zakończenia dostawy",
                "data wystawienia/sprzedaży",
                "data wystawienia i sprzedaży",
            )
        ),
        "place_of_issue": FieldSpec(
            FieldKind.TEXT, labels=("miejsce wystawienia",), label_bound=True
        ),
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
        "payment.due_date": _DATE(labels=(*_DUE_DATE_LABELS, _PAYMENT_DAY_LABEL)),
        "payment.form": FieldSpec(
            FieldKind.PAYMENT_FORM, labels=("forma płatności", "sposób płatności")
        ),
        "payment.bank_account": FieldSpec(FieldKind.NRB, labels=_ACCOUNT_LABELS),
        "payment.paid": FieldSpec(FieldKind.PAID),
        "payment.payment_date": _DATE(labels=_PAYMENT_DATE_LABELS),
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
    """The normalised source text and the searches on it.

    `ocr`: the text was read by OCR, so it is normalised folded (no diacritics). A text
    read by OCR may also hold text-layer parts (`extraction.source_parts`: a PDF read
    partly from its text layer): it is then `mixed`, and a value counts with OCR
    tolerance only where OCR read it; in a text-layer part it must match exactly
    (`find_exact`, on a second normalisation without folding, mapped to this one).
    Labels and headers are found in the folded text everywhere: they only place values.
    The marker lines themselves are blanked out (the offsets stay)."""

    def __init__(self, text: str, *, ocr: bool) -> None:
        self.original = text
        self.ocr = ocr
        searched = text
        exact_parts: list[Span] = []
        if ocr:
            exact_parts = source_parts.text_layer_spans(text)
            for start, end in source_parts.marker_spans(text):
                searched = searched[:start] + " " * (end - start) + searched[end:]
        self._normalized = normalizers.normalize(searched, folded=ocr)
        self.text = self._normalized.text
        self.mixed = bool(exact_parts)
        self._exact: normalizers.Normalized | None = None
        self._exact_parts: list[Span] = []
        if self.mixed:
            self._exact = normalizers.normalize(searched, folded=False)
            origin = self._normalized.origin
            self._exact_parts = [
                (bisect.bisect_left(origin, low), bisect.bisect_left(origin, high))
                for low, high in exact_parts
            ]
        self._found: dict[str, tuple[Span, ...]] = {}
        self._found_exact: dict[str, tuple[Span, ...]] = {}
        self._words: dict[tuple[str, ...], tuple[Span, ...]] = {}
        self._word_spans: dict[str, list[Span]] | None = None

    def find(self, pattern: str) -> tuple[Span, ...]:
        """Spans (in the normalised text) of every non-overlapping match."""
        spans = self._found.get(pattern)
        if spans is None:
            spans = tuple(match.span() for match in _compiled(pattern).finditer(self.text))
            self._found[pattern] = spans
        return spans

    def in_text_layer(self, position: int) -> bool:
        """Whether a position of the normalised text lies in a text-layer part."""
        index = bisect.bisect_right(self._exact_parts, (position, len(self.text) + 1)) - 1
        return index >= 0 and self._exact_parts[index][0] <= position < self._exact_parts[index][1]

    def ocr_only(self, spans: tuple[Span, ...]) -> tuple[Span, ...]:
        """The spans that start outside the text-layer parts (all of them unless
        `mixed`)."""
        if not self.mixed:
            return spans
        return tuple(span for span in spans if not self.in_text_layer(span[0]))

    def find_exact(self, pattern: str) -> tuple[Span, ...]:
        """Mixed text: the matches of `pattern` (an exact pattern, not folded) in the
        text-layer parts, as spans of the normalised text. () unless `mixed`."""
        exact = self._exact
        if exact is None:
            return ()
        spans = self._found_exact.get(pattern)
        if spans is None:
            origin = self._normalized.origin
            found: list[Span] = []
            for match in _compiled(pattern).finditer(exact.text):
                if match.end() <= match.start():
                    continue
                low, high = exact.span(*match.span())
                start = bisect.bisect_left(origin, low)
                end = bisect.bisect_left(origin, high)
                if end > start and self.in_text_layer(start):
                    found.append((start, end))
            spans = self._found_exact[pattern] = tuple(found)
        return spans

    def find_both(self, pattern: str | None, exact_pattern: str | None) -> tuple[Span, ...]:
        """The matches of `pattern` (built for this text: OCR tolerant and folded when
        `ocr`) outside the text-layer parts, and in a mixed text those of
        `exact_pattern` in the text-layer parts; by start."""
        found = self.ocr_only(self.find(pattern)) if pattern is not None else ()
        if not self.mixed or exact_pattern is None:
            return found
        return tuple(sorted(set(found) | set(self.find_exact(exact_pattern))))

    def words(self, value: str) -> tuple[Span, ...]:
        """Spans where the words of `value` occur in order (OCR text values, see
        `normalizers.words_in_order_spans`)."""
        words = normalizers.ocr_words(value, folded=self.ocr)
        spans = self._words.get(words)
        if spans is None:
            spans = normalizers.words_in_order_spans(
                words, self.text, occurrences=self._occurrences
            )
            self._words[words] = spans
        return spans

    def _occurrences(self, word: str) -> list[Span]:
        if self._word_spans is None:
            self._word_spans = normalizers.word_index(self.text)
        return self._word_spans.get(word, [])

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
    {
        "seller": (
            "sprzedawca",
            "sprzedający",
            "wystawca",
            "dostawca",
            "wykonawca",
            "usługodawca",
        ),
        "buyer": ("nabywca", "kupujący", "klient", "zamawiający", "usługobiorca"),
    }
)
_OTHER_HEADERS: Final = ("odbiorca", "płatnik")
# Party fields the seller and the buyer cannot share (`_Grounder._drop_shared_party_values`).
_DISTINCT_PARTY_KEYS: Final = ("name",)
_ADDRESS_KEYS: Final = ("address_line1", "address_line2")
_NIP_WORD: Final = re.compile(r"(?<!\w)nip(?!\w)")
# A NIP with its number on the same line ("NIP: 377-935-80-54", "NIP PL 377...").
_NIP_NUMBER_LINE: Final = re.compile(r"(?<!\w)nip(?!\w)[^\n\d]{0,8}\d")
# An invoice number that names itself ("FV/12/2026", "Faktura 12/2026").
_NUMBER_PREFIX: Final = re.compile(r"(?:fv|f-ra|faktura)(?![^\W\d_])")
# A section has content when it holds a word of two characters or more.
_CONTENT: Final = re.compile(r"\w{2,}")
# What may precede a left-column value at its line's start.
_LINE_PREFIX: Final = re.compile(r"[\W_]*(?:nip[\W_]*|(?:nazwa|adres)\s*:[\W_]*)?(?:pl[\W_]*)?")
_PARTY_CELL_LABEL: Final = re.compile(r"(?<!\w)(nazwa|adres|nip)\s*:")
_PARTY_COLUMN_END: Final = re.compile(r"^(?:lp\.|forma p[łl]atno[śs]ci\b|razem\b)")
# A line of two party blocks side by side: two NIPs or two postal codes on it.
_TWO_PARTIES: Final = re.compile(
    r"(?<!\w)nip(?!\w).*(?<!\w)nip(?!\w)|(?<!\d)\d{2}-\d{3}(?!\d).*(?<!\d)\d{2}-\d{3}(?!\d)"
)

# A run of digit groups (an account number as printed: `61 1090 1014 ...`).
_DIGIT_GROUPS: Final = re.compile(r"\d+(?:[ -]\d+)*")

_PAID_WORDS: Final = ("zapłacono", "zapłacona", "opłacono", "opłacona")
_AMOUNT_DUE: Final = ("do zapłaty",)
# What is still open after a payment: against "paid" even next to "Zapłacono".
_REMAINING: Final = ("pozostało do zapłaty", "pozostało", "pozostaje do zapłaty")
# FA(3) payment forms paid on the spot: cash, card, mobile.
_IMMEDIATE_FORMS: Final = frozenset({"1", "2", "7"})
# Account labels that name an account other than the payment account in PLN.
_ACCOUNT_TAGS: Final = ("vat", "eur", "usd", "gbp", "chf")
# Generic date labels of other dates ("Data zamówienia", "Termin dostawy", "Okres
# rozliczeniowy", "dnia"): they end the windows of the known date labels.
_OTHER_DATE_LABEL: Final = re.compile(
    r"(?<!\w)(?:data\s?[^\W\d_]{3,}|termin|okres|dnia)(?!\w)(?=\D{0,40}\d)"
)
# Words that make "dnia" part of a known label ("do dnia", "zapłacono dnia").
_DNIA_PART_OF: Final = re.compile(r"(?<!\w)(?:do|zapłacono|zaplacono|wystawiono|z)\s?$")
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
    a `left` value starts its line, a `right` value does not. `tail`: where the party's
    details after its NIP line end (its account), at least `high`."""

    low: int
    high: int
    column: Literal["left", "right"] | None = None
    tail: int = 0

    @property
    def end(self) -> int:
        return max(self.high, self.tail)


def _within(spans: tuple[Span, ...], windows: list[Span]) -> Span | None:
    for start, end in spans:
        for low, high in windows:
            if start >= low and end <= high:
                return start, end
    return None


def _inside(span: Span, windows: list[Span]) -> bool:
    return any(span[0] >= low and span[1] <= high for low, high in windows)


# What may stand around a cell of a row of date headings or values.
_CELL_PADDING: Final = " :.,;|\t"


def _date_row_contains_only(text: str, start: int, end: int, cells: list[Span]) -> bool:
    edges = [(start, start), *cells, (end, end)]
    return all(
        left[1] <= right[0] and not text[left[1] : right[0]].strip(_CELL_PADDING)
        for left, right in itertools.pairwise(edges)
    )


def _inside_any(spans: tuple[Span, ...], windows: list[Span]) -> tuple[Span, ...]:
    """The spans (sorted by start, as found) that lie inside one of `windows`: a value
    printed in every row (`10,00`) has as many occurrences as there are rows."""
    starts = [start for start, _ in spans]
    kept: set[Span] = set()
    for low, high in windows:
        index = bisect.bisect_left(starts, low)
        while index < len(spans) and spans[index][0] < high:
            if spans[index][1] <= high:
                kept.add(spans[index])
            index += 1
    return tuple(span for span in spans if span in kept)


def _nested(
    span: Span, size: int, spans: list[tuple[int, int, int]], starts: list[int], longest: int
) -> bool:
    """Whether `span` lies inside another of `spans` (`(start, end, value size)`, sorted,
    `starts` their starts) whose value is longer than `size`."""
    index = bisect.bisect_right(starts, span[0]) - 1
    while index >= 0 and starts[index] >= span[0] - longest:
        low, high, other = spans[index]
        if other > size and high >= span[1] and (low, high) != span:
            return True
        index -= 1
    return False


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
        self._party_blocks: dict[Party, list[_Region]] | None = None
        self._parties_from: int | None = None
        self._account_list: list[tuple[int, int, bool]] | None = None
        self._anchor_cache: dict[str, list[tuple[int, str]]] = {}
        self._anchor_paths: set[str] = set()
        self._rows: list[Span] | None = None
        self._other_dates: list[Span] | None = None
        self._date_grid_rows: list[Span] = []
        self._ends: dict[FieldKind, list[int]] = {}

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
            self._anchor_paths = {
                _sibling(f.path, f.spec.anchor) for f in self.fields.values() if f.spec.anchor
            }
            # Long values first: the row anchors (a line's name), then the other values
            # without an anchor (a date must know the rows), then the anchored ones.
            long = [f for f in searched if not f.short]
            anchors = [f for f in long if f.path in self._anchor_paths]
            for field in anchors:
                self._ground_long(field)
            self._drop_nested_anchors()
            for field in long:
                if field.path not in self._anchor_paths and not field.spec.anchor:
                    self._ground_long(field)
            for field in long:
                if field.path not in self._anchor_paths and field.spec.anchor:
                    self._ground_long(field)
            for field in searched:
                if field.short:
                    self._ground_near(field)
            self._drop_shared_party_values()
            for field in ordinary:
                self._ground_special(field)
        return {path: self._result(field) for path, field in self.fields.items()}

    def _drop_shared_party_values(self) -> None:
        """The seller and the buyer read with the same name: one of the two readings is
        wrong (an OCR reading order may put both names in one party's block), so
        neither is grounded. They stay uncertain, not contradicted: the source text does
        not disagree with either. A shared street address is legitimate (two firms in
        one business centre), unless the NIP is shared too: one party read twice, whose
        blocks the NIP cannot tell apart."""

        def same(key: str) -> bool:
            seller = self.fields.get(f"seller.{key}")
            buyer = self.fields.get(f"buyer.{key}")
            if seller is None or buyer is None:
                return False
            words = normalizers.ocr_words(str(seller.value))
            return bool(words) and words == normalizers.ocr_words(str(buyer.value))

        keys: tuple[str, ...] = _DISTINCT_PARTY_KEYS
        if same("nip"):
            keys = (*keys, *_ADDRESS_KEYS)
        for key in keys:
            if same(key):
                for party in ("seller", "buyer"):
                    self.fields[f"{party}.{key}"].spans = ()

    def missing_payment(self) -> Iterator[str]:
        """Absent payment fields with labeled evidence in the source."""
        if self.source is None:
            return
        form = "payment.form"
        if form not in self.fields and (form_spec := self.registry.get(form)) is not None:
            words = tuple(
                word for names in normalizers.PAYMENT_FORM_WORDS.values() for word in names
            )
            pattern = normalizers.words_pattern(words, folded=self.source.ocr)
            if pattern and any(
                re.match(rf"[ \t:-]*(?:\n[ \t]*)?{pattern}", self.source.text[end:])
                for _, end in self._label_spans(form_spec.labels)
            ):
                yield form
        account = "payment.bank_account"
        if (
            account not in self.fields
            and (account_spec := self.registry.get(account)) is not None
            and self._label_spans(account_spec.labels)
            and self._account_placed(
                account_spec, tuple((start, end) for start, end, _ in self._accounts())
            )
        ):
            yield account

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
        """Every occurrence of the value in the text, wherever it is (in a mixed text:
        OCR spellings only where OCR read it, see `SourceText`)."""
        source = self._source
        exact = None
        if source.mixed:
            try:
                exact = value_pattern(field.spec.kind, field.value, ocr=False)
            except (TypeError, ValueError):
                exact = None
        if source.ocr and field.spec.kind in (FieldKind.TEXT, FieldKind.NAME):
            found = source.ocr_only(source.words(str(field.value)))
            if exact is None:
                return found
            return tuple(sorted(set(found) | set(source.find_exact(exact))))
        return source.find_both(self._pattern(field), exact)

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
        return source.ocr_only(source.find(pattern)) if pattern is not None else ()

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
        if field.spec.kind is FieldKind.IDENTIFIER:
            field.spans = self._number_placed(field, spans)
            field.contradicted = not field.spans
            return
        anchors = self._anchor_windows(field)
        found = _within(spans, anchors)
        if found is None and not (field.spec.row_bound and anchors):
            found = _within(spans, self._label_windows(field.spec.labels))
        if found is not None:
            field.spans = (found,)
            if field.path in self._anchor_paths:
                # A short anchor (a line named "Kit") opens a row too.
                self._anchor_cache.clear()
                self._rows = None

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

    def _anchor_starts(self, generic: str) -> list[tuple[int, str]]:
        """`(start, path)` of every occurrence of the fields of a generic anchor path
        (`lines[*].name`), sorted: where the rows begin."""
        starts = self._anchor_cache.get(generic)
        if starts is None:
            starts = sorted(
                (span[0], other.path)
                for other in self.fields.values()
                if generic_path(other.path) == generic
                for span in other.spans
            )
            self._anchor_cache[generic] = starts
        return starts

    def _rows_of(self, anchor: _Field) -> list[Span]:
        """The rows an anchor's occurrences open: from the anchor's start to the next
        row's start (without its row number), at most `ANCHOR_WINDOW_AFTER` after it."""
        text = self._source.text
        starts = self._anchor_starts(generic_path(anchor.path))
        windows: list[Span] = []
        for start, end in anchor.spans:
            index = bisect.bisect_left(starts, (end, ""))
            while index < len(starts) and starts[index][1] == anchor.path:
                index += 1  # the anchor's own later occurrences do not end its row
            high = end + ANCHOR_WINDOW_AFTER
            if index < len(starts) and starts[index][0] < high:
                limit = starts[index][0]
                # The next row starts with its own number: not part of this row.
                head = _ROW_NUMBER_END.search(text, max(end, limit - 8), limit)
                high = head.start() if head else limit
            # From the anchor's start: OCR may read a wrapped name's second line after
            # the row's other cells, so the anchor's match ends past them.
            windows.append((start, high))
        return windows

    def _anchor_windows(self, field: _Field) -> list[Span]:
        spec = field.spec
        if spec.anchor is None:
            return []
        anchor = self.fields.get(_sibling(field.path, spec.anchor))
        if anchor is None or not anchor.spans:
            return []
        if spec.before_anchor:
            return [(max(0, start - ANCHOR_WINDOW_BEFORE), start) for start, _ in anchor.spans]
        return self._rows_of(anchor)

    def _all_rows(self) -> list[Span]:
        """The rows of every line (where a date in a line's name, a service period, is)."""
        if self._rows is None:
            self._rows = [
                window
                for field in self.fields.values()
                if generic_path(field.path) == "lines[*].name"
                for window in self._rows_of(field)
            ]
        return self._rows

    def _drop_nested_anchors(self) -> None:
        """A row anchor found inside a longer sibling anchor ("Kurs BHP" inside "Kurs BHP
        dla kierowców") is that other row: drop such occurrences."""
        by_generic: dict[str, dict[str, _Field]] = {}
        for path in self._anchor_paths:
            anchor = self.fields.get(path)
            if anchor is not None:
                by_generic.setdefault(generic_path(path), {})[path] = anchor
        for members in by_generic.values():
            group = list(members.values())
            sizes = {field.path: len(normalizers.normal(str(field.value))) for field in group}
            # Every occurrence in the group, by start: (start, end, size of its value).
            spans = sorted(
                (start, end, sizes[field.path]) for field in group for start, end in field.spans
            )
            starts = [start for start, _, _ in spans]
            longest = max((end - start for start, end, _ in spans), default=0)
            for field in group:
                size = sizes[field.path]
                kept = tuple(
                    span for span in field.spans if not _nested(span, size, spans, starts, longest)
                )
                if field.spans and not kept:
                    field.contradicted = True
                field.spans = kept
            self._anchor_cache.clear()

    # --------------------------------------------------------------------- roles

    def _placed(self, field: _Field, spans: tuple[Span, ...]) -> tuple[Span, ...]:
        """The occurrences that lie where the field's role puts them."""
        spec = field.spec
        if not spans:
            return spans
        if spec.row_bound and (rows := self._anchor_windows(field)):
            spans = _inside_any(tuple(sorted(spans)), rows)
        if spec.label_bound:
            spans = self._by_label(field, spans)
        if spec.party is not None:
            spans = self._in_party(spec.party, spans)
        if spec.kind is FieldKind.IDENTIFIER:
            spans = self._number_placed(field, spans)
        if spec.kind is FieldKind.NRB:
            spans = self._account_placed(spec, spans)
        return spans

    def _number_placed(self, field: _Field, spans: tuple[Span, ...]) -> tuple[Span, ...]:
        """Tie an invoice number to its own label (`_NUMBER_LABELS`, the title among
        them) or prefix, excluding other documents' numbers (`_FOREIGN_NUMBER_LABEL`).
        With an own label printed anywhere, the number must follow one; without any, a
        long number may stand anywhere but after a foreign label. A label followed by a
        foreign word ("Numer rachunku") is none of its own, and a value that starts
        with one ("ZAM/2026/77") is another document's. The title ("Faktura" at the
        start of a line above the parties) may name its kind ("zaliczkowa",
        "korygująca"), which elsewhere names another invoice. In OCR text a line
        starting with "nr" just after the title is an own label too
        (`_LINE_START_NUMBER`)."""
        source = self._source
        text = source.text
        limit = self._parties_start()
        own: set[int] = set()
        kind_titles: list[Span] = []  # titles naming their kind: (label end, gap end)
        for start, end in self._label_spans(field.spec.labels):
            gap = _OWN_NUMBER_GAP.match(text, end, end + LABEL_WINDOW)
            if gap is not None:
                own.add(gap.end())
            line_start = text.rfind("\n", 0, start) + 1
            if (
                start < limit
                and text.startswith("faktura", start)
                and not _WORD_CHARACTER.search(text, line_start, start)
                and (titled := _TITLE_NUMBER_GAP.match(text, end, end + LABEL_WINDOW))
                and (gap is None or titled.end() > gap.end())
            ):
                kind_titles.append((end, titled.end()))
        if source.ocr:
            for end in self._ocr_number_lines():
                gap = _OWN_NUMBER_GAP.match(text, end, end + LABEL_WINDOW)
                if gap is not None:
                    own.add(gap.end())
        own = {end for end in own if _FOREIGN_NUMBER_LABEL.match(text, end) is None}
        # "Faktura zaliczkowa nr X" is the invoice's own title only when no other own
        # label is printed; next to one it names the invoice being settled or corrected.
        title_gaps: list[Span] = []
        if not own:
            title_gaps = kind_titles
            own = {high for _, high in kind_titles}
        foreign = {
            gap.end()
            for label in _FOREIGN_NUMBER_LABEL.finditer(text)
            if not _inside(label.span(), title_gaps)
            and (gap := _FOREIGN_NUMBER_GAP.match(text, label.end(), label.end() + LABEL_WINDOW))
        }
        unlabelled = not own and not field.short
        return tuple(
            span
            for span in spans
            if span[0] not in foreign
            and _FOREIGN_NUMBER_LABEL.match(text, span[0]) is None
            and (span[0] in own or unlabelled or _NUMBER_PREFIX.match(text, span[0]) is not None)
        )

    def _parties_start(self) -> int:
        """Where the parties begin: the first party header or NIP (the end of the text
        without either). A title stands above them."""
        if self._parties_from is None:
            source = self._source
            words = (*_PARTY_HEADERS["seller"], *_PARTY_HEADERS["buyer"], "nip")
            pattern = normalizers.words_pattern(words, folded=source.ocr)
            found = source.find(pattern) if pattern is not None else ()
            self._parties_from = found[0][0] if found else len(source.text)
        return self._parties_from

    def _ocr_number_lines(self) -> list[int]:
        """OCR text: the ends of the bare "nr" that start a line (outside the text-layer
        parts) as the first such line within `OCR_TITLE_LINES` lines after an open
        title line (`_OCR_TITLE`: one with no "nr <number>" of its own)."""
        source = self._source
        text = source.text
        lines = text.split("\n")
        starts = list(itertools.accumulate((len(line) + 1 for line in lines[:-1]), initial=0))
        ends: list[int] = []
        for match in _LINE_START_NUMBER.finditer(text):
            if source.in_text_layer(match.start()):
                continue
            number = bisect.bisect_right(starts, match.start()) - 1
            for above in range(number - 1, max(-1, number - OCR_TITLE_LINES - 1), -1):
                line = lines[above]
                if _LINE_START_NUMBER.match(line):
                    break  # another "nr" line came first
                title = _OCR_TITLE.search(line)
                if title is not None:
                    if not _TITLE_WITH_NUMBER.search(line, title.end()):
                        ends.append(match.end())
                    break
        return ends

    def _other_date_labels(self) -> list[Span]:
        """Spans of the generic date labels that are none of the registry's ("Data
        zamówienia", "Termin dostawy", "Okres", "dnia"), each followed by a value."""
        if self._other_dates is None:
            text = self._source.text
            known = [
                span
                for spec in self.registry.values()
                if spec.label_bound and spec.kind is FieldKind.DATE
                for span in self._label_spans(spec.labels)
            ]
            labels: list[Span] = []
            for match in _OTHER_DATE_LABEL.finditer(text):
                start = match.start()
                if any(low <= start < high for low, high in known):
                    continue  # one of the known labels
                if match.group() == "dnia" and _DNIA_PART_OF.search(
                    text, max(0, start - 16), start
                ):
                    continue  # "do dnia", "zapłacono dnia": part of a known label
                labels.append(match.span())
            self._other_dates = labels
        return self._other_dates

    def _other_date_windows(self) -> list[Span]:
        return self._bounded(self._other_date_labels(), FieldKind.DATE)

    def _bounded(self, labels: list[Span], kind: FieldKind) -> list[Span]:
        """The windows after `labels`, each ending at the next label of a date (any,
        known or not) or of another `label_bound` field of `kind`."""
        starts = self._terminators(kind)
        windows: list[Span] = []
        for _, end in labels:
            high = end + LABEL_WINDOW
            index = bisect.bisect_left(starts, end)
            if index < len(starts):
                high = min(high, starts[index])
            windows.append((end, high))
        return windows

    def _terminators(self, kind: FieldKind) -> list[int]:
        starts = self._ends.get(kind)
        if starts is None:
            found = [
                start
                for spec in self.registry.values()
                if spec.label_bound and spec.kind is kind
                for start, _ in self._label_spans(spec.labels)
            ]
            if kind is FieldKind.DATE:
                found += [start for start, _ in self._other_date_labels()]
            starts = self._ends[kind] = sorted(found)
        return starts

    def _paired_date_windows(self, labels: dict[str, tuple[Span, ...]]) -> dict[Span, Span]:
        """Date labels whose values stand apart from them, paired by position (label
        span -> the window of its value): a row of headings with the cell in the same
        column of the next row, and labels stacked on consecutive lines above as many
        lines of one date each. A label printed for two fields ("Data płatności") is one
        heading. With a value missing or one too many, every label of the group gets an
        empty window (its date stays uncertain). The value rows go to
        `_date_grid_rows`: no unlabelled date lies there."""
        owners: dict[Span, set[str]] = {}
        for path, spans in labels.items():
            for span in spans:
                owners.setdefault(span, set()).add(path)
        pairs = self._date_grid_pairs(owners)
        pairs.update(self._stacked_date_pairs(owners))
        return pairs

    def _stacked_date_pairs(self, owners: Mapping[Span, set[str]]) -> dict[Span, Span]:
        """Labels stacked on consecutive lines, each alone on its line, then as many
        lines of one date each ("Data wystawienia:\\nData sprzedaży:\\n27.09.2026\\n
        25.09.2026"): the k-th label's value is the k-th date. A line of an unknown date
        label ("Data zamówienia:") takes its place in the stack and its date."""
        text = self._source.text
        lines = text.split("\n")
        starts = list(itertools.accumulate((len(line) + 1 for line in lines[:-1]), initial=0))
        on_line: dict[int, list[Span]] = {}
        for span in itertools.chain(owners, self._other_date_labels()):
            on_line.setdefault(bisect.bisect_right(starts, span[0]) - 1, []).append(span)

        def content(number: int) -> Span:
            line = lines[number]
            low = starts[number] + len(line) - len(line.lstrip(_CELL_PADDING))
            return low, starts[number] + len(line.rstrip(_CELL_PADDING))

        def label_line(number: int) -> list[Span] | None:
            """The known labels of a line that holds nothing but a date label ([]: an
            unknown one), or None."""
            low, high = content(number)
            spans = on_line.get(number, [])
            if not any(span == (low, high) for span in spans):
                return None
            return [span for span in spans if span in owners]

        def date_line(number: int) -> Span | None:
            low, high = content(number)
            dates = [m.span() for m in _compiled(_ANY_DATE).finditer(text, low, high)]
            return dates[0] if len(dates) == 1 and dates[0] == (low, high) else None

        pairs: dict[Span, Span] = {}
        number = 0
        while number < len(lines):
            stack: list[list[Span]] = []
            while number < len(lines) and (cells := label_line(number)) is not None:
                stack.append(cells)
                number += 1
            if not stack:
                number += 1
            if len(stack) < 2:
                continue
            values: list[Span] = []
            while number < len(lines) and (value := date_line(number)) is not None:
                values.append(value)
                number += 1
            if not values:
                continue
            self._date_grid_rows.extend(values)
            for index, cells in enumerate(stack):
                for cell in cells:
                    matched = len(values) == len(stack)
                    pairs[cell] = values[index] if matched else (cell[1], cell[1])
        return pairs

    def _date_grid_pairs(self, owners: Mapping[Span, set[str]]) -> dict[Span, Span]:
        """Each date heading of a row of headings ("Data wystawienia Data sprzedaży")
        with the cell in the same column of the next row."""
        text = self._source.text
        rows: dict[Span, list[Span]] = {}
        for start, end in owners:
            row_start = text.rfind("\n", 0, start) + 1
            row_end = text.find("\n", start)
            if row_end >= end:
                rows.setdefault((row_start, row_end), []).append((start, end))

        pairs: dict[Span, Span] = {}
        for (start, end), cells in rows.items():
            paths = [path for cell in cells for path in owners[cell]]
            if len(cells) < 2 or len(set(paths)) != len(paths):
                continue
            cells.sort()
            if not _date_row_contains_only(text, start, end, cells):
                continue
            value_start = end + 1
            value_end = text.find("\n", value_start)
            if value_end < 0:
                value_end = len(text)
            values = [
                match.span()
                for match in _compiled(_ANY_DATE).finditer(text, value_start, value_end)
            ]
            if not values:
                continue
            self._date_grid_rows.append((value_start, value_end))
            # With a missing or ambiguous cell, keep every date in the row uncertain.
            pairs.update({cell: (cell[1], cell[1]) for cell in cells})
            if len(values) == len(cells) and _date_row_contains_only(
                text, value_start, value_end, values
            ):
                pairs.update(zip(cells, values, strict=True))
        return pairs

    def _role_labels(self, path: str, spec: FieldSpec) -> tuple[str, ...]:
        """A field's labels for its role windows. "Data płatności" (`_PAYMENT_DAY_LABEL`)
        is the payment date's label on an invoice read as paid and the due date's on
        one read as unpaid, never both: the reading of `paid` (confirmed or not on its
        own evidence) says which date it is."""
        if _PAYMENT_DAY_LABEL not in spec.labels:
            return spec.labels
        paid = self.fields.get("payment.paid")
        read_as_paid = paid is not None and paid.value is True
        if (path == "payment.payment_date") == read_as_paid:
            return spec.labels
        return tuple(label for label in spec.labels if label != _PAYMENT_DAY_LABEL)

    def _role_windows(self, kind: FieldKind) -> dict[str, list[Span]]:
        """Per generic path of a `label_bound` field of `kind`: the windows after its
        printed labels, each ending at the next date label (dates) or the next such
        label of any of these fields."""
        windows = self._roles.get(kind)
        if windows is None:
            labels = {
                path: self._label_spans(self._role_labels(path, spec))
                for path, spec in self.registry.items()
                if spec.label_bound and spec.kind is kind
            }
            paired = self._paired_date_windows(labels) if kind is FieldKind.DATE else {}
            windows = {
                path: [
                    paired.get(label, default)
                    for label, default in zip(spans, self._bounded(list(spans), kind), strict=True)
                ]
                for path, spans in labels.items()
                if spans
            }
            self._roles[kind] = windows
        return windows

    def _by_label(self, field: _Field, spans: tuple[Span, ...]) -> tuple[Span, ...]:
        """After one of its own labels when one is printed. Otherwise: not after another
        field's label (nor, for a date, after an unknown date label or in a line's row:
        a service period) and not in a party's section."""
        kind = field.spec.kind
        roles = self._role_windows(kind)
        generic = generic_path(field.path)
        own = roles.get(generic)
        if own:
            return tuple(span for span in spans if _inside(span, own))
        blocked = [window for name, list_ in roles.items() if name != generic for window in list_]
        if kind is FieldKind.DATE:
            blocked += self._other_date_windows() + self._all_rows() + self._date_grid_rows
        regions = [region for list_ in self._regions().values() for region in list_]
        return tuple(
            span
            for span in spans
            if not _starts_in(span, blocked)
            and not any(self._in_region(span, region) for region in regions)
        )

    def _regions(self) -> dict[Party, list[_Region]]:
        """Each party's parts of the text.

        A sequential text (a PDF text layer, one reading of an OCR text) has a section
        per party: from its header to the end of the first line with a NIP (its block
        ends there), the next header, or `PARTY_SECTION_LENGTH`, whichever comes first.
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
        sections: list[tuple[Party | None, int, int, int, bool]] = []
        for index, (start, end, party) in enumerate(heads):
            following = heads[index + 1][0] if index + 1 < len(heads) else len(text)
            high = tail = min(end + PARTY_SECTION_LENGTH, following)
            # The first NIP on a line after the header's ("Sprzedawca: X, NIP ..." keeps
            # its address lines below).
            nip = _NIP_WORD.search(text, max(end, offset(line_of(start) + 1)), high)
            if nip is not None:
                nip_line = line_of(nip.start())
                limit = high
                high = min(high, offset(nip_line + 1))
                if not _POLISH_POSTAL_CODE.search(text, end, offset(nip_line)):
                    # The NIP right after the name: the address follows it.
                    for line in range(nip_line + 1, nip_line + 1 + PARTY_TAIL_LINES):
                        if _POLISH_POSTAL_CODE.search(
                            text, offset(line), min(offset(line + 1), limit)
                        ):
                            high = min(limit, offset(line + 1))
                            break
                tail = min(tail, max(high, offset(nip_line + 1 + PARTY_TAIL_LINES)))
            empty = _CONTENT.search(text, end, high) is None
            line = line_of(start)
            stop = min(line + 1 + PARTY_COLUMN_LINES, len(lines))
            stop = next(
                (i for i in range(line + 1, stop) if _PARTY_COLUMN_END.match(lines[i])), stop
            )
            below = range(line + 1, stop)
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
            sections.append((party, end, high, tail, empty))
        for index, (party, low, high, tail, empty) in enumerate(sections):
            stacked = index > 0 and sections[index - 1][4]
            if party is not None and not empty and not stacked:
                regions[party].append(_Region(low, high, tail=tail))
        self._party_regions = regions
        return regions

    def _in_region(self, span: Span, region: _Region, *, tail: bool = False) -> bool:
        start = span[0]
        if not region.low <= start < (region.end if tail else region.high):
            return False
        if region.column is None:
            return True
        text = self._source.text
        line_start = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", start)
        line_end = len(text) if line_end < 0 else line_end
        labels = list(_PARTY_CELL_LABEL.finditer(text, line_start, line_end))
        if len(labels) == 2 and labels[0].group(1) == labels[1].group(1):
            left, right = labels
            low, high = (
                (left.end(), right.start()) if region.column == "left" else (right.end(), line_end)
            )
            return low <= start and span[1] <= high
        at_line_start = _LINE_PREFIX.fullmatch(text, line_start, start) is not None
        if region.column == "left" or not at_line_start:
            return at_line_start == (region.column == "left")
        # A value alone on its line (the other column has no line there) is either's.
        line_end = text.find("\n", span[1])
        line_end = len(text) if line_end < 0 else line_end
        return _CONTENT.search(text, span[1], line_end) is None

    def _in_party(self, party: Party, spans: tuple[Span, ...]) -> tuple[Span, ...]:
        """In the party's own regions when the text has any. Otherwise (a header
        Tesseract misread, a header word not known, both headers on one line above both
        blocks) not in the other party's, and in the block that ends at the party's own
        NIP line when that NIP is printed (`_nip_blocks`)."""
        regions = self._regions()
        own = regions[party]
        if own:
            return tuple(
                span for span in spans if any(self._in_region(span, region) for region in own)
            )
        other = regions[_other_party(party)]
        spans = tuple(
            span for span in spans if not any(self._in_region(span, region) for region in other)
        )
        blocks = self._nip_blocks(party)
        if blocks:
            spans = tuple(
                span for span in spans if any(self._in_region(span, block) for block in blocks)
            )
        return spans

    def _nip_blocks(self, party: Party) -> list[_Region]:
        """A party's blocks, told apart by its NIP (the value extracted for it, which
        the rules tie to the right party) where no section header does. [] when the
        NIP is not printed. See `_all_nip_blocks`."""
        if self._party_blocks is None:
            self._party_blocks = self._all_nip_blocks()
        return self._party_blocks[party]

    def _all_nip_blocks(self) -> dict[Party, list[_Region]]:
        """Both parties' blocks, line by line through the lines with either party's NIP.
        A block starts after the previous block and the previous line with any NIP
        number on it (at most `PARTY_SECTION_LENGTH` before its NIP line). With the
        address before the NIP (a postal code in the block), the block ends at the NIP
        line; with the NIP right after the name, it goes on to the address's postal code
        (at most `PARTY_TAIL_LINES` lines on, before the next NIP line), and the next
        party's block starts after it. So the other party's name and address, on the far
        side of its own NIP, are never in a party's block. A line with both NIPs ends two
        columns side by side: the party whose NIP comes first owns the left one."""
        source = self._source
        text = source.text

        def occurrences(name: Party) -> tuple[Span, ...]:
            field = self.fields.get(f"{name}.nip")
            pattern = normalizers.nip_pattern(str(field.value)) if field is not None else None
            return source.find(pattern) if pattern is not None else ()

        def line_start(position: int) -> int:
            return text.rfind("\n", 0, position) + 1

        def line_end(position: int) -> int:
            end = text.find("\n", position)
            return len(text) if end < 0 else end

        lines: dict[int, dict[Party, int]] = {}  # NIP line start -> party -> first NIP
        parties: tuple[Party, ...] = ("seller", "buyer")
        for party in parties:
            for start, _ in occurrences(party):
                lines.setdefault(line_start(start), {}).setdefault(party, start)
        nip_lines = sorted(
            {line_start(match.start()) for match in _NIP_NUMBER_LINE.finditer(text)} | set(lines)
        )
        blocks: dict[Party, list[_Region]] = {"seller": [], "buyer": []}
        boundary = 0
        for first in sorted(lines):
            nips = lines[first]
            index = bisect.bisect_left(nip_lines, first) - 1
            previous = line_end(nip_lines[index]) + 1 if index >= 0 else 0
            low = max(boundary, previous, first - PARTY_SECTION_LENGTH)
            high = line_end(first)
            if not _POLISH_POSTAL_CODE.search(text, low, first):
                following = bisect.bisect_right(nip_lines, first)
                stop = nip_lines[following] if following < len(nip_lines) else len(text)
                tail = high
                for _ in range(PARTY_TAIL_LINES):
                    if tail >= stop or tail >= len(text):
                        break
                    tail = line_end(tail + 1)
                    if _POLISH_POSTAL_CODE.search(text, high, min(tail, stop)):
                        high = min(tail, stop)
                        break
            for party, start in nips.items():
                column: Literal["left", "right"] | None = None
                other = nips.get(_other_party(party))
                if other is not None:
                    column = "left" if start < other else "right"
                blocks[party].append(_Region(low, high, column))
            boundary = high + 1
        return blocks

    def _accounts(self) -> list[tuple[int, int, bool]]:
        """`(start, end, valid)` of the account numbers printed in the text, in order: 26
        digits in groups that pass the checksum, or a whole run of digit groups of 26
        digits that does not (an account Tesseract misread)."""
        if self._account_list is None:
            found: dict[int, tuple[int, int, bool]] = {}
            for match in _DIGIT_GROUPS.finditer(self._source.text):
                position = match.start()
                groups = re.split(r"[ -]", match.group())
                starts = list(itertools.accumulate((len(g) + 1 for g in groups), initial=0))
                total = sum(len(group) for group in groups)
                for first in range(len(groups)):
                    digits, last = "", first
                    while last < len(groups) and len(digits) < NRB_LENGTH:
                        digits += groups[last]
                        last += 1
                    if len(digits) != NRB_LENGTH:
                        continue
                    start = position + starts[first]
                    end = position + starts[last] - 1
                    if is_valid_nrb(digits):
                        found[start] = (start, end, True)
                    elif first == 0 and total == NRB_LENGTH:
                        found[start] = (start, end, False)
            self._account_list = sorted(found.values())
        return self._account_list

    def _tagged_accounts(self) -> set[int]:
        """Starts of the accounts labelled as another account: VAT (split payment) or
        another currency than the invoice's ("Rachunek VAT:", "Numer rachunku (EUR):",
        "... 1981 2874 (VAT)")."""
        text = self._source.text
        currency = self.fields.get("currency")
        own = str(currency.value).lower() if currency is not None else "pln"
        tags = "|".join(tag for tag in _ACCOUNT_TAGS if tag != own)
        after_tag = re.compile(rf"\s*\(?\s*(?:{tags})(?!\w)")
        before_tag = re.compile(rf"(?<!\w)(?:{tags})(?!\w)")
        accounts = self._accounts()
        tagged: set[int] = set()
        previous_end = 0
        previous_tag_end = 0
        for index, (start, end, _) in enumerate(accounts):
            line_start = text.rfind("\n", 0, start) + 1
            low = max(line_start, previous_end, previous_tag_end)
            if before_tag.search(text, low, start):
                tagged.add(start)
            line_end = text.find("\n", end)
            line_end = len(text) if line_end < 0 else line_end
            following = accounts[index + 1][0] if index + 1 < len(accounts) else line_end
            behind = after_tag.match(text, end, min(line_end, following))
            if behind is not None:
                tagged.add(start)
            previous_end = end
            previous_tag_end = behind.end() if behind is not None else end
        return tagged

    def _account_placed(self, spec: FieldSpec, spans: tuple[Span, ...]) -> tuple[Span, ...]:
        """The payment account: not in the buyer's block (its own account), and, when an
        account label is printed, the first account after one, VAT and foreign-currency
        accounts left out. Valid or not: an account Tesseract misread still holds its
        place, so the buyer's account printed after it does not move up. Without any
        account label, only a lone account (several: which one is meant cannot be told)."""
        buyer = self._regions()["buyer"]
        spans = tuple(
            span
            for span in spans
            if not any(self._in_region(span, region, tail=True) for region in buyer)
        )
        labels = self._label_spans(spec.labels)
        tagged = self._tagged_accounts()
        candidates = [start for start, _, _ in self._accounts() if start not in tagged]
        if not labels:
            # Without a label only a lone account is the payment account.
            text = self._source.text
            printed = {
                re.sub(r"\D", "", text[start:end])
                for start, end, _ in self._accounts()
                if start not in tagged
            }
            if len(printed) != 1:
                return ()
            return tuple(
                span for span in spans if any(span[0] <= start < span[1] for start in candidates)
            )
        firsts: set[int] = set()
        for _, end in labels:
            index = bisect.bisect_left(candidates, end)
            if index < len(candidates) and candidates[index] < end + ACCOUNT_LABEL_WINDOW:
                firsts.add(candidates[index])
        return tuple(span for span in spans if any(span[0] <= s < span[1] for s in firsts))

    # ------------------------------------------------------------- special kinds

    def _ground_special(self, field: _Field) -> None:
        source = self._source
        kind = field.spec.kind
        if kind is FieldKind.CURRENCY:
            signs = _CURRENCY_OTHER + _CURRENCY_SIGNS
            other = source.find_both(_CURRENCY_OTHER if source.ocr else signs, signs)
            if str(field.value).upper() == "PLN" and not other:
                field.spans = source.find(_CURRENCY_PLN)[:1]
        elif kind is FieldKind.PAID:
            self._paid(field)
        elif kind is FieldKind.COUNTRY:
            field.spans = self._country(field)

    def _after(
        self, words: tuple[str, ...], value: str, exact_value: str | None = None
    ) -> tuple[Span, ...]:
        """Occurrences of one of `words` followed by `value` within `PAID_WINDOW`
        characters with no digit between (the first number after the words); in the
        text-layer parts of a mixed text, the words unfolded and `exact_value` (default
        `value`)."""
        source = self._source
        pattern = normalizers.words_pattern(words, folded=source.ocr)
        if pattern is None:
            return ()
        exact = None
        if source.mixed and (exact_words := normalizers.words_pattern(words)) is not None:
            exact = rf"(?:{exact_words})\D{{0,{PAID_WINDOW}}}?(?:{exact_value or value})"
        return source.find_both(rf"(?:{pattern})\D{{0,{PAID_WINDOW}}}?(?:{value})", exact)

    def _paid(self, field: _Field) -> None:
        """`paid`: nothing is left to pay. Printed words alone ("Zapłacono", "do
        zapłaty") are on paid and unpaid invoices alike, so the amount after them
        decides.

        - Paid evidence: "Do zapłaty" (or "Pozostało") followed by 0, "Zapłacono"
          followed by the gross, and for a cash, card or mobile payment with no due
          date and no account printed, a payment-date label followed by a date.
        - Against paid: "Pozostało (do zapłaty)" followed by an amount above 0, or "Do
          zapłaty" followed by an amount above 0 other than the gross. "Razem do
          zapłaty: <gross>" stands on paid invoices too, above "Zapłacono".
        - Unpaid evidence: "Do zapłaty" followed by an amount above 0 (not for a cash,
          card or mobile payment without a due date or an account: there it is the
          amount paid at the till), "Pozostało" followed by one, or a due-date label
          followed by a date.

        `true` needs paid evidence and nothing against it; `false` needs unpaid
        evidence, no paid evidence, and no "Zapłacono" followed by anything but 0 (a
        payment date: the invoice was paid)."""
        source = self._source
        text = source.text
        gross_field = self.fields.get("total_gross")
        gross = _decimal(gross_field.value) if gross_field is not None else None
        gross_pattern = exact_gross = None
        if gross is not None and gross > 0:
            gross_pattern = normalizers.amount_pattern(str(gross), ocr=source.ocr)
            exact_gross = normalizers.amount_pattern(str(gross))
        dated_due = self._after(_DUE_DATE_LABELS, _ANY_DATE)
        form = self.fields.get("payment.form")
        immediate = (
            form is not None
            and str(form.value) in _IMMEDIATE_FORMS
            and not dated_due
            and not self._accounts()
        )
        due = normalizers.words_pattern(_AMOUNT_DUE, folded=source.ocr)
        amounts_due: list[tuple[Span, bool]] = []  # (span, is the gross)
        lead = _compiled(rf"(?:{due})\D{{0,{PAID_WINDOW}}}?(?={_POSITIVE})")
        for match in lead.finditer(text):
            amount = _compiled(_POSITIVE).match(text, match.end())
            if amount is None:
                continue
            # Amounts are digits: the exact pattern reads the folded text as well.
            gross_here = exact_gross if source.in_text_layer(match.end()) else gross_pattern
            is_gross = (
                gross_here is not None
                and _compiled(gross_here).match(text, match.end()) is not None
            )
            amounts_due.append(((match.start(), amount.end()), is_gross))
        remaining = self._after(_REMAINING, _POSITIVE)
        paid = list(self._after(_AMOUNT_DUE + _REMAINING, _ZERO))
        if gross_pattern is not None:
            paid += self._after(_PAID_WORDS, gross_pattern, exact_gross)
        if immediate:
            paid += self._after(_PAYMENT_DATE_LABELS, _ANY_DATE)
        paid.sort()
        if field.value is True:
            against = [*remaining, *(span for span, is_gross in amounts_due if not is_gross)]
            if paid and not against:
                field.spans = (paid[0],)
            field.contradicted = bool(against)
            return
        unpaid = [*remaining, *dated_due]
        if not immediate:
            unpaid += [span for span, _ in amounts_due]
        unpaid.sort()
        paid_otherwise = len(self._after(_PAID_WORDS, "")) > len(self._after(_PAID_WORDS, _ZERO))
        if unpaid and not paid and not paid_otherwise:
            field.spans = (unpaid[0],)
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
    require_printed_payment: bool = False,
) -> dict[str, Grounding]:
    """One `Grounding` per non-null leaf of `extracted` (path -> result), in the order
    of the data. `ocr`: the source text is Tesseract output (diacritics folded, amounts
    also without a decimal separator). Without source text nothing is grounded.
    When requested, also report missing payment fields evidenced by a labeled value."""
    source = SourceText(source_text, ocr=ocr) if source_text and source_text.strip() else None
    grounder = _Grounder(extracted, source, fields)
    result = grounder.run()
    if require_printed_payment:
        result.update(
            (path, Grounding(path, groundable=True, grounded=False))
            for path in grounder.missing_payment()
        )
    return result
