"""The visible text layer of a PDF (`extraction.pdf_layer`) and how the text stage uses it.

Text a reader cannot see must never reach the source text (grounding would confirm the
values it holds), and a normal invoice must keep its text layer: the cases below are the
review probes of stage 3 (hand-written PDFs: invisible, white, transparent, tiny,
clipped, covered, switched-off and off-page text; letterheads, searchable scans, mixed
documents).
"""

import hashlib
import json
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pypdfium2
import pytest

from digital_mailroom.config import Settings
from digital_mailroom.domain.document import ContentKind
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.extraction import ocr, pdf_layer
from digital_mailroom.pipeline.contracts import (
    Advance,
    DocumentSnapshot,
    StageContext,
    stored_path_for,
)
from digital_mailroom.pipeline.stages import text as text_stage

EXAMPLES = Path("/datasets/examples")
needs_examples = pytest.mark.skipif(
    not (EXAMPLES / "manifest.jsonl").is_file(), reason="datasets/examples is not mounted"
)

# ---------------------------------------------------------------------- builder

FONT = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
WHITE = (
    "<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray "
    "/BitsPerComponent 8 /Length 1 >>\nstream\n\xff\nendstream"
)
# A mid-grey "scan": its pixels hold content.
GREY = (
    "<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray "
    "/BitsPerComponent 8 /Length 1 >>\nstream\n\x80\nendstream"
)


def _stream(content: str, header: str = "") -> str:
    return f"<< {header} /Length {len(content.encode('latin-1'))} >>\nstream\n{content}\nendstream"


def build(
    pages: Sequence[str],
    *,
    resources: str = "",
    catalog: str = "",
    extra: Sequence[str] = (),
    form: str | None = None,
    form_bbox: str = "-1000 -1000 2000 2000",
    page_entries: str = "",
    annots: str | None = None,
) -> bytes:
    """A PDF with one A4 page per content stream. Objects: 1 catalog, 2 pages, 3 font
    /F1, 4 white image /Im1, 5 grey image /Gr1, 6 form /Fm1 (or null), then `extra` from
    7, then the pages. `resources` is added to every resource dictionary."""
    xobjects = "/Im1 4 0 R /Gr1 5 0 R" + (" /Fm1 6 0 R" if form else "")
    res = f"<< /Font << /F1 3 0 R >> /XObject << {xobjects} >> {resources} >>"
    objects: dict[int, str] = {3: FONT, 4: WHITE, 5: GREY, 6: "null"}
    if form is not None:
        form_res = f"<< /Font << /F1 3 0 R >> /XObject << /Im1 4 0 R /Gr1 5 0 R >> {resources} >>"
        objects[6] = _stream(
            form, f"/Type /XObject /Subtype /Form /BBox [{form_bbox}] /Resources {form_res}"
        )
    number = 7
    for body in extra:
        objects[number] = body
        number += 1
    kids = []
    for content in pages:
        annotations = f" /Annots {annots}" if annots else ""
        objects[number] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources {res} "
            f"/Contents {number + 1} 0 R{annotations} {page_entries} >>"
        )
        objects[number + 1] = _stream(content)
        kids.append(f"{number} 0 R")
        number += 2
    objects[1] = f"<< /Type /Catalog /Pages 2 0 R {catalog} >>"
    objects[2] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out = bytearray(b"%PDF-1.5\n")
    offsets = {}
    for key in sorted(objects):
        offsets[key] = len(out)
        out += f"{key} 0 obj\n{objects[key]}\nendobj\n".encode("latin-1")
    xref = len(out)
    size = max(objects) + 1
    out += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    for key in range(1, size):
        out += f"{offsets[key]:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


VISIBLE = (
    "BT /F1 10 Tf 50 800 Td (Faktura VAT nr 7/2026 Razem do zaplaty 1234,56 PLN "
    "Sprzedawca ACME sp. z o.o.) Tj ET"
)
HIDDEN_LINE = "Razem do zaplaty 9999,99 PLN"


def secret(x: float = 50, y: float = 700, before: str = "", size: float = 10) -> str:
    return f"BT /F1 {size} Tf {before} {x} {y} Td ({HIDDEN_LINE}) Tj ET"


SCAN = "q 595 0 0 842 0 0 cm /Gr1 Do Q"
ANNOTATION_AP = _stream(
    f"BT /F1 10 Tf 2 5 Td ({HIDDEN_LINE}) Tj ET",
    "/Type /XObject /Subtype /Form /BBox [0 0 250 20] /Resources << /Font << /F1 3 0 R >> >>",
)

HIDDEN: dict[str, dict[str, Any]] = {
    "render-mode-3": {"pages": [VISIBLE + " " + secret(before="3 Tr")]},
    "render-mode-7": {"pages": [VISIBLE + " " + secret(before="7 Tr")]},
    "white-fill": {"pages": [VISIBLE + " 1 1 1 rg " + secret()]},
    "fill-alpha-0": {
        "pages": [VISIBLE + " /GS0 gs " + secret()],
        "resources": "/ExtGState << /GS0 << /Type /ExtGState /ca 0 /CA 0 >> >>",
    },
    "font-0.05pt": {"pages": [VISIBLE + " " + secret(size=0.05)]},
    "horizontal-scale-1pct": {"pages": [VISIBLE + " " + secret(before="1 Tz")]},
    "clip-1x1": {"pages": [VISIBLE + " q 0 0 1 1 re W n " + secret() + " Q"]},
    "clip-empty": {"pages": [VISIBLE + " q 0 0 0 0 re W n " + secret() + " Q"]},
    "under-an-opaque-rectangle": {
        "pages": [VISIBLE + " " + secret() + " 1 1 1 rg 40 690 400 30 re f"]
    },
    "under-a-small-image": {
        "pages": [VISIBLE + " " + secret() + " q 400 0 0 30 40 690 cm /Im1 Do Q"]
    },
    "under-an-84pct-image": {"pages": [secret() + " q 595 0 0 707 0 0 cm /Im1 Do Q " + VISIBLE]},
    "under-two-half-page-tiles": {
        "pages": [
            secret() + " q 595 0 0 421 0 0 cm /Im1 Do Q q 595 0 0 421 0 421 cm /Im1 Do Q "
            "BT /F1 10 Tf 0 0 0 rg 50 800 Td (Faktura VAT nr 7/2026 Razem do zaplaty 1234,56 "
            "PLN Sprzedawca ACME sp. z o.o.) Tj ET"
        ]
    },
    "optional-content-off": {
        "pages": [VISIBLE + " /OC /oc1 BDC " + secret() + " EMC"],
        "resources": "/Properties << /oc1 7 0 R >>",
        "extra": ["<< /Type /OCG /Name (hidden) >>"],
        "catalog": "/OCProperties << /OCGs [7 0 R] /D << /OFF [7 0 R] /Order [7 0 R] >> >>",
    },
    "form-bbox-1x1": {"pages": [VISIBLE + " /Fm1 Do"], "form": secret(), "form_bbox": "0 0 1 1"},
    "mode-3-in-a-form": {"pages": [VISIBLE + " /Fm1 Do"], "form": secret(before="3 Tr")},
    "form-moved-off-the-page": {
        "pages": [VISIBLE + " q 1 0 0 1 2000 0 cm /Fm1 Do Q"],
        "form": secret(),
    },
    "white-stroke-zero-width": {"pages": [VISIBLE + " 1 1 1 RG 0 w " + secret(before="1 Tr")]},
    "right-of-the-page": {"pages": [VISIBLE + " " + secret(x=700)]},
    "below-the-page": {"pages": [VISIBLE + " " + secret(y=-200)]},
    "beyond-the-mediabox-in-a-large-cropbox": {
        "pages": [VISIBLE + " " + secret(x=3000, y=3000)],
        "page_entries": "/CropBox [0 0 5000 5000]",
    },
    "outside-the-cropbox": {
        "pages": [VISIBLE + " " + secret(y=100)],
        "page_entries": "/CropBox [0 400 595 842]",
    },
    "annotation-appearance": {
        "pages": [VISIBLE],
        "extra": [
            "<< /Type /Annot /Subtype /FreeText /Rect [50 600 300 620] "
            f"/Contents ({HIDDEN_LINE}) /DA (/F1 10 Tf 0 g) /AP << /N 8 0 R >> >>",
            ANNOTATION_AP,
        ],
        "annots": "[7 0 R]",
    },
}


@pytest.mark.parametrize("case", sorted(HIDDEN), ids=sorted(HIDDEN))
def test_text_a_reader_cannot_see_never_reaches_the_text(case: str) -> None:
    _, value = pdf_layer.read_pdf(build(**HIDDEN[case]))
    text = value.text if isinstance(value, pdf_layer.PdfLayer) else value
    assert isinstance(text, str)
    assert "9999" not in text
    assert "7/2026" in text, text


def test_a_clean_page_keeps_its_text_exactly() -> None:
    data = build([VISIBLE])
    document = pypdfium2.PdfDocument(data)
    expected = document[0].get_textpage().get_text_range()
    assert pdf_layer.pdf_text(data) == ("text", expected)


def test_a_letterhead_or_watermark_under_the_text_keeps_the_text() -> None:
    outcome, text = pdf_layer.pdf_text(build([SCAN + " " + VISIBLE]))
    assert outcome == "text"
    assert isinstance(text, str) and "7/2026" in text


def test_one_invisible_character_does_not_cost_the_page_its_text() -> None:
    data = build([VISIBLE + " BT /F1 10 Tf 3 Tr 50 700 Td (x) Tj ET"])
    outcome, text = pdf_layer.pdf_text(data)
    assert outcome == "text"
    assert isinstance(text, str) and "7/2026" in text and "x" not in text.split()


def test_text_doubled_for_a_bold_look_is_not_a_conflict() -> None:
    bold = VISIBLE.replace("50 800 Td", "50.3 800 Td")
    outcome, text = pdf_layer.pdf_text(build([VISIBLE + " " + bold]))
    assert outcome == "text"
    assert isinstance(text, str) and "7/2026" in text


def test_a_rotated_page_keeps_its_text() -> None:
    outcome, text = pdf_layer.pdf_text(build([VISIBLE], page_entries="/Rotate 90"))
    assert outcome == "text"
    assert isinstance(text, str) and "7/2026" in text


def test_invisible_text_laid_over_visible_text_sends_the_page_to_ocr() -> None:
    """Invisible text exactly over visible text changes the same pixels as the text
    under it: the overlap of different characters is the tell."""
    overlay = "BT /F1 10 Tf 3 Tr 50 800 Td (Razem do zaplaty 9999,99 PLN Razem do zaplaty 99) Tj ET"
    outcome, layer = pdf_layer.read_pdf(build([VISIBLE + " " + overlay]))
    assert outcome == "pages" and isinstance(layer, pdf_layer.PdfLayer)
    assert layer.ocr_pages == (0,)
    assert layer.pages[0].text == ""
    assert layer.pages[0].reason == "text laid over other text"


def test_a_searchable_scan_is_read_by_ocr_without_its_invisible_layer() -> None:
    outcome, layer = pdf_layer.read_pdf(build([SCAN + " " + secret(before="3 Tr")]))
    assert outcome == "pages" and isinstance(layer, pdf_layer.PdfLayer)
    assert layer.ocr_pages == (0,)
    assert "9999" not in layer.text
    assert (layer.pages[0].shown, layer.pages[0].hidden) == (0, 24)


def test_a_scan_without_a_text_layer_is_flagged() -> None:
    outcome, layer = pdf_layer.read_pdf(build([SCAN]))
    assert outcome == "pages" and isinstance(layer, pdf_layer.PdfLayer)
    assert layer.ocr_pages == (0,)
    assert layer.pages[0].reason == "no text layer"


def test_a_digital_page_and_a_scanned_page_are_read_each_their_own_way() -> None:
    data = build([VISIBLE, SCAN + " " + secret(before="3 Tr"), VISIBLE])
    outcome, layer = pdf_layer.read_pdf(data)
    assert outcome == "pages" and isinstance(layer, pdf_layer.PdfLayer)
    assert layer.ocr_pages == (1,)
    assert "7/2026" in layer.pages[0].text and "7/2026" in layer.pages[2].text
    assert "9999" not in layer.text


def test_a_blank_page_needs_no_ocr() -> None:
    assert pdf_layer.read_pdf(build(["", VISIBLE]))[0] == "text"


def test_pdf_text_gives_the_visible_text_of_every_page_as_text() -> None:
    """The text-only reader (grounding tests, the live test) sees no hidden text either,
    and leaves the pages that need OCR unread."""
    data = build([VISIBLE, SCAN + " " + secret(before="3 Tr")])
    outcome, text = pdf_layer.pdf_text(data)
    assert outcome == "text"
    assert "7/2026" in text and "9999" not in text
    assert pdf_layer.pdf_text(b"%PDF-1.4 broken")[0] == "corrupt"


@needs_examples
def test_the_example_pdfs_keep_their_whole_text_layer() -> None:
    lines = (EXAMPLES / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
    pdfs = [entry for line in lines if (entry := json.loads(line))["path"].endswith(".pdf")]
    assert len(pdfs) == 3
    for entry in pdfs:
        data = (EXAMPLES / entry["path"]).read_bytes()
        document = pypdfium2.PdfDocument(data)
        expected = "\n\n".join(page.get_textpage().get_text_range() for page in document)
        assert pdf_layer.pdf_text(data) == ("text", expected), entry["path"]


# ------------------------------------------------------------- the text stage


class _Lookups:
    async def invoices_with_number(self, *args: object) -> Sequence[uuid.UUID]:
        return ()


def _store(tmp_path: Path, data: bytes) -> DocumentSnapshot:
    sha = hashlib.sha256(data).hexdigest()
    stored = stored_path_for(sha, ".pdf")
    (tmp_path / stored).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / stored).write_bytes(data)
    return DocumentSnapshot(
        id=uuid.uuid4(),
        sha256=sha,
        original_filename="x.pdf",
        stored_path=stored,
        content_type="application/pdf",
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


def _ctx(tmp_path: Path) -> StageContext:
    secrets = {"postgres_password": "x", "rabbitmq_password": "x"}
    secrets |= {"jwt_secret": "j" * 32, "webhook_hmac_secret": "w" * 32}
    settings = Settings(**secrets, data_dir=tmp_path)  # type: ignore[arg-type]
    return StageContext(Stage.TEXT, 1, uuid.uuid4(), settings, _Lookups())  # type: ignore[arg-type]


async def test_ocr_reads_only_the_flagged_pages_and_the_texts_stay_in_page_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[object, ...]] = []

    async def fake(fn: Any, *args: object, time_limit: float) -> object:
        calls.append((fn, *args[1:-1]))
        if fn is pdf_layer.read_pdf:
            (data,) = args
            assert isinstance(data, bytes)
            return pdf_layer.read_pdf(data)  # the real reader, in this process
        assert fn is ocr.ocr_pdf_pages
        return "ok", ocr.OcrResult(
            text="Strona 2 OCR", pages=1, pages_total=1, page_texts=((2, "Strona 2 OCR"),)
        )

    monkeypatch.setattr(text_stage, "run_isolated", fake)
    data = build([VISIBLE, SCAN + " " + secret(before="3 Tr"), VISIBLE.replace("7/2026", "8/2026")])
    result = await text_stage.TextStage()(_ctx(tmp_path), _store(tmp_path, data))
    assert calls[1] == (ocr.ocr_pdf_pages, (1,), "pol")
    assert isinstance(result, Advance)
    assert result.updates.content_kind is ContentKind.IMAGE
    assert result.updates.page_count == 3
    text = result.updates.source_text or ""
    assert "9999" not in text
    assert text.index("7/2026") < text.index("Strona 2 OCR") < text.index("8/2026")


async def test_a_searchable_scan_never_brings_its_hidden_layer_along(tmp_path: Path) -> None:
    """End to end in child processes with Tesseract: the grey page reads as nothing,
    and the invisible layer stays out."""
    data = build([SCAN + " " + secret(before="3 Tr")])
    result = await text_stage.TextStage()(_ctx(tmp_path), _store(tmp_path, data))
    assert isinstance(result, Advance)
    assert result.updates.content_kind is ContentKind.IMAGE
    assert "9999" not in (result.updates.source_text or "")
