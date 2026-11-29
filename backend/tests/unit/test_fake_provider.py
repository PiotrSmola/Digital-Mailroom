"""The `fake` model provider: answers by printed number, then by SHA-256, else unknown."""

import json
from pathlib import Path

import pytest
from pydantic import SecretStr

from digital_mailroom.config import LlmProvider, Settings
from digital_mailroom.domain.document import ContentKind, DocType
from digital_mailroom.llm import (
    FakeProvider,
    ModelInput,
    OpenAICompatibleProvider,
    ProviderNotConfigured,
    build_provider,
)
from digital_mailroom.llm.fake import number_pattern
from digital_mailroom.pipeline.contracts import FAKE_PROVIDER_UNKNOWN_FILE

SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_OTHER = "c" * 64


def _entry(path: str, sha: str, number: str) -> dict[str, object]:
    return {
        "path": path,
        "sha256": sha,
        "doc_type": "invoice",
        "expected": {"number": number, "total_gross": "1.00", "defects": ["totals"]},
    }


@pytest.fixture
def provider(tmp_path: Path) -> FakeProvider:
    lines = [_entry("a.pdf", SHA_A, "013/09/26"), _entry("b.jpg", SHA_B, "014/09/26")]
    (tmp_path / "manifest.jsonl").write_text(
        "\n".join(json.dumps(line) for line in lines) + "\n\n", encoding="utf-8"
    )
    return FakeProvider(tmp_path)


def _input(text: str | None, sha: str = SHA_OTHER) -> ModelInput:
    return ModelInput(
        sha256=sha, content_kind=ContentKind.TEXT, source_text=text, file_path=Path("/x")
    )


@pytest.mark.parametrize(
    ("text", "matches"),
    [
        ("Faktura nr 013/09/26", True),
        ("nr 013/09/26.\nData", True),
        ("(013/09/26)", True),
        ("nr 1013/09/26", False),
        ("nr FV/013/09/26", False),
        ("nr 013/09/261", False),
        ("nr 013/09/26-K", False),
        ("nr 013/09/26.5", False),
    ],
)
def test_number_is_matched_as_a_whole_token(text: str, matches: bool) -> None:
    assert bool(number_pattern("013/09/26").search(text)) is matches


async def test_answer_by_number(provider: FakeProvider) -> None:
    classification = await provider.classify(_input("Faktura VAT nr 014/09/26"))
    assert (classification.doc_type, classification.model, classification.review_code) == (
        DocType.INVOICE,
        "fake",
        None,
    )
    extraction = await provider.extract(DocType.INVOICE, _input("nr 014/09/26"))
    assert extraction.data == {"number": "014/09/26", "total_gross": "1.00"}  # no defects


async def test_number_wins_over_digest(provider: FakeProvider) -> None:
    extraction = await provider.extract(DocType.INVOICE, _input("nr 013/09/26", sha=SHA_B))
    assert extraction.data is not None
    assert extraction.data["number"] == "013/09/26"


async def test_digest_when_there_is_no_text(provider: FakeProvider) -> None:
    extraction = await provider.extract(DocType.INVOICE, _input(None, sha=SHA_B))
    assert extraction.data is not None
    assert extraction.data["number"] == "014/09/26"


async def test_two_numbers_in_the_text_fall_back_to_the_digest(provider: FakeProvider) -> None:
    text = "013/09/26 and 014/09/26"
    extraction = await provider.extract(DocType.INVOICE, _input(text, sha=SHA_A))
    assert extraction.data is not None
    assert extraction.data["number"] == "013/09/26"
    unknown = await provider.classify(_input(text))
    assert unknown.doc_type is DocType.UNKNOWN


async def test_unknown_file(provider: FakeProvider) -> None:
    classification = await provider.classify(_input("nothing known here"))
    assert classification.doc_type is DocType.UNKNOWN
    assert classification.review_code == FAKE_PROVIDER_UNKNOWN_FILE
    extraction = await provider.extract(DocType.INVOICE, _input("nothing"))
    assert extraction.data is None
    assert extraction.review_code == FAKE_PROVIDER_UNKNOWN_FILE


async def test_a_type_the_example_is_not_has_no_answer(provider: FakeProvider) -> None:
    extraction = await provider.extract(DocType.CUSTOMER_EMAIL, _input("nr 013/09/26"))
    assert extraction.data is None


async def test_missing_manifest_is_a_configuration_error(tmp_path: Path) -> None:
    with pytest.raises(ProviderNotConfigured, match="no manifest"):
        await FakeProvider(tmp_path / "missing").classify(_input("x"))


async def test_broken_manifest_line_is_a_configuration_error(tmp_path: Path) -> None:
    (tmp_path / "manifest.jsonl").write_text('{"path": "x"}\n', encoding="utf-8")
    with pytest.raises(ProviderNotConfigured, match="line 1"):
        await FakeProvider(tmp_path).classify(_input("x"))


def _settings(provider: LlmProvider, examples_dir: Path) -> Settings:
    return Settings(
        postgres_password=SecretStr("x"),
        rabbitmq_password=SecretStr("x"),
        jwt_secret=SecretStr("j" * 32),
        webhook_hmac_secret=SecretStr("w" * 32),
        llm_provider=provider,
        examples_dir=examples_dir,
    )


async def test_build_provider(tmp_path: Path) -> None:
    assert isinstance(build_provider(_settings("fake", tmp_path)), FakeProvider)
    # lmstudio and ollama: see test_llm_openai_provider.py.
    names: tuple[LlmProvider, ...] = ("lmstudio", "ollama")
    for name in names:
        provider = build_provider(_settings(name, tmp_path))
        assert isinstance(provider, OpenAICompatibleProvider)
        await provider.aclose()
