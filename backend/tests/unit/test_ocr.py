"""OCR (`extraction.ocr`) and the text stage's OCR path.

The preparation helpers run without Tesseract; the tests marked `slow` run the real
`tesseract -l pol` (installed in every backend image) on the committed example photos
and scans, skipped when `datasets/examples` is not mounted.
"""

import io
import json
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw
from pydantic import SecretStr

from digital_mailroom.config import Settings
from digital_mailroom.domain.document import ContentKind
from digital_mailroom.domain.rules.trainee_request import TraineeEnrolment
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.extraction import normalizers, ocr
from digital_mailroom.extraction.grounding import ground_fields
from digital_mailroom.extraction.pdf_layer import PdfLayer, PdfPage
from digital_mailroom.messaging.topology import MAX_ATTEMPTS
from digital_mailroom.pipeline.contracts import (
    STAGE_TIMEOUT,
    UNEXPECTED_ERROR,
    Advance,
    DocumentSnapshot,
    Fail,
    Retry,
    StageContext,
    stored_path_for,
)
from digital_mailroom.pipeline.isolation import IsolatedCrash, IsolatedTimeout
from digital_mailroom.pipeline.stages import text as text_stage
from digital_mailroom.pipeline.stages.codes import CORRUPT_FILE

EXAMPLES = Path(__file__).resolve().parents[3] / "datasets" / "examples"
needs_examples = pytest.mark.skipif(
    not (EXAMPLES / "manifest.jsonl").is_file(), reason="datasets/examples is not mounted"
)


def _manifest(form: str) -> list[dict[str, Any]]:
    if not (EXAMPLES / "manifest.jsonl").is_file():
        return []
    lines = (EXAMPLES / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
    return [entry for line in lines if (entry := json.loads(line))["form"] == form]


def _jpeg(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


def _ruled_page() -> Image.Image:
    """A white A4 page at 150 dpi with a ruled 3 x 4 table in light grey and a text-like
    black bar (thick, so not a rule)."""
    page = Image.new("L", (1240, 1754), 245)
    draw = ImageDraw.Draw(page)
    for y in (600, 680, 760, 840):
        draw.line((150, y, 1090, y), fill=160, width=3)
    for x in (150, 400, 650, 1090):
        draw.line((x, 600, x, 840), fill=160, width=3)
    draw.rectangle((150, 300, 700, 330), fill=20)  # a "word" bar: thick
    return page


# ----------------------------------------------------------------- preparation


def test_rules_are_found_and_text_bars_are_not() -> None:
    page = _ruled_page()
    ink = ocr.ink_of(page, ocr.RULE_THRESHOLD)
    horizontal = ocr.thin_lines(ink, 60, horizontal=True)
    vertical = ocr.thin_lines(ink, 60, horizontal=False)
    assert horizontal.getpixel((500, 680)) == 255
    assert vertical.getpixel((400, 700)) == 255
    assert horizontal.getpixel((400, 315)) == 0  # the thick bar is not a rule
    [table] = ocr.find_tables(horizontal, vertical)
    left, top, right, bottom = table
    assert left <= 150 and top <= 600 and right >= 1090 and bottom >= 840


def test_a_lone_separator_is_not_a_table() -> None:
    page = Image.new("L", (1240, 1754), 245)
    ImageDraw.Draw(page).line((100, 500, 1100, 500), fill=150, width=3)
    ink = ocr.ink_of(page, ocr.RULE_THRESHOLD)
    tables = ocr.find_tables(
        ocr.thin_lines(ink, 60, horizontal=True), ocr.thin_lines(ink, 60, horizontal=False)
    )
    assert tables == ()


@pytest.mark.parametrize("angle", [-3.0, -1.2, 0.0, 2.0])
def test_skew_is_estimated(angle: float) -> None:
    page = Image.new("L", (1200, 1600), 0)
    draw = ImageDraw.Draw(page)
    for y in range(200, 1400, 60):  # text lines as dashed ink rows
        for x in range(150, 1050, 40):
            draw.rectangle((x, y, x + 28, y + 14), fill=255)
    tilted = page.rotate(-angle, resample=Image.Resampling.NEAREST, fillcolor=0)
    assert ocr.estimate_skew(tilted) == pytest.approx(angle, abs=0.25)


def test_prepared_page_erases_table_rules_only() -> None:
    prepared = ocr.prepare_page(_ruled_page())
    assert len(prepared.tables) == 1
    # Ruled lines became paper; the thick bar stayed ink.
    ink = ocr.ink_of(prepared.image, ocr.RULE_THRESHOLD)
    assert ink.crop(prepared.tables[0]).getbbox() is None
    assert ink.getbbox() is not None


def test_tsv_becomes_lines_and_blocks() -> None:
    columns = ("level", "page_num", "block_num", "par_num", "line_num", "word_num")
    header = "\t".join((*columns, "left", "top", "width", "height", "conf", "text"))
    rows = [
        "5\t1\t1\t1\t1\t1\t10\t20\t50\t12\t95.5\tFaktura",
        "5\t1\t1\t1\t1\t2\t70\t20\t30\t12\t91\tVAT",
        "4\t1\t1\t1\t1\t0\t10\t20\t90\t12\t-1\t",
        "5\t1\t2\t1\t1\t1\t10\t5\t40\t12\t88\tnr",
        "5\t1\t1\t1\t2\t1\t10\t40\t40\t12\t-1\t ",
    ]
    lines = ocr.parse_tsv("\n".join([header, *rows]), offset=(100, 0))
    assert [line.text for line in lines] == ["Faktura VAT", "nr"]
    assert lines[0].words[0].left == 110
    assert ocr.lines_to_text(lines) == "nr\n\nFaktura VAT"


def test_undecodable_or_unreadable_images() -> None:
    assert ocr.ocr_image(b"\xff\xd8\xff\xe0 not a jpeg")[0] == "corrupt"
    assert ocr.ocr_image(_jpeg(Image.new("L", (20, 20), 255)))[0] == "unreadable"


# --------------------------------------------------------------- real Tesseract


@pytest.mark.slow
@needs_examples
@pytest.mark.parametrize("entry", _manifest("image"), ids=lambda entry: entry["path"])
def test_ocr_reads_the_example_images(entry: dict[str, Any]) -> None:
    outcome, result = ocr.ocr_image((EXAMPLES / entry["path"]).read_bytes())
    assert outcome == "ok" and isinstance(result, ocr.OcrResult)
    expected = {k: v for k, v in entry["expected"].items() if k != "defects"}
    if entry["doc_type"] == "trainee_request":
        text = normalizers.normal(result.text, folded=True)
        for field in ("full_name", "trainee_number", "course_code"):
            assert normalizers.normal(expected[field], folded=True) in text, (field, result.text)
    else:
        groundings = ground_fields(expected, result.text, ocr=True)
        for path in ("number", "issue_date", "seller.nip", "buyer.nip", "payment.bank_account",
                     "total_gross", "rate_totals[0].net"):  # fmt: skip
            assert groundings[path].grounded, (path, result.text)
        grounded = sum(g.grounded for g in groundings.values())
        assert grounded >= 0.85 * len(groundings)
    assert result.words and all(0 <= word.confidence <= 100 for word in result.words)


@pytest.mark.slow
@needs_examples
def test_ocr_reads_a_scanned_pdf() -> None:
    """An image-only PDF (the scan saved as PDF): its page is rendered and read."""
    entry = next(
        e for e in _manifest("image") if e["doc_type"] == "invoice" and e["profile"] == "scan"
    )
    image = Image.open(EXAMPLES / entry["path"])
    buffer = io.BytesIO()
    image.save(buffer, format="PDF", resolution=200)
    outcome, result = ocr.ocr_pdf_pages(buffer.getvalue())
    assert outcome == "ok" and isinstance(result, ocr.OcrResult)
    assert entry["expected"]["number"] in result.text
    assert result.pages == 1


# -------------------------------------------------------------------- text stage


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        postgres_password=SecretStr("x"),
        rabbitmq_password=SecretStr("x"),
        jwt_secret=SecretStr("j" * 32),
        webhook_hmac_secret=SecretStr("w" * 32),
        data_dir=tmp_path,
    )


class _Lookups:
    async def invoice_supplier_findings(self, invoice: object, *, exclude: uuid.UUID) -> tuple[()]:
        return ()

    async def invoice_duplicates(self, **_: object) -> list[uuid.UUID]:
        return []

    async def trainee_enrolments(self, *, trainee_number: str) -> Sequence[TraineeEnrolment]:
        return ()

    async def course_known(self, *, course_code: str) -> bool:
        return False


def _stored(tmp_path: Path, data: bytes, extension: str, content_type: str) -> DocumentSnapshot:
    import hashlib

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


async def _run_text(tmp_path: Path, document: DocumentSnapshot, attempt: int = 1) -> Any:
    ctx = StageContext(Stage.TEXT, attempt, uuid.uuid4(), _settings(tmp_path), _Lookups())
    return await text_stage.TextStage()(ctx, document)


@pytest.mark.slow
@needs_examples
async def test_text_stage_reads_photos_by_ocr(tmp_path: Path) -> None:
    entry = _manifest("image")[0]
    data = (EXAMPLES / entry["path"]).read_bytes()
    result = await _run_text(tmp_path, _stored(tmp_path, data, ".jpg", "image/jpeg"))
    assert isinstance(result, Advance)
    assert result.updates.content_kind is ContentKind.IMAGE
    assert result.updates.source_text is not None
    assert entry["expected"]["number"] in result.updates.source_text


async def test_a_blank_photo_has_no_source_text(tmp_path: Path) -> None:
    data = _jpeg(Image.new("L", (600, 800), 255))
    result = await _run_text(tmp_path, _stored(tmp_path, data, ".jpg", "image/jpeg"))
    assert isinstance(result, Advance)
    assert (result.updates.content_kind, result.updates.source_text) == (ContentKind.IMAGE, None)


async def test_a_photo_that_cannot_be_decoded_is_corrupt(tmp_path: Path) -> None:
    document = _stored(tmp_path, b"\x89PNG\r\n\x1a\nbroken", ".png", "image/png")
    result = await _run_text(tmp_path, document)
    assert isinstance(result, Fail) and result.error_code == CORRUPT_FILE


@pytest.mark.parametrize(
    ("error", "code"),
    [(IsolatedTimeout("slow"), STAGE_TIMEOUT), (IsolatedCrash("died"), UNEXPECTED_ERROR)],
)
async def test_stuck_ocr_is_retried_then_skipped_on_the_last_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception, code: str
) -> None:
    async def failing(fn: object, *args: object, time_limit: float) -> object:
        if fn is ocr.ocr_image:
            raise error
        raise AssertionError(fn)

    monkeypatch.setattr(text_stage, "run_isolated", failing)
    document = _stored(tmp_path, _jpeg(Image.new("L", (64, 64))), ".jpg", "image/jpeg")
    result = await _run_text(tmp_path, document)
    assert isinstance(result, Retry) and result.error_code == code
    result = await _run_text(tmp_path, document, attempt=MAX_ATTEMPTS)
    assert isinstance(result, Advance)
    assert (result.updates.content_kind, result.updates.source_text) == (ContentKind.IMAGE, None)


async def test_a_scanned_pdf_keeps_its_layer_text_before_the_ocr_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake(fn: object, *args: object, time_limit: float) -> object:
        if fn is text_stage.read_pdf:
            page = PdfPage(text="skan 7", shown=6, hidden=0)
            return "text", PdfLayer(pages=(page,), page_count=1)
        assert fn is ocr.ocr_pdf_pages
        return "ok", ocr.OcrResult(text="Faktura VAT nr 7/2026")

    monkeypatch.setattr(text_stage, "run_isolated", fake)
    document = _stored(tmp_path, b"%PDF-1.4 scanned", ".pdf", "application/pdf")
    result = await _run_text(tmp_path, document)
    assert isinstance(result, Advance)
    assert result.updates.content_kind is ContentKind.IMAGE
    # Both kinds of text: each part after its marker, so grounding reads the layer text
    # exactly and only the OCR text with OCR tolerance (`extraction.source_parts`).
    assert result.updates.source_text == (
        "[page 1: text layer]\nskan 7\n\n[page 1: OCR]\nFaktura VAT nr 7/2026"
    )
    assert result.updates.page_count == 1
