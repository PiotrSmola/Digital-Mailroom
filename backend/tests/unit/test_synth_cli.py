"""The generator command line: files, manifest, determinism and safety of `--clean`."""

from collections import Counter
from datetime import date
from pathlib import Path

import pytest

from digital_mailroom.extraction.ksef import validate_fa3
from digital_mailroom.tools.synth import cli
from digital_mailroom.tools.synth.cli import (
    GenerationError,
    Options,
    generate_dataset,
    options_from_args,
    profile_for,
    split_for,
)
from digital_mailroom.tools.synth.manifest import (
    EXAMPLES_DIR,
    GENERATED_DIR,
    MANIFEST_NAME,
    DocForm,
    Split,
    read_manifest,
    sha256_hex,
)
from digital_mailroom.tools.synth.records import DEFAULT_SEED, REFERENCE_DATE

COUNT = 3


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("run1")
    generate_dataset(Options(out=out, seed=7, count=COUNT))
    return out


def test_every_record_gets_three_files_with_their_own_numbers(generated: Path) -> None:
    entries = read_manifest(generated / MANIFEST_NAME)
    assert len(entries) == 3 * COUNT
    assert Counter(entry.form for entry in entries) == dict.fromkeys(DocForm, COUNT)
    numbers = [entry.expected["number"] for entry in entries]
    assert len(set(numbers)) == len(numbers)
    for index in range(COUNT):
        xml, pdf, image = entries[3 * index : 3 * index + 3]
        assert (xml.form, pdf.form, image.form) == tuple(DocForm)
        assert xml.path == f"invoice/ksef_xml/{index:04d}.xml"
        assert pdf.path == f"invoice/pdf/{index:04d}.pdf"
        assert image.path == f"invoice/image/{index:04d}-{image.profile}.jpg"
        assert (xml.layout, pdf.layout, image.layout) == ("fa3", "basic", "basic")
        assert (xml.profile, pdf.profile, image.profile) == (None, None, profile_for(index))
        assert xml.split == pdf.split == image.split == split_for(7, index)
        # same invoice apart from the number
        bodies = [{**e.expected, "number": None} for e in (xml, pdf, image)]
        assert bodies[0] == bodies[1] == bodies[2]
    for entry in entries:
        data = (generated / entry.path).read_bytes()
        assert sha256_hex(data) == entry.sha256
        assert entry.seed == 7
        assert entry.defects == ()
        if entry.form is DocForm.KSEF_XML:
            assert validate_fa3(data) == []
            assert f"<P_2>{entry.expected['number']}</P_2>" in data.decode("utf-8")
        elif entry.form is DocForm.PDF:
            assert data.startswith(b"%PDF-")
        else:
            assert data.startswith(b"\xff\xd8")


def test_same_arguments_give_an_identical_manifest(generated: Path, tmp_path: Path) -> None:
    generate_dataset(Options(out=tmp_path, seed=7, count=COUNT))
    first = (generated / MANIFEST_NAME).read_bytes()
    assert (tmp_path / MANIFEST_NAME).read_bytes() == first


def test_a_subset_of_forms_gives_the_same_entries_for_those_forms(
    generated: Path, tmp_path: Path
) -> None:
    generate_dataset(Options(out=tmp_path, seed=7, count=COUNT, forms=(DocForm.KSEF_XML,)))
    subset = read_manifest(tmp_path / MANIFEST_NAME)
    full = [e for e in read_manifest(generated / MANIFEST_NAME) if e.form is DocForm.KSEF_XML]
    assert subset == full
    assert not (tmp_path / "invoice" / "pdf").exists()


def test_invalid_xml_fails_the_run_without_a_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / MANIFEST_NAME).write_text("stale\n", encoding="utf-8")
    monkeypatch.setattr(cli, "validate_fa3", lambda xml: ["line 1: broken"])
    with pytest.raises(GenerationError, match="invalid FA\\(3\\) XML: line 1: broken"):
        generate_dataset(Options(out=tmp_path, count=1, forms=(DocForm.KSEF_XML,)))
    assert not (tmp_path / MANIFEST_NAME).exists()
    assert cli.main(["--out", str(tmp_path), "--count", "1", "--forms", "ksef_xml"]) == 1


def test_split_and_profiles_are_deterministic_and_mixed() -> None:
    splits = [split_for(DEFAULT_SEED, index) for index in range(1000)]
    assert splits == [split_for(DEFAULT_SEED, index) for index in range(1000)]
    dev = splits.count(Split.DEV)
    assert 640 <= dev <= 760
    assert [profile_for(index) for index in range(4)] == ["scan", "phone", "scan", "phone"]


def test_clean_only_inside_datasets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    keep = tmp_path / "datasets" / ".gitkeep"
    keep.parent.mkdir()
    keep.touch()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    for out in (Path("datasets"), Path("."), Path("datasets/.."), outside):
        with pytest.raises(GenerationError, match="--clean only works inside"):
            cli._clean(out)
    assert keep.exists()
    assert outside.exists()
    inside = Path("datasets/generated")
    (inside / "invoice").mkdir(parents=True)
    (inside / "invoice" / "old.xml").touch()
    cli._clean(inside)
    assert not inside.exists()
    cli._clean(inside)  # missing directory: nothing to do


def test_options_defaults_and_examples_preset() -> None:
    options = options_from_args([])
    assert options == Options(out=GENERATED_DIR)
    assert (options.seed, options.count, options.forms) == (DEFAULT_SEED, 30, tuple(DocForm))
    assert options.reference_date == REFERENCE_DATE
    assert not options.clean
    examples = options_from_args(["--examples"])
    assert (examples.out, examples.count, examples.clean) == (EXAMPLES_DIR, 3, True)
    custom = options_from_args(
        ["--seed", "5", "--count", "4", "--out", "x", "--forms", "pdf, ksef_xml",
         "--reference-date", "2025-03-01", "--clean"]
    )  # fmt: skip
    assert custom == Options(
        out=Path("x"),
        seed=5,
        count=4,
        forms=(DocForm.KSEF_XML, DocForm.PDF),
        reference_date=date(2025, 3, 1),
        clean=True,
    )


@pytest.mark.parametrize(
    "argv",
    [["--forms", "docx"], ["--forms", ""], ["--count", "0"], ["--reference-date", "15.11.2026"]],
)
def test_bad_arguments_exit_with_usage_error(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as error:
        options_from_args(argv)
    assert error.value.code == 2
