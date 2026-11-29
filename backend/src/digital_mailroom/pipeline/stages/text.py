"""Stage `text`: what kind of file this is, and its text (RECEIVED -> TEXT_READY).

The kind follows the content type intake decided from the file's bytes and stored on the
document (`documents.content_type`, see `intake.filetypes`); the bytes are checked again
for consistency, and a file that does not match its stored type is `corrupt_file`:

- `application/pdf` (must start with `%PDF-`) -> the text layer (pdfium). With at least
  `MIN_PDF_TEXT_CHARS` printable characters it is `text`; with fewer it is a scan in a
  PDF: `image` (its pages are rendered and read by OCR in stage 3), keeping whatever text
  there is;
- `image/jpeg`, `image/png` (with their signatures) -> `image`, no text before OCR
  (stage 3);
- `message/rfc822` -> `email`: the main headers and the plain-text body (HTML stripped
  when there is no plain part), charsets decoded;
- `application/xml` whose root is a KSeF `Faktura` -> `xml`, no source text: the
  extractor reads the XML itself. Other XML is an unsupported file; malformed XML or XML
  with a DOCTYPE is corrupt.

Any other content type fails at once (`unsupported_file_type`), as does a file that
breaks its own format (`corrupt_file`).

pdfium runs in a child process per file (`pipeline.isolation.run_isolated`): it is not
thread-safe, and a call stuck in native code cannot be cancelled in a thread, so the
child is killed after `PDF_TIMEOUT_SECONDS` (or when the stage timeout cancels the
handler) and the next file starts clean. A PDF pdfium refuses, on opening or on any page,
is `corrupt_file` (not retried); a timeout is `stage_timeout` and a crashed reader
`unexpected_error` (both retried, then FAILED). Text is cleaned (`clean_text`): no
control characters, and a lone surrogate (a broken text layer, undecodable e-mail bytes)
becomes U+FFFD, so the source text is always valid UTF-8.
"""

import asyncio
import dataclasses
import email.parser
import email.policy
import html.parser
import re
from email.message import EmailMessage
from typing import Final, Literal

import pypdfium2

from digital_mailroom.domain.document import ContentKind
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.extraction.ksef import parse_fa3
from digital_mailroom.extraction.ksef.variants import INVOICE_ROOT, local_name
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


@dataclasses.dataclass(frozen=True, slots=True)
class PdfText:
    text: str
    page_count: int


def pdf_text(data: bytes) -> tuple[Literal["text"], PdfText] | tuple[Literal["corrupt"], str]:
    """The text layer of every page (up to `MAX_PDF_TEXT_PAGES`), pages separated by a
    blank line, and the total page count; or `("corrupt", reason)` when pdfium
    refuses the file or one of its pages.

    Runs in a child process (`run_isolated`): it returns its expected failure instead of
    raising one (exceptions with their own constructor do not survive pickling).
    """
    try:
        document = pypdfium2.PdfDocument(data)
    except pypdfium2.PdfiumError as error:
        return "corrupt", f"PDF cannot be opened: {error}"
    pages: list[str] = []
    try:
        page_count = len(document)
        for index in range(min(page_count, MAX_PDF_TEXT_PAGES)):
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
    return "text", PdfText(text="\n\n".join(pages), page_count=page_count)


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


def _text_ready(kind: ContentKind, text: str | None, *, page_count: int | None = None) -> Advance:
    return Advance(
        DocumentStatus.TEXT_READY,
        updates=DocumentUpdates(content_kind=kind, source_text=text, page_count=page_count),
    )


class TextStage:
    def __init__(self, *, pdf_timeout: float = PDF_TIMEOUT_SECONDS) -> None:
        self._pdf_timeout = pdf_timeout

    async def __call__(self, ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        path = document.file_path(ctx.data_dir)
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError:
            return Retry(FILE_NOT_FOUND, f"stored file not found: {document.stored_path}")
        if media_type(document.content_type) == PDF_CONTENT_TYPE:
            return await self._pdf(data)
        try:
            kind, text = await asyncio.to_thread(read_content, data, document.content_type)
        except _FileProblem as problem:
            return Fail(problem.code, str(problem))
        return _text_ready(kind, text, page_count=1 if kind is ContentKind.IMAGE else None)

    async def _pdf(self, data: bytes) -> StageResult:
        if not data.startswith(PDF_MAGIC):
            return Fail(CORRUPT_FILE, "stored as application/pdf but does not start with %PDF-")
        try:
            read = await run_isolated(pdf_text, data, time_limit=self._pdf_timeout)
        except IsolatedTimeout:
            return Retry(STAGE_TIMEOUT, f"reading the PDF took longer than {self._pdf_timeout:g} s")
        except IsolatedCrash as error:
            return Retry(UNEXPECTED_ERROR, clean_text(f"the PDF reader failed: {error}"))
        if read[0] == "corrupt":
            return Fail(CORRUPT_FILE, clean_text(read[1]))
        pdf = read[1]
        text = clean_text(pdf.text)
        enough = _printable_count(text) >= MIN_PDF_TEXT_CHARS
        return _text_ready(
            ContentKind.TEXT if enough else ContentKind.IMAGE,
            text or None,
            page_count=pdf.page_count,
        )
