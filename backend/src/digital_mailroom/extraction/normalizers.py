"""Normalisers for grounding: one comparable form of the source text, and per field kind
the regular expression of every way a value may be written in it.

Both sides go through `normalize`: Unicode NFKC, case folded, every dash (and pdfium's
U+FFFE line-break hyphen) as `-`, typographic quotes as ASCII, invisible characters
(word joiner, zero-width space, soft hyphen) removed, whitespace runs as one space (or
one newline when the run had a line break), and the Polish legal forms in one spelling
(`spółka z ograniczoną odpowiedzialnością` = `sp. z o.o.`, `spółka akcyjna` = `S.A.`
...). OCR text is also folded to ASCII letters (`ł` -> `l`, `ą` -> `a`), since Tesseract
often drops the diacritics; the value is folded the same way then.

The patterns are whitespace-insensitive where a layout may break or space a value
(text, identifiers, NIP, NRB) and exact about digit groups where it matters: an amount
may have a thousands separator only between its groups of three digits, so `12.00` never
matches the quantity `1` followed by the price `2,00`. OCR adds spellings Tesseract
produces: an amount without its decimal separator (`1025400` for `10254.00`), and a text
value as its words in order with some noise between them (`words_in_order_spans`, a
linear scan rather than a pattern).

`normalize` keeps, for every character of the normalised text, the index of the
original character it came from, so a match can be shown in the original text.
"""

import bisect
import dataclasses
import functools
import re
import unicodedata
from collections.abc import Callable
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Final

# ----------------------------------------------------------------------- characters

# Every dash and minus sign, and pdfium's U+FFFE (a hyphen at a line break); the soft
# hyphen U+00AD is dropped.
_DASHES: Final = frozenset([chr(code) for code in range(0x2010, 0x2016)] + ["\u2212", "\ufffe"])
_SOFT_HYPHEN: Final = "\u00ad"
# Characters that carry no text: word joiner, zero-width (non-)joiners and space, BOM.
_INVISIBLE: Final = frozenset(["\u2060", "\u200b", "\u200c", "\u200d", "\ufeff", _SOFT_HYPHEN])
_REPLACEMENTS: Final = {
    "\u201e": '"',
    "\u201d": '"',
    "\u201c": '"',
    "\u00ab": '"',
    "\u00bb": '"',
    "\u2033": '"',
    "\u2018": "'",
    "\u2019": "'",
    "\u201a": "'",
    "\u2032": "'",
    "\u00d7": "x",  # multiplication sign: "85x200 cm" as OCR reads it
}
# Letters NFKD does not decompose.
_FOLD_EXTRA: Final = {"ł": "l", "đ": "d", "ø": "o", "ß": "ss", "æ": "ae", "œ": "oe"}

# Legal forms, most specific first; both the value and the source are rewritten to the
# canonical spelling. Folded text has no diacritics, so the patterns accept both.
_O = "[oó]"
_A = "[aą]"
_S = "[sś]"
_L = "[lł]"
_SPOLKA = rf"sp{_O}{_L}ka"
_LEGAL_FORMS: Final[tuple[tuple[re.Pattern[str], str], ...]] = tuple(
    (re.compile(rf"(?<!\w)(?:{pattern})(?!\w)"), canonical)
    for pattern, canonical in (
        (
            rf"(?:{_SPOLKA}|sp\.?)\s?z\s?"
            rf"(?:ograniczon{_A}\s?odpowiedzialno{_S}ci{_A}|[o0]\.\s?[o0]\.?|oo)",
            "sp. z o.o.",
        ),
        (rf"prosta\s{_SPOLKA}\sakcyjna|p\.\s?s\.\s?a\.?", "p.s.a."),
        (rf"{_SPOLKA}\skomandytowo-akcyjna|s\.\s?k\.\s?a\.?|sp\.\s?k\.\s?a\.?", "s.k.a."),
        (rf"{_SPOLKA}\sakcyjna|s\.\s?a\.?|sa", "s.a."),
        (rf"{_SPOLKA}\sjawna|sp\.\s?j\.?|s\.\s?j\.", "sp.j."),
        (rf"{_SPOLKA}\skomandytowa|sp\.\s?k\.?", "sp.k."),
        (rf"{_SPOLKA}\scywilna|s\.\s?c\.?", "s.c."),
    )
)


def fold(text: str) -> str:
    """ASCII letters: diacritics removed (`Łódź` -> `Lodz`), case kept."""
    out = []
    for char in text:
        lower = char.lower()
        if lower in _FOLD_EXTRA:
            replacement = _FOLD_EXTRA[lower]
            out.append(replacement.upper() if char != lower else replacement)
            continue
        decomposed = unicodedata.normalize("NFKD", char)
        out.append("".join(c for c in decomposed if not unicodedata.combining(c)))
    return "".join(out)


@functools.lru_cache(maxsize=1024)
def _normal_char(char: str, folded: bool) -> str:
    if char in _DASHES:
        return "-"
    if char in _INVISIBLE:
        return ""
    if char in _REPLACEMENTS:
        return _REPLACEMENTS[char]
    if char.isspace():
        return "\n" if char in "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029" else " "
    text = unicodedata.normalize("NFKC", char).casefold()
    return fold(text) if folded else text


@dataclasses.dataclass(frozen=True, slots=True)
class Normalized:
    """Normalised text and, per character, the index of its original character."""

    text: str
    origin: tuple[int, ...]

    def span(self, start: int, end: int) -> tuple[int, int]:
        """The original span of the normalised span `[start, end)` (`end > start`)."""
        return self.origin[start], self.origin[end - 1] + 1


def _rewrite(
    text: str, origin: list[int], pattern: re.Pattern[str], replace: Callable[[str], str]
) -> tuple[str, list[int]]:
    parts: list[str] = []
    new_origin: list[int] = []
    position = 0
    for match in pattern.finditer(text):
        parts.append(text[position : match.start()])
        new_origin.extend(origin[position : match.start()])
        replacement = replace(match.group())
        if replacement:
            first, last = origin[match.start()], origin[match.end() - 1]
            parts.append(replacement)
            new_origin.extend([first] * (len(replacement) - 1) + [last])
        position = match.end()
    parts.append(text[position:])
    new_origin.extend(origin[position:])
    return "".join(parts), new_origin


# A single separator is already normalised by _normal_char.
_WHITESPACE_RUN: Final = re.compile(r"\s{2,}")


def _constant(value: str, _: str) -> str:
    return value


def normalize(text: str, *, folded: bool = False) -> Normalized:
    """The comparable form of `text` (see the module documentation)."""
    chars: list[str] = []
    origin: list[int] = []
    for index, char in enumerate(text):
        for out in _normal_char(char, folded):
            chars.append(out)
            origin.append(index)
    joined = "".join(chars)
    joined, origin = _rewrite(
        joined, origin, _WHITESPACE_RUN, lambda run: "\n" if "\n" in run else " "
    )
    for pattern, canonical in _LEGAL_FORMS:
        joined, origin = _rewrite(joined, origin, pattern, functools.partial(_constant, canonical))
    # Trim, keeping the map aligned.
    start = len(joined) - len(joined.lstrip())
    end = len(joined.rstrip())
    return Normalized(joined[start:end], tuple(origin[start:end]))


def normal(text: str, *, folded: bool = False) -> str:
    """`normalize(text).text`: the normalised form of a value."""
    return normalize(text, folded=folded).text


# ------------------------------------------------------------------------- patterns

# Between two characters of a text value: any whitespace, or a hyphen that broke a word
# at a line end. So `polisa roczna`, `polisa\nroczna` and `poli-\nsa roczna` all match.
_TEXT_JOIN: Final = r"(?:\s|-\n)*"
# What may stand around a number without making it part of a longer one.
_NUMBER_START: Final = r"(?<![\d,.])"
_NUMBER_END: Final = r"(?!\d|[,.]\d)"


def text_pattern(value: str, *, folded: bool = False, boundary: str = r"\w") -> str | None:
    """Regex of a text value: whitespace-insensitive, a whole word sequence (no letter or
    digit, or other `boundary` characters, directly before or after it). None when the
    value has nothing but whitespace."""
    norm = normal(value, folded=folded)
    chars = [re.escape(char) for char in norm if not char.isspace()]
    if not chars:
        return None
    body = _TEXT_JOIN.join(chars)
    start = rf"(?<!{boundary})" if re.match(boundary, norm[0]) else ""
    end = rf"(?!{boundary})" if re.match(boundary, norm[-1]) else ""
    return start + body + end


# OCR: the words of a text value in order, each whole, with at most this many characters
# between two of them (a table cell read into the middle of a wrapped name, a mark
# Tesseract misread). A word of up to `OCR_TIGHT_WORD` characters (`z`, `i`, `A4`) would
# be found by chance in that much noise, so it must follow its predecessor directly,
# with nothing but punctuation and whitespace between them.
OCR_WORD_GAP: Final = 60
OCR_TIGHT_WORD: Final = 2
_WORD: Final = re.compile(r"\w+")
_WORD_CHAR: Final = re.compile(r"\w")


def ocr_words(value: str, *, folded: bool = True) -> tuple[str, ...]:
    """The words (letters and digits) of a value, normalised, punctuation dropped."""
    return tuple(_WORD.findall(normal(value, folded=folded)))


@functools.lru_cache(maxsize=4096)
def _whole_word(word: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(word)}(?!\w)")


type _Occurrences = list[tuple[int, int]]


def word_occurrences(word: str, text: str) -> _Occurrences:
    """`(start, end)` of every whole occurrence of `word` in `text`, in order."""
    return [match.span() for match in _whole_word(word).finditer(text)]


def word_index(text: str) -> dict[str, _Occurrences]:
    """Index the whole words of normalised text for repeated OCR searches."""
    words: dict[str, _Occurrences] = {}
    for match in _WORD.finditer(text):
        words.setdefault(match.group(), []).append(match.span())
    return words


def _near(occurrences: _Occurrences, windows: list[tuple[int, int]]) -> _Occurrences:
    """The occurrences that start in one of `windows` (sorted, merged)."""
    starts = [start for start, _ in occurrences]
    kept: _Occurrences = []
    for low, high in windows:
        index = bisect.bisect_left(starts, low)
        while index < len(occurrences) and occurrences[index][0] < high:
            kept.append(occurrences[index])
            index += 1
    return kept


def words_in_order_spans(
    words: tuple[str, ...],
    text: str,
    *,
    gap: int = OCR_WORD_GAP,
    occurrences: Callable[[str], _Occurrences] | None = None,
) -> tuple[tuple[int, int], ...]:
    """Spans of `text` (normalised) where `words` occur in order, each a whole word, at
    most `gap` characters apart (a short word: directly after its predecessor, see
    `OCR_TIGHT_WORD`); non-overlapping, left to right. `occurrences` (default
    `word_occurrences` on `text`) may cache the occurrences of a word across values.

    A linear scan instead of one regular expression: a regex with a bounded gap between
    many words backtracks exponentially on noisy OCR text full of one-letter tokens. Per
    word, every whole occurrence is linked to the predecessor occurrences that end at
    most `gap` characters before it (at most a few dozen: whole words do not overlap);
    an occurrence keeps the latest start of a chain that reaches it, so the span is the
    shortest one ending there. Only the occurrences near one of the rarest word's are
    looked at: a chain through it cannot reach further (a table of 800 rows "Pozycja
    towarowa numer 0001" ... stays linear)."""
    if not words:
        return ()
    find = occurrences or (lambda word: word_occurrences(word, text))
    found = [find(word) for word in words]
    if not all(found):
        return ()
    rare = min(range(len(words)), key=lambda index: len(found[index]))
    before = sum(gap + len(word) for word in words[:rare])
    after = sum(gap + len(word) for word in words[rare + 1 :])
    windows: list[tuple[int, int]] = []
    for start, end in found[rare]:
        low, high = start - before, end + after + 1
        if windows and low <= windows[-1][1]:
            windows[-1] = (windows[-1][0], high)
        else:
            windows.append((low, high))
    found = [_near(occurrence, windows) for occurrence in found]
    # (start of the chain, end of this word's occurrence), ascending by end.
    chains = list(found[0])
    for word, occurrence in zip(words[1:], found[1:], strict=True):
        if not chains:
            return ()
        ends = [end for _, end in chains]
        tight = len(word) <= OCR_TIGHT_WORD
        linked: list[tuple[int, int]] = []
        for start, word_end in occurrence:
            index = bisect.bisect_left(ends, start) - 1
            best: int | None = None
            if tight:
                # Only the nearest predecessor can have no word character before it.
                if (
                    index >= 0
                    and start - ends[index] <= gap
                    and not _WORD_CHAR.search(text, ends[index], start)
                ):
                    best = chains[index][0]
            else:
                while index >= 0 and start - ends[index] <= gap:
                    best = chains[index][0] if best is None else max(best, chains[index][0])
                    index -= 1
            if best is not None:
                linked.append((best, word_end))
        chains = linked
    spans: list[tuple[int, int]] = []
    for start, end in sorted(chains):
        if not spans or start >= spans[-1][1]:
            spans.append((start, end))
    return tuple(spans)


def identifier_pattern(value: str, *, folded: bool = False) -> str | None:
    """An invoice number: like text, but `/` and `-` also end a token, so `12/2026` is
    not found inside `FV/12/2026`."""
    return text_pattern(value, folded=folded, boundary=r"[\w/\-]")


def _digits_with(digits: str, separator: str) -> str:
    return separator.join(digits)


def nip_pattern(value: str) -> str | None:
    """A NIP with or without dashes, spaces or dots between its digits, with or without
    `PL` before it."""
    digits = "".join(char for char in value if char.isdigit())
    if len(digits) != 10:
        return None
    return r"(?<!\d)" + _digits_with(digits, r"[\s\-.]?\s?") + r"(?!\d)"


def nrb_pattern(value: str) -> str | None:
    """A bank account (26 digits) grouped in any way, with or without `PL`."""
    digits = "".join(char for char in value if char.isdigit())
    if len(digits) != 26:
        return None
    return r"(?<!\d)" + _digits_with(digits, r"[\s\-]?") + r"(?!\d)"


def _decimal(value: str) -> Decimal | None:
    try:
        number = Decimal(value)
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _grouped(whole: str, separator: str) -> str:
    head = len(whole) % 3 or 3
    groups = [whole[:head]] + [whole[i : i + 3] for i in range(head, len(whole), 3)]
    return separator.join(groups)


def _amount_parts(value: str, min_places: int) -> tuple[Decimal, str, str] | None:
    number = _decimal(value)
    if number is None:
        return None
    whole, _, fraction = format(abs(number), "f").partition(".")
    return number, whole.lstrip("0") or "0", fraction.ljust(min_places, "0")


def amount_digits(value: str, *, min_places: int = 2) -> int:
    """How many digits an amount is printed with (`1234.5` -> 6, `0.00` -> 3); 0 when
    `value` is not a number."""
    parts = _amount_parts(value, min_places)
    return 0 if parts is None else len(parts[1]) + len(parts[2])


def amount_pattern(
    value: str,
    *,
    ocr: bool = False,
    min_places: int = 2,
    joined: bool | None = None,
    spaced: bool = False,
) -> str | None:
    """An amount (`1234.50`) as printed: `1 234,50`, `1.234,50`, `1234,50`, `1234.50`,
    `1,234.50`, with a minus sign when negative; with `ocr` also with stray spaces around
    the separators. `joined` (default: `ocr`) also accepts the decimal separator lost or
    read as a space (`123450`, `1234 50`), as Tesseract gives it; `spaced` only the
    space (`1234 50`). Such forms of a short amount are common chance matches (`20.26`
    in `2026`, `1.00` in `100 szt`): the grounding accepts the lost separator only for
    long amounts, and the space only near a label or in the value's row. The integer
    part may have a separator only between its groups of three digits."""
    parts = _amount_parts(value, min_places)
    if parts is None:
        return None
    number, whole, fraction = parts
    group = r"(?:[ .',]|\s)?" if not ocr else r"(?:\s?[ .',]\s?|\s)?"
    integer = _grouped(whole, group) if len(whole) > 3 else whole
    if ocr if joined is None else joined:
        decimal_separator = r"(?:\s?[,.]\s?|\s?)"
    elif spaced:
        decimal_separator = r"(?:\s?[,.]\s?|\s)"
    else:
        decimal_separator = r"\s?[,.]\s?"
    sign = r"-\s?" if number < 0 else ""
    return rf"{_NUMBER_START}{sign}{integer}{decimal_separator}{fraction}{_NUMBER_END}"


def quantity_pattern(value: str) -> str | None:
    """A quantity (`50`, `2.5`): its digits with `,` or `.` as decimal separator and any
    number of trailing zeros (`50,00`, `2,50`); thousands grouped or not."""
    number = _decimal(value)
    if number is None or number <= 0:
        return None
    text = format(number.normalize(), "f")
    whole, _, fraction = text.partition(".")
    integer = _grouped(whole, r"(?:[ .']|\s)?") if len(whole) > 3 else whole
    if fraction:
        return rf"{_NUMBER_START}{integer}[,.]{fraction}0*{_NUMBER_END}"
    return rf"{_NUMBER_START}{integer}(?:[,.]0+)?{_NUMBER_END}"


def integer_pattern(value: int) -> str:
    """A whole number on its own (a line position), optionally followed by a dot."""
    return rf"{_NUMBER_START}{value}{_NUMBER_END}"


# Genitive month names as dates are written in Polish ("12 marca 2026"), and Roman
# numerals ("12 III 2026").
MONTHS_GENITIVE: Final = (
    "stycznia",
    "lutego",
    "marca",
    "kwietnia",
    "maja",
    "czerwca",
    "lipca",
    "sierpnia",
    "września",
    "października",
    "listopada",
    "grudnia",
)
ROMAN_MONTHS: Final = ("i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii")


def date_pattern(value: str, *, folded: bool = False) -> str | None:
    """A date (`2026-03-12`) as printed: `12.03.2026`, `12-03-2026`, `12/03/2026`,
    `12.03.26`, `2026-03-12`, `2026.03.12`, `12 marca 2026`, `12 III 2026`; leading zeros
    optional."""
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    d = f"0?{day.day}" if day.day < 10 else str(day.day)
    m = f"0?{day.month}" if day.month < 10 else str(day.month)
    year = f"{day.year:04d}"
    short_year = year[2:]
    sep = r"\s?[.\-/]\s?"
    month_name = MONTHS_GENITIVE[day.month - 1]
    if folded:
        month_name = fold(month_name)
    roman = ROMAN_MONTHS[day.month - 1]
    forms = (
        rf"{d}{sep}{m}{sep}(?:{year}|{short_year})",
        rf"{year}{sep}{m}{sep}{d}",
        rf"{d}\s?(?:{month_name}|{roman}\.?)\s?{year}",
    )
    return r"(?<!\d)(?:" + "|".join(forms) + r")(?!\d)"


# VAT rate codes as printed (`domain.types.invoice.VatRate` values).
def vat_rate_pattern(value: str, *, percent_required: bool = True) -> str | None:
    """A rate: `23` as `23%` / `23 %` (the percent sign optional when not
    `percent_required`), `zw` as `zw`, `zw.`, `zwolnione`, `0 KR` as `0%`."""
    code = value.strip().lower()
    if code == "zw":
        return r"(?<!\w)zw(?:\.|olni\w*)?(?!\w)"
    if code == "0 kr":
        code = "0"
    if not code.isdigit():
        return None
    percent = r"\s?%" if percent_required else r"(?:\s?%)?"
    return rf"{_NUMBER_START}{code}{percent}{_NUMBER_END}"


# FA(3) payment form codes (`PaymentForm`) and the words that print them.
PAYMENT_FORM_WORDS: Final[dict[str, tuple[str, ...]]] = {
    "1": ("gotówka", "gotówką", "gotówkowa", "kasa"),
    "2": ("karta", "kartą", "karta płatnicza"),
    "3": ("bon",),
    "4": ("czek",),
    "5": ("kredyt",),
    "6": ("przelew", "przelewem", "przelew bankowy"),
    "7": ("mobilna", "płatność mobilna", "blik"),
}


def words_pattern(words: tuple[str, ...], *, folded: bool = False) -> str | None:
    """Any of `words` (text patterns), longest first."""
    patterns = [text_pattern(word, folded=folded) for word in sorted(words, key=len, reverse=True)]
    usable = [pattern for pattern in patterns if pattern]
    return "(?:" + "|".join(usable) + ")" if usable else None


def significant_length(value: str) -> int:
    """How many letters and digits a value has: `0.00` -> 3, `szt.` -> 3, `23` -> 2."""
    return sum(1 for char in value if char.isalnum())
