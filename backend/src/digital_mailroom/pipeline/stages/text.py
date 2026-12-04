"""Stage `text`: what kind of file this is, and its text (RECEIVED -> TEXT_READY).

The kind follows the content type intake decided from the file's bytes and stored on the
document (`documents.content_type`, see `intake.filetypes`); the bytes are checked again
for consistency, and a file that does not match its stored type is `corrupt_file`:

- `application/pdf` (must start with `%PDF-`) -> the visible text layer, page by page
  (`extraction.pdf_layer`, pdfium): characters a reader cannot see or read (invisible,
  white, transparent, too small or squashed, clipped, covered, outside the page) are
  dropped, and a page is flagged for OCR when it is a scan with little visible text or
  mostly invisible text (a searchable scan), or when visible text lies over other text
  (its text layer is then dropped altogether). With no page flagged and at least
  `MIN_PDF_TEXT_CHARS` printable characters the PDF is `text`, its source text the
  visible layer text. Otherwise it is `image`: OCR (`extraction.ocr`) reads the flagged
  pages, or with too little text and none flagged the first pages (at most
  `OCR_MAX_PDF_PAGES` either way), and the source text is, page by page, the page's
  visible layer text followed by its OCR text (`pdf_source_text`). When it holds any
  layer text, every part comes after a marker line (`[page 1: text layer]`,
  `[page 2: OCR]`, `extraction.source_parts`), also when OCR gave nothing;
- `image/jpeg`, `image/png` (with their signatures) -> `image`, the source text read by
  OCR (Tesseract, `OCR_LANGUAGE`, `pol` by default).

Grounding (`extraction.grounding`) reads the OCR text of an `image` document with OCR
tolerance (diacritics, amounts without their decimal separator), and the marked
text-layer parts of a PDF exactly, as it reads a `text` PDF. An image Tesseract cannot
read at all (too large, no text found) gets no source text: its fields stay `uncertain`
and a person checks it.
- `message/rfc822` -> `email`: the main headers and the plain-text body (HTML stripped
  when there is no plain part), charsets decoded;
- `application/xml` whose root is a KSeF `Faktura` -> `xml`, no source text: the
  extractor reads the XML itself. Other XML is an unsupported file; malformed XML or XML
  with a DOCTYPE is corrupt.

Any other content type fails at once (`unsupported_file_type`), as does a file that
breaks its own format (`corrupt_file`).

pdfium and OCR run in a child process per file (`pipeline.isolation.run_isolated`):
pdfium is not thread-safe, and a call stuck in native code cannot be cancelled in a
thread, so the child is killed after `PDF_TIMEOUT_SECONDS` / `OCR_TIMEOUT_SECONDS`, or
when the file's share of the stage timeout is used up (see `TextStage`), and the next
file starts clean; Tesseract, a program the child starts, dies with it. At most
`OCR_CONCURRENCY` OCR jobs run at once per worker process (one CPU core each). A PDF
pdfium refuses, on opening or on any page, and an image Pillow cannot decode are
`corrupt_file` (not retried); a timeout is `stage_timeout` and a crashed reader
`unexpected_error` (both retried). OCR that still times out or crashes on the last
attempt does not fail the document: it goes on without OCR text (and so to a person)
instead. Text is cleaned (`clean_text`): no
control characters, and a lone surrogate (a broken text layer, undecodable e-mail bytes)
becomes U+FFFD, so the source text is always valid UTF-8.
"""

import asyncio
import email.parser
import email.policy
import html.parser
import os
import re
from collections.abc import Callable, Sequence
from email.message import EmailMessage
from typing import Any, Final

from digital_mailroom.config import Settings
from digital_mailroom.domain.document import ContentKind
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.extraction import ocr, source_parts
from digital_mailroom.extraction.ksef import parse_fa3
from digital_mailroom.extraction.ksef.variants import INVOICE_ROOT, local_name
from digital_mailroom.extraction.pdf_layer import PdfLayer
from digital_mailroom.extraction.pdf_layer import pdf_text as pdf_text  # re-exported
from digital_mailroom.extraction.pdf_layer import read_pdf as read_pdf  # re-exported
from digital_mailroom.log import get_logger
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
    StageInterrupted,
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
# A PDF with fewer visible non-whitespace characters than this, and no page
# `extraction.pdf_layer` flagged, is still read by OCR (its first OCR_MAX_PDF_PAGES pages).
MIN_PDF_TEXT_CHARS: Final = 50
# Longest reading one PDF may take (in its child process) before the child is killed,
# within the stage's time budget.
PDF_TIMEOUT_SECONDS: Final = 60.0
# The handler's own time budget ends this long before the stage timeout (at most this
# share of it), so it reports a slow reader itself before the runner cancels it.
STAGE_MARGIN_SECONDS: Final = 5.0
STAGE_MARGIN_SHARE: Final = 0.1
# An OCR child gets this much less time than its time limit (at most this share of it),
# so it reports running out of time itself, with the pages read so far, before it is
# killed.
OCR_CHILD_MARGIN_SECONDS: Final = 3.0
OCR_CHILD_MARGIN_SHARE: Final = 0.1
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


def email_header_values(data: bytes) -> dict[str, str | None]:
    """Read the original From address and Subject, with None for an ambiguous subject."""
    message = email.parser.BytesParser(policy=email.policy.default).parsebytes(
        data, headersonly=True
    )
    values: dict[str, str | None] = {}
    if len(senders := message.get_all("From", [])) == 1:
        addresses = senders[0].addresses
        if len(addresses) == 1:
            values["sender"] = addresses[0].addr_spec
    if subjects := message.get_all("Subject", []):
        values["subject"] = str(subjects[0]) if len(subjects) == 1 else None
    return values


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


def _default(name: str) -> Any:
    """The default of a `config.Settings` field, for a stage built without settings."""
    return Settings.model_fields[name].default


def stage_budget(stage_timeout: float) -> float:
    """Seconds the handler gives itself: the stage timeout less a margin."""
    return stage_timeout - min(STAGE_MARGIN_SECONDS, stage_timeout * STAGE_MARGIN_SHARE)


logger = get_logger(__name__)


class TextStage:
    """The text stage handler; one per worker process (`build_handlers`).

    Time: everything one file needs (the PDF reading, the wait for an OCR slot, OCR of
    its pages) shares one deadline, `stage_budget(stage_timeout)` after the handler
    starts, so a slow file ends with the handler's own answer (retried, or on the last
    attempt without the OCR text it lacks) rather than with the runner cancelling it.
    Within it the PDF reading may take `pdf_timeout` and OCR `ocr_timeout` seconds.
    OCR that read only some of its pages before the deadline is retried, and accepted
    as it is on the last attempt (the missing pages' values stay `uncertain`).

    `ocr_slots`: OCR runs at once in this process (one CPU core each, `OCR_CONCURRENCY`);
    `ocr_max_pdf_pages` (at most this many pages of one PDF are read by OCR) and
    `ocr_language`: see `config.Settings`. When the worker stops (`begin_shutdown`), a
    file still waiting for a slot gives up (`StageInterrupted`: the runner hands its
    message back to the queue at once); the files being read finish.
    """

    def __init__(
        self,
        *,
        stage_timeout: float = _default("stage_timeout_text"),
        pdf_timeout: float = PDF_TIMEOUT_SECONDS,
        ocr_timeout: float = _default("ocr_timeout_seconds"),
        ocr_max_pdf_pages: int = _default("ocr_max_pdf_pages"),
        ocr_language: str = _default("ocr_language"),
        ocr_slots: int | None = None,
    ) -> None:
        self._budget = stage_budget(stage_timeout)
        self._pdf_timeout = pdf_timeout
        self._ocr_timeout = ocr_timeout
        self._ocr_max_pdf_pages = ocr_max_pdf_pages
        self._ocr_language = ocr_language
        self.ocr_slots = ocr_slots or os.process_cpu_count() or 1
        self._ocr_semaphore = asyncio.Semaphore(self.ocr_slots)
        self._stopping = asyncio.Event()

    @classmethod
    def from_settings(cls, settings: Settings) -> "TextStage":
        return cls(
            stage_timeout=settings.stage_timeout_text,
            ocr_timeout=settings.ocr_timeout_seconds,
            ocr_max_pdf_pages=settings.ocr_max_pdf_pages,
            ocr_language=settings.ocr_language,
            ocr_slots=settings.ocr_slots,
        )

    def begin_shutdown(self) -> None:
        """The worker is stopping: files waiting for an OCR slot give up."""
        self._stopping.set()

    async def __call__(self, ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        deadline = asyncio.get_running_loop().time() + self._budget
        path = document.file_path(ctx.data_dir)
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError:
            return Retry(FILE_NOT_FOUND, f"stored file not found: {document.stored_path}")
        if media_type(document.content_type) == PDF_CONTENT_TYPE:
            return await self._pdf(ctx, data, deadline)
        try:
            kind, text = await asyncio.to_thread(read_content, data, document.content_type)
        except _FileProblem as problem:
            return Fail(problem.code, str(problem))
        if kind is not ContentKind.IMAGE:
            return _text_ready(kind, text)
        read = await self._read_by_ocr(ctx, ocr.ocr_image, (data, self._ocr_language), deadline)
        if isinstance(read, Retry | Fail):
            return read
        return _text_ready(ContentKind.IMAGE, _ocr_text(read) or None, page_count=1)

    async def _pdf(self, ctx: StageContext, data: bytes, deadline: float) -> StageResult:
        if not data.startswith(PDF_MAGIC):
            return Fail(CORRUPT_FILE, "stored as application/pdf but does not start with %PDF-")
        limit = min(self._pdf_timeout, _left(deadline))
        try:
            if limit <= 0:
                raise IsolatedTimeout
            result = await run_isolated(read_pdf, data, time_limit=limit)
        except IsolatedTimeout:
            return Retry(STAGE_TIMEOUT, f"reading the PDF took longer than {limit:.3g} s")
        except IsolatedCrash as error:
            return Retry(UNEXPECTED_ERROR, clean_text(f"the PDF reader failed: {error}"))
        if result[0] == "corrupt":
            return Fail(CORRUPT_FILE, clean_text(result[1]))
        outcome, layer = result
        if outcome == "pages":
            return await self._pdf_pages(ctx, data, layer, deadline)
        text = clean_text(layer.text)
        if _printable_count(text) >= MIN_PDF_TEXT_CHARS:
            return _text_ready(ContentKind.TEXT, text or None, page_count=layer.page_count)
        # Hardly any visible text and no page flagged: read the first pages by OCR.
        read = await self._read_by_ocr(
            ctx,
            ocr.ocr_pdf_pages,
            (data, self._ocr_max_pdf_pages, self._ocr_language),
            deadline,
        )
        if isinstance(read, Retry | Fail):
            return read
        return _text_ready(
            ContentKind.IMAGE, pdf_source_text(layer, read), page_count=layer.page_count
        )

    async def _pdf_pages(
        self, ctx: StageContext, data: bytes, layer: PdfLayer, deadline: float
    ) -> StageResult:
        """Some pages need OCR (`extraction.pdf_layer`): every page's visible text, and
        after it the OCR text of the flagged pages (the first `ocr_max_pdf_pages`), see
        `pdf_source_text`."""
        flagged = layer.ocr_pages
        pages = flagged[: self._ocr_max_pdf_pages]
        logger.info(
            "pdf_pages_flagged",
            pages=layer.page_count,
            flagged=len(flagged),
            read=len(pages),
            hidden_characters=layer.hidden,
            reasons=sorted({page.reason for page in layer.pages if page.ocr and page.reason}),
        )
        read = await self._read_by_ocr(
            ctx, ocr.ocr_pdf_pages, (data, pages, self._ocr_language), deadline
        )
        if isinstance(read, Retry | Fail):
            return read
        first_read = pages[0] + 1 if pages else 1
        return _text_ready(
            ContentKind.IMAGE,
            pdf_source_text(layer, read, first_read=first_read),
            page_count=layer.page_count,
        )

    async def _read_by_ocr(
        self,
        ctx: StageContext,
        reader: Callable[..., ocr.OcrOutcome],
        args: Sequence[object],
        deadline: float,
    ) -> ocr.OcrResult | Retry | Fail | None:
        """The OCR result; a `Retry` (out of time, waiting for a slot included, some pages
        not read, or a crash) or `Fail` (corrupt) to return; or None when there is no OCR
        text to go on with (nothing readable, or a last attempt that failed)."""
        last_attempt = ctx.attempt >= MAX_ATTEMPTS
        try:
            outcome, value = await self._run_ocr(reader, args, deadline)
        except IsolatedTimeout as error:
            return None if last_attempt else Retry(STAGE_TIMEOUT, f"OCR: {error}")
        except IsolatedCrash as error:
            if last_attempt:
                return None
            return Retry(UNEXPECTED_ERROR, clean_text(f"OCR failed: {error}"))
        if outcome == "corrupt":
            return Fail(CORRUPT_FILE, clean_text(str(value)))
        if outcome == "timeout":
            return None if last_attempt else Retry(STAGE_TIMEOUT, clean_text(f"OCR: {value}"))
        if not isinstance(value, ocr.OcrResult):  # `unreadable`: too large or small to read
            return None
        if not value.complete:
            logger.warning(
                "ocr_pages_cut",
                pages_read=value.pages,
                pages_total=value.pages_total,
                last_attempt=last_attempt,
            )
            if not last_attempt:
                return Retry(
                    STAGE_TIMEOUT,
                    f"OCR read {value.pages} of {value.pages_total} pages before the deadline",
                )
        return value

    async def _run_ocr(
        self, reader: Callable[..., ocr.OcrOutcome], args: Sequence[object], deadline: float
    ) -> ocr.OcrOutcome:
        """`reader(*args, budget)` in a child once an OCR slot is free, all by `deadline`.
        Raises `IsolatedTimeout` (no slot or no answer in time), `IsolatedCrash`, or
        `StageInterrupted` (the worker stopped while this waited for a slot)."""
        await self._acquire_slot(deadline)
        try:
            limit = min(self._ocr_timeout, _left(deadline))
            if limit <= 0:
                raise IsolatedTimeout("no time was left for OCR before the stage deadline")
            budget = limit - min(OCR_CHILD_MARGIN_SECONDS, limit * OCR_CHILD_MARGIN_SHARE)
            try:
                return await run_isolated(reader, *args, budget, time_limit=limit)
            except IsolatedTimeout:
                raise IsolatedTimeout(f"no answer within {limit:.3g} s") from None
        finally:
            self._ocr_semaphore.release()

    async def _acquire_slot(self, deadline: float) -> None:
        """Take an OCR slot by `deadline`; raises `IsolatedTimeout` or, when the worker
        stops first, `StageInterrupted`. Never leaks a slot, also when cancelled."""
        if self._stopping.is_set():
            raise StageInterrupted("the worker is stopping")
        acquire = asyncio.ensure_future(self._ocr_semaphore.acquire())
        stopping = asyncio.ensure_future(self._stopping.wait())
        acquired = False
        try:
            await asyncio.wait(
                {acquire, stopping},
                timeout=max(0.0, _left(deadline)),
                return_when=asyncio.FIRST_COMPLETED,
            )
            acquired = acquire.done() and not acquire.cancelled()
        finally:
            stopping.cancel()
            if not acquired:
                if acquire.done() and not acquire.cancelled():
                    self._ocr_semaphore.release()  # granted just as this gave up
                else:
                    acquire.cancel()
        if acquired:
            return
        if self._stopping.is_set():
            raise StageInterrupted("the worker is stopping")
        raise IsolatedTimeout("no OCR slot was free before the stage deadline")


def _ocr_text(read: ocr.OcrResult | None) -> str:
    return _part_text(read.text) if read is not None else ""


def _part_text(text: str) -> str:
    """One part of a source text: cleaned, without lines that look like part markers
    (`extraction.source_parts`), so a page cannot mark its own text."""
    return source_parts.without_markers(clean_text(text)).strip()


def pdf_source_text(
    layer: PdfLayer, read: ocr.OcrResult | None, *, first_read: int = 1
) -> str | None:
    """The source text of a PDF read partly by OCR: page by page, the page's visible
    text-layer text, then its OCR text (`read`, None when OCR gave nothing; OCR text
    without page numbers belongs to `first_read`, the first page OCR read, from 1). When
    it holds text-layer text, every part comes after its marker line
    (`extraction.source_parts`), so grounding reads the text layer exactly and only the
    OCR text with OCR tolerance, also when OCR gave nothing; OCR text alone is joined as
    it is."""
    texts = dict(read.page_texts) if read is not None else {}
    if read is not None and read.text.strip() and not texts:
        texts = {first_read: read.text}
    parts: list[tuple[int, source_parts.PartKind, str]] = []
    for number in range(1, max([len(layer.pages), *texts]) + 1):
        if number <= len(layer.pages):
            parts.append(
                (number, source_parts.TEXT_LAYER, _part_text(layer.pages[number - 1].text))
            )
        parts.append((number, source_parts.OCR, _part_text(texts.get(number, ""))))
    parts = [part for part in parts if part[2]]
    if any(kind == source_parts.TEXT_LAYER for _, kind, _ in parts):
        return source_parts.join_parts(parts)
    return "\n\n".join(text for _, _, text in parts) or None


def _left(deadline: float) -> float:
    """Seconds until `deadline` (event loop time)."""
    return deadline - asyncio.get_running_loop().time()
