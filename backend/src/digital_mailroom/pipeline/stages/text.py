"""Stage `text`: what kind of file this is, and its text (RECEIVED -> TEXT_READY).

The kind comes from the bytes, not from the name a sender gave the file:

- `%PDF-` -> the text layer (pypdfium2). With at least `MIN_PDF_TEXT_CHARS` printable
  characters it is `text`; with fewer it is a scan in a PDF: `image` (its pages are
  rendered and read by OCR in stage 3), keeping whatever text there is;
- JPEG / PNG signatures -> `image`, no text before OCR (stage 3);
- an `.eml` file (by extension or `message/rfc822`) -> `email`: the main headers and the
  plain-text body (HTML stripped when there is no plain part), charsets decoded;
- XML whose root is a KSeF `Faktura` -> `xml`, no source text: the extractor reads the XML
  itself. Other XML is an unsupported file; malformed XML or XML with a DOCTYPE is corrupt.

Anything else fails at once (`unsupported_file_type`), as does a file that breaks its own
format (`corrupt_file`).
"""

import asyncio
import email.parser
import email.policy
import html.parser
import re
import threading
from email.message import EmailMessage
from pathlib import PurePosixPath
from typing import Final

import pypdfium2

from digital_mailroom.domain.document import ContentKind
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.extraction.ksef import parse_fa3
from digital_mailroom.extraction.ksef.variants import INVOICE_ROOT, local_name
from digital_mailroom.pipeline.contracts import (
    Advance,
    DocumentSnapshot,
    DocumentUpdates,
    Fail,
    Retry,
    StageContext,
    StageResult,
)
from digital_mailroom.pipeline.stages.codes import (
    CORRUPT_FILE,
    FILE_NOT_FOUND,
    UNSUPPORTED_FILE_TYPE,
)

PDF_MAGIC: Final = b"%PDF-"
# PDF readers accept the header anywhere in the first kilobyte.
PDF_MAGIC_WINDOW: Final = 1024
JPEG_MAGIC: Final = b"\xff\xd8\xff"
PNG_MAGIC: Final = b"\x89PNG\r\n\x1a\n"
UTF8_BOM: Final = b"\xef\xbb\xbf"
UTF16_BOMS: Final = (b"\xff\xfe", b"\xfe\xff")
EML_EXTENSION: Final = ".eml"
EML_CONTENT_TYPE: Final = "message/rfc822"
# A PDF with fewer non-whitespace characters than this in its text layer is a scan.
MIN_PDF_TEXT_CHARS: Final = 50
# Text is read from at most this many pages (an invoice has one or two).
MAX_PDF_TEXT_PAGES: Final = 50
# E-mail headers kept in the source text, in this order.
EMAIL_HEADERS: Final = ("From", "To", "Cc", "Date", "Subject")

# pdfium is not thread-safe: one call at a time per process (worker-io runs handlers
# concurrently, each in a thread).
_PDFIUM_LOCK: Final = threading.Lock()
# Control characters PostgreSQL text cannot hold (NUL) or that carry no text; tab and
# newline stay.
_CONTROL: Final = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class _FileProblem(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def clean_text(text: str) -> str:
    """Line ends as `\\n`, pdfium's soft hyphen (U+FFFE) as `-`, no control characters."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("￾", "-")
    return _CONTROL.sub("", text).strip()


# ---------------------------------------------------------------------------- PDF


def pdf_text(data: bytes) -> str:
    """The text layer of every page (up to `MAX_PDF_TEXT_PAGES`), pages separated by a
    blank line. Raises `_FileProblem(corrupt_file)` for a PDF pdfium cannot open."""
    with _PDFIUM_LOCK:
        try:
            document = pypdfium2.PdfDocument(data)
        except pypdfium2.PdfiumError as error:
            raise _FileProblem(CORRUPT_FILE, f"PDF cannot be opened: {error}") from None
        try:
            pages: list[str] = []
            for index in range(min(len(document), MAX_PDF_TEXT_PAGES)):
                page = document[index]
                textpage = page.get_textpage()
                try:
                    pages.append(str(textpage.get_text_range()))
                finally:
                    textpage.close()
                    page.close()
            return "\n\n".join(pages)
        finally:
            document.close()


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


def _is_email(document: DocumentSnapshot) -> bool:
    suffix = PurePosixPath(document.stored_path).suffix.lower()
    original = PurePosixPath(document.original_filename).suffix.lower()
    content_type = document.content_type.split(";", 1)[0].strip().lower()
    return EML_EXTENSION in (suffix, original) or content_type == EML_CONTENT_TYPE


def read_content(data: bytes, document: DocumentSnapshot) -> tuple[ContentKind, str | None]:
    """The content kind and the source text (None when there is none) of a file.

    Blocking (pdfium, lxml): call it in a worker thread. Raises `_FileProblem`.
    """
    if PDF_MAGIC in data[:PDF_MAGIC_WINDOW]:
        text = clean_text(pdf_text(data))
        kind = (
            ContentKind.TEXT if _printable_count(text) >= MIN_PDF_TEXT_CHARS else ContentKind.IMAGE
        )
        return kind, text or None
    if data.startswith((JPEG_MAGIC, PNG_MAGIC)):
        return ContentKind.IMAGE, None
    if _is_email(document):
        return ContentKind.EMAIL, clean_text(email_text(data)) or None
    if _looks_like_xml(data):
        _check_ksef_xml(data)
        return ContentKind.XML, None
    raise _FileProblem(
        UNSUPPORTED_FILE_TYPE,
        f"unsupported file type ({document.content_type or 'unknown content type'}): "
        "expected PDF, JPEG, PNG, .eml or KSeF XML",
    )


class TextStage:
    async def __call__(self, ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        path = document.file_path(ctx.data_dir)
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError:
            return Retry(FILE_NOT_FOUND, f"stored file not found: {document.stored_path}")
        try:
            kind, text = await asyncio.to_thread(read_content, data, document)
        except _FileProblem as problem:
            return Fail(problem.code, str(problem))
        return Advance(
            DocumentStatus.TEXT_READY,
            updates=DocumentUpdates(content_kind=kind, source_text=text),
        )
