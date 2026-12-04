"""Command line of the generator: records -> KSeF XML, PDF, image and .eml files + manifest.

    docker compose --profile tools run --rm tools python -m digital_mailroom.tools.synth
    ... python -m digital_mailroom.tools.synth --count 30 --clean
    ... python -m digital_mailroom.tools.synth --examples
    ... python -m digital_mailroom.tools.synth --image-profiles phone_hard --forms image

Every file gets its own invoice number. The XML takes the first available number for
the record and the PDF and image continue the seller's sequence. The KSeF renderer validates
its output against the bundled FA(3) schema and refuses a record FA(3)
cannot express. A record that cannot be rendered fails the run (exit code 1, naming the
record and the file) and no manifest is written. An image's entry records the degradation
values drawn for it (`pdf_to_image_with_params`).

The output depends only on the arguments: records, numbers, image seeds, profiles and the
dev/test split all derive from `(seed, record index)`; the image seed does not depend on
the profile, so `phone` and `phone_hard` sets of one seed show the same scenes. With
`--vary-invoice-layouts`, PDF and image records rotate through different layout pools
for the two splits. With `--invoice-defects`, about one record in five of each split
carries one labelled defect (`invoice_plan`), and some test records come from the seller
of an earlier clean dev record: with its bank account (a returning supplier), with
another account (`bank_account_changed`) or with its number (`duplicate_number`).

Trainee requests (`--trainee-requests`) and customer e-mails (`--emails`) follow the
invoices in the manifest. Each trainee request is one file, PDF and scanned image in turn
(`trainee_request/pdf/0000.pdf`, `trainee_request/image/0001-scan.jpg`, ...), each with
its own printed form number (the manifest `key`); each e-mail one `.eml`
(`customer_email/eml/0000.eml`). About a quarter of the trainee requests and a sixth of
the e-mails carry a deliberate defect, listed in `defects`; `--examples` uses a fixed plan
instead (`EXAMPLES_TRAINEE_DEFECTS`, `EXAMPLES_EMAIL_DEFECTS`, `EXAMPLES_EMAIL_HTML`).
"""

import argparse
import hashlib
import shutil
import sys
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from digital_mailroom.tools.synth.degrade import IMAGE_PROFILES, pdf_to_image_with_params
from digital_mailroom.tools.synth.emails import (
    EmailDefect,
    generate_customer_emails,
    render_eml,
)
from digital_mailroom.tools.synth.emails import defect_for as email_defect_for
from digital_mailroom.tools.synth.emails import html_for as email_html_for
from digital_mailroom.tools.synth.ksef_xml import render_ksef_xml
from digital_mailroom.tools.synth.manifest import (
    DATASETS_DIR,
    EXAMPLES_DIR,
    GENERATED_DIR,
    MANIFEST_NAME,
    TYPE_FORMS,
    DegradationParams,
    DocForm,
    DocType,
    ManifestEntry,
    Split,
    customer_email_entry,
    invoice_entry,
    trainee_request_entry,
    write_manifest,
)
from digital_mailroom.tools.synth.records import (
    DEFAULT_SEED,
    HISTORY_DEFECTS,
    ISSUE_WINDOW_DAYS,
    MAX_DUE_DAYS,
    REFERENCE_DATE,
    Defect,
    InvoiceRecord,
    generate_invoice_records,
    sibling_numbers,
    with_defect,
    with_number,
    with_seller_of,
)
from digital_mailroom.tools.synth.render_pdf import (
    DEV_PDF_LAYOUTS,
    TEST_PDF_LAYOUTS,
    render_invoice_pdf,
    render_trainee_request_pdf,
)
from digital_mailroom.tools.synth.trainee_requests import (
    TraineeDefect,
    TraineeRequestDocument,
    generate_trainee_requests,
)
from digital_mailroom.tools.synth.trainee_requests import defect_for as trainee_defect_for

DEFAULT_COUNT: Final = 30
EXAMPLES_COUNT: Final = 3
# Trainee requests and customer e-mails of a command-line run (`Options` itself defaults
# to none, so a library call renders invoices only unless it asks for more).
DEFAULT_TRAINEE_REQUESTS: Final = 20
DEFAULT_EMAILS: Final = 20
EXAMPLES_TRAINEE_REQUESTS: Final = 3
EXAMPLES_EMAILS: Final = 3
# The committed examples show each case once: a clean trainee request PDF, a scan with a
# malformed trainee number, a PDF naming a course the trainee is not enrolled in; a plain
# e-mail, one with an HTML alternative, one with an unusable sender address. Records past
# the plan (a larger count) draw their defects as usual.
EXAMPLES_TRAINEE_DEFECTS: Final[tuple[TraineeDefect | None, ...]] = (
    None,
    TraineeDefect.TRAINEE_NUMBER_FORMAT,
    TraineeDefect.TRAINEE_COURSE_MISMATCH,
)
EXAMPLES_EMAIL_DEFECTS: Final[tuple[EmailDefect | None, ...]] = (
    None,
    None,
    EmailDefect.INVALID_SENDER_ADDRESS,
)
EXAMPLES_EMAIL_HTML: Final[tuple[bool, ...]] = (False, True, False)
# The committed examples have a seed of their own: with the default seed they would be
# records 0-2 of every default data set (record i does not depend on the count), so a demo
# loading both would see byte-identical files and duplicate invoice numbers.
EXAMPLES_SEED: Final = 20261101
PDF_LAYOUT: Final = "basic"
XML_LAYOUT: Final = "fa3"
_INVOICE_LAYOUTS: Final[dict[Split, tuple[str, ...]]] = {
    Split.DEV: DEV_PDF_LAYOUTS,
    Split.TEST: TEST_PDF_LAYOUTS,
}
DEV_SHARE_PERCENT: Final = 70
# `--invoice-defects`: one record in this many of each split carries a defect (about
# 20 %), from these cycles. The test split leads with the defects that need an approved
# earlier invoice of the same seller, which the evaluator preloads from the dev split.
DEFECT_EVERY: Final = 5
TEST_DEFECTS: Final = (
    Defect.BANK_ACCOUNT_CHANGED,
    Defect.DUPLICATE_NUMBER,
    Defect.TOTALS,
    Defect.FUTURE_ISSUE_DATE,
    Defect.SELLER_NIP,
    Defect.DUE_DATE,
    Defect.FOREIGN_BUYER_NIP,
)
DEV_DEFECTS: Final = (
    Defect.TOTALS,
    Defect.SELLER_NIP,
    Defect.FOREIGN_BUYER_NIP,
    Defect.FUTURE_ISSUE_DATE,
    Defect.DUE_DATE,
)
# Default image profiles (the stage-1 data set), used in turn; `--image-profiles` picks
# others, e.g. `phone_hard` for the stage-7 evaluation set.
GENERATOR_PROFILES: Final = ("scan", "phone")

# Which of a record's sibling numbers each form carries (fixed, so a form's file does not
# depend on which other forms are generated).
_NUMBER_SLOT: Final = {DocForm.KSEF_XML: 0, DocForm.PDF: 1, DocForm.IMAGE: 2}
_EXTENSION: Final = {
    DocForm.KSEF_XML: "xml",
    DocForm.PDF: "pdf",
    DocForm.IMAGE: "jpg",
    DocForm.EML: "eml",
}
INVOICE_FORMS: Final = TYPE_FORMS[DocType.INVOICE]

_WRITE_HINT: Final = (
    "The tools container runs as TOOLS_UID:TOOLS_GID (default 10001) and must be allowed "
    "to write ./datasets; on Linux set both in .env to the output of `id -u` and `id -g` "
    "(see .env.example). Files left by a run under another user must be removed by it."
)


def check_image_profiles(profiles: Sequence[str]) -> tuple[str, ...]:
    """`profiles` as a tuple; `ValueError` when empty or naming an unknown profile."""
    unknown = sorted(set(profiles) - set(IMAGE_PROFILES))
    if unknown or not profiles:
        raise ValueError(
            f"unknown image profile(s) {', '.join(unknown) or '(none)'}; "
            f"valid: {', '.join(IMAGE_PROFILES)}"
        )
    return tuple(profiles)


check_image_profiles(GENERATOR_PROFILES)

# Issue dates go back `ISSUE_WINDOW_DAYS` from the reference date (sale dates a few days
# more) and due dates up to `MAX_DUE_DAYS` after the issue date, so the reference date must
# leave room on both sides. Any form: the dates must exist (`date.min`..`date.max`; the
# margin covers the sale date). With KSeF XML: FA(3) dates an invoice's creation
# (`Naglowek/DataWytworzeniaFa`, derived from the issue date) from 2025-09-01, and every
# FA(3) date ends at 2050-01-01.
DATE_MARGIN_DAYS: Final = 31
GENERATOR_EARLIEST_REFERENCE_DATE: Final = date.min + timedelta(
    days=ISSUE_WINDOW_DAYS + DATE_MARGIN_DAYS
)
GENERATOR_LATEST_REFERENCE_DATE: Final = date.max - timedelta(days=MAX_DUE_DAYS)
FA3_EARLIEST_CREATION: Final = date(2025, 9, 1)
FA3_LATEST_DATE: Final = date(2050, 1, 1)
EARLIEST_REFERENCE_DATE: Final = FA3_EARLIEST_CREATION + timedelta(days=ISSUE_WINDOW_DAYS)
LATEST_REFERENCE_DATE: Final = FA3_LATEST_DATE - timedelta(days=MAX_DUE_DAYS)


def check_reference_date(reference_date: date, forms: Sequence[DocForm]) -> date:
    """`reference_date`; `ValueError` when its records' dates cannot exist, or when the
    KSeF XML of its records cannot be valid."""
    if not GENERATOR_EARLIEST_REFERENCE_DATE <= reference_date <= GENERATOR_LATEST_REFERENCE_DATE:
        raise ValueError(
            f"{reference_date} is outside "
            f"{GENERATOR_EARLIEST_REFERENCE_DATE}..{GENERATOR_LATEST_REFERENCE_DATE}: issue "
            f"dates go back {ISSUE_WINDOW_DAYS} days and due dates up to {MAX_DUE_DAYS} days "
            "after issue, and every date must lie between "
            f"{date.min} and {date.max}"
        )
    if DocForm.KSEF_XML in forms and not (
        EARLIEST_REFERENCE_DATE <= reference_date <= LATEST_REFERENCE_DATE
    ):
        raise ValueError(
            f"{reference_date} is outside {EARLIEST_REFERENCE_DATE}..{LATEST_REFERENCE_DATE}: "
            f"FA(3) dates an invoice's creation from {FA3_EARLIEST_CREATION} (issue dates go "
            f"back {ISSUE_WINDOW_DAYS} days) and accepts no date after {FA3_LATEST_DATE} "
            f"(due dates up to {MAX_DUE_DAYS} days after issue); pick a date in the range "
            "or leave ksef_xml out of --forms"
        )
    return reference_date


class GenerationError(RuntimeError):
    """The run cannot produce a valid data set (unrenderable record, unwritable output)."""


@dataclass(frozen=True, slots=True)
class Options:
    out: Path
    seed: int = DEFAULT_SEED
    count: int = DEFAULT_COUNT
    forms: tuple[DocForm, ...] = tuple(DocForm)
    reference_date: date = REFERENCE_DATE
    clean: bool = False
    # Used in turn by record index (scan, phone, scan, ...); repeat one to weight it.
    image_profiles: tuple[str, ...] = GENERATOR_PROFILES
    # Trainee requests (each one file: PDF and image in turn, from `forms`) and customer
    # e-mails (`.eml`, when `eml` is in `forms`).
    trainee_requests: int = 0
    emails: int = 0
    # Use the committed examples' defect plan (`EXAMPLES_*`) for the first records.
    example_plan: bool = False
    vary_invoice_layouts: bool = False
    invoice_defects: bool = False

    def __post_init__(self) -> None:
        check_image_profiles(self.image_profiles)
        check_reference_date(self.reference_date, self.forms)
        if self.count < 0 or self.trainee_requests < 0 or self.emails < 0:
            raise ValueError("counts must not be negative")


# ------------------------------------------------------------------ derivations


def _digest(*parts: object) -> bytes:
    text = ":".join(["digital-mailroom", *map(str, parts)])
    return hashlib.sha256(text.encode("utf-8")).digest()


def _type_tag(doc_type: DocType) -> tuple[str, ...]:
    """Digest prefix of a type; none for invoices (their values predate the other types)."""
    return () if doc_type is DocType.INVOICE else (doc_type.value,)


def split_for(seed: int, index: int, doc_type: DocType = DocType.INVOICE) -> Split:
    """About 70 % dev, 30 % test, fixed per (type, seed, record index)."""
    digest = _digest("split", *_type_tag(doc_type), seed, index)
    bucket = int.from_bytes(digest[:4], "big") % 100
    return Split.DEV if bucket < DEV_SHARE_PERCENT else Split.TEST


@dataclass(frozen=True, slots=True)
class InvoicePlan:
    """What `--invoice-defects` does to one record: a defect, or a returning seller."""

    defect: Defect | None = None
    # The seller and bank account of the latest clean dev record (a known supplier).
    returning: bool = False


def invoice_plan(seed: int, split: Split, ordinal: int, *, has_anchor: bool) -> InvoicePlan:
    """The plan of the `ordinal`-th record of `split` (0-based, in record order).

    One record in five of each split carries a defect, cycling through the split's
    defects; the test split starts with the defects that need an earlier invoice of the
    same seller (the anchor: the latest clean dev record), and falls back to `totals`
    while there is no anchor yet. Another one test record in five comes from the anchor's
    seller with the anchor's bank account. Depends only on its arguments, so record `i`
    does not depend on `--count`.
    """
    phase = ordinal % DEFECT_EVERY
    if phase == seed % DEFECT_EVERY:
        cycle = TEST_DEFECTS if split is Split.TEST else DEV_DEFECTS
        defect = cycle[(ordinal // DEFECT_EVERY) % len(cycle)]
        if defect in HISTORY_DEFECTS and not has_anchor:
            defect = Defect.TOTALS
        return InvoicePlan(defect=defect)
    if split is Split.TEST and has_anchor and phase == (seed + 2) % DEFECT_EVERY:
        return InvoicePlan(returning=True)
    return InvoicePlan()


def image_seed_for(seed: int, index: int, doc_type: DocType = DocType.INVOICE) -> int:
    return int.from_bytes(_digest("image", *_type_tag(doc_type), seed, index)[:8], "big")


def profile_for(index: int, profiles: Sequence[str] = GENERATOR_PROFILES) -> str:
    """`profiles` in turn by record index (by default scan, phone, scan, ...)."""
    return profiles[index % len(profiles)]


def file_path(
    form: DocForm, index: int, profile: str | None = None, doc_type: DocType = DocType.INVOICE
) -> str:
    """Path relative to the output directory, e.g. `invoice/image/0001-phone.jpg`,
    `customer_email/eml/0002.eml`."""
    stem = f"{index:04d}" if profile is None else f"{index:04d}-{profile}"
    return f"{doc_type.value}/{form.value}/{stem}.{_EXTENSION[form]}"


# --------------------------------------------------------------------- rendering


def _render(
    record: InvoiceRecord,
    form: DocForm,
    *,
    seed: int,
    index: int,
    profile: str | None,
    layout: str,
) -> tuple[bytes, DegradationParams | None]:
    """The file's bytes, plus the degradation values drawn for an image (else None)."""
    if form is DocForm.KSEF_XML:
        # Schema-valid by contract: the renderer validates its own output and raises
        # `ValueError` for an invoice FA(3) cannot express.
        return render_ksef_xml(record), None
    pdf = render_invoice_pdf(record, layout)
    if form is DocForm.PDF:
        return pdf, None
    if profile is None:
        raise ValueError("an image needs a profile")
    jpeg, params = pdf_to_image_with_params(pdf, seed=image_seed_for(seed, index), profile=profile)
    degradation: DegradationParams = {**params}
    return jpeg, degradation


def generate_dataset(options: Options) -> list[ManifestEntry]:
    """Render the files and write `manifest.jsonl` into `options.out`; returns the entries.

    The manifest is removed first and written last, so a failed run never leaves a
    manifest that disagrees with the files.
    """
    out = options.out
    if options.clean:
        _clean(out)
    _prepare(out)
    entries = _invoices(options)
    entries += _trainee_requests(options)
    entries += _emails(options)
    write_manifest(out / MANIFEST_NAME, entries)
    return entries


def _invoices(options: Options) -> list[ManifestEntry]:
    out = options.out
    forms = [form for form in options.forms if form in INVOICE_FORMS]
    if not forms or not options.count:
        return []
    try:
        records = generate_invoice_records(options.seed, options.count, options.reference_date)
    # A ValidationError is a ValueError; OverflowError: a date beyond `date.min`/`date.max`.
    except (ValueError, RuntimeError, OverflowError) as error:
        raise GenerationError(f"cannot generate the records: {error}") from error
    entries: list[ManifestEntry] = []
    split_counts: Counter[Split] = Counter()
    used_numbers: set[str] = set()
    # Index of the latest clean dev record (the anchor of a returning seller), and the
    # final records and numbers of the clean dev records.
    anchor: int | None = None
    clean_dev: dict[int, tuple[InvoiceRecord, tuple[str, ...]]] = {}
    for index, record in enumerate(records):
        split = split_for(options.seed, index)
        ordinal = split_counts[split]
        numbers: tuple[str, ...] | None = None
        if options.invoice_defects:
            planned = invoice_plan(options.seed, split, ordinal, has_anchor=anchor is not None)
            anchor_record, anchor_numbers = clean_dev[anchor] if anchor is not None else (None, ())
            if planned.defect is not None:
                record = with_defect(
                    record,
                    planned.defect,
                    seed=options.seed,
                    index=index,
                    reference_date=options.reference_date,
                    anchor=anchor_record if planned.defect in HISTORY_DEFECTS else None,
                )
                if planned.defect is Defect.DUPLICATE_NUMBER:
                    numbers = anchor_numbers  # every form repeats the anchor's form's number
            elif planned.returning and anchor_record is not None:
                record = with_seller_of(record, anchor_record)
        if numbers is None:
            # Reserve all forms so selecting a subset gives each file the same number.
            numbers = sibling_numbers(record, len(_NUMBER_SLOT), used=used_numbers)
            used_numbers.update(numbers)
        if split is Split.DEV and not record.defects:
            anchor = index
            clean_dev[index] = (record, numbers)
        pool = _INVOICE_LAYOUTS[split] if options.vary_invoice_layouts else (PDF_LAYOUT,)
        layout = pool[ordinal % len(pool)]
        split_counts[split] += 1
        for form in forms:
            profile = profile_for(index, options.image_profiles) if form is DocForm.IMAGE else None
            relative = file_path(form, index, profile)
            number = numbers[_NUMBER_SLOT[form]]
            try:
                file_record = with_number(record, number)
            except ValidationError as error:
                raise GenerationError(
                    f"record {index} ({record.number}): cannot give {relative} the number "
                    f"{number!r}: {error}"
                ) from error
            try:
                data, degradation = _render(
                    file_record,
                    form,
                    seed=options.seed,
                    index=index,
                    profile=profile,
                    layout=layout,
                )
            except (ValueError, OverflowError) as error:
                raise GenerationError(
                    f"record {index} ({file_record.number}): cannot render {relative}: {error}"
                ) from error
            _write(out / relative, data)
            entries.append(
                invoice_entry(
                    path=relative,
                    data=data,
                    record=file_record,
                    form=form,
                    layout=XML_LAYOUT if form is DocForm.KSEF_XML else layout,
                    split=split,
                    seed=options.seed,
                    profile=profile,
                    degradation=degradation,
                )
            )
        if (index + 1) % 10 == 0 and index + 1 < len(records):
            print(f"  {index + 1}/{len(records)} records", file=sys.stderr, flush=True)
    return entries


def _planned[T](plan: Sequence[T], index: int, default: T) -> T:
    return plan[index] if index < len(plan) else default


def _trainee_requests(options: Options) -> list[ManifestEntry]:
    """Each request is one file: PDF and image in turn (of the forms asked for); the n-th
    image uses `image_profiles[n % len]`."""
    forms = [form for form in options.forms if form in TYPE_FORMS[DocType.TRAINEE_REQUEST]]
    count = options.trainee_requests
    if not forms or not count:
        return []
    seed, doc_type = options.seed, DocType.TRAINEE_REQUEST
    plan = EXAMPLES_TRAINEE_DEFECTS if options.example_plan else ()
    defects = [_planned(plan, i, trainee_defect_for(seed, i)) for i in range(count)]
    try:
        documents = generate_trainee_requests(seed, count, options.reference_date, defects=defects)
    except (ValueError, RuntimeError, OverflowError) as error:
        raise GenerationError(f"cannot generate the trainee requests: {error}") from error
    entries: list[ManifestEntry] = []
    images = 0
    for index, document in enumerate(documents):
        form = forms[index % len(forms)]
        profile = None
        if form is DocForm.IMAGE:
            profile = options.image_profiles[images % len(options.image_profiles)]
            images += 1
        relative = file_path(form, index, profile, doc_type)
        try:
            data, degradation = _render_trainee_request(document, form, seed, index, profile)
        except (ValueError, OverflowError) as error:
            raise GenerationError(
                f"trainee request {index} ({document.reference}): cannot render {relative}: {error}"
            ) from error
        _write(options.out / relative, data)
        entries.append(
            trainee_request_entry(
                path=relative,
                data=data,
                document=document,
                form=form,
                split=split_for(seed, index, doc_type),
                seed=seed,
                profile=profile,
                degradation=degradation,
            )
        )
    return entries


def _render_trainee_request(
    document: TraineeRequestDocument, form: DocForm, seed: int, index: int, profile: str | None
) -> tuple[bytes, DegradationParams | None]:
    pdf = render_trainee_request_pdf(document)
    if form is DocForm.PDF:
        return pdf, None
    if profile is None:
        raise ValueError("an image needs a profile")
    image_seed = image_seed_for(seed, index, DocType.TRAINEE_REQUEST)
    jpeg, params = pdf_to_image_with_params(pdf, seed=image_seed, profile=profile)
    return jpeg, {**params}


def _emails(options: Options) -> list[ManifestEntry]:
    count = options.emails
    if DocForm.EML not in options.forms or not count:
        return []
    seed, doc_type = options.seed, DocType.CUSTOMER_EMAIL
    defect_plan = EXAMPLES_EMAIL_DEFECTS if options.example_plan else ()
    html_plan = EXAMPLES_EMAIL_HTML if options.example_plan else ()
    try:
        documents = generate_customer_emails(
            seed,
            count,
            options.reference_date,
            defects=[_planned(defect_plan, i, email_defect_for(seed, i)) for i in range(count)],
            html=[_planned(html_plan, i, email_html_for(seed, i)) for i in range(count)],
        )
    except (ValueError, RuntimeError, OverflowError) as error:
        raise GenerationError(f"cannot generate the e-mails: {error}") from error
    entries: list[ManifestEntry] = []
    for index, document in enumerate(documents):
        relative = file_path(DocForm.EML, index, doc_type=doc_type)
        data = render_eml(document)
        _write(options.out / relative, data)
        entries.append(
            customer_email_entry(
                path=relative,
                data=data,
                document=document,
                split=split_for(seed, index, doc_type),
                seed=seed,
            )
        )
    return entries


# ---------------------------------------------------------------------- files


def _clean(out: Path) -> None:
    """Remove `out`; refused unless it lies strictly inside `datasets/`."""
    root = DATASETS_DIR.resolve()
    target = out.resolve()
    if target == root or not target.is_relative_to(root):
        raise GenerationError(f"--clean only works inside {DATASETS_DIR}/, not on {out}")
    if target.exists():
        if not target.is_dir():
            raise GenerationError(f"--clean needs a directory, but {out} is a file")
        try:
            shutil.rmtree(target)
        except PermissionError as error:
            raise GenerationError(f"cannot delete {out}: {error}. {_WRITE_HINT}") from error
        except OSError as error:
            raise GenerationError(f"cannot delete {out}: {error}") from error


def _prepare(out: Path) -> None:
    if out.exists() and not out.is_dir():
        raise GenerationError(f"the output {out} is a file, not a directory")
    try:
        out.mkdir(parents=True, exist_ok=True)
        (out / MANIFEST_NAME).unlink(missing_ok=True)
        probe = out / ".write-test"
        probe.write_bytes(b"")
        probe.unlink()
    except PermissionError as error:
        raise GenerationError(f"cannot write to {out}: {error.strerror}. {_WRITE_HINT}") from error
    except OSError as error:
        raise GenerationError(f"cannot write to {out}: {error}") from error


def _write(path: Path, data: bytes) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except PermissionError as error:
        raise GenerationError(f"cannot write {path}: {error.strerror}. {_WRITE_HINT}") from error
    except OSError as error:
        raise GenerationError(f"cannot write {path}: {error}") from error


# ----------------------------------------------------------------- command line


def _forms(value: str) -> tuple[DocForm, ...]:
    names = {name.strip() for name in value.split(",") if name.strip()}
    valid = {form.value for form in DocForm}
    unknown = sorted(names - valid)
    if unknown or not names:
        raise argparse.ArgumentTypeError(
            f"unknown form(s) {', '.join(unknown) or '(none)'}; valid: {', '.join(valid)}"
        )
    return tuple(form for form in DocForm if form.value in names)


def _image_profiles(value: str) -> tuple[str, ...]:
    try:
        return check_image_profiles([name.strip() for name in value.split(",") if name.strip()])
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _count(value: str) -> int:
    count = int(value)
    if count < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return count


def _optional_count(value: str) -> int:
    count = int(value)
    if count < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return count


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m digital_mailroom.tools.synth",
        description="Generate synthetic cost invoices (KSeF XML, PDF, scan/photo JPEG), "
        "trainee requests (PDF, scan) and customer e-mails (.eml) with a manifest of the "
        "expected extraction results.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help=f"default: {DEFAULT_SEED}, with --examples {EXAMPLES_SEED}",
    )
    parser.add_argument(
        "--count",
        type=_count,
        default=None,
        help=f"number of invoice records (default: {DEFAULT_COUNT}, with --examples "
        f"{EXAMPLES_COUNT})",
    )
    parser.add_argument(
        "--trainee-requests",
        type=_optional_count,
        default=None,
        help=f"number of trainee requests, PDF and image in turn (default: "
        f"{DEFAULT_TRAINEE_REQUESTS}, with --examples {EXAMPLES_TRAINEE_REQUESTS})",
    )
    parser.add_argument(
        "--emails",
        type=_optional_count,
        default=None,
        help=f"number of customer e-mails (default: {DEFAULT_EMAILS}, with --examples "
        f"{EXAMPLES_EMAILS})",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help=f"output directory (default: {GENERATED_DIR}, with --examples {EXAMPLES_DIR})",
    )
    parser.add_argument(
        "--forms",
        type=_forms,
        default=tuple(DocForm),
        help="comma-separated subset of "
        + ",".join(form.value for form in DocForm)
        + " (a type is rendered to the forms it has: invoices ksef_xml,pdf,image; trainee "
        "requests pdf,image; e-mails eml)",
    )
    parser.add_argument(
        "--image-profiles",
        type=_image_profiles,
        default=GENERATOR_PROFILES,
        help="comma-separated image profiles used in turn by record index, from "
        + ",".join(IMAGE_PROFILES)
        + " (default: "
        + ",".join(GENERATOR_PROFILES)
        + ")",
    )
    parser.add_argument(
        "--vary-invoice-layouts",
        action="store_true",
        help="rotate invoice PDF and image layouts by split, using "
        f"{', '.join(DEV_PDF_LAYOUTS)} for dev and {', '.join(TEST_PDF_LAYOUTS)} for test",
    )
    parser.add_argument(
        "--invoice-defects",
        action="store_true",
        help="introduce a labelled defect in about 20%% of the invoice records of each "
        "split, and let about 20%% of the test records come from a returning dev seller",
    )
    parser.add_argument(
        "--reference-date",
        type=date.fromisoformat,
        default=REFERENCE_DATE,
        help=f"issue dates fall within {ISSUE_WINDOW_DAYS} days before it (default: "
        f"%(default)s; with ksef_xml from {EARLIEST_REFERENCE_DATE} to {LATEST_REFERENCE_DATE}, "
        f"otherwise from {GENERATOR_EARLIEST_REFERENCE_DATE} to "
        f"{GENERATOR_LATEST_REFERENCE_DATE})",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help=f"delete the output directory first (only inside {DATASETS_DIR}/)",
    )
    parser.add_argument(
        "--examples",
        action="store_true",
        help=f"small committed preset: {EXAMPLES_COUNT} invoice records, "
        f"{EXAMPLES_TRAINEE_REQUESTS} trainee requests and {EXAMPLES_EMAILS} e-mails of seed "
        f"{EXAMPLES_SEED} (with a fixed defect plan) into {EXAMPLES_DIR}, cleaned first",
    )
    return parser


def options_from_args(argv: Sequence[str] | None = None) -> Options:
    parser = _parser()
    args = parser.parse_args(argv)
    examples: bool = args.examples
    if examples and args.invoice_defects:
        parser.error("--invoice-defects cannot be used with --examples")
    if examples and args.vary_invoice_layouts:
        parser.error("--vary-invoice-layouts cannot be used with --examples")
    default_seed = EXAMPLES_SEED if examples else DEFAULT_SEED
    default_count = EXAMPLES_COUNT if examples else DEFAULT_COUNT
    default_out = EXAMPLES_DIR if examples else GENERATED_DIR
    default_requests = EXAMPLES_TRAINEE_REQUESTS if examples else DEFAULT_TRAINEE_REQUESTS
    default_emails = EXAMPLES_EMAILS if examples else DEFAULT_EMAILS
    try:
        check_reference_date(args.reference_date, args.forms)
    except ValueError as error:
        parser.error(f"argument --reference-date: {error}")
    return Options(
        out=args.out if args.out is not None else default_out,
        seed=args.seed if args.seed is not None else default_seed,
        count=args.count if args.count is not None else default_count,
        forms=args.forms,
        reference_date=args.reference_date,
        clean=args.clean or examples,
        image_profiles=args.image_profiles,
        trainee_requests=(
            args.trainee_requests if args.trainee_requests is not None else default_requests
        ),
        emails=args.emails if args.emails is not None else default_emails,
        example_plan=examples,
        vary_invoice_layouts=args.vary_invoice_layouts,
        invoice_defects=args.invoice_defects,
    )


def summary(entries: Sequence[ManifestEntry], records: int, out: Path, elapsed: float) -> str:
    """`records`: the number of invoice records (each gives one file per invoice form)."""
    by_form = Counter(f"{entry.doc_type.value}/{entry.form.value}" for entry in entries)
    by_split = Counter(entry.split.value for entry in entries)
    by_profile = Counter(entry.profile for entry in entries if entry.profile is not None)
    defects = Counter(defect for entry in entries for defect in entry.defects)
    lines = [
        f"Wrote {len(entries)} files ({records} invoice records) to {out} "
        f"(+ {MANIFEST_NAME}) in {elapsed:.1f} s",
        "  files per form:   "
        + ", ".join(f"{form} {count}" for form, count in sorted(by_form.items())),
        "  files by split:   "
        + ", ".join(f"{name} {count}" for name, count in sorted(by_split.items())),
    ]
    if by_profile:
        lines.append(
            "  image profiles:   "
            + ", ".join(f"{name} {count}" for name, count in sorted(by_profile.items()))
        )
    if defects:
        lines.append(
            "  defects:          "
            + ", ".join(f"{name} {count}" for name, count in sorted(defects.items()))
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    options = options_from_args(argv)
    started = time.perf_counter()
    try:
        entries = generate_dataset(options)
    except GenerationError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(summary(entries, options.count, options.out, time.perf_counter() - started))
    return 0
