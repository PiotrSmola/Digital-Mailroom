"""Helpers of the model providers: the response schema, answer parsing, page images,
prompt text limits, and the speed check of `tools.llm_probe`."""

import io
import json
import threading
from collections.abc import Iterator
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest
from PIL import Image

from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.llm.answers import (
    AnswerNotJson,
    parse_answer,
    strip_reasoning,
    to_json_data,
)
from digital_mailroom.llm.images import PageImages, page_images
from digital_mailroom.llm.prompts import TRUNCATED_MARK, truncate
from digital_mailroom.llm.schema import classification_schema, response_schema
from digital_mailroom.tools.llm_probe import main

# ---------------------------------------------------------------------------- schema


def _walk(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def test_invoice_schema_is_inlined_and_strict() -> None:
    schema = response_schema(Invoice)
    text = json.dumps(schema)
    assert "$ref" not in text
    assert "$defs" not in text
    objects = [node for node in _walk(schema) if "properties" in node]
    assert len(objects) >= 6  # invoice, seller, buyer, line, rate total, payment
    for node in objects:
        assert node["required"] == list(node["properties"])
        assert node["additionalProperties"] is False
    for node in _walk(schema):
        assert "title" not in node and "default" not in node
        if "pattern" in node:
            assert "maxLength" not in node and "minLength" not in node


def test_invoice_schema_keeps_the_instructions_and_enums() -> None:
    schema = response_schema(Invoice)
    properties = schema["properties"]
    assert set(properties) == set(Invoice.model_fields)
    line = properties["lines"]["items"]
    assert line["properties"]["vat_rate"]["enum"] == ["23", "8", "5", "0 KR", "zw"]
    assert "0 KR" in line["properties"]["vat_rate"]["description"]
    assert "10 digits" in properties["seller"]["properties"]["nip"]["description"]
    assert properties["total_gross"]["type"] == "string"
    assert properties["total_gross"]["pattern"].startswith("^")
    form = properties["payment"]["properties"]["form"]
    assert {"type": "null"} in form["anyOf"]
    # The model's own schema is untouched.
    assert "$defs" in Invoice.model_json_schema()


def test_classification_schema_allows_only_the_document_types() -> None:
    schema = classification_schema()
    assert schema["required"] == ["doc_type"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["doc_type"]["enum"] == [doc_type.value for doc_type in DocType]


# --------------------------------------------------------------------------- answers


@pytest.mark.parametrize(
    ("text", "clean"),
    [
        ('{"a": 1}', True),
        ('```json\n{"a": 1}\n```', False),
        ('Here you go: {"a": 1} Anything else?', False),
        ('<think>{"a": 2} no wait</think>{"a": 1}', False),
    ],
)
def test_parse_answer_finds_the_json(text: str, clean: bool) -> None:
    parsed = parse_answer(text)
    assert parsed.value == {"a": 1}
    assert parsed.clean is clean


def test_parse_answer_reads_numbers_as_decimals() -> None:
    parsed = parse_answer('{"amount": 1234.50, "lines": [0.1]}')
    assert parsed.value == {"amount": Decimal("1234.50"), "lines": [Decimal("0.1")]}
    assert to_json_data(parsed.value) == {"amount": "1234.50", "lines": ["0.1"]}


@pytest.mark.parametrize("text", ["", "no json here", "{broken", "<think>only thinking"])
def test_parse_answer_refuses_text_without_json(text: str) -> None:
    with pytest.raises(AnswerNotJson):
        parse_answer(text)


def test_strip_reasoning() -> None:
    assert strip_reasoning("<think>a\nb</think>\n answer ") == "answer"
    assert strip_reasoning("<think>cut off") == ""


# ------------------------------------------------------------------------- prompts


def test_truncate_cuts_at_a_line_end_with_a_mark() -> None:
    text = "\n".join("x" * 99 for _ in range(30))  # 100 characters per line
    cut = truncate(text, 1050)
    assert cut.endswith(TRUNCATED_MARK)
    assert cut.removesuffix(TRUNCATED_MARK) == "\n".join("x" * 99 for _ in range(10))
    assert truncate("short\n", 1050) == "short"


# -------------------------------------------------------------------------- images


def _pdf(pages: int, size: tuple[int, int] = (595, 842)) -> bytes:
    images = [Image.new("RGB", size, "white") for _ in range(pages)]
    buffer = io.BytesIO()
    images[0].save(buffer, format="PDF", save_all=True, append_images=images[1:])
    return buffer.getvalue()


def _ok(result: PageImages) -> list[bytes]:
    assert result[0] == "ok", result
    pages = result[1]
    assert isinstance(pages, list)
    return pages


def test_page_images_renders_at_most_max_pages() -> None:
    pages = _ok(page_images(_pdf(5), 3, 1000))
    assert len(pages) == 3
    for page in pages:
        with Image.open(io.BytesIO(page)) as image:
            assert image.format == "JPEG"
            assert max(image.size) == 1000


def test_page_images_does_not_upscale_beyond_200_dpi() -> None:
    pages = _ok(page_images(_pdf(1, (144, 72)), 3, 4000))  # 2 x 1 inch
    with Image.open(io.BytesIO(pages[0])) as image:
        assert image.size == (400, 200)


def test_page_images_shrinks_a_photo_and_keeps_a_small_one() -> None:
    for size, expected in (((3000, 1000), (1500, 500)), ((300, 200), (300, 200))):
        buffer = io.BytesIO()
        Image.new("RGB", size, "white").save(buffer, format="PNG")
        pages = _ok(page_images(buffer.getvalue(), 3, 1500))
        with Image.open(io.BytesIO(pages[0])) as image:
            assert image.size == expected


def test_page_images_reports_unreadable_files() -> None:
    assert page_images(b"%PDF-1.4 broken", 3, 1000)[0] == "unreadable"
    assert page_images(b"\xff\xd8\xff\xe0 garbage", 3, 1000)[0] == "unreadable"


# ----------------------------------------------------------------- llm_probe --speed


class _ModelServer(BaseHTTPRequestHandler):
    chat_status = 200
    completion_tokens: int | None = 128
    requests: list[dict[str, Any]] = []  # noqa: RUF012

    def _send(self, status: int, payload: object) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._send(200, {"data": [{"id": "text-model"}, {"id": "other"}]})

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).requests.append(body)
        if type(self).chat_status != 200:
            self._send(type(self).chat_status, {"error": "model not found"})
            return
        usage = (
            {} if self.completion_tokens is None else {"completion_tokens": self.completion_tokens}
        )
        self._send(200, {"choices": [{"message": {"content": "1, 2, 3"}}], "usage": usage})

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def model_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    _ModelServer.chat_status = 200
    _ModelServer.completion_tokens = 128
    _ModelServer.requests = []
    server = HTTPServer(("127.0.0.1", 0), _ModelServer)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/v1"
    monkeypatch.setenv("LLM_PROVIDER", "lmstudio")
    monkeypatch.setenv("LMSTUDIO_BASE_URL", url)
    monkeypatch.setenv("LLM_TEXT_MODEL", "text-model")
    monkeypatch.setenv("LLM_VISION_MODEL", "vision-model")
    try:
        yield url
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_speed_check_reports_tokens_per_second(
    model_server: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--only", "lmstudio", "--speed"]) == 0

    out = capsys.readouterr().out
    assert "OK    LM Studio lists the model text-model" in out
    assert "WARN  LM Studio does not list the model vision-model" in out
    assert "OK    generation speed:" in out
    assert "tokens/s with text-model (128 tokens" in out
    warmup, measured = _ModelServer.requests
    assert (warmup["max_tokens"], measured["max_tokens"]) == (1, 128)
    assert measured["model"] == "text-model"
    assert measured["reasoning_effort"] == "none"


def test_speed_check_warns_when_generation_is_slow(
    model_server: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LLM_MIN_TOKENS_PER_SECOND", "1e12")
    assert main(["--only", "lmstudio", "--speed"]) == 0

    out = capsys.readouterr().out
    assert "WARN  slow generation:" in out
    assert "GPU offload" in out


def test_speed_check_fails_when_the_model_cannot_answer(
    model_server: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _ModelServer.chat_status = 404
    assert main(["--only", "lmstudio", "--speed"]) == 1

    out = capsys.readouterr().out
    assert "FAIL  test request to text-model failed (HTTP 404" in out


def test_speed_check_without_usage_is_only_a_warning(
    model_server: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _ModelServer.completion_tokens = None
    assert main(["--only", "lmstudio", "--speed"]) == 0
    assert "speed unknown" in capsys.readouterr().out


def test_no_speed_check_without_the_flag_or_for_an_unselected_provider(
    model_server: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--only", "lmstudio"]) == 0
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    assert main(["--only", "lmstudio", "--speed"]) == 0
    assert _ModelServer.requests == []
    assert "generation" not in capsys.readouterr().out
