"""Manifest of a generated data set: one JSONL line per generated file.

Each entry names a file (relative to the directory holding the manifest), its SHA-256,
how it was made (document type, form, layout, degradation profile and the values drawn
for it, split, seed) and the ground truth: `expected` is the record the pipeline should
extract, as JSON-safe data (Decimals as strings, dates ISO), and `defects` lists the
deliberate defects. `key` (trainee requests) is the form number printed on the document.

Document types and their forms (`TYPE_FORMS`): invoices as KSeF XML, PDF and image;
trainee requests as PDF and image; customer e-mails as `.eml`.

Locations, relative to the working directory (`/app` in the tools image, where
`./datasets` of the repository is mounted):

- `datasets/generated/` (gitignored): the full set, reproducible from the seed;
- `datasets/examples/` (committed): a few examples with their own manifest.
"""

import hashlib
import re
from collections.abc import Iterable
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Final, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

from digital_mailroom.tools.synth.emails import CustomerEmailDocument, CustomerEmailRecord
from digital_mailroom.tools.synth.emails import record_from_json as customer_email_from_json
from digital_mailroom.tools.synth.emails import record_to_json as customer_email_to_json
from digital_mailroom.tools.synth.records import InvoiceRecord, record_from_json, record_to_json
from digital_mailroom.tools.synth.trainee_requests import (
    TraineeRequestDocument,
    TraineeRequestRecord,
)
from digital_mailroom.tools.synth.trainee_requests import (
    record_from_json as trainee_request_from_json,
)
from digital_mailroom.tools.synth.trainee_requests import (
    record_to_json as trainee_request_to_json,
)

# Layout of the trainee request PDF (and of its images); `render_pdf` renders it.
TRAINEE_REQUEST_LAYOUT: Final = "form"

# Values drawn by `degrade.pdf_to_image_with_params` for one image: flat, JSON-safe.
type DegradationParams = dict[str, str | float | int | bool]

DATASETS_DIR: Final = Path("datasets")
GENERATED_DIR: Final = DATASETS_DIR / "generated"
EXAMPLES_DIR: Final = DATASETS_DIR / "examples"
MANIFEST_NAME: Final = "manifest.jsonl"

_DRIVE: Final = re.compile(r"^[A-Za-z]:")


class DocType(StrEnum):
    INVOICE = "invoice"
    TRAINEE_REQUEST = "trainee_request"
    CUSTOMER_EMAIL = "customer_email"


class DocForm(StrEnum):
    KSEF_XML = "ksef_xml"
    PDF = "pdf"
    IMAGE = "image"
    EML = "eml"


# The forms each document type is rendered to.
TYPE_FORMS: Final[dict[DocType, tuple[DocForm, ...]]] = {
    DocType.INVOICE: (DocForm.KSEF_XML, DocForm.PDF, DocForm.IMAGE),
    DocType.TRAINEE_REQUEST: (DocForm.PDF, DocForm.IMAGE),
    DocType.CUSTOMER_EMAIL: (DocForm.EML,),
}


class Split(StrEnum):
    DEV = "dev"
    TEST = "test"


class ManifestEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    # POSIX path relative to the manifest's directory, e.g. "invoices/0001.pdf".
    path: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    doc_type: DocType
    form: DocForm
    # Layout id: the PDF template ("basic", "form", ...), "fa3" for KSeF XML, "plain" or
    # "html" (with an HTML alternative) for an e-mail; an image keeps the layout of the
    # PDF it was rasterised from.
    layout: str = Field(min_length=1)
    # Degradation profile ("scan", "phone", "phone_hard") for images; None for XML and PDF.
    profile: str | None = None
    # The values drawn for an image (`degrade.pdf_to_image_with_params`), its "profile"
    # key equal to `profile`; None for XML and PDF.
    degradation: DegradationParams | None = None
    split: Split
    seed: int
    expected: dict[str, JsonValue]
    defects: tuple[str, ...] = ()
    # A token printed in the document that identifies the file, for the `fake` model
    # provider (`llm/fake.py`): a trainee request's form number. None: the invoice's
    # number in `expected` serves, and an e-mail is found by its SHA-256 (its bytes do
    # not depend on library versions).
    key: str | None = Field(default=None, min_length=1)

    @field_validator("path")
    @classmethod
    def _relative_posix(cls, value: str) -> str:
        """A normalised relative POSIX path naming a file: no `..`, no `.`, no trailing
        slash, no backslash and no Windows drive (`C:/x`)."""
        pure = PurePosixPath(value)
        if (
            "\\" in value
            or pure.is_absolute()
            or ".." in pure.parts
            or str(pure) != value
            or value == "."
            or _DRIVE.match(value)
        ):
            raise ValueError(f"must be a normalised relative POSIX file path, got {value!r}")
        return value

    @model_validator(mode="after")
    def _form_fits_type(self) -> Self:
        if self.form not in TYPE_FORMS[self.doc_type]:
            raise ValueError(f"a {self.doc_type.value} is not rendered as {self.form.value}")
        return self

    @model_validator(mode="after")
    def _degradation_matches_form(self) -> Self:
        """An image has a profile and its drawn values; XML and PDF have neither."""
        if self.form is DocForm.IMAGE:
            if not self.profile:
                raise ValueError("an image entry needs a profile")
            if not self.degradation:
                raise ValueError("an image entry needs its degradation parameters")
            if self.degradation.get("profile") != self.profile:
                raise ValueError(
                    f"degradation profile {self.degradation.get('profile')!r} "
                    f"differs from the entry's profile {self.profile!r}"
                )
        elif self.profile is not None or self.degradation is not None:
            raise ValueError(f"a {self.form.value} entry has no profile or degradation")
        return self

    def expected_invoice(self) -> InvoiceRecord:
        """The ground truth as a record (doc_type `invoice` only)."""
        if self.doc_type is not DocType.INVOICE:
            raise ValueError(f"not an invoice entry: {self.doc_type}")
        return record_from_json(dict(self.expected))

    def expected_trainee_request(self) -> TraineeRequestRecord:
        """The ground truth as a record (doc_type `trainee_request` only)."""
        if self.doc_type is not DocType.TRAINEE_REQUEST:
            raise ValueError(f"not a trainee request entry: {self.doc_type}")
        return trainee_request_from_json(dict(self.expected))

    def expected_customer_email(self) -> CustomerEmailRecord:
        """The ground truth as a record (doc_type `customer_email` only)."""
        if self.doc_type is not DocType.CUSTOMER_EMAIL:
            raise ValueError(f"not a customer e-mail entry: {self.doc_type}")
        return customer_email_from_json(dict(self.expected))


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def invoice_entry(
    *,
    path: str,
    data: bytes,
    record: InvoiceRecord,
    form: DocForm,
    layout: str,
    split: Split,
    seed: int,
    profile: str | None = None,
    degradation: DegradationParams | None = None,
) -> ManifestEntry:
    """Manifest entry for a rendered invoice file; `data` are the file's bytes.

    An image needs `profile` and `degradation`; XML and PDF take neither.
    """
    return ManifestEntry(
        path=path,
        sha256=sha256_hex(data),
        doc_type=DocType.INVOICE,
        form=form,
        layout=layout,
        profile=profile,
        degradation=degradation,
        split=split,
        seed=seed,
        expected=record_to_json(record),
        defects=record.defects,
    )


def trainee_request_entry(
    *,
    path: str,
    data: bytes,
    document: TraineeRequestDocument,
    form: DocForm,
    split: Split,
    seed: int,
    profile: str | None = None,
    degradation: DegradationParams | None = None,
) -> ManifestEntry:
    """Manifest entry for a rendered trainee request (PDF, or an image of the PDF)."""
    record = document.record
    return ManifestEntry(
        path=path,
        sha256=sha256_hex(data),
        doc_type=DocType.TRAINEE_REQUEST,
        form=form,
        layout=TRAINEE_REQUEST_LAYOUT,
        profile=profile,
        degradation=degradation,
        split=split,
        seed=seed,
        expected=trainee_request_to_json(record),
        defects=tuple(defect.value for defect in record.defects),
        key=document.reference,
    )


def customer_email_entry(
    *, path: str, data: bytes, document: CustomerEmailDocument, split: Split, seed: int
) -> ManifestEntry:
    """Manifest entry for a rendered `.eml` message."""
    record = document.record
    return ManifestEntry(
        path=path,
        sha256=sha256_hex(data),
        doc_type=DocType.CUSTOMER_EMAIL,
        form=DocForm.EML,
        layout="html" if document.html else "plain",
        split=split,
        seed=seed,
        expected=customer_email_to_json(record),
        defects=tuple(defect.value for defect in record.defects),
    )


def write_manifest(path: Path, entries: Iterable[ManifestEntry]) -> None:
    """Write entries as JSONL (UTF-8, LF, one compact object per line) in the given order.

    The output is byte-identical for identical entries; callers pass a deterministic order.
    """
    lines = [entry.model_dump_json() + "\n" for entry in entries]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.writelines(lines)


def read_manifest(path: Path) -> list[ManifestEntry]:
    """Read a JSONL manifest; blank lines are skipped."""
    entries: list[ManifestEntry] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                entries.append(ManifestEntry.model_validate_json(line))
    return entries
