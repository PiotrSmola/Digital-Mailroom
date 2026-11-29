"""Property-style QA of grounding (`extraction.grounding`) on generated invoices.

Oracle: the synth generator makes an invoice record, the PDF renderer prints it, pdfium's
text layer (exactly what the `text` stage stores as `source_text`) is the source text.

* Every value the renderer printed must be grounded in that text.
* A perturbed value (amount +-0.01 / +-1, a digit of a NIP / NRB / number changed, a date
  +-1 day, a letter of a name changed) must NOT be grounded, unless the perturbed value
  happens to be printed somewhere else in the document (checked by an oracle of its own:
  the renderer's formatter and plain regular expressions, not the grounding code). A date
  printed under another date's label is not grounded either (`contradicted`).
* The OCR tolerances (folded diacritics, an amount without its decimal separator) never
  apply to a PDF text layer (`ocr=False`).
"""

import dataclasses
import random
import re
import unicodedata
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.extraction.grounding import ground_fields, leaf_values
from digital_mailroom.pipeline.stages.text import clean_text, pdf_text
from digital_mailroom.tools.synth.records import generate_invoice_records, record_to_json
from digital_mailroom.tools.synth.render_pdf import format_amount, format_date, render_invoice_pdf

SEEDS = (20261101, 777, 4242)
PER_SEED = 6


@dataclasses.dataclass(frozen=True)
class Rendered:
    label: str
    extracted: dict[str, Any]  # as the validate stage sees it: Invoice.model_dump(mode="json")
    text: str  # the PDF text layer as the text stage stores it

    @property
    def flat(self) -> str:
        return " ".join(self.text.split())


@pytest.fixture(scope="module")
def corpus() -> list[Rendered]:
    result: list[Rendered] = []
    for seed in SEEDS:
        for index, record in enumerate(generate_invoice_records(seed=seed, count=PER_SEED)):
            kind, text = pdf_text(render_invoice_pdf(record))
            assert kind == "text"
            data = record_to_json(record)
            data.pop("defects")
            extracted = Invoice.model_validate(data).model_dump(mode="json")
            result.append(Rendered(f"{seed}/{index}", extracted, clean_text(text)))
    return result


def ground(doc: Rendered, extracted: dict[str, Any] | None = None, *, ocr: bool = False) -> Any:
    return ground_fields(extracted or doc.extracted, doc.text, ocr=ocr)


def with_value(data: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    """A deep copy of `data` with the leaf at `path` (`lines[1].net_value`) replaced."""
    import copy

    result = copy.deepcopy(data)
    target: Any = result
    parts = re.findall(r"[^.\[\]]+", path)
    for part in parts[:-1]:
        target = target[int(part)] if part.isdigit() else target[part]
    last = parts[-1]
    target[int(last) if last.isdigit() else last] = value
    return result


# --------------------------------------------------------------------- rendered values


def test_corpus_is_big_enough(corpus: list[Rendered]) -> None:
    assert len(corpus) == len(SEEDS) * PER_SEED
    assert all(len(doc.text) > 300 for doc in corpus)


def test_every_rendered_value_is_grounded_in_the_text_layer(corpus: list[Rendered]) -> None:
    missing: list[str] = []
    for doc in corpus:
        for path, grounding in ground(doc).items():
            if grounding.groundable and not grounding.grounded:
                missing.append(f"{doc.label} {path}={dict(leaf_values(doc.extracted))[path]!r}")
    assert missing == []


def test_the_evidence_of_every_grounded_value_lies_in_the_text(corpus: list[Rendered]) -> None:
    for doc in corpus:
        for path, grounding in ground(doc).items():
            if grounding.evidence is None:
                continue
            evidence = grounding.evidence
            assert 0 <= evidence.start < evidence.end <= len(doc.text), (doc.label, path)
            assert doc.text[evidence.start : evidence.end] == evidence.text, (doc.label, path)


def test_grounding_is_deterministic(corpus: list[Rendered]) -> None:
    for doc in corpus[:4]:
        assert ground(doc) == ground(doc)


def test_pdf_evidence_of_a_nip_has_the_nips_digits(corpus: list[Rendered]) -> None:
    for doc in corpus:
        for path in ("seller.nip", "buyer.nip"):
            evidence = ground(doc)[path].evidence
            assert evidence is not None
            digits = re.sub(r"\D", "", evidence.text)
            assert digits.endswith(dict(leaf_values(doc.extracted))[path])


# -------------------------------------------------------------------- perturbed values


def _amount_paths(data: dict[str, Any]) -> list[str]:
    suffixes = ("net_value", "unit_net_price", ".net", ".vat", "total_net", "total_vat")
    return [
        path for path, _ in leaf_values(data) if path.endswith(suffixes) or path == "total_gross"
    ]


def _printed_amount(text: str, value: Decimal) -> bool:
    shown = " ".join(format_amount(value).split())
    return re.search(rf"(?<![\d,.]){re.escape(shown)}(?![\d]|,\d)", text) is not None


@pytest.mark.parametrize("delta", ["0.01", "-0.01", "1", "-1"])
def test_a_perturbed_amount_is_not_grounded(corpus: list[Rendered], delta: str) -> None:
    rng = random.Random(f"amounts{delta}")
    checked = 0
    wrongly: list[str] = []
    for doc in corpus:
        paths = _amount_paths(doc.extracted)
        for path in rng.sample(paths, min(8, len(paths))):
            original = Decimal(str(dict(leaf_values(doc.extracted))[path]))
            changed = original + Decimal(delta)
            if changed < 0 or _printed_amount(doc.flat, changed):
                continue
            checked += 1
            mutated = with_value(doc.extracted, path, str(changed))
            if ground(doc, mutated)[path].grounded:
                wrongly.append(f"{doc.label} {path}: {original} -> {changed}")
    assert checked > 50
    assert wrongly == []


def _change_digit(value: str, rng: random.Random) -> str:
    positions = [index for index, char in enumerate(value) if char.isdigit()]
    index = rng.choice(positions)
    new = rng.choice([d for d in "0123456789" if d != value[index]])
    return value[:index] + new + value[index + 1 :]


@pytest.mark.parametrize(("path", "digits"), [("seller.nip", 10), ("payment.bank_account", 26)])
def test_a_changed_digit_of_nip_or_account_is_not_grounded(
    corpus: list[Rendered], path: str, digits: int
) -> None:
    rng = random.Random(path)
    for doc in corpus:
        original = str(dict(leaf_values(doc.extracted))[path])
        assert len(original) == digits
        assert ground(doc)[path].grounded
        for _ in range(5):
            changed = _change_digit(original, rng)
            if changed in re.sub(r"\D", "", doc.text):
                continue
            result = ground(doc, with_value(doc.extracted, path, changed))[path]
            assert not result.grounded, (doc.label, original, changed)


def test_a_changed_digit_of_the_invoice_number_is_not_grounded(corpus: list[Rendered]) -> None:
    rng = random.Random("number")
    for doc in corpus:
        original = doc.extracted["number"]
        changed = _change_digit(original, rng)
        if changed.casefold() in doc.flat.casefold():
            continue
        result = ground(doc, with_value(doc.extracted, "number", changed))["number"]
        assert not result.grounded, (doc.label, original, changed)


@pytest.mark.parametrize("path", ["issue_date", "sale_date", "payment.due_date"])
@pytest.mark.parametrize("days", [-1, 1])
def test_a_date_moved_by_a_day_is_not_grounded_unless_printed_elsewhere(
    corpus: list[Rendered], path: str, days: int
) -> None:
    checked = 0
    for doc in corpus:
        original = date.fromisoformat(str(dict(leaf_values(doc.extracted))[path]))
        changed = original + timedelta(days=days)
        if format_date(changed) in doc.flat:
            continue  # the documented exception: that date is printed elsewhere
        checked += 1
        result = ground(doc, with_value(doc.extracted, path, changed.isoformat()))[path]
        assert not result.grounded, (doc.label, original, changed)
    assert checked >= 5


def test_a_date_printed_under_another_label_is_contradicted(corpus: list[Rendered]) -> None:
    """A date is grounded under its own label only: an issue date moved onto the printed
    due date (and the other way round) is in the text, but in another date's place."""
    checked = 0
    for doc in corpus:
        issue, due = doc.extracted["issue_date"], doc.extracted["payment"]["due_date"]
        if issue == due:
            continue
        checked += 1
        for path, value in (("issue_date", due), ("payment.due_date", issue)):
            result = ground(doc, with_value(doc.extracted, path, value))[path]
            assert not result.grounded, (doc.label, path, value)
            assert result.contradicted, (doc.label, path, value)
    assert checked >= 10


def _mutable_name_paths(data: dict[str, Any]) -> list[str]:
    name_path = re.compile(
        r"seller\.name|buyer\.name|place_of_issue|(seller|buyer)\.address_line[12]|lines\[\d+\]\.name"
    )
    return [
        path
        for path, value in leaf_values(data)
        if name_path.fullmatch(path)
        and any(len(word) >= 4 and word.isalpha() for word in str(value).split())
    ]


def _change_letter(value: str, rng: random.Random) -> str:
    words = list(re.finditer(r"[^\W\d_]{4,}", value))
    word = max(words, key=lambda m: len(m.group()))
    index = rng.randrange(word.start(), word.end())
    new = "q" if value[index].lower() != "q" else "x"
    return value[:index] + new + value[index + 1 :]


def test_a_changed_letter_of_a_name_is_not_grounded(corpus: list[Rendered]) -> None:
    rng = random.Random("names")
    checked = 0
    for doc in corpus:
        for path in _mutable_name_paths(doc.extracted):
            original = str(dict(leaf_values(doc.extracted))[path])
            changed = _change_letter(original, rng)
            if " ".join(changed.casefold().split()) in doc.flat.casefold():
                continue
            checked += 1
            result = ground(doc, with_value(doc.extracted, path, changed))[path]
            assert not result.grounded, (doc.label, path, original, changed)
    assert checked > 100


# ---------------------------------------------------------------- OCR tolerances


def _fold(text: str) -> str:
    text = text.replace("ł", "l").replace("Ł", "L")
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def test_diacritic_folding_is_an_ocr_tolerance_only(corpus: list[Rendered]) -> None:
    checked = 0
    for doc in corpus:
        folded_text = _fold(doc.text)
        for path in ("seller.name", "seller.address_line2", "place_of_issue"):
            value = str(dict(leaf_values(doc.extracted))[path])
            if _fold(value) == value:
                continue
            checked += 1
            as_pdf = ground_fields(doc.extracted, folded_text, ocr=False)[path]
            as_ocr = ground_fields(doc.extracted, folded_text, ocr=True)[path]
            assert not as_pdf.grounded, (doc.label, path, value)
            assert as_ocr.grounded, (doc.label, path, value)
    assert checked >= 5


def test_a_missing_decimal_separator_is_an_ocr_tolerance_only(corpus: list[Rendered]) -> None:
    checked = 0
    for doc in corpus:
        gross = Decimal(doc.extracted["total_gross"])
        printed = format_amount(gross)
        stripped = re.sub(r"\D", "", printed)
        text = doc.text.replace(printed, stripped)
        if re.sub(r"\s", "", printed) in re.sub(r"\s", "", text).replace(stripped, ""):
            continue
        checked += 1
        as_pdf = ground_fields(doc.extracted, text, ocr=False)["total_gross"]
        as_ocr = ground_fields(doc.extracted, text, ocr=True)["total_gross"]
        assert not as_pdf.grounded, (doc.label, printed)
        assert as_ocr.grounded, (doc.label, printed)
    assert checked >= 10
