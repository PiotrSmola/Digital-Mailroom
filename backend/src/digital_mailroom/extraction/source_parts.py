"""Parts of one source text read in different ways: a PDF's text layer and its OCR text.

A PDF read partly from its text layer and partly by OCR (a scanned page in a digital
document, a page whose text layer had to be dropped) has one source text holding both.
Grounding (`extraction.grounding`) reads OCR text with OCR tolerance (diacritics, a
lost decimal separator) and a text layer exactly, so the text stage marks every part of
such a text with a line of its own before it: `[page 2: text layer]`, `[page 2: OCR]`
(`join_parts`). In a text read by OCR, a part after a text-layer marker is text layer up
to the next marker; everything else is OCR text (the source text of an image has no
markers at all). Lines that look like markers are removed from the parts first
(`without_markers`), so a document cannot mark its own text.
"""

import re
from collections.abc import Iterable
from typing import Final, Literal

type PartKind = Literal["text layer", "OCR"]
TEXT_LAYER: Final = "text layer"
OCR: Final = "OCR"

_MARKER: Final = re.compile(r"^\[page [0-9]{1,6}: (?:text layer|OCR)\]$", re.MULTILINE)
_MARKER_LINE: Final = re.compile(r"^\[page [0-9]{1,6}: (?:text layer|OCR)\]$\n?", re.MULTILINE)


def marker(page: int, kind: PartKind) -> str:
    """The line that starts a part: `[page 2: OCR]`."""
    return f"[page {page}: {kind}]"


def without_markers(text: str) -> str:
    """`text` without any line that is a marker."""
    return _MARKER_LINE.sub("", text)


def join_parts(parts: Iterable[tuple[int, PartKind, str]]) -> str:
    """`(page, kind, text)` parts (empty ones left out), each after its marker line,
    separated by a blank line. The texts must be free of markers (`without_markers`)."""
    return "\n\n".join(f"{marker(page, kind)}\n{text}" for page, kind, text in parts if text)


def with_ocr_part(text: str | None, ocr_text: str | None, *, page: int = 1) -> str | None:
    """`text` followed by more OCR text (another reading of the pages, e.g. a model's
    transcript), without markers of its own. When `text` is marked, the OCR text comes
    after its own marker (`page`), so it never falls into a text-layer part."""
    extra = without_markers(ocr_text).strip() if ocr_text else ""
    if not extra:
        return text or None
    if not text:
        return extra
    if marker_spans(text):
        return f"{text}\n\n{marker(page, OCR)}\n{extra}"
    return f"{text}\n\n{extra}"


def text_layer_spans(text: str) -> list[tuple[int, int]]:
    """`[start, end)` of `text` of every text-layer part: from the end of its marker line
    to the start of the next marker line (or the end of the text)."""
    markers = list(_MARKER.finditer(text))
    spans: list[tuple[int, int]] = []
    for index, match in enumerate(markers):
        if match.group().endswith(f": {TEXT_LAYER}]"):
            end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
            spans.append((match.end(), end))
    return spans


def marker_spans(text: str) -> list[tuple[int, int]]:
    """`[start, end)` of every marker line (without its line break)."""
    return [match.span() for match in _MARKER.finditer(text)]
