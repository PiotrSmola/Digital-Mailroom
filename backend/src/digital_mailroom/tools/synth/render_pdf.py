"""Render an invoice record as a Polish "Faktura VAT" PDF with a real text layer (and a
trainee request as the trainee office's form, `render_trainee_request_pdf`, with the same
filters, text-layer rules and determinism).

HTML from a Jinja2 template (one template per layout in `templates/`, shared partials and
CSS) is laid out by WeasyPrint. Every printed value comes from the record; the filters
below only format it the Polish way (`1 234,50`, `15.11.2026`, `583-274-10-92`, `23%`).
The only arithmetic is the per-rate gross (`net + vat`, exact `Decimal` addition), which
the record does not carry as a field.

Optional values that are None leave their row out: place of issue, second address line,
payment form, due date, bank account, exemption basis, and the whole payment block when
the invoice states no payment detail. A line without unit, quantity or unit price prints a
dash in that cell. A paid invoice prints "Zapłacono: <payment date>" instead of the due
date, and "Razem brutto", its "Słownie" and then "Do zapłaty: 0,00 PLN" instead of "Razem
do zapłaty" and its "Słownie" (the amount in words always follows the gross). Every
filter takes None (the text filters print a dash, the formatting ones hand it on to
`finalize`), so a None that reaches the output prints as a dash, never as "None" and
never as an error.

Text layer. pdfium (and other extractors) read a line that ends in "-" as a hyphenated
word: it reports U+FFFE and joins the halves, and a line break after "/" becomes a space,
so "Kowalska-Nowakowska" or "FV/12/11/2026" wrapped at the line end would not come back
as the record's value. Record text therefore goes through `keep_words`, which puts a
WORD JOINER (U+2060) around every "-", "/" and dash inside a word, so the word breaks
only at spaces; the invoice number goes through `keep_together` and does not break at
all. WeasyPrint draws no glyph for U+2060, so the text layer holds exactly the record's
characters. A word wider than its cell still breaks, as a last resort, wherever
`overflow-wrap: anywhere` puts the break (class `text`), instead of overflowing. (CSS
`white-space: nowrap` cannot do this: it also disables that last-resort break.)

Output is byte-deterministic for the same record and layout within one image build: the
templates contain no dates or ids, WeasyPrint writes no creation date and no file
identifier unless asked to, and nothing is fetched (every URL lookup fails the
rendering). Across builds the bytes may change: the WeasyPrint version is embedded as the
PDF `/Producer`, and layout and font embedding depend on Pango, HarfBuzz, fontconfig and
the fonts from apt and on the Python packages pinned in `uv.lock`.
"""

import re
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Final

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from markupsafe import Markup, escape

from digital_mailroom.domain.organization import (
    ORGANIZATION_ADDRESS_LINE1,
    ORGANIZATION_ADDRESS_LINE2,
    ORGANIZATION_EMAIL_DOMAIN,
    ORGANIZATION_NAME,
)
from digital_mailroom.domain.rules.bank_account import format_nrb
from digital_mailroom.domain.rules.nip import format_nip
from digital_mailroom.domain.types.invoice import Invoice, PaymentForm, RateTotal, VatRate
from digital_mailroom.tools.synth.catalogue import LEGAL_FORMS
from digital_mailroom.tools.synth.trainee_requests import KIND_LABELS, TraineeRequestDocument

DEV_PDF_LAYOUTS: Final = ("basic", "ledger", "service")
# Test split only. `date_grid` and `party_columns` were never shown to a model, but the
# grounding rules were tuned on them; `itemized` was added after that and is never used
# while developing the pipeline (see the generator README).
HELD_OUT_PDF_LAYOUTS: Final = ("date_grid", "party_columns")
UNSEEN_PDF_LAYOUTS: Final = ("itemized",)
TEST_PDF_LAYOUTS: Final = HELD_OUT_PDF_LAYOUTS + UNSEEN_PDF_LAYOUTS
PDF_LAYOUTS: Final = DEV_PDF_LAYOUTS + TEST_PDF_LAYOUTS

_TEMPLATES_DIR: Final = Path(__file__).resolve().parent / "templates"

_MULTI_WORD_LEGAL_FORMS: Final = tuple(
    form for form, _ in LEGAL_FORMS if form is not None and " " in form
)

# FA(3) `FormaPlatnosci` codes as printed on Polish invoices.
PAYMENT_FORM_NAMES: Final[dict[PaymentForm, str]] = {
    PaymentForm.CASH: "gotówka",
    PaymentForm.CARD: "karta",
    PaymentForm.VOUCHER: "bon",
    PaymentForm.CHEQUE: "czek",
    PaymentForm.CREDIT: "kredyt",
    PaymentForm.TRANSFER: "przelew",
    PaymentForm.MOBILE: "mobilna",
}


# ------------------------------------------------------------------- formatting


def _group_thousands(digits: str) -> str:
    """`"1234567"` -> `"1 234 567"` (plain spaces; the templates keep numbers on one line)."""
    head = len(digits) % 3 or 3
    groups = [digits[:head]] + [digits[i : i + 3] for i in range(head, len(digits), 3)]
    return " ".join(groups)


def _format_decimal(value: Decimal) -> str:
    """Grouped integer part, comma decimal, the value's own decimal places kept."""
    if not value.is_finite():
        raise ValueError(f"cannot format {value!r}")
    text = format(value, "f")
    sign = ""
    if text.startswith("-"):
        sign, text = "-", text[1:]
    whole, _, fraction = text.partition(".")
    return sign + _group_thousands(whole) + ("," + fraction if fraction else "")


def format_amount(value: Decimal) -> str:
    """Money or unit price: `Decimal("1234.50")` -> `"1 234,50"` (at least 2 places)."""
    exponent = value.as_tuple().exponent
    if isinstance(exponent, int) and exponent > -2:
        value = value.quantize(Decimal("0.01"))
    return _format_decimal(value)


def format_quantity(value: Decimal) -> str:
    """Quantity without trailing zeros: `Decimal("2.50")` -> `"2,5"`, `1500` -> `"1 500"`."""
    whole = value == value.to_integral_value()
    return _format_decimal(value.quantize(Decimal(1)) if whole else value.normalize())


def format_date(value: date) -> str:
    """`date(2026, 11, 15)` -> `"15.11.2026"`."""
    return f"{value.day:02d}.{value.month:02d}.{value.year:04d}"


def format_rate(rate: VatRate) -> str:
    """Label derived from the rate itself: `23` -> `"23%"`; a rate without a percentage
    prints its code (`zw` -> `"zw"`). New rates need no change here."""
    percent = rate.percent
    if percent is None:
        return rate.value
    return f"{format_quantity(percent)}%"


# What a None prints as, in every filter and every `{{ ... }}` output (never "None").
MISSING_VALUE: Final = "\u2014"  # em dash

WORD_JOINER: Final = "\u2060"
# "-", "/", and the hyphen and dash characters U+2010-U+2014 between two non-space
# characters: Unicode line breaking (UAX #14) allows a break after (some: before) them.
_IN_WORD_BREAK: Final = re.compile(r"(?<=\S)([-/\u2010-\u2014])(?=\S)")


def _join_words(value: str) -> str:
    return _IN_WORD_BREAK.sub(lambda match: f"{WORD_JOINER}{match[1]}{WORD_JOINER}", value)


def keep_words(value: str | None) -> Markup:
    """Escaped text whose words never break at "-", "/" or a dash, only at spaces.

    `"Kowalska-Nowakowska"` stays whole on one line (or moves to the next one), so the
    text layer gives it back unchanged. See the module docstring. None is a dash.
    """
    if value is None:
        return escape(MISSING_VALUE)
    return escape(_join_words(value))


def keep_together(value: str | None) -> Markup:
    """Escaped text that does not break at all, spaces included (the invoice number).

    Only a value wider than its cell still breaks, as a last resort (`overflow-wrap`).
    None is a dash.
    """
    if value is None:
        return escape(MISSING_VALUE)
    return escape(_join_words(value).replace(" ", " " + WORD_JOINER))


def party_name(name: str | None) -> Markup:
    """Escaped name (`keep_words`) whose trailing legal form never breaks ("sp. z o.o.").
    None is a dash."""
    if name is None:
        return escape(MISSING_VALUE)
    for form in _MULTI_WORD_LEGAL_FORMS:
        if name.endswith(" " + form):
            head = name[: -len(form)]
            return keep_words(head) + Markup('<span class="nowrap">{}</span>').format(form)
    return keep_words(name)


def rate_gross(total: RateTotal) -> Decimal:
    """Gross of one VAT rate: net + VAT (exact; the record holds both parts)."""
    return total.net + total.vat


# ------------------------------------------------------------- amount in words

_UNITS: Final = (
    "",
    "jeden",
    "dwa",
    "trzy",
    "cztery",
    "pięć",
    "sześć",
    "siedem",
    "osiem",
    "dziewięć",
)
_TEENS: Final = (
    "dziesięć",
    "jedenaście",
    "dwanaście",
    "trzynaście",
    "czternaście",
    "piętnaście",
    "szesnaście",
    "siedemnaście",
    "osiemnaście",
    "dziewiętnaście",
)
_TENS: Final = (
    "",
    "",
    "dwadzieścia",
    "trzydzieści",
    "czterdzieści",
    "pięćdziesiąt",
    "sześćdziesiąt",
    "siedemdziesiąt",
    "osiemdziesiąt",
    "dziewięćdziesiąt",
)
_HUNDREDS: Final = (
    "",
    "sto",
    "dwieście",
    "trzysta",
    "czterysta",
    "pięćset",
    "sześćset",
    "siedemset",
    "osiemset",
    "dziewięćset",
)
# (singular, 2-4 form, genitive plural) per power of a thousand.
_SCALES: Final = (
    ("", "", ""),
    ("tysiąc", "tysiące", "tysięcy"),
    ("milion", "miliony", "milionów"),
)
_ZLOTY: Final = ("złoty", "złote", "złotych")


def _plural(count: int, forms: tuple[str, str, str]) -> str:
    """Polish plural: 1 -> singular; 2-4, 22-24, ... (not 12-14) -> second; else third."""
    if count == 1:
        return forms[0]
    if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
        return forms[1]
    return forms[2]


def _below_thousand(number: int) -> list[str]:
    hundreds, rest = divmod(number, 100)
    tens, units = divmod(rest, 10)
    words = [_HUNDREDS[hundreds]]
    if tens == 1:
        words.append(_TEENS[units])
    else:
        words += [_TENS[tens], _UNITS[units]]
    return [word for word in words if word]


def number_in_words(number: int) -> str:
    """Polish cardinal: `1234` -> `"tysiąc dwieście trzydzieści cztery"` (0 .. 999 999 999)."""
    if not 0 <= number < 1000**3:
        raise ValueError(f"out of range: {number}")
    if number == 0:
        return "zero"
    words: list[str] = []
    for power in range(len(_SCALES) - 1, -1, -1):
        group = number // 1000**power % 1000
        if not group:
            continue
        if power and group == 1:
            words.append(_SCALES[power][0])  # "tysiąc", not "jeden tysiąc"
            continue
        words += _below_thousand(group)
        if power:
            words.append(_plural(group, _SCALES[power]))
    return " ".join(words)


def amount_in_words(value: Decimal) -> str:
    """`Decimal("1234.50")` -> `"tysiąc dwieście trzydzieści cztery złote 50/100"`."""
    cents = value.quantize(Decimal("0.01"))
    if cents != value or cents < 0:
        raise ValueError(f"expected a non-negative amount with 2 places, got {value!r}")
    zloty, grosze = divmod(int(cents * 100), 100)
    return f"{number_in_words(zloty)} {_plural(zloty, _ZLOTY)} {grosze:02d}/100"


# ------------------------------------------------------------------- rendering


def _finalize(value: object) -> object:
    """Every `{{ ... }}` output passes here: None prints as a dash, never as "None"."""
    return MISSING_VALUE if value is None else value


def _none_passes[T, R](function: Callable[[T], R]) -> Callable[[T | None], R | None]:
    """A formatting filter that hands a None on unchanged (`finalize` or `text` then
    prints the dash) instead of failing on it."""

    def wrapper(value: T | None) -> R | None:
        return None if value is None else function(value)

    return wrapper


@cache
def stylesheet(name: str) -> Markup:
    """A CSS file of `templates/`, inserted as it is (not rendered as a Jinja template, so
    a `{#` or `{{` in CSS cannot break the page)."""
    path = _TEMPLATES_DIR / name
    if path.suffix != ".css" or path.parent != _TEMPLATES_DIR or not path.is_file():
        raise ValueError(f"unknown stylesheet {name!r}")
    css = path.read_text(encoding="utf-8")
    if "</" in css:  # would end the <style> element early
        raise ValueError(f"stylesheet {name!r} must not contain '</'")
    return Markup(css)  # noqa: S704  # a file of this package, checked above


@cache
def _environment() -> Environment:
    env = Environment(
        loader=FileSystemLoader(_TEMPLATES_DIR),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
        finalize=_finalize,
    )
    env.globals["stylesheet"] = stylesheet
    env.filters.update(
        text=keep_words,
        nobreak=keep_together,
        party_name=party_name,
        amount=_none_passes(format_amount),
        quantity=_none_passes(format_quantity),
        date_pl=_none_passes(format_date),
        nip=_none_passes(format_nip),
        nrb=_none_passes(format_nrb),
        rate=_none_passes(format_rate),
        rate_gross=_none_passes(rate_gross),
        payment_form=_none_passes(PAYMENT_FORM_NAMES.__getitem__),
        amount_words=_none_passes(amount_in_words),
    )
    return env


def render_invoice_html(record: Invoice, layout: str = "basic") -> str:
    """The HTML the PDF is laid out from (useful for debugging a layout)."""
    if layout not in PDF_LAYOUTS:
        raise ValueError(f"unknown PDF layout {layout!r}; valid layouts: {', '.join(PDF_LAYOUTS)}")
    template = _environment().get_template(f"invoice_{layout}.html.j2")
    return template.render(record=record)


def render_invoice_pdf(record: Invoice, layout: str = "basic") -> bytes:
    """A4 PDF of the invoice in the given layout (one page for up to 6 lines)."""
    return _html_to_pdf(render_invoice_html(record, layout))


def render_trainee_request_html(document: TraineeRequestDocument) -> str:
    """The HTML of a trainee request form (layout `form`)."""
    template = _environment().get_template("trainee_request_form.html.j2")
    return template.render(
        doc=document,
        record=document.record,
        kinds=[(kind.value, label) for kind, label in KIND_LABELS.items()],
        org={
            "name": ORGANIZATION_NAME,
            "address_line1": ORGANIZATION_ADDRESS_LINE1,
            "address_line2": ORGANIZATION_ADDRESS_LINE2,
            "email": f"bok@{ORGANIZATION_EMAIL_DOMAIN}",
        },
    )


def render_trainee_request_pdf(document: TraineeRequestDocument) -> bytes:
    """A4 PDF of the trainee request form (one page), with a text layer."""
    return _html_to_pdf(render_trainee_request_html(document))


def _html_to_pdf(html: str) -> bytes:
    # WeasyPrint has no type information; keep it behind this typed function.
    from weasyprint import HTML  # synth group only
    from weasyprint.urls import FatalURLFetchingError, URLFetcher

    class _NoFetch(URLFetcher):  # type: ignore[misc]
        """Refuses every URL: the templates are self-contained (inline CSS, no images)."""

        def fetch(self, url: str, headers: object = None) -> object:
            raise FatalURLFetchingError(f"refusing to fetch {url!r}: no external resources")

    try:
        document = HTML(string=html, base_url=None, url_fetcher=_NoFetch())
        pdf = document.write_pdf(pdf_identifier=False)
    except FatalURLFetchingError as error:  # a BaseException in WeasyPrint
        raise ValueError(str(error)) from error
    if not isinstance(pdf, bytes):
        raise TypeError("WeasyPrint returned no PDF bytes")
    return pdf
