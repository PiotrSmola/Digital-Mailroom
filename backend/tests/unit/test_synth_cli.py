"""The generator command line: files, manifest, determinism and safety of `--clean`."""

from collections import Counter
from datetime import date
from pathlib import Path

import pytest
from PIL import Image

from digital_mailroom.extraction.ksef import validate_fa3
from digital_mailroom.tools.synth import cli, ksef_xml
from digital_mailroom.tools.synth.cli import (
    DEFAULT_COUNT,
    EARLIEST_REFERENCE_DATE,
    EXAMPLES_SEED,
    GENERATOR_EARLIEST_REFERENCE_DATE,
    GENERATOR_LATEST_REFERENCE_DATE,
    INVOICE_FORMS,
    LATEST_REFERENCE_DATE,
    PDF_LAYOUT,
    GenerationError,
    Options,
    generate_dataset,
    image_seed_for,
    options_from_args,
    profile_for,
    split_for,
)
from digital_mailroom.tools.synth.degrade import pdf_to_image_with_params
from digital_mailroom.tools.synth.manifest import (
    EXAMPLES_DIR,
    GENERATED_DIR,
    MANIFEST_NAME,
    DocForm,
    Split,
    read_manifest,
    sha256_hex,
)
from digital_mailroom.tools.synth.records import (
    DEFAULT_SEED,
    REFERENCE_DATE,
    Defect,
    generate_invoice_records,
    sibling_numbers,
)
from digital_mailroom.tools.synth.render_pdf import (
    DEV_PDF_LAYOUTS,
    TEST_PDF_LAYOUTS,
    render_invoice_pdf,
)

COUNT = 3
# Keys every image's degradation record has, whatever the profile kind.
_COMMON_KEYS = {
    "profile", "jpeg_quality", "width", "height", "rotation_deg", "paper_r", "paper_g",
    "paper_b", "ink_level", "gamma", "blur_radius", "noise_sigma",
}  # fmt: skip
_SCAN_KEYS = {"dpi", "edge_shadow", "edge_shadow_edge", "edge_shadow_strength", "dust_specks"}
_PHONE_KEYS = {
    "page_fill", "keystone_vertical", "keystone_horizontal", "corner_tl_x", "corner_br_y",
    "desk", "page_shadow", "vignette", "light_direction_deg", "hand_shadow", "exposure",
    "chroma_sigma",
}  # fmt: skip


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("run1")
    generate_dataset(Options(out=out, seed=7, count=COUNT))
    return out


def test_every_record_gets_three_files_with_their_own_numbers(generated: Path) -> None:
    entries = read_manifest(generated / MANIFEST_NAME)
    assert len(entries) == 3 * COUNT
    assert Counter(entry.form for entry in entries) == dict.fromkeys(INVOICE_FORMS, COUNT)
    numbers = [entry.expected["number"] for entry in entries]
    assert len(set(numbers)) == len(numbers)
    for index in range(COUNT):
        xml, pdf, image = entries[3 * index : 3 * index + 3]
        assert (xml.form, pdf.form, image.form) == INVOICE_FORMS
        assert xml.path == f"invoice/ksef_xml/{index:04d}.xml"
        assert pdf.path == f"invoice/pdf/{index:04d}.pdf"
        assert image.path == f"invoice/image/{index:04d}-{image.profile}.jpg"
        assert (xml.layout, pdf.layout, image.layout) == ("fa3", "basic", "basic")
        assert (xml.profile, pdf.profile, image.profile) == (None, None, profile_for(index))
        assert (xml.degradation, pdf.degradation) == (None, None)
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


def test_image_entries_record_the_drawn_degradation(generated: Path) -> None:
    images = [e for e in read_manifest(generated / MANIFEST_NAME) if e.form is DocForm.IMAGE]
    assert [image.profile for image in images] == ["scan", "phone", "scan"]
    for index, image in enumerate(images):
        params = image.degradation
        assert params is not None
        assert params["profile"] == image.profile
        kind_keys = _SCAN_KEYS if image.profile == "scan" else _PHONE_KEYS
        other_keys = _PHONE_KEYS if image.profile == "scan" else _SCAN_KEYS
        assert params.keys() >= _COMMON_KEYS | kind_keys
        assert not other_keys & params.keys()
        with Image.open(generated / image.path) as jpeg:
            assert jpeg.size == (params["width"], params["height"])
        # The file and the record are exactly what degrade gives for the image's own PDF.
        pdf = render_invoice_pdf(image.expected_invoice(), PDF_LAYOUT)
        data, drawn = pdf_to_image_with_params(
            pdf, seed=image_seed_for(7, index), profile=image.profile
        )
        assert sha256_hex(data) == image.sha256
        assert drawn == params


def test_same_arguments_give_an_identical_manifest(generated: Path, tmp_path: Path) -> None:
    generate_dataset(Options(out=tmp_path, seed=7, count=COUNT))
    first = (generated / MANIFEST_NAME).read_bytes()
    assert b'"degradation":{"profile":"scan",' in first
    assert (tmp_path / MANIFEST_NAME).read_bytes() == first


def test_image_profiles_option_gives_phone_hard_images(generated: Path, tmp_path: Path) -> None:
    options = options_from_args(
        ["--out", str(tmp_path), "--seed", "7", "--count", "2", "--forms", "image",
         "--image-profiles", "phone_hard", "--trainee-requests", "0"]
    )  # fmt: skip
    assert options.image_profiles == ("phone_hard",)
    entries = generate_dataset(options)
    assert [entry.path for entry in entries] == [
        "invoice/image/0000-phone_hard.jpg",
        "invoice/image/0001-phone_hard.jpg",
    ]
    default = [e for e in read_manifest(generated / MANIFEST_NAME) if e.form is DocForm.IMAGE]
    for entry, same_record in zip(entries, default, strict=False):
        assert entry.profile == "phone_hard"
        assert entry.degradation is not None
        assert entry.degradation["profile"] == "phone_hard"
        assert entry.degradation.keys() >= _COMMON_KEYS | _PHONE_KEYS
        assert entry.expected == same_record.expected  # only the look differs
        assert entry.split == same_record.split
    # Same image seed as the default `phone` image of record 1: same scene, harsher values.
    hard, phone = entries[1].degradation, default[1].degradation
    assert hard is not None
    assert phone is not None
    assert hard["desk"] == phone["desk"]
    assert hard["blur_radius"] != phone["blur_radius"]
    assert (tmp_path / "invoice" / "image" / "0001-phone_hard.jpg").is_file()


def test_image_profiles_are_used_in_turn() -> None:
    profiles = ("phone", "phone_hard", "phone_hard")
    assert [profile_for(i, profiles) for i in range(4)] == [
        "phone", "phone_hard", "phone_hard", "phone",
    ]  # fmt: skip
    parsed = options_from_args(["--image-profiles", " scan , phone_hard,"])
    assert parsed.image_profiles == ("scan", "phone_hard")
    assert options_from_args([]).image_profiles == ("scan", "phone")


@pytest.mark.parametrize("value", ["blurry", "scan,phone_hardest", "", " , "])
def test_unknown_image_profile_is_a_usage_error(
    value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as error:
        options_from_args(["--image-profiles", value])
    assert error.value.code == 2
    message = capsys.readouterr().err
    assert "argument --image-profiles: unknown image profile(s)" in message
    assert "valid: scan, phone, phone_hard" in message


def test_options_reject_an_unknown_image_profile(tmp_path: Path) -> None:
    for profiles in ((), ("scan", "sepia")):
        with pytest.raises(ValueError, match="unknown image profile"):
            Options(out=tmp_path, image_profiles=profiles)


def test_a_subset_of_forms_gives_the_same_entries_for_those_forms(
    generated: Path, tmp_path: Path
) -> None:
    generate_dataset(Options(out=tmp_path, seed=7, count=COUNT, forms=(DocForm.KSEF_XML,)))
    subset = read_manifest(tmp_path / MANIFEST_NAME)
    full = [e for e in read_manifest(generated / MANIFEST_NAME) if e.form is DocForm.KSEF_XML]
    assert subset == full
    assert not (tmp_path / "invoice" / "pdf").exists()


def test_a_record_fa3_cannot_express_fails_the_run_without_a_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The KSeF renderer validates its own output; make that check fail.
    monkeypatch.setattr(ksef_xml, "validate_fa3", lambda xml: ["line 1: broken"])
    (tmp_path / MANIFEST_NAME).write_text("stale\n", encoding="utf-8")
    with pytest.raises(GenerationError) as error:
        generate_dataset(Options(out=tmp_path, count=1, forms=(DocForm.KSEF_XML,)))
    message = str(error.value)
    assert message.startswith("record 0 (")
    assert "cannot render invoice/ksef_xml/0000.xml" in message
    assert "cannot be written as a valid FA(3) document: line 1: broken" in message
    assert isinstance(error.value.__cause__, ValueError)
    assert not (tmp_path / MANIFEST_NAME).exists()

    capsys.readouterr()
    assert cli.main(["--out", str(tmp_path), "--count", "1", "--forms", "ksef_xml"]) == 1
    stderr = capsys.readouterr().err
    assert stderr.startswith("error: record 0 (")
    assert "invoice/ksef_xml/0000.xml" in stderr
    assert "line 1: broken" in stderr
    assert not (tmp_path / MANIFEST_NAME).exists()


def test_a_renderer_error_names_the_record_and_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(record: object, layout: str = "basic") -> bytes:
        raise ValueError("no layout")

    monkeypatch.setattr(cli, "render_invoice_pdf", refuse)
    expected = r"^record 0 \(.+\): cannot render invoice/pdf/0000\.pdf: no layout$"
    with pytest.raises(GenerationError, match=expected):
        generate_dataset(Options(out=tmp_path, count=1, forms=(DocForm.PDF,)))
    assert not (tmp_path / MANIFEST_NAME).exists()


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
    assert options == Options(out=GENERATED_DIR, trainee_requests=20, emails=20)
    assert (options.seed, options.count, options.forms) == (DEFAULT_SEED, 30, tuple(DocForm))
    assert options.reference_date == REFERENCE_DATE
    assert not options.clean
    examples = options_from_args(["--examples"])
    assert (examples.out, examples.count, examples.clean) == (EXAMPLES_DIR, 3, True)
    assert examples.seed == EXAMPLES_SEED
    assert options_from_args(["--examples", "--seed", "9"]).seed == 9
    custom = options_from_args(
        ["--seed", "5", "--count", "4", "--out", "x", "--forms", "pdf, ksef_xml",
         "--reference-date", "2026-03-01", "--clean", "--image-profiles", "phone,phone_hard"]
    )  # fmt: skip
    assert custom == Options(
        out=Path("x"),
        seed=5,
        count=4,
        forms=(DocForm.KSEF_XML, DocForm.PDF),
        reference_date=date(2026, 3, 1),
        clean=True,
        image_profiles=("phone", "phone_hard"),
        trainee_requests=20,
        emails=20,
    )


@pytest.mark.parametrize(
    "argv",
    [["--forms", "docx"], ["--forms", ""], ["--count", "0"], ["--reference-date", "15.11.2026"]],
)
def test_bad_arguments_exit_with_usage_error(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as error:
        options_from_args(argv)
    assert error.value.code == 2


def test_reference_date_range_follows_fa3() -> None:
    assert date(2025, 10, 31) == EARLIEST_REFERENCE_DATE  # 2025-09-01 + 60 days of issue dates
    assert date(2049, 12, 2) == LATEST_REFERENCE_DATE  # 2050-01-01 - 30 days to the due date
    edge = options_from_args(["--reference-date", "2025-10-31"])
    assert edge.reference_date == EARLIEST_REFERENCE_DATE
    # Without the XML form any date works: PDFs and images have no FA(3) limits.
    early = options_from_args(["--reference-date", "2020-01-01", "--forms", "pdf,image"])
    assert early.reference_date == date(2020, 1, 1)
    with pytest.raises(ValueError, match=r"outside 2025-10-31\.\.2049-12-02"):
        Options(out=Path("x"), reference_date=date(2025, 10, 30))


@pytest.mark.parametrize("value", ["2025-10-30", "2049-12-03", "2000-01-01"])
def test_a_reference_date_fa3_cannot_express_is_a_usage_error(
    value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as error:
        options_from_args(["--reference-date", value])
    assert error.value.code == 2
    message = capsys.readouterr().err
    assert f"argument --reference-date: {value} is outside 2025-10-31..2049-12-02" in message
    assert "from 2025-09-01" in message


def test_reference_date_range_without_ksef_keeps_every_date_valid() -> None:
    # date.min + 60 days of issue dates + 31 days of margin (sale dates); date.max - 30 days.
    assert date(1, 4, 2) == GENERATOR_EARLIEST_REFERENCE_DATE
    assert date(9999, 12, 1) == GENERATOR_LATEST_REFERENCE_DATE
    for value in (GENERATOR_EARLIEST_REFERENCE_DATE, GENERATOR_LATEST_REFERENCE_DATE):
        options = options_from_args(["--reference-date", value.isoformat(), "--forms", "pdf"])
        assert options.reference_date == value
    with pytest.raises(ValueError, match=r"outside 0001-04-02\.\.9999-12-01"):
        Options(out=Path("x"), reference_date=date(9999, 12, 2), forms=(DocForm.PDF,))


@pytest.mark.parametrize(
    "argv",
    [
        ["--reference-date", "0001-01-15", "--forms", "pdf"],
        ["--reference-date", "9999-12-31", "--forms", "pdf"],
        ["--reference-date", "0001-04-01", "--forms", "image"],
        ["--reference-date", "9999-12-31"],
    ],
)
def test_a_reference_date_near_the_ends_of_the_calendar_is_a_usage_error(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as error:
        options_from_args(argv)
    assert error.value.code == 2
    message = capsys.readouterr().err
    assert f"argument --reference-date: {argv[1]} is outside 0001-04-02..9999-12-01" in message
    assert "Traceback" not in message


def test_records_at_the_ends_of_the_safe_range_render(tmp_path: Path) -> None:
    for value in (GENERATOR_EARLIEST_REFERENCE_DATE, GENERATOR_LATEST_REFERENCE_DATE):
        out = tmp_path / value.isoformat()
        options = Options(out=out, count=2, forms=(DocForm.PDF,), reference_date=value)
        assert len(generate_dataset(options)) == 2


def test_an_overflowing_date_is_a_generation_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def overflow(*args: object, **kwargs: object) -> object:
        raise OverflowError("date value out of range")

    monkeypatch.setattr(cli, "generate_invoice_records", overflow)
    with pytest.raises(GenerationError, match=r"^cannot generate the records: date value out"):
        generate_dataset(Options(out=tmp_path / "a", count=1, forms=(DocForm.PDF,)))
    monkeypatch.undo()
    monkeypatch.setattr(cli, "render_invoice_pdf", overflow)
    with pytest.raises(GenerationError, match=r"^record 0 \(.+\): cannot render invoice/pdf"):
        generate_dataset(Options(out=tmp_path / "b", count=1, forms=(DocForm.PDF,)))
    out = tmp_path / "c"
    assert cli.main(["--out", str(out), "--count", "1", "--forms", "pdf"]) == 1
    assert "error: record 0 (" in capsys.readouterr().err
    assert not (out / MANIFEST_NAME).exists()


def test_a_number_the_model_refuses_is_a_generation_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "sibling_numbers", lambda record, count, **kw: ("   ",) * count)
    with pytest.raises(GenerationError, match=r"^record 0 \(.+\): cannot give invoice/ksef_xml"):
        generate_dataset(Options(out=tmp_path, count=1, forms=(DocForm.KSEF_XML,)))
    assert not (tmp_path / MANIFEST_NAME).exists()
    assert cli.main(["--out", str(tmp_path), "--count", "1", "--forms", "ksef_xml"]) == 1


def test_invoice_numbers_remain_unique_when_records_repeat_a_number(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (record,) = generate_invoice_records(DEFAULT_SEED, 1)
    monkeypatch.setattr(cli, "generate_invoice_records", lambda *args: [record, record])
    entries = generate_dataset(Options(out=tmp_path, count=2, forms=(DocForm.PDF,)))

    assert [entry.expected["number"] for entry in entries] == list(sibling_numbers(record, 6)[1::3])


def test_examples_do_not_overlap_the_default_data_set() -> None:
    def keys(seed: int, count: int) -> set[tuple[str, str]]:
        return {
            (record.seller.nip, number)
            for record in generate_invoice_records(seed, count)
            for number in sibling_numbers(record, 3)
        }

    examples = options_from_args(["--examples"])
    assert not keys(examples.seed, examples.count) & keys(DEFAULT_SEED, DEFAULT_COUNT)


def test_varied_layouts_are_reserved_by_split(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Capture the PDF the image path receives without repeating the rasterisation
    # tests. The PDF and image carry different numbers, so compare against the
    # renderer invoked with each file's own ground truth.
    image_pdfs: list[bytes] = []

    def rasterise(pdf: bytes, *, seed: int, profile: str) -> tuple[bytes, dict[str, str]]:
        image_pdfs.append(pdf)
        return b"jpeg", {"profile": profile}

    monkeypatch.setattr(cli, "pdf_to_image_with_params", rasterise)
    options = options_from_args(
        [
            "--vary-invoice-layouts",
            "--seed",
            "7",
            "--count",
            "11",
            "--out",
            str(tmp_path),
            "--trainee-requests",
            "0",
            "--emails",
            "0",
        ]
    )
    entries = generate_dataset(options)
    pdfs = [entry for entry in entries if entry.form is DocForm.PDF]
    images = [entry for entry in entries if entry.form is DocForm.IMAGE]
    assert len(pdfs) == len(images) == 11
    assert {entry.layout for entry in pdfs if entry.split is Split.DEV} == set(DEV_PDF_LAYOUTS)
    assert {entry.layout for entry in pdfs if entry.split is Split.TEST} == set(TEST_PDF_LAYOUTS)
    for pdf, image, source_pdf in zip(pdfs, images, image_pdfs, strict=True):
        assert (pdf.layout, pdf.split) == (image.layout, image.split)
        assert (tmp_path / pdf.path).read_bytes() == render_invoice_pdf(
            pdf.expected_invoice(), pdf.layout
        )
        assert source_pdf == render_invoice_pdf(image.expected_invoice(), image.layout)
    assert {entry.layout for entry in entries if entry.form is DocForm.KSEF_XML} == {"fa3"}


def test_examples_keep_the_basic_layout() -> None:
    with pytest.raises(SystemExit) as error:
        options_from_args(["--examples", "--vary-invoice-layouts"])
    assert error.value.code == 2


def test_evaluation_invoices_label_schema_valid_defects(tmp_path: Path) -> None:
    options = Options(
        out=tmp_path, seed=7, count=15, forms=(DocForm.KSEF_XML,), invoice_defects=True
    )
    entries = generate_dataset(options)
    # One record in five of each split (the plan: `test_synth_defect_plan.py`).
    labelled = [entry.defects for entry in entries if entry.defects]
    assert labelled and all(len(defects) == 1 for defects in labelled)
    assert {defect for (defect,) in labelled} <= {defect.value for defect in Defect}
    assert len(labelled) == 3
    assert all(not validate_fa3((tmp_path / entry.path).read_bytes()) for entry in entries)
