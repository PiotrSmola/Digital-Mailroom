"""The OpenAI-compatible provider (LM Studio, Ollama) against a stub server.

The stub is a tiny OpenAI-compatible HTTP server in a thread: it records every request
body and answers with scripted replies (content, HTTP errors, delays). The provider runs
behind the real classify and extract stage handlers, so these tests cover the requests
(model per role, schema, sampling), the corrections, the fallbacks and the mapping of
failures to Retry / Fail / NEEDS_REVIEW, without a model.
"""

import base64
import dataclasses
import hashlib
import io
import json
import threading
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from pydantic import SecretStr

from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department
from digital_mailroom.domain.document import ContentKind, DocType
from digital_mailroom.domain.organization import ORGANIZATION_NIP
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.llm import (
    INVALID_MODEL_ANSWER,
    LLM_REQUEST_REJECTED,
    OpenAICompatibleProvider,
    build_provider,
    openai_compatible,
    prompts,
)
from digital_mailroom.llm.schema import classification_schema, response_schema
from digital_mailroom.pipeline.contracts import (
    NO_EXTRACTOR_FOR_TYPE,
    UNKNOWN_DOC_TYPE,
    Advance,
    DocumentSnapshot,
    Fail,
    Retry,
    StageContext,
    StageResult,
    stored_path_for,
)
from digital_mailroom.pipeline.stages.classify import ClassifyStage
from digital_mailroom.pipeline.stages.codes import (
    CORRUPT_FILE,
    FILE_NOT_FOUND,
    INVALID_EXTRACTION,
    LLM_PROVIDER_NOT_CONFIGURED,
    LLM_PROVIDER_UNAVAILABLE,
)
from digital_mailroom.pipeline.stages.extract import ExtractStage

TEXT_MODEL = "test/text-model"
VISION_MODEL = "test/vision-model"
INVOICE_TEXT = "Faktura VAT nr FV/1/2026\nSprzedawca: Firma Testowa sp. z o.o.\nRazem 246,00 zł"

VALID_INVOICE: dict[str, Any] = {
    "number": "FV/1/2026",
    "issue_date": "2026-03-12",
    "sale_date": "2026-03-12",
    "place_of_issue": "Łódź",
    "currency": "PLN",
    "seller": {
        "name": "Firma Testowa sp. z o.o.",
        "nip": "1234563218",
        "address_line1": "ul. Prosta 1",
        "address_line2": "00-001 Warszawa",
        "country_code": "PL",
    },
    "buyer": {
        "name": "Centrum Szkoleń Zawodowych Wektra",
        "nip": ORGANIZATION_NIP,
        "address_line1": "ul. Wektorowa 12",
        "address_line2": "90-361 Łódź",
        "country_code": "PL",
    },
    "lines": [
        {
            "position": 1,
            "name": "Szkolenie BHP",
            "unit": "szt.",
            "quantity": "2",
            "unit_net_price": "100.00",
            "net_value": "200.00",
            "vat_rate": "23",
        }
    ],
    "rate_totals": [{"rate": "23", "net": "200.00", "vat": "46.00"}],
    "total_net": "200.00",
    "total_vat": "46.00",
    "total_gross": "246.00",
    "payment": {
        "due_date": "2026-03-26",
        "form": "6",
        "bank_account": "12345678901234567890123456",
        "paid": False,
        "payment_date": None,
    },
    "exemption_basis": None,
}


def invoice_json(**changes: Any) -> str:
    return json.dumps({**VALID_INVOICE, **changes}, ensure_ascii=False)


# ------------------------------------------------------------------------- stub server


@dataclasses.dataclass(frozen=True)
class Reply:
    content: str | None = None
    status: int = 200
    error: str = ""
    delay: float = 0.0
    finish_reason: str = "stop"
    reasoning: str | None = None  # `reasoning_content` beside the answer


class Stub:
    """Scripted answers for POST /v1/chat/completions; records the request bodies."""

    def __init__(self) -> None:
        self.replies: list[Reply] = []
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self.url = ""

    def queue(self, *replies: Reply | str) -> None:
        with self.lock:
            self.replies.extend(Reply(r) if isinstance(r, str) else r for r in replies)

    def next_reply(self, body: dict[str, Any]) -> Reply:
        with self.lock:
            self.requests.append(body)
            if not self.replies:
                return Reply(status=500, error="no scripted reply left")
            return self.replies.pop(0)


def _handler(stub: Stub) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
            if self.path != "/v1/chat/completions":
                self._send(404, {"error": {"message": f"unknown path {self.path}"}})
                return
            reply = stub.next_reply(body)
            if reply.delay:
                threading.Event().wait(reply.delay)
            if reply.status != 200:
                self._send(reply.status, {"error": {"message": reply.error}})
                return
            message: dict[str, Any] = {"role": "assistant", "content": reply.content}
            if reply.reasoning is not None:
                message["reasoning_content"] = reply.reasoning
            self._send(
                200,
                {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "created": 0,
                    "model": body.get("model", ""),
                    "choices": [
                        {
                            "index": 0,
                            "message": message,
                            "finish_reason": reply.finish_reason,
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                },
            )

        def _send(self, status: int, payload: dict[str, Any]) -> None:
            data = json.dumps(payload).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except OSError:  # the client gave up (timeout tests)
                pass

        def log_message(self, format: str, *args: object) -> None:
            pass

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: object, client_address: object) -> None:
        pass  # a client that hung up mid-reply is expected in the timeout tests


@pytest.fixture
def stub() -> Iterator[Stub]:
    stub = Stub()
    server = _Server(("127.0.0.1", 0), _handler(stub))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    stub.url = f"http://127.0.0.1:{server.server_port}/v1"
    try:
        yield stub
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# ----------------------------------------------------------------------------- helpers


class LogRecorder:
    """Stands in for the provider's logger; keeps the event names."""

    def __init__(self) -> None:
        self.events: list[str] = []

    def _record(self, event: str, **_: object) -> None:
        self.events.append(event)

    info = warning = _record


@pytest.fixture
def log_events(monkeypatch: pytest.MonkeyPatch) -> LogRecorder:
    recorder = LogRecorder()
    monkeypatch.setattr(openai_compatible, "logger", recorder)
    return recorder


def make_settings(tmp_path: Path, base_url: str, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "postgres_password": SecretStr("x"),
        "rabbitmq_password": SecretStr("x"),
        "jwt_secret": SecretStr("j" * 32),
        "webhook_hmac_secret": SecretStr("w" * 32),
        "data_dir": tmp_path / "data",
        "examples_dir": tmp_path / "no-examples",
        "llm_provider": "lmstudio",
        "lmstudio_base_url": base_url,
        "ollama_base_url": base_url,
        "llm_text_model": TEXT_MODEL,
        "llm_vision_model": VISION_MODEL,
        "llm_request_timeout_seconds": 10.0,
        # The text PDFs here are fake bytes; test_a_text_pdf_also_sends_its_page_images
        # covers the page images of a real one.
        "llm_pdf_page_images": False,
    }
    values.update(overrides)
    return Settings(**values)


@dataclasses.dataclass
class Stages:
    settings: Settings
    provider: OpenAICompatibleProvider
    classify: ClassifyStage
    extract: ExtractStage

    def ctx(self, stage: Stage) -> StageContext:
        return StageContext(
            stage=stage,
            attempt=1,
            correlation_id=uuid.uuid4(),
            settings=self.settings,
            lookups=None,  # type: ignore[arg-type]  # classify/extract never look up
        )

    async def run_classify(self, document: DocumentSnapshot) -> StageResult:
        return await self.classify(self.ctx(Stage.CLASSIFY), document)

    async def run_extract(self, document: DocumentSnapshot) -> StageResult:
        return await self.extract(self.ctx(Stage.EXTRACT), document)


@pytest.fixture
async def make_stages() -> AsyncIterator[Any]:
    created: list[OpenAICompatibleProvider] = []

    def factory(settings: Settings) -> Stages:
        provider = OpenAICompatibleProvider.from_settings(settings)
        created.append(provider)
        return Stages(
            settings, provider, ClassifyStage(lambda: provider), ExtractStage(lambda: provider)
        )

    yield factory
    for provider in created:
        await provider.aclose()


@pytest.fixture
def stages(make_stages: Any, stub: Stub, tmp_path: Path) -> Stages:
    result: Stages = make_stages(make_settings(tmp_path, stub.url))
    return result


def document(
    settings: Settings,
    data: bytes,
    extension: str,
    *,
    kind: ContentKind,
    text: str | None,
    doc_type: DocType | None = None,
) -> DocumentSnapshot:
    sha = hashlib.sha256(data).hexdigest()
    stored = stored_path_for(sha, extension)
    target = settings.data_dir / stored
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return DocumentSnapshot(
        id=uuid.uuid4(),
        sha256=sha,
        original_filename=f"upload{extension}",
        stored_path=stored,
        content_type="application/octet-stream",
        size_bytes=len(data),
        content_kind=kind,
        doc_type=doc_type,
        department=None,
        status=DocumentStatus.CLASSIFIED if doc_type else DocumentStatus.TEXT_READY,
        source_text=text,
        extracted=None,
        final=None,
        reference_date=date(2026, 11, 23),
        version=1,
        created_at=datetime(2026, 11, 23, 10, tzinfo=UTC),
    )


def text_pdf(settings: Settings, doc_type: DocType | None = None) -> DocumentSnapshot:
    return document(
        settings,
        b"%PDF-1.4 text " + uuid.uuid4().bytes,
        ".pdf",
        kind=ContentKind.TEXT,
        text=INVOICE_TEXT,
        doc_type=doc_type,
    )


def jpeg_bytes(width: int, height: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (250, 250, 250)).save(buffer, format="JPEG")
    return buffer.getvalue()


def scanned_pdf_bytes(pages: int) -> bytes:
    images = [Image.new("RGB", (595, 842), (255, 255, 255)) for _ in range(pages)]
    buffer = io.BytesIO()
    images[0].save(buffer, format="PDF", save_all=True, append_images=images[1:])
    return buffer.getvalue()


def user_content(request: dict[str, Any]) -> list[dict[str, Any]]:
    content = request["messages"][1]["content"]
    assert isinstance(content, list)
    return content


def images_of(request: dict[str, Any]) -> list[Image.Image]:
    prefix = "data:image/jpeg;base64,"
    images: list[Image.Image] = []
    for part in user_content(request):
        if part["type"] == "image_url":
            url = part["image_url"]["url"]
            assert url.startswith(prefix)
            images.append(Image.open(io.BytesIO(base64.b64decode(url.removeprefix(prefix)))))
    return images


def texts_of(request: dict[str, Any]) -> str:
    return "\n".join(part["text"] for part in user_content(request) if part["type"] == "text")


# ------------------------------------------------------------------- build_provider


@pytest.mark.parametrize("name", ["lmstudio", "ollama"])
async def test_build_provider_gives_the_openai_compatible_provider(
    tmp_path: Path, name: str
) -> None:
    settings = make_settings(
        tmp_path,
        "unused",
        llm_provider=name,
        lmstudio_base_url="http://lmstudio.test:1234/v1/",
        ollama_base_url="http://ollama.test:11434/v1",
    )
    provider = build_provider(settings)
    assert isinstance(provider, OpenAICompatibleProvider)
    try:
        assert provider.config.kind == name
        assert (
            provider.config.base_url
            == {
                "lmstudio": "http://lmstudio.test:1234/v1",
                "ollama": "http://ollama.test:11434/v1",
            }[name]
        )
        assert (provider.config.text_model, provider.config.vision_model) == (
            TEXT_MODEL,
            VISION_MODEL,
        )
        assert provider.name == TEXT_MODEL
    finally:
        await provider.aclose()


# ------------------------------------------------------------------------- classify


async def test_classify_sends_text_to_the_text_model_with_an_enum_schema(
    stages: Stages, stub: Stub
) -> None:
    stub.queue('{"doc_type": "invoice"}')
    result = await stages.run_classify(text_pdf(stages.settings))

    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.CLASSIFIED
    assert result.updates.doc_type is DocType.INVOICE
    assert result.updates.department is Department.ACCOUNTING
    assert result.model == TEXT_MODEL

    (request,) = stub.requests
    assert request["model"] == TEXT_MODEL
    assert request["temperature"] == 0
    assert request["seed"] == 0
    assert request["max_tokens"] == 64
    assert request["reasoning_effort"] == "none"  # LM Studio: thinking off
    response_format = request["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["schema"] == classification_schema()
    assert response_format["json_schema"]["strict"] is True
    assert response_format["json_schema"]["schema"]["properties"]["doc_type"]["enum"] == [
        "invoice",
        "trainee_request",
        "customer_email",
        "unknown",
    ]
    assert request["messages"][0]["role"] == "system"
    assert INVOICE_TEXT in texts_of(request)


async def test_the_model_choosing_unknown_goes_to_review(stages: Stages, stub: Stub) -> None:
    stub.queue('{"doc_type": "unknown"}')
    result = await stages.run_classify(text_pdf(stages.settings))

    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.NEEDS_REVIEW
    assert result.updates.doc_type is DocType.UNKNOWN
    assert [finding.code for finding in result.findings] == [UNKNOWN_DOC_TYPE]
    assert result.model == TEXT_MODEL


async def test_a_classification_outside_the_enum_is_corrected(stages: Stages, stub: Stub) -> None:
    stub.queue('{"doc_type": "faktura"}', '{"doc_type": "invoice"}')
    result = await stages.run_classify(text_pdf(stages.settings))

    assert isinstance(result, Advance)
    assert result.updates.doc_type is DocType.INVOICE
    _, second = stub.requests
    assert [message["role"] for message in second["messages"]] == [
        "system",
        "user",
        "assistant",
        "user",
    ]
    assert second["messages"][2]["content"] == '{"doc_type": "faktura"}'
    assert "'faktura'" in second["messages"][3]["content"]


async def test_a_classification_that_stays_invalid_goes_to_review(
    stages: Stages, stub: Stub
) -> None:
    stub.queue("I think it is an invoice.", '{"doc_type": "rachunek"}', "nie wiem")
    result = await stages.run_classify(text_pdf(stages.settings))

    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.NEEDS_REVIEW
    assert [finding.code for finding in result.findings] == [INVALID_MODEL_ANSWER]
    assert len(stub.requests) == 3  # the answer and two corrections


async def test_reasoning_and_a_bare_word_are_understood(stages: Stages, stub: Stub) -> None:
    stub.queue('<think>Numer, NIP, kwoty: to faktura.</think>\n{"doc_type": "invoice"}')
    result = await stages.run_classify(text_pdf(stages.settings))
    assert isinstance(result, Advance)
    assert result.updates.doc_type is DocType.INVOICE

    stub.queue("Customer_Email")
    result = await stages.run_classify(text_pdf(stages.settings))
    assert isinstance(result, Advance)
    assert result.updates.doc_type is DocType.CUSTOMER_EMAIL


async def test_an_image_goes_to_the_vision_model_resized_with_its_ocr_text(
    stages: Stages, stub: Stub
) -> None:
    photo = document(
        stages.settings,
        jpeg_bytes(4000, 3000),
        ".jpg",
        kind=ContentKind.IMAGE,
        text="FAKTURA VAT nr 7/2026 (OCR)",
    )
    stub.queue('{"doc_type": "invoice"}')
    result = await stages.run_classify(photo)

    assert isinstance(result, Advance)
    assert result.model == VISION_MODEL
    (request,) = stub.requests
    assert request["model"] == VISION_MODEL
    (image,) = images_of(request)
    assert max(image.size) == stages.settings.llm_image_max_side
    assert image.size == (1600, 1200)
    assert "FAKTURA VAT nr 7/2026 (OCR)" in texts_of(request)
    assert "may contain errors" in texts_of(request)


async def test_a_scanned_pdf_is_rendered_page_by_page(
    make_stages: Any, stub: Stub, tmp_path: Path
) -> None:
    stages: Stages = make_stages(make_settings(tmp_path, stub.url, llm_max_pages=2))
    scan = document(
        stages.settings,
        scanned_pdf_bytes(pages=4),
        ".pdf",
        kind=ContentKind.IMAGE,
        text=None,
        doc_type=DocType.INVOICE,
    )
    stub.queue('{"doc_type": "invoice"}', invoice_json())

    assert isinstance(await stages.run_classify(scan), Advance)
    assert isinstance(await stages.run_extract(scan), Advance)

    classify_request, extract_request = stub.requests
    assert len(images_of(classify_request)) == 1  # classification needs the first page
    pages = images_of(extract_request)
    assert len(pages) == 2  # LLM_MAX_PAGES
    assert all(max(page.size) <= 1600 for page in pages)
    assert "may contain errors" not in texts_of(extract_request)  # no OCR text given


async def test_an_unreadable_image_is_a_corrupt_file(stages: Stages, stub: Stub) -> None:
    broken = document(
        stages.settings,
        b"\xff\xd8\xff\xe0 not really a jpeg",
        ".jpg",
        kind=ContentKind.IMAGE,
        text=None,
    )
    result = await stages.run_classify(broken)

    assert isinstance(result, Fail)
    assert result.error_code == CORRUPT_FILE
    assert result.model == VISION_MODEL
    assert stub.requests == []


async def test_a_missing_file_is_retried(stages: Stages, stub: Stub) -> None:
    photo = document(stages.settings, jpeg_bytes(10, 10), ".jpg", kind=ContentKind.IMAGE, text=None)
    photo.file_path(stages.settings.data_dir).unlink()
    result = await stages.run_classify(photo)

    assert isinstance(result, Retry)
    assert result.error_code == FILE_NOT_FOUND


# -------------------------------------------------------------------------- extract


async def test_extract_validates_the_answer_and_stores_the_invoice(
    stages: Stages, stub: Stub
) -> None:
    stub.queue(invoice_json())
    result = await stages.run_extract(text_pdf(stages.settings, DocType.INVOICE))

    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.EXTRACTED
    assert result.model == TEXT_MODEL
    assert result.updates.extracted == Invoice.model_validate(VALID_INVOICE).model_dump(mode="json")
    (request,) = stub.requests
    assert request["model"] == TEXT_MODEL
    assert request["temperature"] == 0
    assert request["max_tokens"] == 4096
    json_schema = request["response_format"]["json_schema"]
    assert json_schema["name"] == "invoice"
    assert json_schema["schema"] == response_schema(Invoice)
    assert "Faktura VAT" in request["messages"][0]["content"]


async def test_an_answer_the_schema_refuses_is_sent_back_with_the_errors(
    stages: Stages, stub: Stub
) -> None:
    wrong = invoice_json(seller={**VALID_INVOICE["seller"], "nip": "PL 123-456-32-18"})
    stub.queue(wrong, invoice_json())
    result = await stages.run_extract(text_pdf(stages.settings, DocType.INVOICE))

    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.EXTRACTED
    first, second = stub.requests
    assert second["messages"][2] == {"role": "assistant", "content": wrong}
    correction = second["messages"][3]["content"]
    assert "seller.nip" in correction
    assert "PL 123-456-32-18" in correction
    assert second["response_format"] == first["response_format"]


async def test_an_answer_that_stays_invalid_goes_to_review_with_the_messages(
    stages: Stages, stub: Stub
) -> None:
    stub.queue(*[invoice_json(total_gross="1 234,50")] * 3)
    result = await stages.run_extract(text_pdf(stages.settings, DocType.INVOICE))

    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.NEEDS_REVIEW
    assert result.model == TEXT_MODEL
    (finding,) = result.findings
    assert (finding.code, finding.kind) == (INVALID_EXTRACTION, "model")
    assert "total_gross" in finding.params["problems"]
    assert len(stub.requests) == 3


async def test_an_answer_that_is_never_json_goes_to_review(stages: Stages, stub: Stub) -> None:
    stub.queue(
        Reply("Faktura numer FV/1/2026, kwota", finish_reason="length"),
        "Nie mogę odczytać",
        "[1, 2]",
    )
    result = await stages.run_extract(text_pdf(stages.settings, DocType.INVOICE))

    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.NEEDS_REVIEW
    (finding,) = result.findings
    assert finding.code == INVALID_MODEL_ANSWER
    assert "one JSON object" in finding.params["problems"]
    first_correction = stub.requests[1]["messages"][3]["content"]
    assert "token limit" in first_correction


async def test_an_empty_answer_after_reasoning_is_corrected(stages: Stages, stub: Stub) -> None:
    # A thinking model that spent max_tokens on reasoning answers with empty content.
    stub.queue(
        Reply("", finish_reason="length", reasoning="Let me look at the seller... " * 50),
        invoice_json(),
    )
    result = await stages.run_extract(text_pdf(stages.settings, DocType.INVOICE))

    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.EXTRACTED
    correction = stub.requests[1]["messages"][3]["content"]
    assert "only reasoning came back" in correction


async def test_no_corrections_when_they_are_switched_off(
    make_stages: Any, stub: Stub, tmp_path: Path
) -> None:
    stages: Stages = make_stages(make_settings(tmp_path, stub.url, llm_correction_attempts=0))
    stub.queue(invoice_json(issue_date="12.03.2026"))
    result = await stages.run_extract(text_pdf(stages.settings, DocType.INVOICE))

    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.NEEDS_REVIEW
    assert len(stub.requests) == 1


async def test_json_around_prose_is_read_and_logged(
    stages: Stages, stub: Stub, log_events: LogRecorder
) -> None:
    stub.queue(f"Oto dane faktury:\n```json\n{invoice_json()}\n```\nCzy coś jeszcze?")
    result = await stages.run_extract(text_pdf(stages.settings, DocType.INVOICE))

    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.EXTRACTED
    assert "llm_answer_not_plain_json" in log_events.events


async def test_amounts_written_as_json_numbers_are_exact(stages: Stages, stub: Stub) -> None:
    answer = invoice_json().replace('"total_gross": "246.00"', '"total_gross": 246.0')
    stub.queue(answer)
    result = await stages.run_extract(text_pdf(stages.settings, DocType.INVOICE))

    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.EXTRACTED
    assert result.updates.extracted is not None
    assert result.updates.extracted["total_gross"] == "246.00"


async def test_a_server_that_refuses_the_schema_gets_it_in_the_prompt(
    stages: Stages, stub: Stub, log_events: LogRecorder
) -> None:
    stub.queue(
        Reply(status=400, error="'response_format.type' must be 'json_object' or 'text'"),
        invoice_json(),
        invoice_json(number="FV/2/2026"),
    )
    first = await stages.run_extract(text_pdf(stages.settings, DocType.INVOICE))
    second = await stages.run_extract(text_pdf(stages.settings, DocType.INVOICE))

    assert isinstance(first, Advance) and first.status is DocumentStatus.EXTRACTED
    assert isinstance(second, Advance) and second.status is DocumentStatus.EXTRACTED
    refused, retried, later = stub.requests
    assert "response_format" in refused
    for request in (retried, later):  # remembered for this model
        assert "response_format" not in request
        assert '"total_gross"' in request["messages"][0]["content"]  # the schema
    assert log_events.events.count("llm_structured_output_unsupported") == 1


async def test_other_document_types_have_no_extractor_yet(stages: Stages, stub: Stub) -> None:
    result = await stages.run_extract(text_pdf(stages.settings, DocType.TRAINEE_REQUEST))

    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.NEEDS_REVIEW
    assert [finding.code for finding in result.findings] == [NO_EXTRACTOR_FOR_TYPE]
    assert stub.requests == []


async def test_reasoning_effort_adds_its_budget_to_max_tokens(
    make_stages: Any, stub: Stub, tmp_path: Path
) -> None:
    stages: Stages = make_stages(
        make_settings(tmp_path, stub.url, llm_reasoning_effort="medium", llm_max_tokens=1000)
    )
    stub.queue(invoice_json())
    await stages.run_extract(text_pdf(stages.settings, DocType.INVOICE))

    (request,) = stub.requests
    assert request["max_tokens"] == 1000 + 4096
    assert request["reasoning_effort"] == "medium"


async def test_ollama_gets_reasoning_effort_none_to_switch_thinking_off(
    make_stages: Any, stub: Stub, tmp_path: Path
) -> None:
    # Ollama maps "none" to `think: false`; without it a thinking model thinks.
    stages: Stages = make_stages(make_settings(tmp_path, stub.url, llm_provider="ollama"))
    stub.queue('{"doc_type": "invoice"}')
    await stages.run_classify(text_pdf(stages.settings))

    (request,) = stub.requests
    assert request["reasoning_effort"] == "none"


async def test_a_text_pdf_also_sends_its_page_images(
    make_stages: Any, stub: Stub, tmp_path: Path
) -> None:
    stages: Stages = make_stages(make_settings(tmp_path, stub.url, llm_pdf_page_images=True))
    pdf = document(
        stages.settings,
        scanned_pdf_bytes(pages=1),
        ".pdf",
        kind=ContentKind.TEXT,
        text=INVOICE_TEXT,
        doc_type=DocType.INVOICE,
    )
    stub.queue('{"doc_type": "invoice"}', invoice_json())
    await stages.run_classify(pdf)
    result = await stages.run_extract(pdf)

    assert isinstance(result, Advance)
    assert result.model == VISION_MODEL
    classify_request, extract_request = stub.requests
    assert classify_request["model"] == TEXT_MODEL  # classification: the text is enough
    assert images_of(classify_request) == []
    assert extract_request["model"] == VISION_MODEL
    assert len(images_of(extract_request)) == 1
    assert INVOICE_TEXT in texts_of(extract_request)
    sent = texts_of(extract_request)
    # The images are the source; the text layer is only a hint (it need not match them).
    assert prompts.TEXT_LAYER_INTRO in sent
    assert "exact characters" not in sent
    assert "only as a hint" in sent and "the images are right" in sent


async def test_long_text_is_cut(make_stages: Any, stub: Stub, tmp_path: Path) -> None:
    stages: Stages = make_stages(make_settings(tmp_path, stub.url, llm_max_text_chars=1000))
    long_text = "\n".join(f"pozycja {number} " + "x" * 40 for number in range(200))
    pdf = document(
        stages.settings,
        b"%PDF-1.4 long",
        ".pdf",
        kind=ContentKind.TEXT,
        text=long_text,
        doc_type=DocType.INVOICE,
    )
    stub.queue(invoice_json())
    await stages.run_extract(pdf)

    sent = texts_of(stub.requests[0])
    assert "the rest of the document is cut off" in sent
    assert len(sent) < 1200


# ----------------------------------------------------------------- failures and timeouts


@pytest.mark.parametrize(
    ("reply", "result_type", "code"),
    [
        (Reply(status=500, error="model crashed"), Retry, LLM_PROVIDER_UNAVAILABLE),
        (Reply(status=503, error="busy"), Retry, LLM_PROVIDER_UNAVAILABLE),
        (Reply(status=429, error="slow down"), Retry, LLM_PROVIDER_UNAVAILABLE),
        (
            Reply(status=404, error="model 'test/text-model' not found"),
            Fail,
            LLM_PROVIDER_NOT_CONFIGURED,
        ),
        (
            Reply(status=400, error="No models loaded. Please load a model."),
            Fail,
            LLM_PROVIDER_NOT_CONFIGURED,
        ),
        (Reply(status=401, error="invalid api key"), Fail, LLM_PROVIDER_NOT_CONFIGURED),
        (
            Reply(status=400, error="the request exceeds the available context size"),
            Fail,
            LLM_REQUEST_REJECTED,
        ),
    ],
)
async def test_http_errors_map_to_retry_or_fail(
    stages: Stages, stub: Stub, reply: Reply, result_type: type[Retry | Fail], code: str
) -> None:
    stub.queue(reply)
    result = await stages.run_classify(text_pdf(stages.settings))

    assert isinstance(result, result_type)
    assert result.error_code == code
    assert result.model == TEXT_MODEL
    assert len(stub.requests) == 1  # no SDK retries: the pipeline's retry queue does that


async def test_a_request_timeout_is_retried(make_stages: Any, stub: Stub, tmp_path: Path) -> None:
    stages: Stages = make_stages(make_settings(tmp_path, stub.url, llm_request_timeout_seconds=0.5))
    stub.queue(Reply('{"doc_type": "invoice"}', delay=3))
    result = await stages.run_classify(text_pdf(stages.settings))

    assert isinstance(result, Retry)
    assert result.error_code == LLM_PROVIDER_UNAVAILABLE
    assert "within 0.5 s" in result.message
    assert result.model == TEXT_MODEL


async def test_the_stage_timeout_bounds_the_request(
    make_stages: Any, stub: Stub, tmp_path: Path
) -> None:
    # 11 s stage timeout - 10 s margin = 1 s for the model, although a request may take 10.
    stages: Stages = make_stages(make_settings(tmp_path, stub.url, stage_timeout_classify=11.0))
    stub.queue(Reply('{"doc_type": "invoice"}', delay=4))
    result = await stages.run_classify(text_pdf(stages.settings))

    assert isinstance(result, Retry)
    assert result.error_code == LLM_PROVIDER_UNAVAILABLE


async def test_no_correction_starts_after_the_deadline(
    make_stages: Any, stub: Stub, tmp_path: Path
) -> None:
    # 1.5 s for the model; the first answer takes 1 s: a second one would not fit.
    stages: Stages = make_stages(make_settings(tmp_path, stub.url, stage_timeout_extract=11.5))
    stub.queue(Reply(invoice_json(issue_date="12.03.2026"), delay=1.0), invoice_json())
    result = await stages.run_extract(text_pdf(stages.settings, DocType.INVOICE))

    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.NEEDS_REVIEW
    assert len(stub.requests) == 1


async def test_connection_refused_is_retried(make_stages: Any, tmp_path: Path) -> None:
    stages: Stages = make_stages(make_settings(tmp_path, "http://127.0.0.1:1/v1"))
    result = await stages.run_classify(text_pdf(stages.settings))

    assert isinstance(result, Retry)
    assert result.error_code == LLM_PROVIDER_UNAVAILABLE
    assert "cannot reach http://127.0.0.1:1/v1" in result.message
