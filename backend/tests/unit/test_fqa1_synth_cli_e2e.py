"""Final QA, stage 1: the generator command line end to end (small counts)."""

import hashlib
from collections import Counter
from pathlib import Path

import pytest

from digital_mailroom.tools.synth import cli
from digital_mailroom.tools.synth.manifest import MANIFEST_NAME, DocForm, Split, read_manifest

SEED = "11"


def _run(*argv: str) -> int:
    """The command line with invoices only (the stage-6 types: test_s6_types_generator.py)."""
    return cli.main([*argv, "--trainee-requests", "0", "--emails", "0"])


@pytest.fixture(scope="module")
def full_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("full")
    assert _run("--seed", SEED, "--count", "2", "--out", str(out)) == 0
    return out


def test_file_layout_and_manifest_match_the_files(full_run: Path) -> None:
    entries = read_manifest(full_run / MANIFEST_NAME)
    assert len(entries) == 6
    expected_paths = {
        "invoice/ksef_xml/0000.xml",
        "invoice/ksef_xml/0001.xml",
        "invoice/pdf/0000.pdf",
        "invoice/pdf/0001.pdf",
        "invoice/image/0000-scan.jpg",
        "invoice/image/0001-phone.jpg",
    }
    assert {e.path for e in entries} == expected_paths
    on_disk = {p.relative_to(full_run).as_posix() for p in full_run.rglob("*") if p.is_file()} - {
        MANIFEST_NAME
    }
    assert on_disk == expected_paths
    for entry in entries:
        data = (full_run / entry.path).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry.sha256
        assert entry.seed == int(SEED)
        assert entry.expected_invoice().number == entry.expected["number"]
        assert entry.defects == ()
    assert (full_run / MANIFEST_NAME).read_bytes().endswith(b"\n")
    assert b"\r" not in (full_run / MANIFEST_NAME).read_bytes()
    assert str(full_run) not in (full_run / MANIFEST_NAME).read_text(encoding="utf-8")


def test_split_is_shared_by_the_forms_of_a_record(full_run: Path) -> None:
    by_record: dict[str, set[Split]] = {}
    for entry in read_manifest(full_run / MANIFEST_NAME):
        by_record.setdefault(Path(entry.path).stem[:4], set()).add(entry.split)
    assert all(len(splits) == 1 for splits in by_record.values())


def test_same_arguments_give_a_deterministic_manifest(tmp_path: Path) -> None:
    first, second = tmp_path / "a", tmp_path / "b"
    for out in (first, second):
        assert _run("--seed", SEED, "--count", "4", "--forms", "ksef_xml", "--out", str(out)) == 0
    assert (first / MANIFEST_NAME).read_bytes() == (second / MANIFEST_NAME).read_bytes()
    assert (
        _run("--seed", "12", "--count", "4", "--forms", "ksef_xml", "--out", str(tmp_path / "c"))
        == 0
    )
    assert (first / MANIFEST_NAME).read_bytes() != (tmp_path / "c" / MANIFEST_NAME).read_bytes()


@pytest.mark.parametrize(
    "forms", [["ksef_xml"], ["pdf"], ["image"], ["pdf", "ksef_xml"], ["image", "pdf"]]
)
def test_forms_subset_writes_only_those_forms(tmp_path: Path, forms: list[str]) -> None:
    assert (
        _run("--seed", SEED, "--count", "1", "--forms", ",".join(forms), "--out", str(tmp_path))
        == 0
    )
    entries = read_manifest(tmp_path / MANIFEST_NAME)
    assert {e.form.value for e in entries} == set(forms)
    assert {p.name for p in (tmp_path / "invoice").iterdir()} == set(forms)
    assert len(entries) == len(forms)


def test_a_forms_number_does_not_depend_on_the_other_forms(tmp_path: Path) -> None:
    assert (
        _run("--seed", SEED, "--count", "1", "--forms", "image", "--out", str(tmp_path / "i")) == 0
    )
    assert _run("--seed", SEED, "--count", "1", "--out", str(tmp_path / "all")) == 0
    (only,) = read_manifest(tmp_path / "i" / MANIFEST_NAME)
    full = {e.form: e for e in read_manifest(tmp_path / "all" / MANIFEST_NAME)}
    assert only.expected["number"] == full[DocForm.IMAGE].expected["number"]
    assert len({e.expected["number"] for e in full.values()}) == 3


def test_split_ratio_is_roughly_70_30_over_100_records(tmp_path: Path) -> None:
    assert (
        _run("--seed", SEED, "--count", "100", "--forms", "ksef_xml", "--out", str(tmp_path)) == 0
    )
    entries = read_manifest(tmp_path / MANIFEST_NAME)
    counts = Counter(e.split for e in entries)
    assert sum(counts.values()) == 100
    assert 55 <= counts[Split.DEV] <= 85
    assert counts[Split.TEST] == 100 - counts[Split.DEV]
    invoices = [e.expected_invoice() for e in entries]
    numbers = [(r.seller.nip, r.number) for r in invoices]
    assert len(set(numbers)) == 100


def test_fewer_records_without_clean_keep_old_files_but_not_old_manifest_lines(
    tmp_path: Path,
) -> None:
    assert _run("--seed", SEED, "--count", "3", "--forms", "ksef_xml", "--out", str(tmp_path)) == 0
    assert _run("--seed", SEED, "--count", "1", "--forms", "ksef_xml", "--out", str(tmp_path)) == 0
    assert len(read_manifest(tmp_path / MANIFEST_NAME)) == 1
    assert (tmp_path / "invoice/ksef_xml/0002.xml").exists()


def test_clean_removes_old_files_inside_datasets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    stale = tmp_path / "datasets" / "generated" / "stale.txt"
    stale.parent.mkdir(parents=True)
    stale.write_text("x")
    assert _run("--count", "1", "--forms", "ksef_xml", "--clean") == 0
    assert not stale.exists()
    assert (tmp_path / "datasets/generated" / MANIFEST_NAME).exists()


@pytest.mark.parametrize("target", ["datasets", "datasets/", ".", "..", "elsewhere", "datasets/.."])
def test_clean_is_refused_outside_datasets_and_for_datasets_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    root = tmp_path / "work"
    (root / "datasets" / "generated").mkdir(parents=True)
    (root / "elsewhere").mkdir()
    sentinels = [root / "datasets" / "keep.txt", root / "elsewhere" / "keep.txt", root / "keep.txt"]
    for sentinel in sentinels:
        sentinel.write_text("x")
    monkeypatch.chdir(root)
    assert _run("--count", "1", "--forms", "ksef_xml", "--out", target, "--clean") == 1
    assert all(sentinel.exists() for sentinel in sentinels)
    assert not (root / MANIFEST_NAME).exists()
    assert not (root / "datasets" / MANIFEST_NAME).exists()


def test_clean_refuses_an_absolute_path_and_a_symlink_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "work"
    outside = tmp_path / "outside"
    (root / "datasets").mkdir(parents=True)
    outside.mkdir()
    (outside / "keep.txt").write_text("x")
    monkeypatch.chdir(root)
    assert _run("--count", "1", "--forms", "ksef_xml", "--out", str(outside), "--clean") == 1
    try:
        (root / "datasets" / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not available")
    assert _run("--count", "1", "--forms", "ksef_xml", "--out", "datasets/link", "--clean") == 1
    assert (outside / "keep.txt").exists()


def test_examples_preset_writes_three_records_and_cleans_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    stale = tmp_path / "datasets" / "examples" / "old.txt"
    stale.parent.mkdir(parents=True)
    stale.write_text("x")
    assert _run("--examples", "--forms", "ksef_xml") == 0
    assert not stale.exists()
    assert len(read_manifest(tmp_path / "datasets/examples" / MANIFEST_NAME)) == 3


@pytest.mark.parametrize(
    "argv",
    [
        ["--count", "-1"],
        ["--count", "abc"],
        ["--seed", "x"],
        ["--forms", "pdf,docx"],
        ["--image-profiles", "scan,bogus"],
        ["--image-profiles", ""],
        ["--reference-date", "2026-13-01"],
        ["--reference-date", "2025-03-01"],
        ["--reference-date", "0001-01-15", "--forms", "pdf"],
        ["--reference-date", "9999-12-31", "--forms", "pdf"],
        ["--no-such-option"],
    ],
)
def test_invalid_options_exit_2_and_write_nothing(
    tmp_path: Path, argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as error:
        _run(*argv, "--out", str(tmp_path / "out"))
    assert error.value.code == 2
    assert not (tmp_path / "out").exists()
    assert "usage" in capsys.readouterr().err.lower()


def test_unusable_output_target_is_an_error_exit_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "a-file"
    target.write_text("x")
    assert _run("--count", "1", "--forms", "ksef_xml", "--out", str(target)) == 1
    assert f"error: the output {target} is a file, not a directory" in capsys.readouterr().err
    assert target.read_text() == "x"
    # A file where a form directory should go is an error exit too.
    out = tmp_path / "out"
    (out / "invoice").mkdir(parents=True)
    (out / "invoice" / "ksef_xml").write_text("x")
    assert _run("--count", "1", "--forms", "ksef_xml", "--out", str(out)) == 1
    assert "error: cannot write " in capsys.readouterr().err
    assert not (out / MANIFEST_NAME).exists()


def test_image_profiles_cycle_by_record_index(tmp_path: Path) -> None:
    assert (
        _run(
            "--seed",
            SEED,
            "--count",
            "3",
            "--forms",
            "image",
            "--image-profiles",
            "phone,phone_hard,phone",
            "--out",
            str(tmp_path),
        )
        == 0
    )
    entries = read_manifest(tmp_path / MANIFEST_NAME)
    assert [e.profile for e in entries] == ["phone", "phone_hard", "phone"]
    assert [Path(e.path).name for e in entries] == [
        "0000-phone.jpg",
        "0001-phone_hard.jpg",
        "0002-phone.jpg",
    ]
