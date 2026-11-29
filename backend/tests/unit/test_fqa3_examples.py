"""Fix-batch QA 3: the committed example data set (`datasets/examples/`).

The data set lives next to `backend/` in the repository, outside the backend image's build
context, so these tests skip when `datasets/examples/manifest.jsonl` is not reachable
(`compose.test.yaml` mounts the repository's `datasets/` read-only at `/datasets`, so they
run in `scripts/check.sh`; do the same in another dev container to run them there).
They check that the manifest validates, that the SHA-256 values match the files, that
`--examples` reproduces the committed bytes, that the examples never collide with the
default data set, and that `datasets/.gitattributes` / `.editorconfig` protect the bytes.
"""

import hashlib
import json
import re
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path

import pypdfium2
import pytest

from digital_mailroom.domain.rules.consistency import consistency_problems
from digital_mailroom.extraction.ksef import parse_fa3, validate_fa3
from digital_mailroom.tools.synth import cli
from digital_mailroom.tools.synth.manifest import (
    MANIFEST_NAME,
    DocForm,
    ManifestEntry,
    read_manifest,
)
from digital_mailroom.tools.synth.records import (
    DEFAULT_SEED,
    REFERENCE_DATE,
    generate_invoice_records,
    sibling_numbers,
)

DATASETS = Path(__file__).resolve().parents[3] / "datasets"
EXAMPLES = DATASETS / "examples"
REPO = DATASETS.parent

pytestmark = pytest.mark.skipif(
    not (EXAMPLES / MANIFEST_NAME).is_file(), reason="datasets/examples is not mounted"
)

NS = {"fa": "http://crd.gov.pl/wzor/2025/06/25/13775/"}


@pytest.fixture(scope="module")
def all_entries() -> list[ManifestEntry]:
    return read_manifest(EXAMPLES / MANIFEST_NAME)


@pytest.fixture(scope="module")
def entries(all_entries: list[ManifestEntry]) -> list[ManifestEntry]:
    """The invoice examples (trainee requests and e-mails: test_s6_types_generator.py)."""
    return [entry for entry in all_entries if entry.doc_type.value == "invoice"]


# ------------------------------------------------------------------ manifest


def test_manifest_has_three_records_in_three_forms(entries: list[ManifestEntry]) -> None:
    assert len(entries) == 9
    assert {e.seed for e in entries} == {cli.EXAMPLES_SEED}
    assert {cli.EXAMPLES_SEED}.isdisjoint({DEFAULT_SEED})
    assert [e.form for e in entries].count(DocForm.KSEF_XML) == 3
    assert {e.path for e in entries} == {
        f"invoice/{form}/000{i}{suffix}"
        for i in range(3)
        for form, suffix in (
            ("ksef_xml", ".xml"),
            ("pdf", ".pdf"),
            ("image", "-scan.jpg" if i != 1 else "-phone.jpg"),
        )
    }
    assert all(e.defects == () for e in entries)


def test_expected_records_round_trip_and_are_consistent(entries: list[ManifestEntry]) -> None:
    for entry in entries:
        record = entry.expected_invoice()
        # The manifest's JSON is exactly the record's JSON (no lossy round trip).
        assert json.loads(json.dumps(entry.expected)) == entry.expected
        assert consistency_problems(record, tolerance=Decimal(0)) == []
        assert not record.payment.paid
        assert record.payment.payment_date is None


def test_sha256_values_match_the_files_and_no_file_is_unlisted(
    all_entries: list[ManifestEntry],
) -> None:
    for entry in all_entries:
        assert hashlib.sha256((EXAMPLES / entry.path).read_bytes()).hexdigest() == entry.sha256
    on_disk = {p.relative_to(EXAMPLES).as_posix() for p in EXAMPLES.rglob("*") if p.is_file()}
    assert on_disk == {e.path for e in all_entries} | {MANIFEST_NAME}


def test_each_file_agrees_with_its_expected_record(entries: list[ManifestEntry]) -> None:
    for entry in entries:
        path = EXAMPLES / entry.path
        if entry.form is DocForm.KSEF_XML:
            xml = path.read_bytes()
            assert validate_fa3(xml) == []
            root, _ = parse_fa3(xml)
            assert root is not None
            assert root.xpath("string(fa:Fa/fa:P_2)", namespaces=NS) == entry.expected["number"]
            assert (
                root.xpath("string(fa:Podmiot1//fa:NIP)", namespaces=NS)
                == (
                    entry.expected["seller"]["nip"]  # type: ignore[call-overload,index]
                )
            )
        elif entry.form is DocForm.PDF:
            document = pypdfium2.PdfDocument(path.read_bytes())
            try:
                text = " ".join(
                    " ".join(p.get_textpage().get_text_range() for p in document).split()
                )
            finally:
                document.close()
            assert str(entry.expected["number"]) in text
            assert "None" not in text


def test_every_file_of_a_record_has_its_own_number(entries: list[ManifestEntry]) -> None:
    numbers = [(e.expected["seller"]["nip"], e.expected["number"]) for e in entries]  # type: ignore[call-overload,index]
    assert len(set(numbers)) == len(numbers)


def test_no_seller_nip_and_number_pair_is_shared_with_the_default_data_set(
    entries: list[ManifestEntry],
) -> None:
    default_pairs = set()
    for record in generate_invoice_records(DEFAULT_SEED, cli.DEFAULT_COUNT, REFERENCE_DATE):
        for number in sibling_numbers(record, 3):
            default_pairs.add((record.seller.nip, number))
    assert len(default_pairs) == cli.DEFAULT_COUNT * 3
    example_pairs = {
        (e.expected["seller"]["nip"], e.expected["number"])  # type: ignore[call-overload,index]
        for e in entries
    }
    assert example_pairs.isdisjoint(default_pairs)


# ------------------------------------------------------------- regeneration


@pytest.fixture(scope="module")
def regenerated(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("regen")
    (root / "datasets").mkdir()
    mp = pytest.MonkeyPatch()
    mp.chdir(root)
    try:
        assert cli.main(["--examples"]) == 0
    finally:
        mp.undo()
    return root / "datasets" / "examples"


def test_examples_preset_reproduces_the_committed_xml_and_metadata(
    regenerated: Path, all_entries: list[ManifestEntry]
) -> None:
    again = read_manifest(regenerated / MANIFEST_NAME)
    assert [e.path for e in again] == [e.path for e in all_entries]
    for new, old in zip(again, all_entries, strict=True):
        assert new.model_dump(exclude={"sha256"}) == old.model_dump(exclude={"sha256"})
        if old.form in (DocForm.KSEF_XML, DocForm.EML):
            assert (regenerated / new.path).read_bytes() == (EXAMPLES / old.path).read_bytes()
            assert new.sha256 == old.sha256


def test_examples_preset_reproduces_every_committed_byte(regenerated: Path) -> None:
    """Byte for byte, within one image build (fonts and library versions)."""
    for path in sorted(p for p in EXAMPLES.rglob("*") if p.is_file()):
        relative = path.relative_to(EXAMPLES)
        assert (regenerated / relative).read_bytes() == path.read_bytes(), relative.as_posix()


# ------------------------------------------------------ attributes and editors


def test_gitattributes_text_rules_cover_the_xml_and_jsonl() -> None:
    lines = [
        line.split()
        for line in (DATASETS / ".gitattributes").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    assert ["examples/**/*.xml", "-text"] in lines
    assert ["examples/**/*.jsonl", "-text"] in lines
    assert ["examples/**/*.eml", "-text"] in lines


def test_editorconfig_turns_the_repository_rules_off_for_the_examples() -> None:
    text = (DATASETS / ".editorconfig").read_text(encoding="utf-8")
    assert "[examples/**]" in text
    section = text.split("[examples/**]", 1)[1]
    for key in ("charset", "end_of_line", "insert_final_newline", "trim_trailing_whitespace"):
        assert re.search(rf"^{key}\s*=\s*unset\s*$", section, re.MULTILINE), key


def test_committed_examples_have_no_carriage_returns() -> None:
    for path in EXAMPLES.rglob("*"):
        if path.suffix in {".xml", ".jsonl"}:
            assert b"\r" not in path.read_bytes(), path.name


@pytest.mark.skipif(
    shutil.which("git") is None or not (REPO / ".git").exists(),
    reason="needs git and a checkout of the repository",
)
def test_git_check_attr_shows_text_unset_for_xml_and_jsonl() -> None:
    paths = [
        *(f"datasets/examples/invoice/ksef_xml/000{i}.xml" for i in range(3)),
        "datasets/examples/manifest.jsonl",
        "datasets/examples/customer_email/eml/0000.eml",
        "datasets/examples/invoice/pdf/0000.pdf",
        "datasets/examples/invoice/image/0000-scan.jpg",
    ]
    out = subprocess.run(  # noqa: S603
        ["git", "-C", str(REPO), "check-attr", "text", "--", *paths],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    for path in paths:
        assert f"{path}: text: unset" in out
