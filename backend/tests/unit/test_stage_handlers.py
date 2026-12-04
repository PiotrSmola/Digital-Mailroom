"""The stage handlers without a database or broker: files in a temporary DATA_DIR, the
`fake` provider on a manifest, a stub for the duplicate lookup and a fixed reference date.

Covers the 26 official MF samples through text -> classify -> extract (-> validate for
the in-scope ones), the committed examples through the whole chain with the fake provider
(skipped when `datasets/examples` is not mounted), unknown and broken files, and the rule
findings of validate.
"""

import dataclasses
import hashlib
import io
import json
import re
import time
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pypdfium2
import pytest
from pydantic import SecretStr

from digital_mailroom.config import LlmProvider, Settings
from digital_mailroom.db.models import Department
from digital_mailroom.domain.document import ContentKind, DocType, FieldState
from digital_mailroom.domain.organization import ORGANIZATION_NIP
from digital_mailroom.domain.rules.trainee_request import TraineeEnrolment
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.extraction import pdf_layer
from digital_mailroom.pipeline.contracts import (
    FAKE_PROVIDER_UNKNOWN_FILE,
    FIELD_STATE,
    STAGE_TIMEOUT,
    UNEXPECTED_ERROR,
    UNSUPPORTED_VARIANT,
    Advance,
    DocumentSnapshot,
    Fail,
    Finding,
    Retry,
    StageContext,
    StageResult,
    stored_path_for,
)
from digital_mailroom.pipeline.isolation import IsolatedCrash, IsolatedTimeout, run_isolated
from digital_mailroom.pipeline.stages import build_handlers
from digital_mailroom.pipeline.stages import text as text_stage
from digital_mailroom.pipeline.stages.codes import (
    CORRUPT_FILE,
    FILE_NOT_FOUND,
    INVALID_STAGE_INPUT,
    LLM_PROVIDER_NOT_CONFIGURED,
    LLM_PROVIDER_UNAVAILABLE,
    UNSUPPORTED_FILE_TYPE,
)
from digital_mailroom.pipeline.stages.text import clean_text, pdf_text

OFFICIAL_DIR = Path(__file__).parents[1] / "fixtures/ksef/official"
EXAMPLES = Path(__file__).resolve().parents[3] / "datasets" / "examples"
REFERENCE = date(2026, 11, 23)

# Official samples: the extracted ones (in scope) and the reason of every other one (the
# full table with the reasons is in test_ksef_extractor.py).
IN_SCOPE = (1, 9, 24, 25)
OFFICIAL_REASONS: dict[int, str | None] = {
    number: None if number in IN_SCOPE else reason
    for number, reason in {
        **dict.fromkeys((2, 3, 5, 6, 7, 11, 12, 13, 18), "correction"),
        **dict.fromkeys((4, 26), "settlement_adjustment"),
        **dict.fromkeys((8, 19), "margin_scheme"),
        10: "advance",
        **dict.fromkeys((14, 17), "settlement"),
        **dict.fromkeys((15, 16), "simplified"),
        **dict.fromkeys((20, 21, 22, 23), "foreign_currency"),
        **dict.fromkeys(IN_SCOPE, ""),
    }.items()
}

needs_examples = pytest.mark.skipif(
    not (EXAMPLES / "manifest.jsonl").is_file(), reason="datasets/examples is not mounted"
)


# --------------------------------------------------------------------------- helpers


class Lookups:
    def __init__(self, duplicates: Sequence[uuid.UUID] = ()) -> None:
        self.duplicates = list(duplicates)
        self.calls: list[tuple[str, str, uuid.UUID]] = []

    async def invoice_supplier_findings(self, invoice: object, *, exclude: uuid.UUID) -> tuple[()]:
        return ()

    async def invoice_duplicates(
        self, *, seller_nip: str, number: str, exclude: uuid.UUID
    ) -> Sequence[uuid.UUID]:
        self.calls.append((seller_nip, number, exclude))
        return self.duplicates

    async def trainee_enrolments(self, *, trainee_number: str) -> Sequence[TraineeEnrolment]:
        return []

    async def course_known(self, *, course_code: str) -> bool:
        return False


def make_settings(data_dir: Path, examples_dir: Path, provider: LlmProvider = "fake") -> Settings:
    return Settings(
        postgres_password=SecretStr("x"),
        rabbitmq_password=SecretStr("x"),
        jwt_secret=SecretStr("j" * 32),
        webhook_hmac_secret=SecretStr("w" * 32),
        data_dir=data_dir,
        examples_dir=examples_dir,
        llm_provider=provider,
    )


# The content type intake stores for each extension it gives a file.
CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".xml": "application/xml",
    ".eml": "message/rfc822",
}


def store(
    data_dir: Path,
    data: bytes,
    extension: str,
    *,
    content_type: str | None = None,
    reference_date: date = REFERENCE,
) -> DocumentSnapshot:
    """The file stored as intake would; the content type follows the extension unless
    given (unknown extensions: `application/octet-stream`)."""
    if content_type is None:
        content_type = CONTENT_TYPES.get(extension, "application/octet-stream")
    sha = hashlib.sha256(data).hexdigest()
    stored = stored_path_for(sha, extension)
    target = data_dir / stored
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return DocumentSnapshot(
        id=uuid.uuid4(),
        sha256=sha,
        original_filename=f"upload{extension}",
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
        reference_date=reference_date,
        version=1,
        created_at=datetime(2026, 11, 23, 10, tzinfo=UTC),
    )


def apply(document: DocumentSnapshot, result: StageResult) -> DocumentSnapshot:
    assert isinstance(result, Advance), result
    return dataclasses.replace(
        document,
        status=result.status,
        version=document.version + 1,
        **result.updates.values(),
    )


class Pipeline:
    def __init__(self, settings: Settings, lookups: Lookups | None = None) -> None:
        self.settings = settings
        self.lookups = lookups or Lookups()
        self.handlers = build_handlers(settings)

    async def run(self, stage: Stage, document: DocumentSnapshot) -> StageResult:
        ctx = StageContext(
            stage=stage,
            attempt=1,
            correlation_id=uuid.uuid4(),
            settings=self.settings,
            lookups=self.lookups,
        )
        return await self.handlers[stage](ctx, document)

    async def until_stop(
        self, document: DocumentSnapshot
    ) -> tuple[DocumentSnapshot, dict[Stage, StageResult]]:
        """Run the stages in order until a result is not a plain advance."""
        results: dict[Stage, StageResult] = {}
        expected = {
            Stage.TEXT: DocumentStatus.TEXT_READY,
            Stage.CLASSIFY: DocumentStatus.CLASSIFIED,
            Stage.EXTRACT: DocumentStatus.EXTRACTED,
        }
        for stage in (Stage.TEXT, Stage.CLASSIFY, Stage.EXTRACT, Stage.VALIDATE):
            result = await self.run(stage, document)
            results[stage] = result
            if not isinstance(result, Advance):
                return document, results
            document = apply(document, result)
            if expected.get(stage) is not result.status:
                break
        return document, results


def failed(findings: Sequence[Finding]) -> list[Finding]:
    return [finding for finding in findings if not finding.passed]


def field_states(findings: Sequence[Finding]) -> dict[str, FieldState | None]:
    return {f.field or "": f.field_state for f in findings if f.code == FIELD_STATE}


def without_defects(expected: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in expected.items() if key != "defects"}


@pytest.fixture
def pipeline(tmp_path: Path) -> Pipeline:
    return Pipeline(make_settings(tmp_path / "data", EXAMPLES))


def make_pdf(lines: Sequence[str]) -> bytes:
    """A one-page PDF with `lines` in Helvetica (ASCII), or no text layer at all."""
    commands = " ".join(f"({line}) Tj 0 -14 Td" for line in lines)
    content = f"BT /F1 10 Tf 50 800 Td {commands} ET" if lines else ""
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        "/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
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


# ----------------------------------------------------------------- build_handlers


def test_build_handlers_has_every_stage(pipeline: Pipeline) -> None:
    # Stage 6 adds `export` (the invoice webhook).
    assert set(pipeline.handlers) == set(Stage)


# --------------------------------------------------------------- official samples


@pytest.mark.parametrize(("number", "reason"), sorted(OFFICIAL_REASONS.items()))
async def test_official_sample_through_the_stages(
    pipeline: Pipeline, tmp_path: Path, number: int, reason: str | None
) -> None:
    xml = (OFFICIAL_DIR / f"FA_3_Przyklad_{number}.xml").read_bytes()
    document = store(tmp_path / "data", xml, ".xml", content_type="application/xml")

    document, results = await pipeline.until_stop(document)

    assert (document.content_kind, document.source_text) == (ContentKind.XML, None)
    assert (document.doc_type, document.department) == (DocType.INVOICE, Department.ACCOUNTING)
    classify = results[Stage.CLASSIFY]
    assert isinstance(classify, Advance) and classify.model is None
    extract = results[Stage.EXTRACT]
    assert isinstance(extract, Advance)
    if reason is not None:
        assert extract.status is DocumentStatus.NEEDS_REVIEW
        (finding,) = extract.findings
        assert (finding.code, finding.kind, finding.passed) == (UNSUPPORTED_VARIANT, reason, False)
        assert Stage.VALIDATE not in results
        return
    # In scope: the only failed rule is the buyer (the MF samples' buyers are not us).
    assert extract.status is DocumentStatus.EXTRACTED
    validate = results[Stage.VALIDATE]
    assert isinstance(validate, Advance)
    assert validate.status is DocumentStatus.NEEDS_REVIEW
    assert [(f.code, f.kind, f.field) for f in failed(validate.findings)] == [
        ("buyer_organization", "not_organization", "buyer.nip"),
        (FIELD_STATE, None, "buyer.nip"),
    ]
    states = field_states(validate.findings)
    assert states.pop("buyer.nip") is FieldState.RULE_FAILED
    assert set(states.values()) == {FieldState.CONFIRMED}
    assert validate.updates.final is None


# --------------------------------------------------------------------- examples


def _manifest() -> list[dict[str, Any]]:
    if not (EXAMPLES / "manifest.jsonl").is_file():
        return []
    lines = (EXAMPLES / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


@needs_examples
@pytest.mark.parametrize(
    "entry",
    [entry for entry in _manifest() if entry["doc_type"] == "invoice"],
    ids=lambda entry: entry["path"],
)
async def test_committed_example_with_the_fake_provider(
    pipeline: Pipeline, tmp_path: Path, entry: dict[str, Any]
) -> None:
    path = EXAMPLES / entry["path"]
    document = store(tmp_path / "data", path.read_bytes(), path.suffix.lower())

    document, results = await pipeline.until_stop(document)

    expected = without_defects(entry["expected"])
    assert document.extracted == expected
    assert (document.doc_type, document.department) == (DocType.INVOICE, Department.ACCOUNTING)
    validate = results[Stage.VALIDATE]
    assert isinstance(validate, Advance)
    rule_failures = [f for f in failed(validate.findings) if f.code != FIELD_STATE]
    assert rule_failures == []
    if entry["form"] == "ksef_xml":
        assert document.content_kind is ContentKind.XML
        assert document.page_count is None
        assert results[Stage.EXTRACT].model is None
        assert validate.status is DocumentStatus.APPROVED
        assert validate.updates.final == expected
        assert set(field_states(validate.findings).values()) == {FieldState.CONFIRMED}
        return
    # PDF and image: the fake model answered; the values are grounded in the PDF text
    # layer or the OCR text of the image.
    assert results[Stage.CLASSIFY].model == "fake"
    assert results[Stage.EXTRACT].model == "fake"
    states = field_states(validate.findings)
    assert document.source_text is not None
    assert expected["number"] in document.source_text
    assert states["number"] is FieldState.CONFIRMED
    assert states["buyer.nip"] is FieldState.CONFIRMED
    if entry["form"] == "pdf":
        # Every value is in the text layer: approved without a person.
        assert document.content_kind is ContentKind.TEXT
        assert document.page_count == 1
        assert validate.status is DocumentStatus.APPROVED
        assert set(states.values()) == {FieldState.CONFIRMED}
        return
    # Images: Tesseract may misread a line name (example 0002: `g/m²` as `g/m?`), which
    # is then uncertain, and so are the short values of its row (quantity, rate), which
    # only a grounded row vouches for; never a rule failure, never another field.
    assert document.content_kind is ContentKind.IMAGE
    assert document.page_count == 1
    assert set(states.values()) <= {FieldState.CONFIRMED, FieldState.UNCERTAIN}
    uncertain = [path for path, state in states.items() if state is FieldState.UNCERTAIN]
    rows = {path.split(".", 1)[0] for path in uncertain}
    assert len(rows) <= 1, uncertain
    for row in rows:
        assert row.startswith("lines["), uncertain
        assert states[f"{row}.name"] is FieldState.UNCERTAIN, uncertain
    assert validate.status is (
        DocumentStatus.NEEDS_REVIEW if uncertain else DocumentStatus.APPROVED
    )


@needs_examples
async def test_duplicate_and_future_issue_date_on_an_example(tmp_path: Path) -> None:
    entry = next(e for e in _manifest() if e["form"] == "ksef_xml")
    other = uuid.uuid4()
    lookups = Lookups([other])
    pipeline = Pipeline(make_settings(tmp_path / "data", EXAMPLES), lookups)
    data = (EXAMPLES / entry["path"]).read_bytes()
    document = store(tmp_path / "data", data, ".xml", reference_date=date(2026, 9, 1))

    document, results = await pipeline.until_stop(document)

    validate = results[Stage.VALIDATE]
    assert isinstance(validate, Advance)
    assert validate.status is DocumentStatus.NEEDS_REVIEW
    expected = entry["expected"]
    assert lookups.calls == [(expected["seller"]["nip"], expected["number"], document.id)]
    rules = {f.code: f for f in failed(validate.findings) if f.code != FIELD_STATE}
    assert set(rules) == {"issue_date", "duplicate"}
    assert rules["duplicate"].params["document_ids"] == str(other)
    assert rules["issue_date"].field_state is FieldState.RULE_FAILED
    states = field_states(validate.findings)
    assert states["number"] is FieldState.RULE_FAILED
    assert states["issue_date"] is FieldState.RULE_FAILED
    assert states["seller.name"] is FieldState.CONFIRMED


# ------------------------------------------------------------- unknown and broken


async def test_unknown_pdf_goes_to_review(pipeline: Pipeline, tmp_path: Path) -> None:
    pdf = make_pdf(["Faktura VAT nr ZZ/999/2026", "Sprzedawca: Nieznana firma sp. z o.o."])
    document = store(tmp_path / "data", pdf, ".pdf", content_type="application/pdf")

    document, results = await pipeline.until_stop(document)

    assert document.content_kind is ContentKind.TEXT
    assert document.source_text is not None and "ZZ/999/2026" in document.source_text
    classify = results[Stage.CLASSIFY]
    assert isinstance(classify, Advance)
    assert (classify.status, classify.model) == (DocumentStatus.NEEDS_REVIEW, "fake")
    assert classify.updates.doc_type is DocType.UNKNOWN
    assert classify.findings == (Finding(code=FAKE_PROVIDER_UNKNOWN_FILE, passed=False),)


async def test_pdf_without_text_is_an_image(pipeline: Pipeline, tmp_path: Path) -> None:
    document = store(tmp_path / "data", make_pdf([]), ".pdf")
    result = await pipeline.run(Stage.TEXT, document)
    assert isinstance(result, Advance)
    assert (result.updates.content_kind, result.updates.source_text) == (ContentKind.IMAGE, None)


async def test_email_unknown_to_the_fake_provider_goes_to_a_person(
    pipeline: Pipeline, tmp_path: Path
) -> None:
    eml = (
        b"From: =?utf-8?q?Jan_Kowalski?= <jan@example.com>\r\n"
        b"To: biuro@wektra.example\r\n"
        b"Subject: =?iso-8859-2?q?Zapytanie_o_kurs_=B3=F3d=BC?=\r\n"
        b"MIME-Version: 1.0\r\n"
        b"Content-Type: text/plain; charset=iso-8859-2\r\n"
        b"Content-Transfer-Encoding: quoted-printable\r\n"
        b"\r\n"
        b"Dzie=F1 dobry,\r\nprosz=EA o informacj=EA.\x00\r\n"
    )
    document = store(tmp_path / "data", eml, ".eml", content_type="message/rfc822")

    document, results = await pipeline.until_stop(document)

    assert document.content_kind is ContentKind.EMAIL
    assert document.source_text is not None
    assert "Subject: Zapytanie o kurs łódź" in document.source_text
    assert "Dzień dobry,\nproszę o informację." in document.source_text
    assert "\x00" not in document.source_text
    assert (document.doc_type, document.department) == (
        DocType.CUSTOMER_EMAIL,
        Department.CUSTOMER_SERVICE,
    )
    extract = results[Stage.EXTRACT]
    assert isinstance(extract, Advance)
    assert extract.status is DocumentStatus.NEEDS_REVIEW
    # E-mails are extracted since stage 6; the fake provider does not know this one.
    assert [f.code for f in extract.findings] == [FAKE_PROVIDER_UNKNOWN_FILE]


async def test_html_only_email_is_read_as_text(pipeline: Pipeline, tmp_path: Path) -> None:
    eml = (
        b"From: a@example.com\r\nSubject: Hi\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
        b"<html><head><style>p{}</style></head><body><p>Hello <b>there</b></p>"
        b"<script>x()</script></body></html>\r\n"
    )
    result = await pipeline.run(Stage.TEXT, store(tmp_path / "data", eml, ".eml"))
    assert isinstance(result, Advance)
    assert result.updates.source_text == "From: a@example.com\nSubject: Hi\n\nHello there"


@pytest.mark.parametrize(
    ("data", "extension", "code"),
    [
        (b"just some text", ".txt", UNSUPPORTED_FILE_TYPE),
        (b"<?xml version='1.0'?><Order/>", ".xml", UNSUPPORTED_FILE_TYPE),
        (b"<Faktura><unclosed></Faktura>", ".xml", CORRUPT_FILE),
        (b'<!DOCTYPE Faktura [<!ENTITY e "x">]><Faktura>&e;</Faktura>', ".xml", CORRUPT_FILE),
        (b"%PDF-1.4\nthis is not a pdf", ".pdf", CORRUPT_FILE),
        # The bytes contradict the content type intake stored.
        (b"junk before %PDF-1.4\n", ".pdf", CORRUPT_FILE),
        (b"%PDF-1.4\n", ".jpg", CORRUPT_FILE),
        (b"\xff\xd8\xff\xe0rest", ".png", CORRUPT_FILE),
        (b"plain words", ".xml", CORRUPT_FILE),
        # Never decided by the bytes alone: XML stored under another type is unsupported.
        (b"<?xml version='1.0'?><Faktura/>", ".bin", UNSUPPORTED_FILE_TYPE),
    ],
)
async def test_text_stage_fails_on_bad_files(
    pipeline: Pipeline, tmp_path: Path, data: bytes, extension: str, code: str
) -> None:
    result = await pipeline.run(Stage.TEXT, store(tmp_path / "data", data, extension))
    assert isinstance(result, Fail)
    assert result.error_code == code


async def test_the_stored_content_type_decides_the_kind(pipeline: Pipeline, tmp_path: Path) -> None:
    pdf = make_pdf(["Faktura VAT nr 7/2026 " * 4])
    document = store(tmp_path / "data", pdf, ".bin", content_type="Application/PDF; x=1")
    result = await pipeline.run(Stage.TEXT, document)
    assert isinstance(result, Advance)
    assert result.updates.content_kind is ContentKind.TEXT
    assert result.updates.page_count == 1
    assert result.updates.source_text is not None and "7/2026" in result.updates.source_text


async def test_pdf_page_count_includes_pages_beyond_the_text_budget(
    pipeline: Pipeline, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pdf_layer, "MAX_PDF_TEXT_PAGES", 1)
    pdf = pypdfium2.PdfDocument.new()
    try:
        for _ in range(3):
            pdf.new_page(200, 300).close()
        data = io.BytesIO()
        pdf.save(data)
    finally:
        pdf.close()

    # In process so the test's page budget also applies in the reader.
    async def read(fn: Any, *args: object, time_limit: float) -> object:
        return fn(*args)

    monkeypatch.setattr(text_stage, "run_isolated", read)
    result = await pipeline.run(Stage.TEXT, store(tmp_path / "data", data.getvalue(), ".pdf"))
    assert isinstance(result, Advance)
    assert result.updates.page_count == 3


async def test_a_pdf_page_pdfium_refuses_is_a_corrupt_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(self: object) -> None:
        raise pypdfium2.PdfiumError("Failed to load text page.")

    monkeypatch.setattr(pypdfium2.PdfPage, "get_textpage", refuse)
    # In process here (the monkeypatch does not reach a child process).
    read = pdf_text(make_pdf(["x"]))
    assert read[0] == "corrupt"
    assert read[1].startswith("PDF page 1 cannot be read")


@pytest.mark.parametrize(
    ("error", "code"),
    [(IsolatedTimeout("slow"), STAGE_TIMEOUT), (IsolatedCrash("died"), UNEXPECTED_ERROR)],
)
async def test_a_stuck_or_crashed_pdf_reader_is_retried(
    pipeline: Pipeline,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    code: str,
) -> None:
    async def failing(*args: object, time_limit: float) -> object:
        raise error

    monkeypatch.setattr(text_stage, "run_isolated", failing)
    result = await pipeline.run(Stage.TEXT, store(tmp_path / "data", make_pdf(["x"]), ".pdf"))
    assert isinstance(result, Retry)
    assert result.error_code == code


async def test_a_pdf_that_hangs_does_not_block_the_next_one(
    pipeline: Pipeline, tmp_path: Path
) -> None:
    """The reader of a stuck file is killed; the next PDF is read as usual."""
    with pytest.raises(IsolatedTimeout):
        await run_isolated(time.sleep, 30, time_limit=0.5)
    pdf = make_pdf(["Faktura VAT nr 8/2026 " * 4])
    result = await pipeline.run(Stage.TEXT, store(tmp_path / "data", pdf, ".pdf"))
    assert isinstance(result, Advance)
    assert result.updates.content_kind is ContentKind.TEXT


def test_clean_text_replaces_lone_surrogates() -> None:
    assert clean_text("a\udcffb\ud800\r\nc\x00") == "a�b�\nc"


async def test_missing_file_is_retried(pipeline: Pipeline, tmp_path: Path) -> None:
    document = store(tmp_path / "data", b"%PDF-1.4", ".pdf")
    document.file_path(tmp_path / "data").unlink()
    result = await pipeline.run(Stage.TEXT, document)
    assert isinstance(result, Retry)
    assert result.error_code == FILE_NOT_FOUND


async def test_images_that_cannot_be_decoded_are_corrupt(
    pipeline: Pipeline, tmp_path: Path
) -> None:
    """The signature is right, the rest is not an image: OCR cannot decode it."""
    for data, extension in ((b"\xff\xd8\xff\xe0rest", ".jpg"), (b"\x89PNG\r\n\x1a\nrest", ".png")):
        result = await pipeline.run(Stage.TEXT, store(tmp_path / "data", data, extension))
        assert isinstance(result, Fail)
        assert result.error_code == CORRUPT_FILE


def blank_jpeg() -> bytes:
    """A valid JPEG without any text (OCR finds nothing)."""
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (400, 300), "white").save(buffer, format="JPEG")
    return buffer.getvalue()


# ------------------------------------------------------------ provider settings


async def test_unreachable_model_server_retries_model_stages_only(tmp_path: Path) -> None:
    settings = make_settings(tmp_path / "data", EXAMPLES, provider="lmstudio").model_copy(
        update={"lmstudio_base_url": "http://127.0.0.1:1/v1"}  # nothing listens there
    )
    pipeline = Pipeline(settings)
    pdf = store(tmp_path / "data", make_pdf(["Faktura VAT nr 1/2026 " * 4]), ".pdf")
    _, results = await pipeline.until_stop(pdf)
    result = results[Stage.CLASSIFY]
    assert isinstance(result, Retry)
    assert result.error_code == LLM_PROVIDER_UNAVAILABLE

    xml = (OFFICIAL_DIR / "FA_3_Przyklad_1.xml").read_bytes()
    document, results = await pipeline.until_stop(store(tmp_path / "data", xml, ".xml"))
    assert document.status is DocumentStatus.NEEDS_REVIEW  # buyer rule; no model involved
    assert Stage.VALIDATE in results


async def test_missing_manifest_fails_classification(tmp_path: Path) -> None:
    pipeline = Pipeline(make_settings(tmp_path / "data", tmp_path / "no-examples"))
    document = store(tmp_path / "data", blank_jpeg(), ".jpg")
    document, results = await pipeline.until_stop(document)
    result = results[Stage.CLASSIFY]
    assert isinstance(result, Fail)
    assert result.error_code == LLM_PROVIDER_NOT_CONFIGURED


# ------------------------------------------------------------------- validate


async def test_validate_refuses_data_that_is_not_an_invoice(
    pipeline: Pipeline, tmp_path: Path
) -> None:
    document = dataclasses.replace(
        store(tmp_path / "data", b"x", ".pdf"),
        status=DocumentStatus.EXTRACTED,
        doc_type=DocType.INVOICE,
        content_kind=ContentKind.TEXT,
        extracted={"number": "1"},
    )
    result = await pipeline.run(Stage.VALIDATE, document)
    assert isinstance(result, Fail)
    assert result.error_code == INVALID_STAGE_INPUT


async def test_our_official_sample_is_approved(pipeline: Pipeline, tmp_path: Path) -> None:
    """Sample 26 with the organisation as buyer and without its deposit settlement
    (`Rozliczenie`, an unsupported variant): every rule passes, every field confirmed."""
    sample = (OFFICIAL_DIR / "FA_3_Przyklad_26.xml").read_bytes()
    xml = re.sub(rb"<Rozliczenie>.*</Rozliczenie>", b"", sample)
    xml = xml.replace(b"<NIP>2222222222</NIP>", f"<NIP>{ORGANIZATION_NIP}</NIP>".encode())
    document, results = await pipeline.until_stop(store(tmp_path / "data", xml, ".xml"))
    assert document.status is DocumentStatus.APPROVED
    validate = results[Stage.VALIDATE]
    assert isinstance(validate, Advance)
    assert failed(validate.findings) == []
    assert validate.updates.final == document.extracted
