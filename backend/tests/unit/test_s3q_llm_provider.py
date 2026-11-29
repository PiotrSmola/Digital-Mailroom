"""Gap tests of the OpenAI-compatible provider against a stub server (QA of stage 3).

The stub records every request body and answers with scripted replies. Covered here:
the schema actually sent (strict, no `$ref`, every property required, optional ones
nullable), the correction loop limits and the deadline, an empty answer with only
reasoning, fenced JSON, the schema-refused fallback remembered per model, the HTTP status
mapping table, `reasoning_effort` for LM Studio and Ollama, and the model id on results.
"""

import asyncio
import dataclasses
import io
import json
import threading
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from pydantic import SecretStr

from digital_mailroom.config import Settings
from digital_mailroom.domain.document import ContentKind, DocType
from digital_mailroom.domain.organization import ORGANIZATION_NIP
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.llm import (
    INVALID_MODEL_ANSWER,
    LLM_REQUEST_REJECTED,
    LlmError,
    ModelInput,
    OpenAICompatibleProvider,
    ProviderUnavailable,
    openai_compatible,
)
from digital_mailroom.llm.schema import classification_schema, response_schema
from digital_mailroom.pipeline.contracts import (
    Advance,
    DocumentSnapshot,
    Fail,
    Retry,
    StageContext,
    StageResult,
)
from digital_mailroom.pipeline.stages.classify import ClassifyStage
from digital_mailroom.pipeline.stages.codes import (
    INVALID_EXTRACTION,
    LLM_PROVIDER_NOT_CONFIGURED,
    LLM_PROVIDER_UNAVAILABLE,
)
from digital_mailroom.pipeline.stages.extract import ExtractStage

TEXT_MODEL = "s3q/text-model"
VISION_MODEL = "s3q/vision-model"
TEXT = "Faktura VAT nr FV/1/2026\nSprzedawca: Firma Testowa sp. z o.o.\nRazem 246,00 zł"

VALID: dict[str, Any] = {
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
VALID_JSON = json.dumps(VALID, ensure_ascii=False)
BROKEN_JSON = json.dumps({**VALID, "issue_date": "12.03.2026"})  # not an ISO date
INVOICE_ANSWER = '{"doc_type": "invoice"}'


# ------------------------------------------------------------------------- stub server


@dataclasses.dataclass(frozen=True)
class Reply:
    content: str | None = None
    status: int = 200
    error: str = ""
    delay: float = 0.0
    finish_reason: str = "stop"
    reasoning: str | None = None
    raw: bytes | None = None  # a non-JSON body (a proxy's error page)
    no_choices: bool = False


class Stub:
    def __init__(self) -> None:
        self.replies: list[Reply] = []
        self.requests: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []
        self.lock = threading.Lock()
        self.url = ""

    def queue(self, *replies: Reply | str) -> None:
        with self.lock:
            self.replies.extend(Reply(r) if isinstance(r, str) else r for r in replies)

    def next_reply(self, body: dict[str, Any], headers: dict[str, str]) -> Reply:
        with self.lock:
            self.requests.append(body)
            self.headers.append(headers)
            if not self.replies:
                return Reply(status=500, error="no scripted reply left")
            return self.replies.pop(0)


def _handler(stub: Stub) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
            reply = stub.next_reply(body, {k.lower(): v for k, v in self.headers.items()})
            if reply.delay:
                threading.Event().wait(reply.delay)
            if reply.raw is not None:
                self._send(reply.status, reply.raw, "text/html")
                return
            if reply.status != 200:
                error_payload: dict[str, Any] = {"error": {"message": reply.error}}
                self._send(reply.status, json.dumps(error_payload).encode())
                return
            message: dict[str, Any] = {"role": "assistant", "content": reply.content}
            if reply.reasoning is not None:
                message["reasoning_content"] = reply.reasoning
            choices = (
                []
                if reply.no_choices
                else [{"index": 0, "message": message, "finish_reason": reply.finish_reason}]
            )
            payload: dict[str, Any] = {
                "id": "chatcmpl-s3q",
                "object": "chat.completion",
                "created": 0,
                "model": body.get("model", ""),
                "choices": choices,
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }
            self._send(200, json.dumps(payload).encode())

        def _send(self, status: int, data: bytes, content_type: str = "application/json") -> None:
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                pass

        def log_message(self, format: str, *args: object) -> None:
            pass

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: object, client_address: object) -> None:
        pass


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


class Events:
    def __init__(self) -> None:
        self.names: list[str] = []
        self.fields: list[dict[str, object]] = []

    def _record(self, event: str, **fields: object) -> None:
        self.names.append(event)
        self.fields.append(fields)

    def fields_of(self, event: str) -> list[dict[str, object]]:
        return [f for name, f in zip(self.names, self.fields, strict=True) if name == event]

    info = warning = _record


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> Events:
    recorder = Events()
    monkeypatch.setattr(openai_compatible, "logger", recorder)
    return recorder


def make_settings(tmp_path: Path, base_url: str, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "postgres_password": SecretStr("x"),
        "rabbitmq_password": SecretStr("x"),
        "jwt_secret": SecretStr("j" * 32),
        "webhook_hmac_secret": SecretStr("w" * 32),
        "data_dir": tmp_path / "data",
        "examples_dir": tmp_path / "none",
        "llm_provider": "lmstudio",
        "lmstudio_base_url": base_url,
        "ollama_base_url": base_url,
        "llm_text_model": TEXT_MODEL,
        "llm_vision_model": VISION_MODEL,
        "llm_request_timeout_seconds": 10.0,
        "llm_pdf_page_images": False,
    }
    values.update(overrides)
    return Settings(**values)


@dataclasses.dataclass
class Rig:
    settings: Settings
    provider: OpenAICompatibleProvider
    classify: ClassifyStage
    extract: ExtractStage
    tmp_path: Path

    def ctx(self, stage: Stage) -> StageContext:
        return StageContext(
            stage=stage,
            attempt=1,
            correlation_id=uuid.uuid4(),
            settings=self.settings,
            lookups=None,  # type: ignore[arg-type]
        )

    def snapshot(
        self,
        *,
        kind: ContentKind = ContentKind.TEXT,
        text: str | None = TEXT,
        doc_type: DocType | None = None,
        data: bytes | None = None,
        extension: str = ".pdf",
    ) -> DocumentSnapshot:
        from datetime import UTC, date, datetime

        from digital_mailroom.pipeline.contracts import stored_path_for

        content = data if data is not None else b"%PDF-1.4 " + uuid.uuid4().bytes
        sha = uuid.uuid4().hex + uuid.uuid4().hex
        stored = stored_path_for(sha, extension)
        target = self.settings.data_dir / stored
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return DocumentSnapshot(
            id=uuid.uuid4(),
            sha256=sha,
            original_filename=f"f{extension}",
            stored_path=stored,
            content_type="application/octet-stream",
            size_bytes=len(content),
            content_kind=kind,
            doc_type=doc_type,
            department=None,
            status=DocumentStatus.CLASSIFIED if doc_type else DocumentStatus.TEXT_READY,
            source_text=text,
            extracted=None,
            final=None,
            reference_date=date(2026, 11, 23),
            version=1,
            created_at=datetime(2026, 11, 23, tzinfo=UTC),
        )

    def image(self, doc_type: DocType | None = None, text: str | None = TEXT) -> DocumentSnapshot:
        buffer = io.BytesIO()
        Image.new("RGB", (400, 600), (250, 250, 250)).save(buffer, format="JPEG")
        return self.snapshot(
            kind=ContentKind.IMAGE,
            text=text,
            doc_type=doc_type,
            data=buffer.getvalue(),
            extension=".jpg",
        )

    def model_input(self, document: DocumentSnapshot, deadline: float | None = None) -> ModelInput:
        return ModelInput(
            sha256=document.sha256,
            content_kind=document.content_kind,
            source_text=document.source_text,
            file_path=document.file_path(self.settings.data_dir),
            deadline=deadline,
        )

    async def run_classify(self, document: DocumentSnapshot) -> StageResult:
        return await self.classify(self.ctx(Stage.CLASSIFY), document)

    async def run_extract(self, document: DocumentSnapshot) -> StageResult:
        return await self.extract(self.ctx(Stage.EXTRACT), document)


@pytest.fixture
async def make_rig(tmp_path: Path) -> AsyncIterator[Any]:
    created: list[OpenAICompatibleProvider] = []

    def factory(url: str, **overrides: Any) -> Rig:
        settings = make_settings(tmp_path, url, **overrides)
        provider = OpenAICompatibleProvider.from_settings(settings)
        created.append(provider)
        return Rig(
            settings, provider, ClassifyStage(lambda: provider), ExtractStage(lambda: provider),
            tmp_path,
        )  # fmt: skip

    yield factory
    for provider in created:
        await provider.aclose()


@pytest.fixture
def rig(make_rig: Any, stub: Stub) -> Rig:
    result: Rig = make_rig(stub.url)
    return result


# ------------------------------------------------------------------------- the schema


def _walk(node: Any, path: str = "") -> Iterator[tuple[str, dict[str, Any]]]:
    if isinstance(node, dict):
        yield path, node
        for key, value in node.items():
            yield from _walk(value, f"{path}/{key}")
    elif isinstance(node, list):
        for index, item in enumerate(node):
            yield from _walk(item, f"{path}[{index}]")


def _allows_null(schema: dict[str, Any]) -> bool:
    if schema.get("type") == "null" or "null" in (schema.get("type") or []):
        return True
    return any(_allows_null(option) for option in schema.get("anyOf", []))


async def test_the_extraction_request_carries_a_strict_inlined_all_required_schema(
    rig: Rig, stub: Stub
) -> None:
    stub.queue(VALID_JSON)
    await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE))

    (request,) = stub.requests
    response_format = request["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["strict"] is True
    assert response_format["json_schema"]["name"] == "invoice"
    schema = response_format["json_schema"]["schema"]
    assert schema == response_schema(Invoice)

    objects = [(p, n) for p, n in _walk(schema) if n.get("type") == "object" or "properties" in n]
    assert len(objects) == 6  # invoice, seller, buyer, a line, a rate total, payment
    for path, node in _walk(schema):
        assert "$ref" not in node and "$defs" not in node, path
        assert "title" not in node or path.endswith("/properties"), path
        assert "default" not in node or path.endswith("/properties"), path
    for path, node in objects:
        properties = node["properties"]
        assert node["required"] == list(properties), path  # every property, in order
        assert node["additionalProperties"] is False, path

    properties = schema["properties"]
    # Optional fields are explicit nulls; required ones can not be null.
    assert _allows_null(properties["exemption_basis"])
    assert _allows_null(properties["payment"]["properties"]["payment_date"])
    assert _allows_null(properties["sale_date"]) == _allows_null(
        Invoice.model_json_schema()["properties"]["sale_date"]
    )
    for name in ("number", "issue_date", "total_gross", "seller", "buyer", "lines"):
        assert not _allows_null(properties[name]), name
    assert properties["lines"]["type"] == "array"
    assert properties["lines"]["items"]["properties"]["name"]["type"] == "string"
    # Strings with a pattern carry no length limits (llama.cpp grammars).
    for path, node in _walk(schema):
        if "pattern" in node:
            assert "minLength" not in node and "maxLength" not in node, path


async def test_the_valid_invoice_data_fits_the_schema_we_send() -> None:
    """The schema allows what the model must write: explicit nulls, no extra keys."""
    schema = response_schema(Invoice)
    assert set(schema["required"]) == set(VALID)
    assert set(schema["properties"]) == set(VALID)
    assert set(schema["properties"]["payment"]["properties"]) == set(VALID["payment"])
    assert set(schema["properties"]["buyer"]["properties"]) == set(VALID["buyer"])
    assert set(schema["properties"]["lines"]["items"]["properties"]) == set(VALID["lines"][0])


async def test_the_classification_request_carries_the_enum_schema(rig: Rig, stub: Stub) -> None:
    stub.queue(INVOICE_ANSWER)
    await rig.run_classify(rig.snapshot())

    (request,) = stub.requests
    json_schema = request["response_format"]["json_schema"]
    assert json_schema["strict"] is True
    assert json_schema["name"] == "classification"
    assert json_schema["schema"] == classification_schema()
    assert json_schema["schema"]["required"] == ["doc_type"]
    assert set(json_schema["schema"]["properties"]["doc_type"]["enum"]) == {
        t.value for t in DocType
    }
    assert request["temperature"] == 0
    assert request["seed"] == rig.settings.llm_seed


# ------------------------------------------------------------ corrections and deadline


@pytest.mark.parametrize("attempts", [0, 1, 2, 4])
async def test_corrections_stop_after_the_configured_number(
    make_rig: Any, stub: Stub, attempts: int
) -> None:
    rig: Rig = make_rig(stub.url, llm_correction_attempts=attempts)
    stub.queue(*[BROKEN_JSON] * 10)
    result = await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE))

    assert len(stub.requests) == attempts + 1
    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.NEEDS_REVIEW
    assert result.findings[0].code == INVALID_EXTRACTION
    # Each correction keeps the conversation: system, user, then (answer, complaint) pairs.
    for index, request in enumerate(stub.requests):
        roles = [message["role"] for message in request["messages"]]
        assert roles == ["system", "user"] + ["assistant", "user"] * index
    if attempts:
        complaint = stub.requests[1]["messages"][-1]["content"]
        assert "issue_date" in complaint


async def test_a_late_valid_answer_is_accepted_within_the_limit(make_rig: Any, stub: Stub) -> None:
    rig: Rig = make_rig(stub.url, llm_correction_attempts=3)
    stub.queue(BROKEN_JSON, "not json at all", "{}", VALID_JSON)
    result = await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE))

    assert len(stub.requests) == 4
    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.EXTRACTED
    assert result.model == TEXT_MODEL


async def test_classification_corrections_stop_too(make_rig: Any, stub: Stub) -> None:
    rig: Rig = make_rig(stub.url, llm_correction_attempts=1)
    stub.queue('{"doc_type": "receipt"}', '{"doc_type": "menu"}', INVOICE_ANSWER)
    result = await rig.run_classify(rig.snapshot())

    assert len(stub.requests) == 2
    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.NEEDS_REVIEW
    assert result.findings[0].code == INVALID_MODEL_ANSWER
    assert result.model == TEXT_MODEL


async def test_the_deadline_bounds_a_slow_first_request(make_rig: Any, stub: Stub) -> None:
    # 12 s stage timeout - 10 s margin = 2 s for the model; the server answers in 6 s.
    rig: Rig = make_rig(stub.url, stage_timeout_extract=12.0)
    stub.queue(Reply(VALID_JSON, delay=6))
    started = time.monotonic()
    result = await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE))

    assert time.monotonic() - started < 4.5
    assert isinstance(result, Retry)
    assert result.error_code == LLM_PROVIDER_UNAVAILABLE
    assert result.model == TEXT_MODEL


async def test_a_correction_that_cannot_finish_in_time_is_not_started(
    make_rig: Any, stub: Stub, events: Events
) -> None:
    # 2 s for the model; the first (invalid) answer takes 1.5 s, so a second one of the
    # same length would end after the deadline: the stage gets the invalid data.
    rig: Rig = make_rig(stub.url, stage_timeout_extract=12.0, llm_correction_attempts=5)
    stub.queue(Reply(BROKEN_JSON, delay=1.5), VALID_JSON)
    result = await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE))

    assert len(stub.requests) == 1
    assert isinstance(result, Advance) and result.status is DocumentStatus.NEEDS_REVIEW
    assert "llm_correction_skipped" in events.names


async def test_a_correction_in_time_is_started_and_then_cut_at_the_deadline(
    make_rig: Any, stub: Stub
) -> None:
    # The first answer is fast and invalid; the correction is slow: the request is cut at
    # the deadline and the stage retries (it does not hang until the request timeout).
    rig: Rig = make_rig(stub.url, stage_timeout_extract=13.0)
    stub.queue(BROKEN_JSON, Reply(VALID_JSON, delay=8))
    started = time.monotonic()
    result = await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE))

    assert time.monotonic() - started < 6
    assert len(stub.requests) == 2
    assert isinstance(result, Retry)
    assert result.error_code == LLM_PROVIDER_UNAVAILABLE


# ---------------------------------------------------- empty answers, fences, odd shapes


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (Reply("", reasoning="let me think " * 50, finish_reason="length"), "only reasoning"),
        (Reply(None, reasoning="thinking", finish_reason="length"), "only reasoning"),
        (Reply('{"number": "FV/1', finish_reason="length"), "cut off at the token limit"),
        (Reply(""), "not JSON"),
        (Reply(no_choices=True), "not JSON"),
    ],
    ids=["reasoning-only", "null-content", "cut-off", "plain-empty", "no-choices"],
)
async def test_an_answer_that_never_comes_goes_to_review_with_the_reason(
    rig: Rig, stub: Stub, reply: Reply, expected: str
) -> None:
    stub.queue(*[reply] * 3)
    result = await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE))

    assert len(stub.requests) == 3
    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.NEEDS_REVIEW
    (finding,) = result.findings
    assert finding.code == INVALID_MODEL_ANSWER
    assert expected in finding.params["problems"]
    assert result.model == TEXT_MODEL


async def test_empty_classification_answers_end_as_unknown_after_the_corrections(
    rig: Rig, stub: Stub
) -> None:
    stub.queue(*[Reply("", reasoning="hm", finish_reason="length")] * 3)
    result = await rig.run_classify(rig.snapshot())

    assert len(stub.requests) == 3
    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.NEEDS_REVIEW
    assert result.findings[0].code == INVALID_MODEL_ANSWER


FENCED = [
    "```json\n" + VALID_JSON + "\n```",
    "```\n" + VALID_JSON + "\n```",
    "```JSON\n" + VALID_JSON + "\n```\nHope this helps!",
    "Here is the invoice:\n```json\n" + VALID_JSON + "\n```",
    "<think>the total is 246</think>" + VALID_JSON,
    "<think>never closed " + "x" * 50 + "</think>\n```json\n" + VALID_JSON + "```",
    "  \n\n" + VALID_JSON + "\n\n",
]


@pytest.mark.parametrize("answer", FENCED, ids=range(len(FENCED)))
async def test_json_in_fences_prose_or_after_thinking_is_read(
    rig: Rig, stub: Stub, events: Events, answer: str
) -> None:
    stub.queue(answer)
    result = await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE))

    assert len(stub.requests) == 1  # no correction needed
    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.EXTRACTED
    assert result.updates.extracted is not None
    assert result.updates.extracted["number"] == "FV/1/2026"
    assert result.updates.extracted["lines"][0]["net_value"] == "200.00"
    if answer.strip() != VALID_JSON:
        assert "llm_answer_not_plain_json" in events.names


@pytest.mark.parametrize(
    "answer",
    [
        '```json\n{"doc_type": "invoice"}\n```',
        "invoice",
        '"invoice"',
        "Invoice.",
        '<think>hmm</think>{"doc_type": "invoice"}',
        '{"doc_type": " INVOICE "}',
    ],
)
async def test_classification_answers_in_odd_shapes_are_understood(
    rig: Rig, stub: Stub, answer: str
) -> None:
    stub.queue(answer)
    result = await rig.run_classify(rig.snapshot())

    assert len(stub.requests) == 1
    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.CLASSIFIED


@pytest.mark.parametrize("answer", ["[1, 2, 3]", '"just a string"', "42", "null"])
async def test_a_json_value_that_is_not_an_object_is_corrected_then_reviewed(
    rig: Rig, stub: Stub, answer: str
) -> None:
    stub.queue(*[answer] * 3)
    result = await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE))

    assert len(stub.requests) == 3
    assert isinstance(result, Advance)
    assert result.status is DocumentStatus.NEEDS_REVIEW
    assert result.findings[0].code == INVALID_MODEL_ANSWER


async def test_json_numbers_keep_their_exact_digits(rig: Rig, stub: Stub) -> None:
    data = json.loads(VALID_JSON)
    answer = VALID_JSON.replace('"246.00"', "246.10").replace('"200.00"', "200.1")
    assert json.loads(answer)["total_gross"] == 246.1  # a binary float would be 246.1
    stub.queue(answer)
    result = await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE))

    assert isinstance(result, Advance)
    assert result.updates.extracted is not None
    assert result.updates.extracted["total_gross"] in ("246.10", "246.1")
    assert data["total_gross"] == "246.00"


# ------------------------------------------------- schema refusal, remembered per model


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (400, "'response_format.type' must be 'json_object' or 'text'"),
        (400, "unsupported grammar construct"),
        (422, "json_schema is not supported by this model"),
        (400, "Invalid schema for response format"),
    ],
)
async def test_a_refused_schema_is_remembered_for_that_model_only(
    rig: Rig, stub: Stub, events: Events, status: int, message: str
) -> None:
    # 1. text model refuses the schema, the retry without it works
    # 2. vision model (an image) still gets the schema: the memory is per model
    # 3. text model again: no schema right away; 4. vision model: no schema either
    stub.queue(
        Reply(status=status, error=message),
        VALID_JSON,
        VALID_JSON,  # vision model, structured
        VALID_JSON,  # text model, remembered
    )
    first = await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE))
    second = await rig.run_extract(rig.image(doc_type=DocType.INVOICE))
    third = await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE))

    assert all(
        isinstance(r, Advance) and r.status is DocumentStatus.EXTRACTED
        for r in (first, second, third)
    )
    sent = [(r["model"], "response_format" in r) for r in stub.requests]
    assert sent == [
        (TEXT_MODEL, True),  # refused
        (TEXT_MODEL, False),  # the fallback
        (VISION_MODEL, True),  # another model: asked with the schema
        (TEXT_MODEL, False),  # remembered
    ]
    assert events.names.count("llm_structured_output_unsupported") == 1
    # The fallback puts the schema into the system prompt instead.
    assert '"total_gross"' in stub.requests[1]["messages"][0]["content"]
    assert '"total_gross"' not in stub.requests[0]["messages"][0]["content"]


async def test_the_memory_is_not_shared_between_providers(make_rig: Any, stub: Stub) -> None:
    first: Rig = make_rig(stub.url)
    second: Rig = make_rig(stub.url)
    stub.queue(Reply(status=400, error="response_format is not supported"), VALID_JSON, VALID_JSON)
    await first.run_extract(first.snapshot(doc_type=DocType.INVOICE))
    await second.run_extract(second.snapshot(doc_type=DocType.INVOICE))

    assert [("response_format" in r) for r in stub.requests] == [True, False, True]


async def test_a_second_refusal_without_the_schema_is_a_rejection(rig: Rig, stub: Stub) -> None:
    refusal = Reply(status=400, error="response_format / schema not understood")
    stub.queue(refusal, refusal)
    result = await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE))

    assert len(stub.requests) == 2  # no endless loop
    assert isinstance(result, Fail)
    assert result.error_code == LLM_REQUEST_REJECTED


async def test_a_400_about_something_else_is_not_a_schema_refusal(
    rig: Rig, stub: Stub, events: Events
) -> None:
    stub.queue(Reply(status=400, error="the request exceeds the available context size"))
    result = await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE))

    assert len(stub.requests) == 1
    assert isinstance(result, Fail) and result.error_code == LLM_REQUEST_REJECTED
    assert "llm_structured_output_unsupported" not in events.names


async def test_a_server_error_that_mentions_the_schema_is_retried_not_worked_around(
    rig: Rig, stub: Stub, events: Events
) -> None:
    stub.queue(Reply(status=500, error="grammar sampler crashed on the schema"))
    result = await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE))

    assert len(stub.requests) == 1
    assert isinstance(result, Retry) and result.error_code == LLM_PROVIDER_UNAVAILABLE
    assert "llm_structured_output_unsupported" not in events.names


# ------------------------------------------------------------------- HTTP status table


@pytest.mark.parametrize(
    ("status", "outcome"),
    [
        (400, "rejected"),
        (401, "not_configured"),
        (403, "not_configured"),
        (404, "not_configured"),
        (405, "rejected"),
        (408, "unavailable"),
        (409, "unavailable"),
        (413, "rejected"),
        (422, "rejected"),
        (425, "unavailable"),
        (429, "unavailable"),
        (500, "unavailable"),
        (502, "unavailable"),
        (503, "unavailable"),
        (504, "unavailable"),
    ],
)
@pytest.mark.parametrize("question", ["classify", "extract"])
async def test_http_status_mapping_table(
    rig: Rig, stub: Stub, status: int, outcome: str, question: str
) -> None:
    stub.queue(Reply(status=status, error="something went wrong"))
    if question == "classify":
        result = await rig.run_classify(rig.snapshot())
    else:
        result = await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE))

    assert len(stub.requests) == 1  # the SDK does not retry on its own
    if outcome == "unavailable":
        assert isinstance(result, Retry)
        assert result.error_code == LLM_PROVIDER_UNAVAILABLE
    elif outcome == "not_configured":
        assert isinstance(result, Fail)
        assert result.error_code == LLM_PROVIDER_NOT_CONFIGURED
    else:
        assert isinstance(result, Fail)
        assert result.error_code == LLM_REQUEST_REJECTED
    assert result.model == TEXT_MODEL
    assert str(status) in result.message


async def test_an_html_error_page_from_a_proxy_is_mapped_like_any_error(
    rig: Rig, stub: Stub
) -> None:
    stub.queue(Reply(status=502, raw=b"<html><body>Bad Gateway</body></html>"))
    result = await rig.run_classify(rig.snapshot())
    assert isinstance(result, Retry) and result.error_code == LLM_PROVIDER_UNAVAILABLE


@pytest.mark.parametrize(
    "message", ["model 'x' not found", "No models loaded.", "Model not loaded"]
)
async def test_a_missing_model_is_a_configuration_failure_at_any_4xx(
    rig: Rig, stub: Stub, message: str
) -> None:
    stub.queue(Reply(status=400, error=message))
    result = await rig.run_classify(rig.snapshot())
    assert isinstance(result, Fail) and result.error_code == LLM_PROVIDER_NOT_CONFIGURED


async def test_the_api_key_is_sent_as_a_bearer_token(make_rig: Any, stub: Stub) -> None:
    rig: Rig = make_rig(stub.url, llm_api_key=SecretStr("sekret-key"))
    stub.queue(INVOICE_ANSWER)
    await rig.run_classify(rig.snapshot())
    assert stub.headers[0]["authorization"] == "Bearer sekret-key"


# ------------------------------------------------------------------ reasoning_effort


BUDGET = {"none": 0, "low": 2048, "medium": 4096, "high": 8192}


@pytest.mark.parametrize("effort", list(BUDGET))
@pytest.mark.parametrize("server", ["lmstudio", "ollama"])
async def test_reasoning_effort_and_the_token_budget_per_server(
    make_rig: Any, stub: Stub, server: str, effort: str
) -> None:
    rig: Rig = make_rig(
        stub.url, llm_provider=server, llm_reasoning_effort=effort, llm_max_tokens=1000
    )
    stub.queue(INVOICE_ANSWER, VALID_JSON)
    await rig.run_classify(rig.snapshot())
    await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE))

    classify, extract = stub.requests
    assert classify["max_tokens"] == 64 + BUDGET[effort]
    assert extract["max_tokens"] == 1000 + BUDGET[effort]
    for request in (classify, extract):
        # Both servers get it, "none" included (Ollama: `think: false`).
        assert request["reasoning_effort"] == effort
        assert "options" not in request  # Ollama's /v1 ignores it: num_ctx is server-side


@pytest.mark.parametrize(
    "message",
    [
        '"s3q/text-model" does not support thinking',  # Ollama, effort for a plain model
        'invalid reasoning value: "none" (must be "low", "medium" or "high")',
        "invalid think value",  # older Ollama
        "Unknown parameter: 'reasoning_effort'",
        "`reasoning_effort` is not supported by this model",
    ],
)
async def test_a_refused_reasoning_effort_is_dropped_for_that_model(
    make_rig: Any, stub: Stub, events: Events, message: str
) -> None:
    rig: Rig = make_rig(stub.url, llm_provider="ollama", llm_reasoning_effort="low")
    stub.queue(Reply(status=400, error=message), INVOICE_ANSWER, VALID_JSON)
    first = await rig.run_classify(rig.snapshot())
    second = await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE))

    assert isinstance(first, Advance) and isinstance(second, Advance)
    refused, retried, extract = stub.requests
    assert refused["reasoning_effort"] == "low"
    assert "reasoning_effort" not in retried and "reasoning_effort" not in extract
    assert "response_format" in retried  # only the refused detail is switched off
    assert events.names.count("llm_reasoning_effort_unsupported") == 1


async def test_reasoning_and_schema_refusals_are_both_handled(
    make_rig: Any, stub: Stub, events: Events
) -> None:
    rig: Rig = make_rig(stub.url, llm_provider="ollama")
    stub.queue(
        Reply(status=400, error="invalid reasoning value"),
        Reply(status=400, error="response_format json_schema is not supported"),
        INVOICE_ANSWER,
    )
    result = await rig.run_classify(rig.snapshot())

    assert isinstance(result, Advance)
    last = stub.requests[-1]
    assert "reasoning_effort" not in last and "response_format" not in last
    assert len(stub.requests) == 3


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (400, "reasoning broke"),
        (400, "reasoning_effort cannot change once the context is initialized"),
        (400, "context length exceeded: think about a shorter prompt"),
        (400, "the input length exceeds the context length"),
        (413, "request too large; context: unsupported parameter: reasoning_effort"),
    ],
)
async def test_an_unrelated_request_error_keeps_reasoning(
    make_rig: Any, stub: Stub, events: Events, status: int, message: str
) -> None:
    rig: Rig = make_rig(stub.url, llm_provider="ollama")
    stub.queue(Reply(status=status, error=message), INVOICE_ANSWER)
    first = await rig.run_classify(rig.snapshot())
    second = await rig.run_classify(rig.snapshot())

    assert isinstance(first, Fail) and first.error_code == LLM_REQUEST_REJECTED
    assert isinstance(second, Advance)
    assert [request["reasoning_effort"] for request in stub.requests] == ["none", "none"]
    assert "llm_reasoning_effort_unsupported" not in events.names


async def test_a_known_refusal_after_dropping_reasoning_is_a_rejection_without_a_loop(
    make_rig: Any, stub: Stub
) -> None:
    rig: Rig = make_rig(stub.url, llm_provider="ollama")
    stub.queue(
        Reply(status=400, error="invalid reasoning value"),
        Reply(status=400, error="invalid reasoning value"),
    )
    result = await rig.run_classify(rig.snapshot())

    assert isinstance(result, Fail) and result.error_code == LLM_REQUEST_REJECTED
    assert len(stub.requests) == 2


async def test_a_message_matching_both_refusals_counts_as_a_schema_refusal(
    make_rig: Any, stub: Stub, events: Events
) -> None:
    rig: Rig = make_rig(stub.url, llm_provider="ollama")
    stub.queue(
        Reply(status=400, error="response_format is invalid: unknown parameter: reasoning_effort"),
        INVOICE_ANSWER,
    )
    result = await rig.run_classify(rig.snapshot())

    assert isinstance(result, Advance)
    _, retried = stub.requests
    assert "response_format" not in retried
    assert retried["reasoning_effort"] == "none"  # reasoning is kept
    assert events.names.count("llm_structured_output_unsupported") == 1
    assert "llm_reasoning_effort_unsupported" not in events.names


async def test_the_reasoning_warning_names_the_effort(
    make_rig: Any, stub: Stub, events: Events
) -> None:
    rig: Rig = make_rig(stub.url, llm_provider="ollama", llm_reasoning_effort="high")
    stub.queue(Reply(status=400, error='"m" does not support thinking'), INVOICE_ANSWER)
    await rig.run_classify(rig.snapshot())

    (fields,) = events.fields_of("llm_reasoning_effort_unsupported")
    assert fields["effort"] == "high"
    assert fields["model"] == TEXT_MODEL


def _pdf_page() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (595, 842), "white").save(buffer, format="PDF")
    return buffer.getvalue()


async def test_a_reasoning_refusal_is_remembered_per_model_only(make_rig: Any, stub: Stub) -> None:
    # Classification of a text PDF goes to the text model, its extraction (with page
    # images) to the vision model: the text model's refusal does not affect the other.
    rig: Rig = make_rig(
        stub.url, llm_provider="ollama", llm_reasoning_effort="low", llm_pdf_page_images=True
    )
    stub.queue(
        Reply(status=400, error='"s3q/text-model" does not support thinking'),
        INVOICE_ANSWER,
        VALID_JSON,
        INVOICE_ANSWER,
    )
    pdf = rig.snapshot(data=_pdf_page())
    await rig.run_classify(pdf)
    await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE, data=_pdf_page()))
    await rig.run_classify(pdf)

    refused, retried, extract, again = stub.requests
    assert (refused["model"], retried["model"]) == (TEXT_MODEL, TEXT_MODEL)
    assert "reasoning_effort" not in retried
    assert extract["model"] == VISION_MODEL
    assert extract["reasoning_effort"] == "low"
    assert again["model"] == TEXT_MODEL and "reasoning_effort" not in again


async def test_a_dropped_reasoning_effort_is_tried_again_after_its_time(
    make_rig: Any, stub: Stub
) -> None:
    rig: Rig = make_rig(stub.url, llm_provider="ollama", llm_reasoning_effort="low")
    stub.queue(Reply(status=400, error="invalid think value"), INVOICE_ANSWER, INVOICE_ANSWER)
    await rig.run_classify(rig.snapshot())
    now = asyncio.get_running_loop().time()
    until = rig.provider._no_reasoning[TEXT_MODEL]
    assert until - now > openai_compatible.NO_REASONING_SECONDS - 60
    rig.provider._no_reasoning[TEXT_MODEL] = now - 1  # the time is up
    await rig.run_classify(rig.snapshot())

    assert stub.requests[-1]["reasoning_effort"] == "low"


async def test_url_credentials_are_not_in_a_connection_error(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path, "http://mailroom:hunter2pass@127.0.0.1:1/v1", llm_request_timeout_seconds=2.0
    )
    provider = OpenAICompatibleProvider.from_settings(settings)
    target = tmp_path / "doc.pdf"
    target.write_bytes(b"%PDF-1.4")
    try:
        with pytest.raises(ProviderUnavailable) as caught:
            await provider.classify(ModelInput("x", ContentKind.TEXT, TEXT, target))
    finally:
        await provider.aclose()
    message = str(caught.value)
    assert "hunter2pass" not in message and "mailroom:" not in message
    assert "http://127.0.0.1:1/v1" in message
    assert "hunter2pass" not in repr(provider.config)


@pytest.mark.parametrize("status", [401, 403, 400])
async def test_the_api_key_is_not_echoed_from_a_refusal(
    tmp_path: Path, stub: Stub, status: int
) -> None:
    key = "sk-live-0123456789abcdef"
    settings = make_settings(tmp_path, stub.url, llm_api_key=SecretStr(key))
    provider = OpenAICompatibleProvider.from_settings(settings)
    # A long error puts the key across the diagnostic length limit.
    prefix = "x" * 220 if status == 400 else ""
    stub.queue(Reply(status=status, error=f"{prefix} Incorrect API key provided: {key}"))
    target = tmp_path / "doc.pdf"
    target.write_bytes(b"%PDF-1.4")
    try:
        with pytest.raises(LlmError) as caught:
            await provider.classify(ModelInput("x", ContentKind.TEXT, TEXT, target))
    finally:
        await provider.aclose()
    message = str(caught.value)
    assert key[:8] not in message
    assert f"HTTP {status}" in message
    if status in (401, 403):
        assert "Incorrect API key" not in message and "LLM_API_KEY" in message
    else:
        assert "Incorrect API key provided: ***" in message


@pytest.mark.parametrize("server", ["lmstudio", "ollama"])
def test_the_ollama_context_length_is_read_from_the_settings(tmp_path: Path, server: str) -> None:
    settings = make_settings(tmp_path, "http://x/v1", llm_provider=server, ollama_num_ctx=8192)
    config = openai_compatible.ProviderConfig.from_settings(settings)
    assert config.context_length == (8192 if server == "ollama" else None)
    unset = make_settings(tmp_path, "http://x/v1", llm_provider="ollama", ollama_num_ctx=None)
    assert openai_compatible.ProviderConfig.from_settings(unset).context_length is None


@pytest.mark.parametrize(("context", "warned"), [(20, True), (32768, False), (None, False)])
async def test_a_prompt_that_fills_the_ollama_context_is_logged(
    tmp_path: Path, stub: Stub, events: Events, context: int | None, warned: bool
) -> None:
    settings = make_settings(tmp_path, stub.url, llm_provider="ollama")
    config = openai_compatible.ProviderConfig.from_settings(settings)
    # 20 is below what the setting accepts: the stub reports a tiny prompt.
    provider = OpenAICompatibleProvider(dataclasses.replace(config, context_length=context))
    try:
        stub.queue(INVOICE_ANSWER)  # the stub reports 10 prompt tokens; 64 are asked for
        rig = Rig(
            make_settings(tmp_path, stub.url), provider, ClassifyStage(lambda: provider),
            ExtractStage(lambda: provider), tmp_path,
        )  # fmt: skip
        result = await rig.run_classify(rig.snapshot())
    finally:
        await provider.aclose()

    assert isinstance(result, Advance)
    assert ("llm_context_nearly_full" in events.names) is warned
    (request,) = stub.requests
    # The context length is never sent: Ollama's /v1 has no field for it.
    assert "options" not in request and "num_ctx" not in request


# ---------------------------------------------------------------- models on the results


async def test_the_model_is_named_on_every_result(rig: Rig, stub: Stub) -> None:
    stub.queue(
        INVOICE_ANSWER,  # text classify
        '{"doc_type": "unknown"}',  # review is still a result with the model
        INVOICE_ANSWER,  # vision classify (an image)
        VALID_JSON,  # text extract
        VALID_JSON,  # vision extract
        BROKEN_JSON, BROKEN_JSON, BROKEN_JSON,  # invalid data still names the model
    )  # fmt: skip
    results = [
        await rig.run_classify(rig.snapshot()),
        await rig.run_classify(rig.snapshot()),
        await rig.run_classify(rig.image()),
        await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE)),
        await rig.run_extract(rig.image(doc_type=DocType.INVOICE)),
        await rig.run_extract(rig.snapshot(doc_type=DocType.INVOICE)),
    ]
    assert [type(r) for r in results] == [Advance] * 6
    models = [r.model for r in results if isinstance(r, Advance)]
    assert models == [TEXT_MODEL, TEXT_MODEL, VISION_MODEL, TEXT_MODEL, VISION_MODEL, TEXT_MODEL]
    assert rig.provider.name == TEXT_MODEL


async def test_an_image_goes_to_the_vision_model_with_its_ocr_text_and_an_empty_ocr_too(
    rig: Rig, stub: Stub
) -> None:
    stub.queue(VALID_JSON, VALID_JSON)
    await rig.run_extract(rig.image(doc_type=DocType.INVOICE, text=TEXT))
    await rig.run_extract(rig.image(doc_type=DocType.INVOICE, text=None))

    with_text, without = stub.requests
    for request in (with_text, without):
        assert request["model"] == VISION_MODEL
        parts = request["messages"][1]["content"]
        assert [p["type"] for p in parts].count("image_url") == 1
    assert any(TEXT in p.get("text", "") for p in with_text["messages"][1]["content"])
    assert not any(TEXT in p.get("text", "") for p in without["messages"][1]["content"])


async def test_unreadable_image_bytes_fail_as_a_corrupt_file(rig: Rig, stub: Stub) -> None:
    document = rig.snapshot(
        kind=ContentKind.IMAGE, text=None, doc_type=DocType.INVOICE, data=b"not an image",
        extension=".jpg",
    )  # fmt: skip
    result = await rig.run_extract(document)

    assert stub.requests == []
    assert isinstance(result, Fail)
    assert result.error_code == "corrupt_file"
    assert result.model == VISION_MODEL


async def test_the_provider_alone_returns_the_invalid_data_for_the_stage(
    rig: Rig, stub: Stub
) -> None:
    stub.queue(*[BROKEN_JSON] * 3)
    document = rig.snapshot(doc_type=DocType.INVOICE)
    loop_time = asyncio.get_running_loop().time()
    extraction = await rig.provider.extract(
        DocType.INVOICE, rig.model_input(document, deadline=loop_time + 60)
    )
    assert extraction.data is not None
    assert extraction.data["issue_date"] == "12.03.2026"
    assert extraction.review_code is None
    assert extraction.model == TEXT_MODEL


async def test_a_deadline_already_past_sends_no_request(rig: Rig, stub: Stub) -> None:
    document = rig.snapshot(doc_type=DocType.INVOICE)
    past = asyncio.get_running_loop().time() - 1
    with pytest.raises(ProviderUnavailable, match="no time left"):
        await rig.provider.extract(DocType.INVOICE, rig.model_input(document, deadline=past))
    with pytest.raises(ProviderUnavailable, match="no time left"):
        await rig.provider.classify(rig.model_input(document, deadline=past))
    assert stub.requests == []
