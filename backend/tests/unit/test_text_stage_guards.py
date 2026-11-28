"""Text stage guards: a PDF whose text layer is not what its pages show is read by OCR,
OCR runs in a limited number of slots, and one deadline covers the PDF reading, the wait
for a slot and OCR of every page (within STAGE_TIMEOUT_TEXT). Also the settings that
feed them and the fork server's preloaded modules.
"""

import asyncio
import hashlib
import io
import json
import subprocess
import sys
import time
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from digital_mailroom.config import Settings
from digital_mailroom.domain.document import ContentKind
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.extraction import ocr
from digital_mailroom.messaging.topology import MAX_ATTEMPTS
from digital_mailroom.pipeline import isolation
from digital_mailroom.pipeline.contracts import (
    STAGE_TIMEOUT,
    Advance,
    DocumentSnapshot,
    Retry,
    StageContext,
    stored_path_for,
)
from digital_mailroom.pipeline.stages import build_handlers
from digital_mailroom.pipeline.stages import text as text_stage

EXAMPLES = Path("/datasets/examples")
needs_examples = pytest.mark.skipif(
    not (EXAMPLES / "manifest.jsonl").is_file(), reason="datasets/examples is not mounted"
)

SECRETS = {
    "postgres_password": "x",
    "rabbitmq_password": "x",
    "jwt_secret": "j" * 32,
    "webhook_hmac_secret": "w" * 32,
}

# --------------------------------------------------------------------- PDF builder

WHITE_PIXEL = (
    "<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray "
    "/BitsPerComponent 8 /Length 1 >>\nstream\n\xff\nendstream"
)
FONT = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"


def _stream(content: str, header: str = "") -> str:
    return f"<< {header} /Length {len(content.encode('latin-1'))} >>\nstream\n{content}\nendstream"


def build_pdf(content: str, *, form: str | None = None) -> bytes:
    """A one-page A4 PDF with the content stream `content`. Resources: font /F1, a white
    1 x 1 image /Im1 and, with `form`, a form XObject /Fm1 (content `form`, bounding
    box the page, the same resources)."""
    resources = "<< /Font << /F1 5 0 R >> /XObject << /Im1 6 0 R{form} >> >>"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        f"/Resources {resources.format(form=' /Fm1 7 0 R' if form else '')} /Contents 4 0 R >>",
        _stream(content),
        FONT,
        WHITE_PIXEL,
    ]
    if form is not None:
        objects.append(
            _stream(
                form,
                "/Type /XObject /Subtype /Form /BBox [-1000 -1000 2000 2000] "
                f"/Resources {resources.format(form='')}",
            )
        )
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


INVOICE_LINE = "Faktura VAT nr 7/2026 Razem do zaplaty 1234,56 PLN"


def text_at(x: int, y: int, mode: int = 0, line: str = INVOICE_LINE) -> str:
    return f"BT /F1 10 Tf {mode} Tr {x} {y} Td ({line}) Tj ET"


FULL_PAGE_IMAGE = "q 595 0 0 842 0 0 cm /Im1 Do Q"
LOGO_IMAGE = "q 120 0 0 60 40 760 cm /Im1 Do Q"


# --------------------------------------------------------------- hidden text layer


@pytest.mark.parametrize(
    "content",
    [
        text_at(50, 800),
        text_at(50, 800, mode=1),  # stroked: visible
        LOGO_IMAGE + " " + text_at(50, 700),  # a logo is not a scan
    ],
    ids=["filled", "stroked", "logo"],
)
def test_a_visible_text_layer_is_read(content: str) -> None:
    outcome, text = text_stage.pdf_text(build_pdf(content))
    assert outcome == "text"
    assert "7/2026" in text


@pytest.mark.parametrize(
    ("content", "form", "reason"),
    [
        (text_at(50, 800, mode=3), None, "invisible text"),
        (text_at(50, 800, mode=7), None, "invisible text"),
        # Visible text, then a scan painted over it, or a scan with text over it.
        (text_at(50, 800) + " " + FULL_PAGE_IMAGE, None, "covered by an image"),
        (FULL_PAGE_IMAGE + " " + text_at(50, 800), None, "covered by an image"),
        (text_at(700, 800), None, "outside the visible page"),
        (text_at(50, -200), None, "outside the visible page"),
        # The OCR layer of a searchable scan in a form XObject (as ocrmypdf writes it).
        (FULL_PAGE_IMAGE + " /Fm1 Do", text_at(50, 800, mode=3), "invisible text"),
        # A scan inside a form: the image fills -300..295 of the form, which is moved
        # 300 points right, so it covers the page (the form's matrix applies).
        (
            "q 1 0 0 1 300 0 cm /Fm1 Do Q " + text_at(50, 800),
            "q 595 0 0 842 -300 0 cm /Im1 Do Q",
            "covered by an image",
        ),
    ],
    ids=[
        "mode-3",
        "mode-7",
        "under-a-scan",
        "over-a-scan",
        "right-of-the-page",
        "below-the-page",
        "ocr-layer-in-a-form",
        "scan-in-a-moved-form",
    ],
)
def test_a_text_layer_the_page_does_not_show_is_hidden(
    content: str, form: str | None, reason: str
) -> None:
    outcome, value = text_stage.pdf_text(build_pdf(content, form=form))
    assert outcome == "hidden"
    assert value.startswith("page 1: ")
    assert reason in value
    assert "7/2026" not in value  # the reason, not the hidden text


def test_an_image_in_a_form_counts_where_the_form_puts_it() -> None:
    """The same image as in `scan-in-a-moved-form`, but the form is not moved: the image
    covers only half the page, so the text layer is the document's."""
    content = "/Fm1 Do " + text_at(350, 800)
    outcome, _ = text_stage.pdf_text(build_pdf(content, form="q 595 0 0 842 -300 0 cm /Im1 Do Q"))
    assert outcome == "text"


def test_only_whitespace_in_invisible_mode_is_not_hidden_text() -> None:
    content = text_at(50, 800) + " " + text_at(50, 700, mode=3, line="   ")
    assert text_stage.pdf_text(build_pdf(content))[0] == "text"


@needs_examples
def test_the_example_pdfs_keep_their_text_layer() -> None:
    lines = (EXAMPLES / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
    entries = [json.loads(line) for line in lines]
    pdfs = [entry for entry in entries if entry["path"].endswith(".pdf")]
    assert pdfs
    for entry in pdfs:
        outcome, _ = text_stage.pdf_text((EXAMPLES / entry["path"]).read_bytes())
        expected = "text" if entry["form"] == "pdf" else ("text", "hidden")
        assert outcome in expected, entry["path"]


# ---------------------------------------------------------------- the text stage


class _Lookups:
    async def invoices_with_number(self, *args: object) -> Sequence[uuid.UUID]:
        return ()


def _store(tmp_path: Path, data: bytes, extension: str, content_type: str) -> DocumentSnapshot:
    sha = hashlib.sha256(data).hexdigest()
    stored = stored_path_for(sha, extension)
    (tmp_path / stored).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / stored).write_bytes(data)
    return DocumentSnapshot(
        id=uuid.uuid4(),
        sha256=sha,
        original_filename=f"x{extension}",
        stored_path=stored,
        content_type=content_type,
        size_bytes=len(data),
        content_kind=None,
        doc_type=None,
        department=None,
        status=DocumentStatus.RECEIVED,
        source_text=None,
        extracted=None,
        final=None,
        reference_date=date(2026, 11, 23),
        version=1,
        created_at=datetime(2026, 11, 23, tzinfo=UTC),
    )


def _ctx(tmp_path: Path, attempt: int = 1) -> StageContext:
    settings = Settings(**SECRETS, data_dir=tmp_path)  # type: ignore[arg-type]
    return StageContext(Stage.TEXT, attempt, uuid.uuid4(), settings, _Lookups())  # type: ignore[arg-type]


def _png() -> bytes:
    buffer = io.BytesIO()
    Image.new("L", (64, 64), 255).save(buffer, format="PNG")
    return buffer.getvalue()


def _photo(tmp_path: Path) -> DocumentSnapshot:
    return _store(tmp_path, _png(), ".png", "image/png")


async def test_a_hidden_layer_is_replaced_by_the_ocr_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hidden text is not kept in the source text: only what OCR reads is."""
    calls: list[object] = []

    async def fake(fn: Any, *args: object, time_limit: float) -> object:
        calls.append(fn)
        if fn is text_stage.pdf_text:
            (data,) = args
            assert isinstance(data, bytes)
            return text_stage.pdf_text(data)  # the real reader, in this process
        assert fn is ocr.ocr_pdf_pages
        return "ok", ocr.OcrResult(text="Faktura VAT nr 7/2026 Razem 99,00")

    monkeypatch.setattr(text_stage, "run_isolated", fake)
    pdf = build_pdf(FULL_PAGE_IMAGE + " " + text_at(50, 800, mode=3))
    document = _store(tmp_path, pdf, ".pdf", "application/pdf")
    result = await text_stage.TextStage()(_ctx(tmp_path), document)
    assert calls == [text_stage.pdf_text, ocr.ocr_pdf_pages]
    assert isinstance(result, Advance)
    assert result.updates.content_kind is ContentKind.IMAGE
    assert result.updates.source_text == "Faktura VAT nr 7/2026 Razem 99,00"


async def test_a_hidden_layer_never_reaches_the_source_text(tmp_path: Path) -> None:
    """End to end in child processes with Tesseract: a blank scan with an invisible
    layer has no source text at all (OCR finds nothing on the white page)."""
    pdf = build_pdf(FULL_PAGE_IMAGE + " " + text_at(50, 800, mode=3))
    document = _store(tmp_path, pdf, ".pdf", "application/pdf")
    result = await text_stage.TextStage()(_ctx(tmp_path), document)
    assert isinstance(result, Advance)
    assert result.updates.content_kind is ContentKind.IMAGE
    assert "1234" not in (result.updates.source_text or "")


async def test_ocr_runs_in_at_most_its_slots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = peak = 0

    async def fake(fn: Any, *args: object, time_limit: float) -> object:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.05)
        running -= 1
        return "ok", ocr.OcrResult(text="Faktura")

    monkeypatch.setattr(text_stage, "run_isolated", fake)
    for slots in (1, 3):
        peak = 0
        stage = text_stage.TextStage(ocr_slots=slots)
        results = await asyncio.gather(*(stage(_ctx(tmp_path), _photo(tmp_path)) for _ in range(6)))
        assert all(isinstance(result, Advance) for result in results)
        assert peak == slots


async def test_waiting_for_a_slot_counts_against_the_stage_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the only slot busy past the deadline, the next file is retried, or on the
    last attempt goes on without OCR text, before the stage timeout would cancel it."""

    async def slow(fn: Any, *args: object, time_limit: float) -> object:
        await asyncio.sleep(1.5)  # holds the slot past the next file's deadline
        raise isolation.IsolatedTimeout("killed")

    monkeypatch.setattr(text_stage, "run_isolated", slow)
    stage = text_stage.TextStage(stage_timeout=1.0, ocr_slots=1)
    busy = asyncio.create_task(stage(_ctx(tmp_path), _photo(tmp_path)))
    await asyncio.sleep(0.05)
    started = time.monotonic()
    waiting = await stage(_ctx(tmp_path), _photo(tmp_path))
    assert time.monotonic() - started < 1.0
    assert isinstance(waiting, Retry) and waiting.error_code == STAGE_TIMEOUT
    assert "no OCR slot" in waiting.message
    assert isinstance(await busy, Retry)
    last = await stage(_ctx(tmp_path, attempt=MAX_ATTEMPTS), _photo(tmp_path))
    assert isinstance(last, Advance) and last.updates.source_text is None


async def test_pdf_reading_and_ocr_share_one_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    limits: dict[str, float] = {}
    budgets: list[object] = []

    async def fake(fn: Any, *args: object, time_limit: float) -> object:
        if fn is text_stage.pdf_text:
            limits["pdf"] = time_limit
            await asyncio.sleep(0.5)
            return "text", ""  # a scan
        limits["ocr"] = time_limit
        budgets.append(args[-1])
        return "ok", ocr.OcrResult(text="Faktura")

    monkeypatch.setattr(text_stage, "run_isolated", fake)
    stage = text_stage.TextStage(stage_timeout=10.0, ocr_timeout=90.0)
    pdf = _store(tmp_path, b"%PDF-1.4 scan", ".pdf", "application/pdf")
    assert isinstance(await stage(_ctx(tmp_path), pdf), Advance)
    budget = text_stage.stage_budget(10.0)
    assert budget == 9.0
    assert budget - 0.1 < limits["pdf"] <= budget
    assert limits["ocr"] <= budget - 0.5  # what the PDF reading used is gone
    child = budgets[0]
    assert isinstance(child, float) and child < limits["ocr"]  # the child ends first

    # The caps still apply when the stage has more time than they allow.
    await text_stage.TextStage(stage_timeout=600.0, ocr_timeout=30.0)(_ctx(tmp_path), pdf)
    assert (limits["pdf"], limits["ocr"]) == (text_stage.PDF_TIMEOUT_SECONDS, 30.0)


async def test_no_time_left_for_ocr_is_a_stage_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake(fn: Any, *args: object, time_limit: float) -> object:
        await asyncio.sleep(time_limit)  # the PDF reading uses the whole budget
        return "text", ""

    monkeypatch.setattr(text_stage, "run_isolated", fake)
    stage = text_stage.TextStage(stage_timeout=0.5)
    pdf = _store(tmp_path, b"%PDF-1.4 scan", ".pdf", "application/pdf")
    result = await stage(_ctx(tmp_path), pdf)
    assert isinstance(result, Retry) and result.error_code == STAGE_TIMEOUT


def test_stage_budget_leaves_a_margin() -> None:
    assert text_stage.stage_budget(120.0) == 115.0
    assert text_stage.stage_budget(10.0) == 9.0


# ------------------------------------------------------------- OCR time budget


def test_the_ocr_budget_is_shared_by_the_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pages are read while the budget lasts; the result has the pages read so far."""
    read: list[int] = []

    def page(image: Image.Image, *, page: int, language: str, deadline: float | None) -> Any:
        read.append(page)
        time.sleep(0.2)
        return ocr.OcrResult(text=f"strona {page}")

    monkeypatch.setattr(ocr, "ocr_page", page)
    pdf = _three_pages()
    outcome, result = ocr.ocr_pdf_pages(pdf, max_pages=3, budget=0.3)
    assert outcome == "ok" and isinstance(result, ocr.OcrResult)
    assert read == [1, 2]
    assert (result.pages, result.text) == (2, "strona 1\n\nstrona 2")
    read.clear()
    assert ocr.ocr_pdf_pages(pdf, max_pages=3)[0] == "ok"
    assert read == [1, 2, 3]


def test_a_page_cut_off_by_the_budget_keeps_the_pages_before_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def page(image: Image.Image, *, page: int, language: str, deadline: float | None) -> Any:
        if page == 2:
            raise ocr._Timeout("the OCR time budget ran out")
        return ocr.OcrResult(text=f"strona {page}")

    monkeypatch.setattr(ocr, "ocr_page", page)
    outcome, result = ocr.ocr_pdf_pages(_three_pages(), max_pages=3, budget=10)
    assert outcome == "ok" and isinstance(result, ocr.OcrResult)
    assert result.pages == 1


def test_a_first_page_out_of_budget_is_a_timeout() -> None:
    assert ocr.ocr_image(_png(), budget=0)[0] == "timeout"
    assert ocr.ocr_pdf_pages(_three_pages(), budget=0)[0] == "timeout"


def test_a_tesseract_call_gets_at_most_what_is_left(monkeypatch: pytest.MonkeyPatch) -> None:
    assert ocr._call_timeout(None) == ocr.TESSERACT_TIMEOUT_SECONDS
    assert 4.0 < ocr._call_timeout(time.monotonic() + 5) <= 5.0
    assert ocr._call_timeout(time.monotonic() + 999) == ocr.TESSERACT_TIMEOUT_SECONDS
    with pytest.raises(ocr._Timeout):
        ocr._call_timeout(time.monotonic() - 1)


def _noise_png(side: int) -> bytes:
    """Dense noise: Tesseract spends its whole per-call timeout (30 s) on it."""
    buffer = io.BytesIO()
    Image.effect_noise((side, side), 90).save(buffer, format="PNG")
    return buffer.getvalue()


def test_a_huge_noisy_image_ends_within_its_budget() -> None:
    """Reviewer probe 7: a 4000 x 4000 noise image took 33.5 s (one `tesseract` call ran
    into its own 30 s timeout); with a budget the job reports `timeout` when it ends."""
    started = time.monotonic()
    outcome = ocr.ocr_image(_noise_png(4000), budget=3.0)
    elapsed = time.monotonic() - started
    assert outcome[0] == "timeout"
    assert elapsed < 3.0 + 2.0, f"{elapsed:.1f} s"


async def test_the_text_stage_answers_a_huge_noisy_photo_before_its_timeout(
    tmp_path: Path,
) -> None:
    """In a real child with Tesseract: the handler returns its own retry before the
    stage timeout, so the runner never has to cancel it."""
    stage = text_stage.TextStage(stage_timeout=6.0)
    document = _store(tmp_path, _noise_png(4000), ".png", "image/png")
    started = time.monotonic()
    result = await stage(_ctx(tmp_path), document)
    assert time.monotonic() - started < 6.0
    assert isinstance(result, Retry) and result.error_code == STAGE_TIMEOUT


def _three_pages() -> bytes:
    buffer = io.BytesIO()
    pages = [Image.new("L", (200, 280), 255) for _ in range(3)]
    pages[0].save(buffer, format="PDF", save_all=True, append_images=pages[1:])
    return buffer.getvalue()


# ------------------------------------------------------------------- settings


def test_the_text_stage_is_built_from_the_settings(tmp_path: Path) -> None:
    settings = Settings(
        **SECRETS,  # type: ignore[arg-type]
        stage_timeout_text=60,
        ocr_concurrency=2,
        ocr_language="pol+eng",
        ocr_max_pdf_pages=5,
        ocr_timeout_seconds=40,
    )
    stage = build_handlers(settings)[Stage.TEXT]
    assert isinstance(stage, text_stage.TextStage)
    assert stage.ocr_slots == 2
    assert vars_of(stage) == {
        "_budget": 55.0,
        "_ocr_timeout": 40,
        "_ocr_max_pdf_pages": 5,
        "_ocr_language": "pol+eng",
    }


def vars_of(stage: text_stage.TextStage) -> dict[str, object]:
    names = ("_budget", "_ocr_timeout", "_ocr_max_pdf_pages", "_ocr_language")
    return {name: getattr(stage, name) for name in names}


# ------------------------------------------------------------------ preloading


def test_the_preloaded_modules_import_and_the_main_module_is_added(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in isolation.PRELOAD_MODULES:
        __import__(name)

    class Spec:
        def __init__(self, name: str) -> None:
            self.name = name

    class Main:
        def __init__(self, name: str | None) -> None:
            self.__spec__ = Spec(name) if name else None

    for main, added in [
        ("digital_mailroom.pipeline.worker", ["digital_mailroom.pipeline.worker"]),
        ("pytest.__main__", []),  # importing it would run pytest in the fork server
        (None, []),  # a script started by path
    ]:
        monkeypatch.setitem(sys.modules, "__main__", Main(main))
        assert isolation._preload_modules() == [*isolation.PRELOAD_MODULES, *added]


def test_an_isolated_pdf_reading_starts_quickly() -> None:
    """A worker-like process (`python -m digital_mailroom.pipeline.worker` imports the
    runner, the broker client and the database models): after the fork server has
    started, a child reads a PDF without importing the worker again."""
    script = (
        "import asyncio, sys, time\n"
        "import digital_mailroom.pipeline.worker\n"
        "from digital_mailroom.pipeline.isolation import run_isolated\n"
        "from digital_mailroom.pipeline.stages.text import pdf_text\n"
        "async def main():\n"
        "    data = sys.stdin.buffer.read()\n"
        "    await run_isolated(len, b'', time_limit=60)\n"
        "    start = time.perf_counter()\n"
        "    for _ in range(3):\n"
        "        assert (await run_isolated(pdf_text, data, time_limit=60))[0] == 'text'\n"
        "    print((time.perf_counter() - start) / 3)\n"
        "if __name__ == '__main__':\n"
        "    asyncio.run(main())\n"
    )
    module = Path(__file__).with_name("_preload_probe_tmp.py")
    try:
        module.write_text(script, encoding="utf-8")
        completed = subprocess.run(  # noqa: S603 - this interpreter, a fixed module
            [sys.executable, "-m", module.stem],
            input=build_pdf(text_at(50, 800)),
            capture_output=True,
            cwd=module.parent,
            timeout=120,
            check=True,
        )
    finally:
        module.unlink(missing_ok=True)
    seconds = float(completed.stdout.decode().strip())
    assert seconds < 0.5, f"an isolated call took {seconds:.2f} s"
