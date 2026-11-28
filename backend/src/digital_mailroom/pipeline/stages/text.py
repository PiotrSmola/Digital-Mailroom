"""Stage `text`: what kind of file this is, and its text (RECEIVED -> TEXT_READY).

The kind follows the content type intake decided from the file's bytes and stored on the
document (`documents.content_type`, see `intake.filetypes`); the bytes are checked again
for consistency, and a file that does not match its stored type is `corrupt_file`:

- `application/pdf` (must start with `%PDF-`) -> the text layer (pdfium). With at least
  `MIN_PDF_TEXT_CHARS` printable characters it is `text`; with fewer it is a scan in a
  PDF: `image`, its first `OCR_MAX_PDF_PAGES` pages rendered and read by OCR
  (`extraction.ocr`), the source text being whatever layer text there is followed by the
  OCR text. A PDF whose text layer is not what its pages show (`hidden_text_reason`:
  invisible text, as in a searchable scan, text outside the page, or text on a page
  covered by an image) is `image` too, read by OCR alone: its layer text would
  otherwise confirm values nobody can see;
- `image/jpeg`, `image/png` (with their signatures) -> `image`, the source text read by
  OCR (Tesseract, `OCR_LANGUAGE`, `pol` by default).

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
import ctypes
import email.parser
import email.policy
import functools
import html.parser
import os
import re
from collections.abc import Callable, Iterator, Sequence
from email.message import EmailMessage
from typing import Any, Final

import pypdfium2
import pypdfium2.raw as pdfium_c

from digital_mailroom.config import Settings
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
# Longest reading one PDF may take (in its child process) before the child is killed,
# within the stage's time budget.
PDF_TIMEOUT_SECONDS: Final = 60.0
# Text render modes that paint nothing: 3 (invisible) and 7 (clip only).
INVISIBLE_RENDER_MODES: Final = frozenset({3, 7})
# An image covering this share of the visible page makes the page a scan.
FULL_PAGE_IMAGE_SHARE: Final = 0.85
# Nested forms (XObjects) entered when looking for hidden text and page images.
MAX_FORM_DEPTH: Final = 8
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


type _Matrix = tuple[float, float, float, float, float, float]  # pdfium (a, b, c, d, e, f)
type _Box = tuple[float, float, float, float]  # (left, bottom, right, top)

_IDENTITY: Final[_Matrix] = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _compose(inner: _Matrix, outer: _Matrix) -> _Matrix:
    """`inner` then `outer` (a child of a form: its matrix, then the form's)."""
    a, b, c, d, e, f = inner
    oa, ob, oc, od, oe, of = outer
    return (
        a * oa + b * oc,
        a * ob + b * od,
        c * oa + d * oc,
        c * ob + d * od,
        e * oa + f * oc + oe,
        e * ob + f * od + of,
    )


def _transform(box: _Box, matrix: _Matrix) -> _Box:
    if matrix == _IDENTITY:
        return box
    a, b, c, d, e, f = matrix
    left, bottom, right, top = box
    xs, ys = [], []
    for x, y in ((left, bottom), (left, top), (right, bottom), (right, top)):
        xs.append(a * x + c * y + e)
        ys.append(b * x + d * y + f)
    return min(xs), min(ys), max(xs), max(ys)


def _overlap(box: _Box, page: _Box) -> float:
    width = min(box[2], page[2]) - max(box[0], page[0])
    height = min(box[3], page[3]) - max(box[1], page[1])
    return max(0.0, width) * max(0.0, height)


def _object_box(obj: object) -> _Box | None:
    values = [ctypes.c_float() for _ in range(4)]
    if not pdfium_c.FPDFPageObj_GetBounds(obj, *(ctypes.byref(value) for value in values)):
        return None
    left, bottom, right, top = (value.value for value in values)
    return left, bottom, right, top


def _object_text(obj: object, textpage: object) -> str:
    size = pdfium_c.FPDFTextObj_GetText(obj, textpage, None, 0)  # bytes, UTF-16 with NUL
    if size <= 2:
        return ""
    buffer = (ctypes.c_ushort * (size // 2))()
    pdfium_c.FPDFTextObj_GetText(obj, textpage, buffer, size)
    return bytes(buffer)[: size - 2].decode("utf-16-le", "replace")


def _page_objects(page: pypdfium2.PdfPage) -> Iterator[tuple[int, object, _Matrix]]:
    """Every object of `page` with the matrix from its parent form to the page
    (`FPDFPageObj_GetBounds` of an object inside a form is in the form's space), forms
    entered up to `MAX_FORM_DEPTH` deep."""

    def walk(
        count: int, get: Callable[[int], object], matrix: _Matrix, depth: int
    ) -> Iterator[tuple[int, object, _Matrix]]:
        for index in range(count):
            obj = get(index)
            if not obj:
                continue
            kind = pdfium_c.FPDFPageObj_GetType(obj)
            yield kind, obj, matrix
            if kind == pdfium_c.FPDF_PAGEOBJ_FORM and depth < MAX_FORM_DEPTH:
                form = pdfium_c.FS_MATRIX()
                own = (
                    (form.a, form.b, form.c, form.d, form.e, form.f)
                    if pdfium_c.FPDFPageObj_GetMatrix(obj, ctypes.byref(form))
                    else _IDENTITY
                )
                yield from walk(
                    pdfium_c.FPDFFormObj_CountObjects(obj),
                    functools.partial(pdfium_c.FPDFFormObj_GetObject, obj),
                    _compose(own, matrix),
                    depth + 1,
                )

    raw = page.raw
    return walk(
        pdfium_c.FPDFPage_CountObjects(raw),
        functools.partial(pdfium_c.FPDFPage_GetObject, raw),
        _IDENTITY,
        0,
    )


def hidden_text_reason(page: pypdfium2.PdfPage, textpage: pypdfium2.PdfTextPage) -> str | None:
    """Why the text layer of `page` cannot be what a reader sees, or None: text drawn
    invisibly (render mode 3 or 7: the OCR layer of a searchable scan, or text planted
    to be read by machines only), text outside the visible page, or any text on a page
    covered by an image (`FULL_PAGE_IMAGE_SHARE`: a scan, the text above or below it is
    not what the image shows)."""
    left, bottom, right, top = page.get_cropbox()
    visible: _Box = (min(left, right), min(bottom, top), max(left, right), max(bottom, top))
    area = (visible[2] - visible[0]) * (visible[3] - visible[1])
    invisible = outside = shown = 0
    full_page_image = False
    for kind, obj, matrix in _page_objects(page):
        if kind == pdfium_c.FPDF_PAGEOBJ_IMAGE:
            box = _object_box(obj)
            if area > 0 and box is not None:
                covered = _overlap(_transform(box, matrix), visible)
                full_page_image = full_page_image or covered >= FULL_PAGE_IMAGE_SHARE * area
            continue
        if kind != pdfium_c.FPDF_PAGEOBJ_TEXT:
            continue
        chars = _printable_count(_object_text(obj, textpage.raw))
        if not chars:
            continue
        box = _object_box(obj)
        if pdfium_c.FPDFTextObj_GetTextRenderMode(obj) in INVISIBLE_RENDER_MODES:
            invisible += chars
        elif box is not None and _overlap(_transform(box, matrix), visible) <= 0:
            outside += chars
        else:
            shown += chars
    if invisible:
        return f"{invisible} characters of invisible text (render mode 3 or 7)"
    if outside:
        return f"{outside} characters of text outside the visible page"
    if full_page_image and shown:
        return f"{shown} characters of text on a page covered by an image"
    return None


def pdf_text(data: bytes) -> tuple[str, str]:
    """The text layer of every page (up to `MAX_PDF_TEXT_PAGES`), pages separated by a
    blank line, as `("text", text)`; `("hidden", reason)` when a page's text layer is not
    what the page shows (`hidden_text_reason`): such a PDF is read by OCR, so the hidden
    text cannot confirm the values it holds; or `("corrupt", reason)` when pdfium refuses
    the file or one of its pages.

    Runs in a child process (`run_isolated`): it returns its expected failure instead of
    raising one (exceptions with their own constructor do not survive pickling).
    """
    try:
        document = pypdfium2.PdfDocument(data)
    except pypdfium2.PdfiumError as error:
        return "corrupt", f"PDF cannot be opened: {error}"
    pages: list[str] = []
    hidden: str | None = None
    try:
        for index in range(min(len(document), MAX_PDF_TEXT_PAGES)):
            page = document[index]
            try:
                textpage = page.get_textpage()
                try:
                    pages.append(str(textpage.get_text_range()))
                    reason = hidden_text_reason(page, textpage)
                    if reason is not None and hidden is None:
                        hidden = f"page {index + 1}: {reason}"
                finally:
                    textpage.close()
            finally:
                page.close()
    except pypdfium2.PdfiumError as error:
        return "corrupt", f"PDF page {len(pages) + 1} cannot be read: {error}"
    finally:
        document.close()
    if hidden is not None:
        return "hidden", hidden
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


def _default(name: str) -> Any:
    """The default of a `config.Settings` field, for a stage built without settings."""
    return Settings.model_fields[name].default


def stage_budget(stage_timeout: float) -> float:
    """Seconds the handler gives itself: the stage timeout less a margin."""
    return stage_timeout - min(STAGE_MARGIN_SECONDS, stage_timeout * STAGE_MARGIN_SHARE)


class TextStage:
    """The text stage handler; one per worker process (`build_handlers`).

    Time: everything one file needs (the PDF reading, the wait for an OCR slot, OCR of
    all its pages) shares one deadline, `stage_budget(stage_timeout)` after the handler
    starts, so a slow file ends with the handler's own answer (retried, or on the last
    attempt without OCR text) rather than with the runner cancelling it. Within it the
    PDF reading may take `pdf_timeout` and OCR `ocr_timeout` seconds at most.

    `ocr_slots`: OCR runs at once in this process (one CPU core each, `OCR_CONCURRENCY`);
    `ocr_max_pdf_pages` and `ocr_language`: see `config.Settings` (`OCR_MAX_PDF_PAGES`,
    `OCR_LANGUAGE`).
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

    @classmethod
    def from_settings(cls, settings: Settings) -> "TextStage":
        return cls(
            stage_timeout=settings.stage_timeout_text,
            ocr_timeout=settings.ocr_timeout_seconds,
            ocr_max_pdf_pages=settings.ocr_max_pdf_pages,
            ocr_language=settings.ocr_language,
            ocr_slots=settings.ocr_slots,
        )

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
        if kind is ContentKind.IMAGE:
            return await self._ocr(
                ctx, ocr.ocr_image, (data, self._ocr_language), deadline, layer_text=None
            )
        return _text_ready(kind, text)

    async def _pdf(self, ctx: StageContext, data: bytes, deadline: float) -> StageResult:
        if not data.startswith(PDF_MAGIC):
            return Fail(CORRUPT_FILE, "stored as application/pdf but does not start with %PDF-")
        limit = min(self._pdf_timeout, _left(deadline))
        try:
            if limit <= 0:
                raise IsolatedTimeout
            outcome, value = await run_isolated(pdf_text, data, time_limit=limit)
        except IsolatedTimeout:
            return Retry(STAGE_TIMEOUT, f"reading the PDF took longer than {limit:.3g} s")
        except IsolatedCrash as error:
            return Retry(UNEXPECTED_ERROR, clean_text(f"the PDF reader failed: {error}"))
        if outcome == "corrupt":
            return Fail(CORRUPT_FILE, clean_text(value))
        if outcome == "hidden":
            # The text layer is not what the pages show: read what they show, and keep
            # none of the layer (it would confirm the values it holds).
            layer_text = None
        else:
            text = clean_text(value)
            if _printable_count(text) >= MIN_PDF_TEXT_CHARS:
                return _text_ready(ContentKind.TEXT, text or None)
            # A scan in a PDF: its pages are read by OCR.
            layer_text = text or None
        return await self._ocr(
            ctx,
            ocr.ocr_pdf_pages,
            (data, self._ocr_max_pdf_pages, self._ocr_language),
            deadline,
            layer_text=layer_text,
        )

    async def _ocr(
        self,
        ctx: StageContext,
        reader: Callable[..., ocr.OcrOutcome],
        args: Sequence[object],
        deadline: float,
        *,
        layer_text: str | None,
    ) -> StageResult:
        """`image` with the OCR text after the layer text (if any). Running out of time
        (waiting for a slot included) or a crash is retried; on the last attempt the
        document goes on without OCR text."""
        last_attempt = ctx.attempt >= MAX_ATTEMPTS
        value: object = None
        try:
            outcome, value = await self._run_ocr(reader, args, deadline)
        except IsolatedTimeout as error:
            if not last_attempt:
                return Retry(STAGE_TIMEOUT, f"OCR: {error}")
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

    async def _run_ocr(
        self, reader: Callable[..., ocr.OcrOutcome], args: Sequence[object], deadline: float
    ) -> ocr.OcrOutcome:
        """`reader(*args, budget)` in a child once an OCR slot is free, all by `deadline`.
        Raises `IsolatedTimeout` (no slot or no answer in time) or `IsolatedCrash`."""
        try:
            async with asyncio.timeout_at(deadline):
                await self._ocr_semaphore.acquire()
        except TimeoutError:
            raise IsolatedTimeout("no OCR slot was free before the stage deadline") from None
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


def _left(deadline: float) -> float:
    """Seconds until `deadline` (event loop time)."""
    return deadline - asyncio.get_running_loop().time()
