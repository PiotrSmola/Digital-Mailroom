"""Text stage guards: OCR runs in a limited number of slots that never leak and that a
stopping worker gives up; one deadline covers the PDF reading, the wait for a slot and
OCR of every page (within STAGE_TIMEOUT_TEXT), and OCR cut short is retried. Also the
settings that feed them and the fork server's preloaded modules. The visible text layer
of a PDF has its own tests (`test_pdf_layer.py`).
"""

import ast
import asyncio
import contextlib
import hashlib
import io
import os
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
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.extraction import ocr
from digital_mailroom.extraction.pdf_layer import PdfLayer
from digital_mailroom.messaging.topology import MAX_ATTEMPTS
from digital_mailroom.pipeline import isolation
from digital_mailroom.pipeline.contracts import (
    STAGE_TIMEOUT,
    Advance,
    DocumentSnapshot,
    Retry,
    StageContext,
    StageInterrupted,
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

    entered = asyncio.Event()

    async def slow(fn: Any, *args: object, time_limit: float) -> object:
        entered.set()
        await asyncio.sleep(1.5)  # holds the slot past the next file's deadline
        raise isolation.IsolatedTimeout("killed")

    monkeypatch.setattr(text_stage, "run_isolated", slow)
    stage = text_stage.TextStage(stage_timeout=1.0, ocr_slots=1)
    busy = asyncio.create_task(stage(_ctx(tmp_path), _photo(tmp_path)))
    await asyncio.wait_for(entered.wait(), timeout=5)
    ctx, document = _ctx(tmp_path), _photo(tmp_path)
    started = time.monotonic()
    waiting = await stage(ctx, document)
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
        if fn is text_stage.read_pdf:
            limits["pdf"] = time_limit
            await asyncio.sleep(0.5)
            return "text", PdfLayer((), 3)  # a scan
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
        return "text", PdfLayer((), 3)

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
    outcome, result = ocr.ocr_pdf_pages(pdf, pages=3, budget=0.3)
    assert outcome == "ok" and isinstance(result, ocr.OcrResult)
    assert read == [1, 2]
    assert (result.pages, result.pages_total, result.text) == (2, 3, "strona 1\n\nstrona 2")
    assert not result.complete
    assert result.page_texts == ((1, "strona 1"), (2, "strona 2"))
    read.clear()
    assert ocr.ocr_pdf_pages(pdf, pages=3)[0] == "ok"
    assert read == [1, 2, 3]


def test_named_pages_are_read_in_order_once(monkeypatch: pytest.MonkeyPatch) -> None:
    read: list[int] = []

    def page(image: Image.Image, *, page: int, language: str, deadline: float | None) -> Any:
        read.append(page)
        return ocr.OcrResult(text=f"strona {page}")

    monkeypatch.setattr(ocr, "ocr_page", page)
    outcome, result = ocr.ocr_pdf_pages(_three_pages(), pages=(2, 0, 2, 9))
    assert outcome == "ok" and isinstance(result, ocr.OcrResult)
    assert read == [1, 3]  # pages 0 and 2 (page 9 does not exist)
    assert (result.pages, result.pages_total, result.complete) == (2, 2, True)


async def test_ocr_cut_short_is_retried_then_kept_on_the_last_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake(fn: Any, *args: object, time_limit: float) -> object:
        if fn is text_stage.read_pdf:
            return "text", PdfLayer((), 3)  # no text layer: the first pages go to OCR
        return "ok", ocr.OcrResult(
            text="Faktura nr 7", pages=1, pages_total=3, page_texts=((1, "Faktura nr 7"),)
        )

    monkeypatch.setattr(text_stage, "run_isolated", fake)
    pdf = _store(tmp_path, b"%PDF-1.4 scan", ".pdf", "application/pdf")
    first = await text_stage.TextStage()(_ctx(tmp_path), pdf)
    assert isinstance(first, Retry) and first.error_code == STAGE_TIMEOUT
    assert first.message == "OCR read 1 of 3 pages before the deadline"
    last = await text_stage.TextStage()(_ctx(tmp_path, attempt=MAX_ATTEMPTS), pdf)
    assert isinstance(last, Advance)
    assert last.updates.source_text == "Faktura nr 7"


def test_a_page_cut_off_by_the_budget_keeps_the_pages_before_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def page(image: Image.Image, *, page: int, language: str, deadline: float | None) -> Any:
        if page == 2:
            raise ocr._Timeout("the OCR time budget ran out")
        return ocr.OcrResult(text=f"strona {page}")

    monkeypatch.setattr(ocr, "ocr_page", page)
    outcome, result = ocr.ocr_pdf_pages(_three_pages(), pages=3, budget=10)
    assert outcome == "ok" and isinstance(result, ocr.OcrResult)
    assert (result.pages, result.pages_total) == (1, 3)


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
    image = _noise_png(4000)
    started = time.monotonic()
    outcome = ocr.ocr_image(image, budget=3.0)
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


# --------------------------------------------------------------- slots and shutdown


async def test_a_stopping_worker_gives_up_files_waiting_for_a_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file being read finishes; the one waiting raises `StageInterrupted` (the
    runner requeues it), and so does a file that arrives after the stop."""
    release = asyncio.Event()
    entered = asyncio.Event()

    async def reading(fn: Any, *args: object, time_limit: float) -> object:
        entered.set()
        await release.wait()
        return "ok", ocr.OcrResult(text="Faktura")

    monkeypatch.setattr(text_stage, "run_isolated", reading)
    stage = text_stage.TextStage(ocr_slots=1)
    busy = asyncio.create_task(stage(_ctx(tmp_path), _photo(tmp_path)))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        queued = asyncio.Event()
        acquire = stage._ocr_semaphore.acquire

        async def observe_waiter() -> bool:
            queued.set()
            return await acquire()

        monkeypatch.setattr(stage._ocr_semaphore, "acquire", observe_waiter)
        waiting = asyncio.create_task(stage(_ctx(tmp_path), _photo(tmp_path)))
        await asyncio.wait_for(queued.wait(), timeout=5)
        stage.begin_shutdown()
        with pytest.raises(StageInterrupted):
            await asyncio.wait_for(waiting, timeout=5)
        with pytest.raises(StageInterrupted):
            await stage(_ctx(tmp_path), _photo(tmp_path))
    finally:
        release.set()
        result = await busy
    assert isinstance(result, Advance)
    assert stage._ocr_semaphore._value == 1  # no slot leaked


async def test_an_ocr_slot_is_never_leaked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review probe: cancelled while reading or waiting, out of time, a crash, a past
    deadline, and a deadline that ends just as a slot is granted."""
    stage = text_stage.TextStage(stage_timeout=3.0, ocr_slots=1)
    semaphore = stage._ocr_semaphore
    loop = asyncio.get_running_loop()

    async def hang(*args: object, time_limit: float) -> object:
        await asyncio.sleep(100)
        raise AssertionError

    async def boom(*args: object, time_limit: float) -> object:
        raise RuntimeError("boom")

    async def answer(*args: object, time_limit: float) -> object:
        return "ok", None

    async def cancelled(task: asyncio.Task[object]) -> None:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    monkeypatch.setattr(text_stage, "run_isolated", hang)
    running = asyncio.create_task(stage._run_ocr(ocr.ocr_image, (), loop.time() + 10))
    await asyncio.sleep(0.05)
    await cancelled(running)
    assert semaphore._value == 1

    holder = asyncio.create_task(stage._run_ocr(ocr.ocr_image, (), loop.time() + 10))
    await asyncio.sleep(0.05)
    waiter = asyncio.create_task(stage._run_ocr(ocr.ocr_image, (), loop.time() + 10))
    await asyncio.sleep(0.05)
    await cancelled(waiter)
    with pytest.raises(isolation.IsolatedTimeout):
        await stage._run_ocr(ocr.ocr_image, (), loop.time() + 0.1)
    await cancelled(holder)
    assert semaphore._value == 1

    monkeypatch.setattr(text_stage, "run_isolated", boom)
    with pytest.raises(RuntimeError):
        await stage._run_ocr(ocr.ocr_image, (), loop.time() + 10)
    with pytest.raises(isolation.IsolatedTimeout):
        await stage._run_ocr(ocr.ocr_image, (), loop.time() - 1)
    assert semaphore._value == 1

    monkeypatch.setattr(text_stage, "run_isolated", answer)
    for _ in range(100):
        await semaphore.acquire()
        deadline = loop.time() + 0.001
        task = asyncio.create_task(stage._run_ocr(ocr.ocr_image, (), deadline))
        await asyncio.sleep(0)
        loop.call_at(deadline, semaphore.release)
        with contextlib.suppress(isolation.IsolatedTimeout):
            await task
    await asyncio.sleep(0.01)
    assert semaphore._value == 1


# ------------------------------------------------------------------ preloading

# A worker started the way Docker starts it (`python -m digital_mailroom.pipeline.worker`,
# run here by runpy as `__main__`), its event loop replaced by a probe that times
# isolated PDF readings. Run with `-W error::RuntimeWarning`: a child that warns dies.
_WORKER_PROBE = """
import asyncio, io, runpy, sys, time

real_run = asyncio.run


async def probe():
    from PIL import Image

    from digital_mailroom.extraction.pdf_layer import pdf_text
    from digital_mailroom.pipeline.isolation import run_isolated

    buffer = io.BytesIO()
    Image.new("L", (100, 140), 255).save(buffer, format="PDF")
    data = buffer.getvalue()
    await run_isolated(len, b"", time_limit=60)  # starts the fork server
    start = time.perf_counter()
    for _ in range(5):
        assert (await run_isolated(pdf_text, data, time_limit=60))[0] == "text"
    print((time.perf_counter() - start) / 5)
    return 0


def fake_run(coroutine, **kwargs):
    coroutine.close()
    return real_run(probe())


asyncio.run = fake_run
sys.argv = ["worker", "--pool", "io", "--heartbeat-file", sys.argv[1]]
runpy.run_module("digital_mailroom.pipeline.worker", run_name="__main__", alter_sys=True)
"""


def test_an_isolated_call_in_a_worker_starts_quickly_and_warns_nothing(tmp_path: Path) -> None:
    """About 30 ms per call with the preload, 80 ms without the worker's imports and
    1.3 s with pdfium alone (the child imports the whole worker again)."""
    (tmp_path / "worker_probe.py").write_text(_WORKER_PROBE, encoding="utf-8")
    source = Path(isolation.__file__).resolve().parents[2]
    completed = subprocess.run(  # noqa: S603 - this interpreter, a fixed module
        [sys.executable, "-W", "error::RuntimeWarning", "-m", "worker_probe", str(tmp_path / "hb")],
        capture_output=True,
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": f"{source}{os.pathsep}{tmp_path}"},
        timeout=180,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr.decode()[-2000:]
    assert b"RuntimeWarning" not in completed.stderr
    seconds = float(completed.stdout.decode().strip().splitlines()[-1])
    assert seconds < 0.3, f"an isolated call took {seconds:.2f} s"


def test_the_fork_server_preloads_what_the_worker_imports(tmp_path: Path) -> None:
    """Every module the worker's main module imports is in sys.modules once the preload
    list is imported (in a fresh interpreter), so a child's re-run of it imports nothing."""
    worker = Path(isolation.__file__).with_name("worker.py")
    tree = ast.parse(worker.read_text(encoding="utf-8"))
    imported = sorted(
        {alias.name for node in tree.body if isinstance(node, ast.Import) for alias in node.names}
        | {node.module for node in tree.body if isinstance(node, ast.ImportFrom) and node.module}
    )
    script = (
        "import importlib, sys\n"
        "from digital_mailroom.pipeline.isolation import PRELOAD_MODULES\n"
        "for name in PRELOAD_MODULES:\n"
        "    importlib.import_module(name)\n"
        f"wanted = {imported!r}\n"
        "print([name for name in wanted if name not in sys.modules])\n"
    )
    source = Path(isolation.__file__).resolve().parents[2]
    completed = subprocess.run(  # noqa: S603 - this interpreter, a fixed script
        [sys.executable, "-c", script],
        capture_output=True,
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(source)},
        timeout=120,
        check=True,
    )
    assert completed.stdout.decode().strip() == "[]"
    assert "digital_mailroom.pipeline.worker" not in isolation.PRELOAD_MODULES
