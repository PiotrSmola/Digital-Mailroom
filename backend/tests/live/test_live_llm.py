"""Opt-in smoke test against a real model server (LM Studio by default).

Skipped unless `LIVE_LLM=1`. It sends one committed example PDF (as text) and one
committed photo (as an image) through the OpenAI-compatible provider and checks that the
model classifies both as invoices and returns a valid `Invoice`.

    docker compose -p <name>-test -f compose.test.yaml run --rm \
        -e LIVE_LLM=1 tests pytest -m live_llm -v

Settings: `LIVE_LLM_PROVIDER` (`lmstudio` or `ollama`, default `lmstudio`) and the usual
`LMSTUDIO_BASE_URL` / `OLLAMA_BASE_URL`, `LLM_TEXT_MODEL`, `LLM_VISION_MODEL` (defaults:
`http://host.docker.internal:1234/v1`, `google/gemma-4-12b-qat`). The model must be
downloaded (LM Studio loads it on first use) and the server reachable from containers.
"""

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from digital_mailroom.config import LlmProvider, Settings
from digital_mailroom.domain.document import ContentKind, DocType
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.llm import ModelInput, OpenAICompatibleProvider
from digital_mailroom.pipeline.stages.text import clean_text, pdf_text

EXAMPLES = Path(__file__).resolve().parents[3] / "datasets" / "examples"
PDF = "invoice/pdf/0000.pdf"
PHOTO = "invoice/image/0001-phone.jpg"
# A model call may take a while on a modest GPU (and the first one loads the model).
DEADLINE_SECONDS = 600.0

pytestmark = [
    pytest.mark.live_llm,
    pytest.mark.skipif(os.environ.get("LIVE_LLM") != "1", reason="set LIVE_LLM=1 to run"),
    pytest.mark.skipif(
        not (EXAMPLES / "manifest.jsonl").is_file(), reason="datasets/examples is not mounted"
    ),
]


def _expected(path: str) -> dict[str, Any]:
    for line in (EXAMPLES / "manifest.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            entry = json.loads(line)
            if entry["path"] == path:
                expected: dict[str, Any] = entry["expected"]
                return expected
    raise AssertionError(f"{path} is not in the manifest")


@pytest.fixture
async def provider() -> Any:
    name: LlmProvider = "ollama" if os.environ.get("LIVE_LLM_PROVIDER") == "ollama" else "lmstudio"
    settings = Settings(
        postgres_password=SecretStr("x"),
        rabbitmq_password=SecretStr("x"),
        jwt_secret=SecretStr("j" * 32),
        webhook_hmac_secret=SecretStr("w" * 32),
        llm_provider=name,
        llm_request_timeout_seconds=DEADLINE_SECONDS,
    )
    instance = OpenAICompatibleProvider.from_settings(settings)
    yield instance
    await instance.aclose()


def _deadline() -> float:
    return asyncio.get_running_loop().time() + DEADLINE_SECONDS


async def _check(provider: OpenAICompatibleProvider, document: ModelInput, path: str) -> None:
    classification = await provider.classify(document)
    assert classification.doc_type is DocType.INVOICE, classification

    extraction = await provider.extract(DocType.INVOICE, document)
    assert extraction.data is not None, extraction.problems
    invoice = Invoice.model_validate(extraction.data)  # raises with the messages
    expected = _expected(path)
    print(
        f"\n{path}: model {extraction.model}, number {invoice.number!r}, "
        f"gross {invoice.total_gross} (expected {expected['number']!r}, "
        f"{expected['total_gross']})"
    )


async def test_a_text_pdf_gives_a_valid_invoice(provider: OpenAICompatibleProvider) -> None:
    status, text = pdf_text((EXAMPLES / PDF).read_bytes())
    assert status == "text"
    document = ModelInput(
        sha256="0" * 64,
        content_kind=ContentKind.TEXT,
        source_text=clean_text(text),
        file_path=EXAMPLES / PDF,
        deadline=_deadline(),
    )
    await _check(provider, document, PDF)


async def test_a_photo_gives_a_valid_invoice(provider: OpenAICompatibleProvider) -> None:
    document = ModelInput(
        sha256="0" * 64,
        content_kind=ContentKind.IMAGE,
        source_text=None,  # no OCR here: the vision model reads the image alone
        file_path=EXAMPLES / PHOTO,
        deadline=_deadline(),
    )
    await _check(provider, document, PHOTO)
