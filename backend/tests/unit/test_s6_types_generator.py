"""Stage 6: the generator's trainee requests and customer e-mails, their manifest entries,
the committed examples, the roster and the fake provider's answers for them."""

import email.parser
import email.policy
import hashlib
from collections import Counter
from datetime import date
from pathlib import Path

import pypdfium2
import pytest

from digital_mailroom.domain.document import ContentKind, DocType
from digital_mailroom.domain.rules.email_address import is_valid_email_address
from digital_mailroom.domain.types.customer_email import CustomerEmail
from digital_mailroom.domain.types.trainee_request import TRAINEE_NUMBER_PATTERN, TraineeRequest
from digital_mailroom.llm.fake import FakeProvider
from digital_mailroom.llm.provider import ModelInput
from digital_mailroom.pipeline.stages.text import email_text
from digital_mailroom.tools.synth import cli
from digital_mailroom.tools.synth.cli import Options, generate_dataset, options_from_args
from digital_mailroom.tools.synth.emails import (
    EmailDefect,
    generate_customer_emails,
    render_eml,
)
from digital_mailroom.tools.synth.manifest import (
    MANIFEST_NAME,
    DocForm,
    ManifestEntry,
    read_manifest,
    sha256_hex,
)
from digital_mailroom.tools.synth.records import DEFAULT_SEED, REFERENCE_DATE
from digital_mailroom.tools.synth.trainee_requests import (
    TraineeDefect,
    TraineeRequestRecord,
    generate_trainee_requests,
    record_problems,
    reference_for,
)
from digital_mailroom.tools.synth.trainees import (
    COURSES_BY_CODE,
    ROSTER_ROWS,
    TRAINEES,
    ascii_slug,
)

EXAMPLES = Path(__file__).resolve().parents[3] / "datasets" / "examples"
needs_examples = pytest.mark.skipif(
    not (EXAMPLES / MANIFEST_NAME).is_file(), reason="datasets/examples is not mounted"
)
NEW_TYPES = {"trainee_request", "customer_email"}


# -------------------------------------------------------------------- roster


def test_roster_is_about_thirty_well_formed_trainees() -> None:
    assert len(TRAINEES) == 30
    numbers = [t.number for t in TRAINEES]
    assert len(set(numbers)) == 30
    assert all(TRAINEE_NUMBER_PATTERN.fullmatch(n) for n in numbers)
    assert all(code in COURSES_BY_CODE for t in TRAINEES for code in t.courses)
    assert all(is_valid_email_address(t.email) and t.email.endswith(".example") for t in TRAINEES)
    assert len({(r.trainee_number, r.course_code) for r in ROSTER_ROWS}) == len(ROSTER_ROWS)
    assert ascii_slug("Łukasz") == "lukasz" and ascii_slug("Dąbrowska") == "dabrowska"


# ------------------------------------------------------------ trainee requests


def test_trainee_requests_are_deterministic_and_independent_of_count() -> None:
    first = generate_trainee_requests(7, 12, REFERENCE_DATE)
    again = generate_trainee_requests(7, 12, REFERENCE_DATE)
    assert first == again
    assert generate_trainee_requests(7, 5, REFERENCE_DATE) == first[:5]
    assert generate_trainee_requests(8, 5, REFERENCE_DATE) != first[:5]


def test_clean_and_defective_records_agree_with_the_roster() -> None:
    documents = generate_trainee_requests(3, 5, REFERENCE_DATE, defects=[None, *TraineeDefect])
    for document in documents:
        record = document.record
        assert record_problems(record) == []
        assert REFERENCE_DATE.toordinal() - 30 <= record.request_date.toordinal()
        assert record.request_date <= REFERENCE_DATE
        assert TraineeRequest.model_validate(
            {k: v for k, v in record.model_dump().items() if k != "defects"}
        )
    clean = documents[0].record
    trainee = next(t for t in TRAINEES if t.number == clean.trainee_number)
    assert clean.full_name == trainee.full_name and clean.course_code in trainee.courses
    assert documents[3].course_name is None  # unknown course: no name to print


def test_a_record_refuses_an_undeclared_or_false_defect() -> None:
    clean = generate_trainee_requests(3, 1, REFERENCE_DATE, defects=[None])[0].record
    data = clean.model_dump()
    with pytest.raises(ValueError, match="number format"):
        TraineeRequestRecord.model_validate({**data, "trainee_number": "K1"})
    with pytest.raises(ValueError, match="course"):
        TraineeRequestRecord.model_validate(
            {**data, "defects": [TraineeDefect.UNKNOWN_COURSE.value]}
        )


def test_defects_come_at_about_a_quarter_by_default() -> None:
    documents = generate_trainee_requests(DEFAULT_SEED, 80, REFERENCE_DATE)
    defective = sum(1 for d in documents if d.record.defects)
    assert 8 <= defective <= 32
    kinds = Counter(d.record.defects[0] for d in documents if d.record.defects)
    assert len(kinds) >= 3


def test_form_numbers_are_unique_and_differ_between_the_default_and_example_sets() -> None:
    default = {reference_for(DEFAULT_SEED, i, REFERENCE_DATE) for i in range(200)}
    examples = {reference_for(cli.EXAMPLES_SEED, i, REFERENCE_DATE) for i in range(200)}
    assert len(default) == len(examples) == 200
    assert default.isdisjoint(examples)


# -------------------------------------------------------------------- e-mails


def test_emails_are_deterministic_byte_for_byte() -> None:
    first = [render_eml(d) for d in generate_customer_emails(5, 8, REFERENCE_DATE)]
    again = [render_eml(d) for d in generate_customer_emails(5, 8, REFERENCE_DATE)]
    assert first == again
    assert all(b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"") for data in first)


def test_emails_parse_back_to_their_record() -> None:
    documents = generate_customer_emails(
        11,
        4,
        REFERENCE_DATE,
        defects=[
            None,
            None,
            EmailDefect.INVALID_SENDER_ADDRESS,
            EmailDefect.INVALID_SENDER_ADDRESS,
        ],
        html=[False, True, False, True],
    )
    for document in documents:
        data = render_eml(document)
        message = email.parser.BytesParser(policy=email.policy.default).parsebytes(data)
        record = document.record
        assert record.sender in str(message["From"])
        assert str(message["Subject"]) == record.subject
        assert message["Message-ID"] and message["Date"] and message["Received"]
        assert message.get_content_type() == (
            "multipart/alternative" if document.html else "text/plain"
        )
        assert not list(message.iter_attachments())
        text = email_text(data)
        assert record.subject in text and record.sender in text
        assert document.display_name in text
        CustomerEmail.model_validate(
            {k: v for k, v in record.model_dump().items() if k != "defects"}
        )
        assert is_valid_email_address(record.sender) == (not record.defects)


# ------------------------------------------------------------------ the CLI


def test_cli_defaults_and_examples_preset() -> None:
    options = options_from_args([])
    assert (options.trainee_requests, options.emails) == (20, 20)
    assert not options.example_plan
    examples = options_from_args(["--examples"])
    assert (examples.trainee_requests, examples.emails, examples.example_plan) == (3, 3, True)
    custom = options_from_args(["--trainee-requests", "0", "--emails", "4"])
    assert (custom.trainee_requests, custom.emails) == (0, 4)
    with pytest.raises(SystemExit):
        options_from_args(["--emails", "-1"])


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> list[ManifestEntry]:
    out = tmp_path_factory.mktemp("s6")
    options = Options(out=out, seed=9, count=1, trainee_requests=4, emails=4, forms=tuple(DocForm))
    entries = generate_dataset(options)
    assert read_manifest(out / MANIFEST_NAME) == entries
    for entry in entries:
        assert sha256_hex((out / entry.path).read_bytes()) == entry.sha256
    return entries


def test_dataset_layout_of_the_new_types(generated: list[ManifestEntry]) -> None:
    requests = [e for e in generated if e.doc_type.value == "trainee_request"]
    emails = [e for e in generated if e.doc_type.value == "customer_email"]
    assert [e.path for e in requests] == [
        "trainee_request/pdf/0000.pdf",
        "trainee_request/image/0001-scan.jpg",
        "trainee_request/pdf/0002.pdf",
        "trainee_request/image/0003-phone.jpg",
    ]
    assert [e.path for e in emails] == [f"customer_email/eml/{i:04d}.eml" for i in range(4)]
    assert all(e.key and e.key.startswith("WK/") for e in requests)
    assert all(e.key is None for e in emails)
    assert {e.layout for e in requests} == {"form"}
    assert {e.layout for e in emails} <= {"plain", "html"}
    for entry in requests:
        record = entry.expected_trainee_request()
        assert entry.defects == tuple(d.value for d in record.defects)
    for entry in emails:
        assert entry.defects == tuple(d.value for d in entry.expected_customer_email().defects)


def test_forms_select_the_types(tmp_path: Path) -> None:
    only_mail = generate_dataset(
        Options(out=tmp_path, count=2, trainee_requests=2, emails=2, forms=(DocForm.EML,))
    )
    assert {e.doc_type.value for e in only_mail} == {"customer_email"}


def test_same_options_give_the_same_manifest(
    generated: list[ManifestEntry], tmp_path: Path
) -> None:
    options = Options(
        out=tmp_path, seed=9, count=1, trainee_requests=4, emails=4, forms=tuple(DocForm)
    )
    assert generate_dataset(options) == generated


def test_a_manifest_entry_keeps_type_and_form_together() -> None:
    with pytest.raises(ValueError, match="not rendered as"):
        ManifestEntry(
            path="x.eml",
            sha256="0" * 64,
            doc_type="trainee_request",  # type: ignore[arg-type]
            form=DocForm.EML,
            layout="plain",
            split="dev",  # type: ignore[arg-type]
            seed=1,
            expected={},
        )


# ------------------------------------------------------- the committed examples


@needs_examples
def test_committed_examples_of_the_new_types() -> None:
    entries = [e for e in read_manifest(EXAMPLES / MANIFEST_NAME) if e.doc_type.value in NEW_TYPES]
    assert [(e.path, e.defects) for e in entries] == [
        ("trainee_request/pdf/0000.pdf", ()),
        ("trainee_request/image/0001-scan.jpg", ("trainee_number_format",)),
        ("trainee_request/pdf/0002.pdf", ("trainee_course_mismatch",)),
        ("customer_email/eml/0000.eml", ()),
        ("customer_email/eml/0001.eml", ()),
        ("customer_email/eml/0002.eml", ("invalid_sender_address",)),
    ]
    assert [e.layout for e in entries[3:]] == ["plain", "html", "plain"]
    for entry in entries:
        data = (EXAMPLES / entry.path).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry.sha256
        if entry.form is DocForm.PDF:
            document = pypdfium2.PdfDocument(data)
            try:
                text = " ".join(
                    " ".join(p.get_textpage().get_text_range() for p in document).split()
                )
            finally:
                document.close()
            record = entry.expected_trainee_request()
            assert entry.key is not None and entry.key in text
            for value in (record.full_name, record.trainee_number, record.course_code):
                assert value in text
            assert record.justification in text
        if entry.form is DocForm.EML:
            assert b"\r\n" in data


@needs_examples
async def test_fake_provider_answers_for_the_new_examples(tmp_path: Path) -> None:
    provider = FakeProvider(EXAMPLES)
    for entry in read_manifest(EXAMPLES / MANIFEST_NAME):
        if entry.doc_type.value not in NEW_TYPES:
            continue
        data = (EXAMPLES / entry.path).read_bytes()
        if entry.form is DocForm.PDF:
            # Found by the printed form number, whatever the bytes (a rebuilt image).
            given = ModelInput("f" * 64, ContentKind.TEXT, f"Nr wniosku: {entry.key}\n", tmp_path)
        elif entry.form is DocForm.EML:
            given = ModelInput(entry.sha256, ContentKind.EMAIL, email_text(data), tmp_path)
        else:
            given = ModelInput(entry.sha256, ContentKind.IMAGE, None, tmp_path)
        doc_type = DocType(entry.doc_type.value)
        assert (await provider.classify(given)).doc_type is doc_type
        answer = await provider.extract(doc_type, given)
        assert answer.data == {k: v for k, v in entry.expected.items() if k != "defects"}


def test_reference_dates_of_examples_are_fixed() -> None:
    assert date(2026, 11, 15) == REFERENCE_DATE
