"""Stage `text`: what kind of file this is, and its text (RECEIVED -> TEXT_READY).

The kind follows the content type intake decided from the file's bytes and stored on the
document (`documents.content_type`, see `intake.filetypes`); the bytes are checked again
for consistency, and a file that does not match its stored type is `corrupt_file`:

- `application/pdf` (must start with `%PDF-`) -> the text layer (pdfium). With at least
  `MIN_PDF_TEXT_CHARS` printable characters it is `text`; with fewer it is a scan in a
  PDF: `image`, its first pages rendered and read by OCR (`extraction.ocr`), the source
  text being whatever layer text there is followed by the OCR text;
- `image/jpeg`, `image/png` (with their signatures) -> `image`, the source text read by
  OCR (Tesseract, `pol`).

The source text of an `image` document is always OCR output: grounding
(`extraction.grounding`) reads it with OCR tolerance (diacritics, amounts without their
decimal separator). An image Tesseract cannot read at all (too large, no text found)
gets no source text: its fields stay `uncertain` and a person checks it.
- `message/rfc822` -> `email`: the main headers and the plain-text body (HTML stripped
  when there is no plain part), charsets decoded;
- `application/xml` whose root is a KSeF `Faktura` -> `xml`, no source text: the
  extractor reads the XML itself. Other XML is an unsupported file; malformed XML or XML
  with a DOCTYPE is corrupt.

Any other content type fails at once (`unsupported_file_type`), as does a file that
breaks its own format (`corrupt_file`).

pdfium and OCR run in a child process per file (`pipeline.isolation.run_isolated`):
pdfium is not thread-safe, and a call stuck in native code cannot be cancelled in a
thread, so the child is killed after `PDF_TIMEOUT_SECONDS` / `OCR_TIMEOUT_SECONDS` (or
when the stage timeout cancels the handler) and the next file starts clean; Tesseract,
a program the child starts, dies with it. A PDF pdfium refuses, on opening or on any
page, and an image Pillow cannot decode are `corrupt_file` (not retried); a timeout is
`stage_timeout` and a crashed reader `unexpected_error` (both retried). OCR that still
times out or crashes on the last attempt does not fail the document: it goes on without
OCR text (and so to a person) instead. Text is cleaned (`clean_text`): no
control characters, and a lone surrogate (a broken text layer, undecodable e-mail bytes)
becomes U+FFFD, so the source text is always valid UTF-8.
"""

import asyncio
import email.parser
import email.policy
import html.parser
import re
from collections.abc import Callable
from email.message import EmailMessage
from typing import Final

import pypdfium2

from digital_mailroom.domain.document import ContentKind
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.extraction import ocr
from digital_mailroom.extraction.ksef import parse_fa3
from digital_mailroom.extraction.ksef.variants import INVOICE_ROOT, local_name
from digital_mailroom.messaging.topology import MAX_ATTEMPTS
from digital_mailroom.pipeline.contracts import (
    STAGE_TIMEOUT,
    UNEXPECTED_ERROR,
    Advance,
    DocumentSnapshot,
    DocumentUpdates,
    Fail,
    Retry,
    StageContext,
    StageResult,
)
from digital_mailroom.pipeline.isolation import IsolatedCrash, IsolatedTimeout, run_isolated
from digital_mailroom.pipeline.stages.codes import (
    CORRUPT_FILE,
    FILE_NOT_FOUND,
    UNSUPPORTED_FILE_TYPE,
)

# Content types intake stores (`intake.filetypes`) and the signatures the files start with.
PDF_CONTENT_TYPE: Final = "application/pdf"
JPEG_CONTENT_TYPE: Final = "image/jpeg"
PNG_CONTENT_TYPE: Final = "image/png"
XML_CONTENT_TYPE: Final = "application/xml"
EML_CONTENT_TYPE: Final = "message/rfc822"
PDF_MAGIC: Final = b"%PDF-"
JPEG_MAGIC: Final = b"\xff\xd8\xff"
PNG_MAGIC: Final = b"\x89PNG\r\n\x1a\n"
IMAGE_MAGIC: Final = {JPEG_CONTENT_TYPE: JPEG_MAGIC, PNG_CONTENT_TYPE: PNG_MAGIC}
UTF8_BOM: Final = b"\xef\xbb\xbf"
UTF16_BOMS: Final = (b"\xff\xfe", b"\xfe\xff")
# A PDF with fewer non-whitespace characters than this in its text layer is a scan.
MIN_PDF_TEXT_CHARS: Final = 50
# Text is read from at most this many pages (an invoice has one or two).
MAX_PDF_TEXT_PAGES: Final = 50
# Longest reading one PDF may take (in its child process) before the child is killed;
# well under the text stage timeout, so the handler reports it itself.
PDF_TIMEOUT_SECONDS: Final = 60.0
# Longest OCR of one file (all pages, a few seconds each) before its child is killed;
# with reading a PDF first it may still meet the text stage timeout (120 s), which
# cancels the handler (and kills the child) the same way.
OCR_TIMEOUT_SECONDS: Final = 90.0
# E-mail headers kept in the source text, in this order.
EMAIL_HEADERS: Final = ("From", "To", "Cc", "Date", "Subject")

# Control characters PostgreSQL text cannot hold (NUL) or that carry no text; tab and
# newline stay.
_CONTROL: Final = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# Any code point in the surrogate range is a lone surrogate in a Python string.
_SURROGATE: Final = re.compile("[\ud800-\udfff]")
# pdfium marks a soft hyphen at a line break with U+FFFE.
_PDFIUM_SOFT_HYPHEN: Final = "￾"


class _FileProblem(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def clean_text(text: str) -> str:
    """Line ends as `\\n`, pdfium's soft hyphen (U+FFFE) as `-`, no control characters,
    lone surrogates as U+FFFD (so the text is valid UTF-8)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace(_PDFIUM_SOFT_HYPHEN, "-")
    text = _SURROGATE.sub("�", text)
    return _CONTROL.sub("", text).strip()


# ---------------------------------------------------------------------------- PDF


def pdf_text(data: bytes) -> tuple[str, str]:
    """The text layer of every page (up to `MAX_PDF_TEXT_PAGES`), pages separated by a
    blank line, as `("text", text)`; or `("corrupt", reason)` when pdfium refuses the
    file or one of its pages.

    Runs in a child process (`run_isolated`): it returns its expected failure instead of
    raising one (exceptions with their own constructor do not survive pickling).
    """
    try:
        document = pypdfium2.PdfDocument(data)
    except pypdfium2.PdfiumError as error:
        return "corrupt", f"PDF cannot be opened: {error}"
    pages: list[str] = []
    try:
        for index in range(min(len(document), MAX_PDF_TEXT_PAGES)):
            page = document[index]
            try:
                textpage = page.get_textpage()
                try:
                    pages.append(str(textpage.get_text_range()))
                finally:
                    textpage.close()
            finally:
                page.close()
    except pypdfium2.PdfiumError as error:
        return "corrupt", f"PDF page {len(pages) + 1} cannot be read: {error}"
    finally:
        document.close()
    return "text", "\n\n".join(pages)


def _printable_count(text: str) -> int:
    return sum(1 for char in text if not char.isspace())


# -------------------------------------------------------------------------- e-mail


class _HtmlText(html.parser.HTMLParser):
    _SKIP: Final = frozenset({"script", "style", "head"})
    _BREAKS: Final = frozenset({"br", "p", "div", "tr", "li", "h1", "h2", "h3", "table"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skipping += 1
        elif tag in self._BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self._skipping:
            self._skipping -= 1
        elif tag in self._BREAKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    parser = _HtmlText()
    parser.feed(markup)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    return "\n".join(line for line in lines if line)


def _body_text(message: EmailMessage) -> str:
    body = message.get_body(preferencelist=("plain", "html"))
    if body is None:
        return ""
    try:
        content = body.get_content()
    except (LookupError, UnicodeError):  # an unknown or lying charset
        payload = body.get_payload(decode=True)
        content = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else ""
    if not isinstance(content, str):
        return ""
    return html_to_text(content) if body.get_content_type() == "text/html" else content


def email_text(data: bytes) -> str:
    """The main headers, a blank line, then the body text."""
    try:
        message = email.parser.BytesParser(policy=email.policy.default).parsebytes(data)
        headers = [
            f"{name}: {value}" for name in EMAIL_HEADERS if (value := message.get(name)) is not None
        ]
        body = _body_text(message)
    except (LookupError, UnicodeError, ValueError) as error:
        raise _FileProblem(CORRUPT_FILE, f"e-mail cannot be read: {error}") from None
    return "\n".join(headers) + "\n\n" + body


# ----------------------------------------------------------------------------- XML


def _looks_like_xml(data: bytes) -> bool:
    if data.startswith(UTF16_BOMS):
        return True
    return data.removeprefix(UTF8_BOM).lstrip().startswith(b"<")


def _check_ksef_xml(data: bytes) -> None:
    root, problems = parse_fa3(data)
    if root is None:
        reason = problems[0] if problems else "not well-formed"
        raise _FileProblem(CORRUPT_FILE, f"XML cannot be read: {reason}")
    if local_name(root) != INVOICE_ROOT:
        raise _FileProblem(
            UNSUPPORTED_FILE_TYPE, f"XML with root <{local_name(root)}> is not a KSeF invoice"
        )


# --------------------------------------------------------------------------- stage


def media_type(content_type: str) -> str:
    """`content_type` without parameters, in lower case."""
    return content_type.split(";", 1)[0].strip().lower()


def read_content(data: bytes, content_type: str) -> tuple[ContentKind, str | None]:
    """The content kind and the source text (None when there is none) of a file that is
    not a PDF, stored as `content_type`.

    Blocking (lxml, e-mail parsing): call it in a worker thread. Raises `_FileProblem`.
    """
    stored = media_type(content_type)
    if stored in IMAGE_MAGIC:
        if not data.startswith(IMAGE_MAGIC[stored]):
            raise _FileProblem(CORRUPT_FILE, f"stored as {stored} but the bytes are not one")
        return ContentKind.IMAGE, None
    if stored == EML_CONTENT_TYPE:
        return ContentKind.EMAIL, clean_text(email_text(data)) or None
    if stored == XML_CONTENT_TYPE:
        if not _looks_like_xml(data):
            raise _FileProblem(CORRUPT_FILE, f"stored as {stored} but the bytes are not XML")
        _check_ksef_xml(data)
        return ContentKind.XML, None
    raise _FileProblem(
        UNSUPPORTED_FILE_TYPE,
        f"unsupported file type ({content_type or 'unknown content type'}): "
        "expected PDF, JPEG, PNG, .eml or KSeF XML",
    )


def _text_ready(kind: ContentKind, text: str | None) -> Advance:
    return Advance(
        DocumentStatus.TEXT_READY,
        updates=DocumentUpdates(content_kind=kind, source_text=text),
    )


class TextStage:
    def __init__(
        self, *, pdf_timeout: float = PDF_TIMEOUT_SECONDS, ocr_timeout: float = OCR_TIMEOUT_SECONDS
    ) -> None:
        self._pdf_timeout = pdf_timeout
        self._ocr_timeout = ocr_timeout

    async def __call__(self, ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        path = document.file_path(ctx.data_dir)
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError:
            return Retry(FILE_NOT_FOUND, f"stored file not found: {document.stored_path}")
        if media_type(document.content_type) == PDF_CONTENT_TYPE:
            return await self._pdf(ctx, data)
        try:
            kind, text = await asyncio.to_thread(read_content, data, document.content_type)
        except _FileProblem as problem:
            return Fail(problem.code, str(problem))
        if kind is ContentKind.IMAGE:
            return await self._ocr(ctx, ocr.ocr_image, data, layer_text=None)
        return _text_ready(kind, text)

    async def _pdf(self, ctx: StageContext, data: bytes) -> StageResult:
        if not data.startswith(PDF_MAGIC):
            return Fail(CORRUPT_FILE, "stored as application/pdf but does not start with %PDF-")
        try:
            outcome, value = await run_isolated(pdf_text, data, time_limit=self._pdf_timeout)
        except IsolatedTimeout:
            return Retry(STAGE_TIMEOUT, f"reading the PDF took longer than {self._pdf_timeout:g} s")
        except IsolatedCrash as error:
            return Retry(UNEXPECTED_ERROR, clean_text(f"the PDF reader failed: {error}"))
        if outcome != "text":
            return Fail(CORRUPT_FILE, clean_text(value))
        text = clean_text(value)
        if _printable_count(text) >= MIN_PDF_TEXT_CHARS:
            return _text_ready(ContentKind.TEXT, text or None)
        # A scan in a PDF: its pages are read by OCR.
        return await self._ocr(ctx, ocr.ocr_pdf_pages, data, layer_text=text or None)

    async def _ocr(
        self,
        ctx: StageContext,
        reader: Callable[[bytes], ocr.OcrOutcome],
        data: bytes,
        *,
        layer_text: str | None,
    ) -> StageResult:
        """`image` with the OCR text after the layer text (if any). A timeout or a
        crash is retried; on the last attempt the document goes on without OCR text."""
        last_attempt = ctx.attempt >= MAX_ATTEMPTS
        value: object = None
        try:
            outcome, value = await run_isolated(reader, data, time_limit=self._ocr_timeout)
        except IsolatedTimeout:
            if not last_attempt:
                return Retry(STAGE_TIMEOUT, f"OCR took longer than {self._ocr_timeout:g} s")
        except IsolatedCrash as error:
            if not last_attempt:
                return Retry(UNEXPECTED_ERROR, clean_text(f"OCR failed: {error}"))
        else:
            if outcome == "corrupt":
                return Fail(CORRUPT_FILE, clean_text(str(value)))
            if outcome == "timeout" and not last_attempt:
                return Retry(STAGE_TIMEOUT, clean_text(f"OCR: {value}"))
        # `ok`, `unreadable` (too large or small to read), or a last attempt that failed.
        ocr_text = clean_text(value.text) if isinstance(value, ocr.OcrResult) else ""
        parts = [part for part in (layer_text, ocr_text) if part]
        return _text_ready(ContentKind.IMAGE, "\n\n".join(parts) or None)
