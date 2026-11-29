"""The `fake` provider's lookup: whole-token number matching, exactly one match, SHA-256
fallback, the review code for an unknown file. Complements `test_fake_provider.py`."""

import json
from pathlib import Path
from typing import Any

import pytest

from digital_mailroom.domain.document import ContentKind, DocType
from digital_mailroom.llm import FakeProvider, ModelInput
from digital_mailroom.llm.fake import find_answer, read_answers
from digital_mailroom.pipeline.contracts import FAKE_PROVIDER_UNKNOWN_FILE

EXAMPLES_MANIFEST = Path("/datasets/examples/manifest.jsonl")


def _sha(letter: str) -> str:
    return letter * 64


def _entry(number: str | None, sha: str, doc_type: str = "invoice", **extra: Any) -> dict[str, Any]:
    expected: dict[str, Any] = {"total_gross": "1.00", "defects": ["totals"], **extra}
    if number is not None:
        expected["number"] = number
    return {"path": f"{sha[:4]}.pdf", "sha256": sha, "doc_type": doc_type, "expected": expected}


def _provider(tmp_path: Path, entries: list[dict[str, Any]]) -> FakeProvider:
    (tmp_path / "manifest.jsonl").write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n", encoding="utf-8"
    )
    return FakeProvider(tmp_path)


def _doc(text: str | None, sha: str = _sha("0")) -> ModelInput:
    return ModelInput(
        sha256=sha, content_kind=ContentKind.TEXT, source_text=text, file_path=Path("/x")
    )


async def _found(provider: FakeProvider, document: ModelInput) -> str | None:
    answer = find_answer(provider.answers(), document)
    return None if answer is None else answer.sha256[0]


@pytest.mark.parametrize(
    ("number", "text", "matches"),
    [
        ("FV/1/26", "FV/1/26", True),  # the whole text
        ("FV/1/26", "x\nFV/1/26\ny", True),
        ("FV/1/26", "nr: FV/1/26, data", True),
        ("FV/1/26", "nr FV/1/26; termin", True),
        ("FV/1/26", "(FV/1/26)", True),
        ("FV/1/26", "nr FV/1/26. Dziekujemy", True),  # a sentence's full stop
        ("FV/1/26", "nr #FV/1/26", True),
        ("FV/1/26", "fv/1/26", False),  # case matters
        ("FV/1/26", "AFV/1/26", False),  # glued to a letter
        ("FV/1/26", "FV/1/260", False),  # glued to a digit
        ("FV/1/26", "FV/1/26/A", False),  # a longer number
        ("FV/1/26", "FV/1/26-A", False),
        ("FV/1/26", "FV/1/26_A", False),  # underscore is a word character
        ("FV/1/26", "XFV/1/26", False),
        ("FV/1/26", "FV/1/26.pdf", False),  # looks like a file name
        ("FV/1/26", "a-FV/1/26", False),
        ("FV/1/26", "FV 1/26", False),
        ("1+2 (a)", "nr 1+2 (a) ok", True),  # regex metacharacters are literal
        ("1+2 (a)", "nr 11 (a)", False),
        ("ZYW/ż/26", "nr ZYW/ż/26 z dnia", True),  # non-ASCII word characters
        ("ZYW/ż/26", "nr ZYW/ż/26ż", False),
        ("ZYW/ż/26", "nr óZYW/ż/26", False),
        ("12.5", "nr 12.5 koniec", True),
        ("12.5", "nr 12x5", False),  # `.` is not a wildcard
    ],
)
async def test_number_token_matching(tmp_path: Path, number: str, text: str, matches: bool) -> None:
    provider = _provider(tmp_path, [_entry(number, _sha("a"))])
    assert (await _found(provider, _doc(text))) == ("a" if matches else None)


async def test_a_number_that_is_a_prefix_of_another_matches_only_where_it_stands_alone(
    tmp_path: Path,
) -> None:
    provider = _provider(tmp_path, [_entry("1/26", _sha("a")), _entry("11/26", _sha("b"))])
    assert await _found(provider, _doc("Faktura 11/26")) == "b"  # "1/26" is inside "11/26"
    assert await _found(provider, _doc("Faktura 1/26")) == "a"
    assert await _found(provider, _doc("Faktura 1/26 oraz 11/26")) is None  # two matches


async def test_two_entries_with_the_same_number_are_ambiguous_and_fall_back_to_the_digest(
    tmp_path: Path,
) -> None:
    provider = _provider(
        tmp_path, [_entry("5/26", _sha("a")), _entry("5/26", _sha("b")), _entry("6/26", _sha("c"))]
    )
    text = "Faktura 5/26"
    assert await _found(provider, _doc(text)) is None  # ambiguous, digest unknown
    assert await _found(provider, _doc(text, _sha("b"))) == "b"  # the digest breaks the tie
    assert await _found(provider, _doc(text, _sha("c"))) == "c"  # digest of another entry


async def test_a_unique_number_beats_a_digest_of_another_entry(tmp_path: Path) -> None:
    provider = _provider(tmp_path, [_entry("5/26", _sha("a")), _entry("6/26", _sha("b"))])
    assert await _found(provider, _doc("Faktura 5/26", _sha("b"))) == "a"


async def test_ambiguous_text_with_a_known_digest_uses_the_digest(tmp_path: Path) -> None:
    provider = _provider(tmp_path, [_entry("5/26", _sha("a")), _entry("6/26", _sha("b"))])
    assert await _found(provider, _doc("5/26 i 6/26", _sha("b"))) == "b"
    assert await _found(provider, _doc("5/26 i 6/26", _sha("d"))) is None


@pytest.mark.parametrize("text", [None, "", "   \n"])
async def test_without_text_the_digest_decides(tmp_path: Path, text: str | None) -> None:
    provider = _provider(tmp_path, [_entry("5/26", _sha("a")), _entry("6/26", _sha("b"))])
    assert await _found(provider, _doc(text, _sha("b"))) == "b"
    assert await _found(provider, _doc(text, _sha("e"))) is None


async def test_digest_comparison_ignores_case(tmp_path: Path) -> None:
    provider = _provider(tmp_path, [_entry(None, "AB" * 32)])
    assert await _found(provider, _doc(None, "ab" * 32)) == "a"  # stored lower-cased
    assert await _found(provider, _doc(None, "AB" * 32)) == "a"


async def test_entries_without_a_number_are_found_by_digest_only(tmp_path: Path) -> None:
    provider = _provider(
        tmp_path, [_entry(None, _sha("a")), _entry("", _sha("b")), _entry("  ", _sha("c"))]
    )
    assert await _found(provider, _doc("anything at all", _sha("0"))) is None
    for letter in "abc":
        assert await _found(provider, _doc("anything", _sha(letter))) == letter


async def test_unknown_file_gets_the_review_code_for_both_questions(tmp_path: Path) -> None:
    provider = _provider(tmp_path, [_entry("5/26", _sha("a"))])
    classification = await provider.classify(_doc("no known number"))
    assert classification.doc_type is DocType.UNKNOWN
    assert classification.review_code == FAKE_PROVIDER_UNKNOWN_FILE
    assert classification.model == "fake"
    extraction = await provider.extract(DocType.INVOICE, _doc("no known number"))
    assert extraction.data is None
    assert extraction.review_code == FAKE_PROVIDER_UNKNOWN_FILE


async def test_answers_are_the_expected_record_without_defects(tmp_path: Path) -> None:
    provider = _provider(tmp_path, [_entry("5/26", _sha("a"), seller={"nip": "1"})])
    classification = await provider.classify(_doc("Faktura 5/26"))
    assert (classification.doc_type, classification.review_code) == (DocType.INVOICE, None)
    extraction = await provider.extract(DocType.INVOICE, _doc("Faktura 5/26"))
    assert extraction.data == {
        "number": "5/26",
        "total_gross": "1.00",
        "seller": {"nip": "1"},
    }
    assert "defects" not in (extraction.data or {})


async def test_a_type_the_example_is_not_has_no_extraction(tmp_path: Path) -> None:
    provider = _provider(tmp_path, [_entry("5/26", _sha("a"))])
    extraction = await provider.extract(DocType.TRAINEE_REQUEST, _doc("Faktura 5/26"))
    assert extraction.data is None
    assert extraction.review_code == FAKE_PROVIDER_UNKNOWN_FILE


async def test_the_manifest_is_read_once_and_cached(tmp_path: Path) -> None:
    provider = _provider(tmp_path, [_entry("5/26", _sha("a"))])
    first = provider.answers()
    (tmp_path / "manifest.jsonl").write_text("not json at all\n", encoding="utf-8")
    assert provider.answers() is first  # later edits do not matter (and do not break it)
    assert await _found(provider, _doc("Faktura 5/26")) == "a"


# ----------------------------------------------------------- the committed examples


@pytest.mark.skipif(not EXAMPLES_MANIFEST.exists(), reason="examples are not mounted")
def test_every_committed_example_is_found_by_its_number_and_by_its_digest() -> None:
    answers = read_answers(EXAMPLES_MANIFEST)
    assert len(answers) == 15
    for answer in answers:
        if answer.doc_type is DocType.CUSTOMER_EMAIL:
            assert answer.number is None  # e-mails are found by their digest
            assert find_answer(answers, _doc(None, answer.sha256)) is answer
            continue
        assert answer.number is not None
        by_number = find_answer(answers, _doc(f"Faktura VAT nr {answer.number}\nSprzedawca"))
        assert by_number is answer
        by_digest = find_answer(answers, _doc(None, answer.sha256))
        assert by_digest is answer
        assert find_answer(answers, _doc("tekst bez numeru")) is None


@pytest.mark.skipif(not EXAMPLES_MANIFEST.exists(), reason="examples are not mounted")
def test_committed_example_numbers_are_unique_and_not_substrings_of_each_other() -> None:
    answers = read_answers(EXAMPLES_MANIFEST)
    numbers = [a.number for a in answers if a.doc_type is not DocType.CUSTOMER_EMAIL]
    assert len(set(numbers)) == len(numbers)
    for number in numbers:
        assert number is not None
        assert [other for other in numbers if other and other != number and number in other] == []
