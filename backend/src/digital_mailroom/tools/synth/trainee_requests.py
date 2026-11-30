"""Ground-truth trainee requests: what the form says, and the form around it.

A `TraineeRequestRecord` is the domain `TraineeRequest` with every field required and
`defects`; it is the expected extraction result in the manifest. A
`TraineeRequestDocument` adds what the form prints but nobody extracts: the form number
(`reference`, unique per file: the manifest's `key`, by which the fake model provider
recognises the file), the course name and the place of signing.

Clean records name a trainee of the roster (`trainees.py`) with their exact name and one
of their courses, so every trainee request rule passes. A record may declare one defect
(`TraineeDefect`); `check_record` verifies against the roster that a declared defect is
really there and that nothing undeclared is wrong.

Deterministic: record `i` of a seed depends only on `(seed, i, reference_date)` and the
defect asked for (`generate_trainee_requests`).
"""

import dataclasses
import hashlib
import random
import re
from collections.abc import Sequence
from datetime import date, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, Self

from pydantic import Field, model_validator

from digital_mailroom.domain.organization import ORGANIZATION_CITY
from digital_mailroom.domain.rules.trainee_request import name_key
from digital_mailroom.domain.types.fields import Text2000
from digital_mailroom.domain.types.invoice import IsoDate
from digital_mailroom.domain.types.trainee_request import (
    TRAINEE_NUMBER_PATTERN,
    RequestKind,
    TraineeRequest,
)
from digital_mailroom.tools.synth.trainees import (
    COURSES,
    COURSES_BY_CODE,
    TRAINEES,
    TRAINEES_BY_NUMBER,
    UNKNOWN_COURSE_CODES,
    RosterTrainee,
)

if TYPE_CHECKING:
    from faker import Faker

# Requests are dated within this many days before the reference date (never after it).
REQUEST_WINDOW_DAYS: Final = 30
# About this share of generated records gets a defect (by a hash of seed and index).
DEFECT_PERCENT: Final = 25


class TraineeDefect(StrEnum):
    """Deliberate defects of a trainee request (stable: stored in manifests)."""

    # The trainee number is not K + 6 digits (a digit missing or one too many).
    TRAINEE_NUMBER_FORMAT = "trainee_number_format"
    # A well-formed trainee number nobody has (with a made-up name).
    UNKNOWN_TRAINEE = "unknown_trainee"
    # A course code no course has (one digit off a real one).
    UNKNOWN_COURSE = "unknown_course"
    # A real course the trainee is not enrolled in.
    TRAINEE_COURSE_MISMATCH = "trainee_course_mismatch"


class TraineeRequestRecord(TraineeRequest):
    """A generated request: every field present, defects declared."""

    justification: Text2000
    request_date: IsoDate
    defects: tuple[TraineeDefect, ...] = Field(default=(), max_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.kind is None:
            raise ValueError(f"unknown request kind {self.request_kind!r}")
        problems = record_problems(self)
        if problems:
            raise ValueError("trainee request record: " + "; ".join(problems))
        return self


def record_problems(record: TraineeRequestRecord) -> list[str]:
    """What disagrees between the record, its declared defects and the roster."""
    defects = set(record.defects)
    problems: list[str] = []
    well_formed = TRAINEE_NUMBER_PATTERN.fullmatch(record.trainee_number) is not None
    if well_formed == (TraineeDefect.TRAINEE_NUMBER_FORMAT in defects):
        problems.append(f"number format of {record.trainee_number!r} vs defects {sorted(defects)}")
    trainee = TRAINEES_BY_NUMBER.get(record.trainee_number)
    unknown = (
        TraineeDefect.UNKNOWN_TRAINEE in defects or TraineeDefect.TRAINEE_NUMBER_FORMAT in defects
    )
    if (trainee is None) != unknown:
        problems.append(f"trainee {record.trainee_number!r} vs defects {sorted(defects)}")
    if trainee is not None and name_key(trainee.full_name) != name_key(record.full_name):
        problems.append(f"name {record.full_name!r} is not {trainee.full_name!r}")
    course_known = record.course_code in COURSES_BY_CODE
    if course_known == (TraineeDefect.UNKNOWN_COURSE in defects):
        problems.append(f"course {record.course_code!r} vs defects {sorted(defects)}")
    enrolled = trainee is not None and record.course_code in trainee.courses
    mismatch = trainee is not None and course_known and not enrolled
    if mismatch != (TraineeDefect.TRAINEE_COURSE_MISMATCH in defects):
        problems.append(f"enrolment of {record.trainee_number} in {record.course_code} vs defects")
    return problems


@dataclasses.dataclass(frozen=True, slots=True)
class TraineeRequestDocument:
    """A request as printed: the record plus what the form shows around it."""

    record: TraineeRequestRecord
    reference: str  # form number, e.g. WK/2026/01234 (the manifest key)
    course_name: str | None  # None for an unknown course code
    place: str  # where it was signed


def record_to_json(record: TraineeRequestRecord) -> dict[str, Any]:
    return record.model_dump(mode="json")


def record_from_json(data: dict[str, Any]) -> TraineeRequestRecord:
    return TraineeRequestRecord.model_validate(data)


# ------------------------------------------------------------------- the text

KIND_LABELS: Final[dict[RequestKind, str]] = {
    RequestKind.ACCESS_EXTENSION: "Przedłużenie dostępu do kursu lub platformy e-learningowej",
    RequestKind.CERTIFICATE_DUPLICATE: "Wydanie duplikatu certyfikatu lub zaświadczenia",
    RequestKind.FEE_REFUND: "Zwrot opłaty za kurs",
    RequestKind.DATE_CHANGE: "Zmiana terminu zajęć lub egzaminu",
    RequestKind.OTHER: "Inne (opisać w uzasadnieniu)",
}
_KIND_WEIGHTS: Final[dict[RequestKind, int]] = {
    RequestKind.ACCESS_EXTENSION: 30,
    RequestKind.CERTIFICATE_DUPLICATE: 20,
    RequestKind.FEE_REFUND: 15,
    RequestKind.DATE_CHANGE: 25,
    RequestKind.OTHER: 10,
}

# `[masculine|feminine]` picks the form of the trainee's gender; `{name}` placeholders.
_JUSTIFICATIONS: Final[dict[RequestKind, tuple[str, ...]]] = {
    RequestKind.ACCESS_EXTENSION: (
        "W ostatnich tygodniach [przebywałem|przebywałam] na zwolnieniu lekarskim i nie "
        "[zdążyłem|zdążyłam] przerobić wszystkich modułów kursu. Proszę o przedłużenie "
        "dostępu do platformy o {days} dni.",
        "Ze względu na wyjazd służbowy nie [mogłem|mogłam] korzystać z materiałów kursu. "
        "Uprzejmie proszę o przedłużenie dostępu do platformy do dnia {until}.",
        "Mój dostęp do kursu wygasa za kilka dni, a zostały mi jeszcze dwa moduły i test "
        "końcowy. Proszę o przedłużenie dostępu o {days} dni.",
    ),
    RequestKind.CERTIFICATE_DUPLICATE: (
        "Oryginał certyfikatu ukończenia kursu uległ zniszczeniu podczas przeprowadzki. "
        "Proszę o wydanie duplikatu.",
        "[Zgubiłem|Zgubiłam] certyfikat ukończenia kursu, a jest mi potrzebny do nowej "
        "pracy. Proszę o wystawienie duplikatu.",
        "Pracodawca prosi o drugi egzemplarz certyfikatu do akt osobowych. Proszę o wydanie "
        "duplikatu.",
    ),
    RequestKind.FEE_REFUND: (
        "Z przyczyn zdrowotnych nie mogę uczestniczyć w kursie. Proszę o zwrot wpłaconej "
        "opłaty na rachunek, z którego dokonano przelewu.",
        "Opłata za kurs została pobrana dwukrotnie, po {amount} zł. Proszę o zwrot nadpłaty.",
        "Grupa, do której [byłem zapisany|byłam zapisana], nie została uruchomiona. Proszę "
        "o zwrot opłaty za kurs.",
    ),
    RequestKind.DATE_CHANGE: (
        "Termin egzaminu końcowego pokrywa się z moim dyżurem w pracy. Proszę o zmianę "
        "terminu na {new_date} lub inny najbliższy wolny termin.",
        "Ze względów rodzinnych nie mogę uczestniczyć w zajęciach praktycznych w "
        "wyznaczonym terminie. Proszę o przeniesienie do grupy, która zaczyna zajęcia "
        "{new_date}.",
        "Od przyszłego miesiąca pracuję na zmiany. Proszę o przeniesienie z grupy "
        "weekendowej do grupy popołudniowej w dni robocze.",
    ),
    RequestKind.OTHER: (
        "Proszę o wystawienie zaświadczenia o uczestnictwie w kursie dla mojego pracodawcy.",
        "Proszę o przesłanie harmonogramu pozostałych zajęć na adres e-mail podany przy zapisie.",
        "Proszę o zmianę adresu do korespondencji w moich danych na: {address}.",
    ),
}
_GENDERED: Final = re.compile(r"\[([^\[\]|]*)\|([^\[\]|]*)\]")


def _gendered(text: str, gender: str) -> str:
    return _GENDERED.sub(lambda match: match[1] if gender == "m" else match[2], text)


def _date_pl(value: date) -> str:
    return f"{value.day:02d}.{value.month:02d}.{value.year:04d}"


# ------------------------------------------------------------------ generation


def _rng(seed: int, index: int) -> random.Random:
    return random.Random(f"digital-mailroom:trainee_request:{seed}:{index}")


def _digest(*parts: object) -> int:
    text = ":".join(["digital-mailroom", "trainee_request", *map(str, parts)])
    return int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")


def defect_for(seed: int, index: int) -> TraineeDefect | None:
    """About `DEFECT_PERCENT` % of the records get a defect, the kinds in turn by hash."""
    value = _digest("defect", seed, index)
    if value % 100 >= DEFECT_PERCENT:
        return None
    defects = tuple(TraineeDefect)
    return defects[(value // 100) % len(defects)]


def reference_for(seed: int, index: int, reference_date: date) -> str:
    """The form number: `WK/<year>/<5 digits>`; a seed's numbers form a block of its own
    (block = hash of the seed), so two data sets of up to 1000 records rarely share one."""
    block = 10 + _digest("reference", seed) % 89
    return f"WK/{reference_date.year:04d}/{block * 1000 + index:05d}"


def _malformed_number(rng: random.Random, number: str) -> str:
    digits = number[1:]
    if rng.random() < 0.5:
        drop = rng.randrange(len(digits))
        return "K" + digits[:drop] + digits[drop + 1 :]
    insert = rng.randrange(len(digits) + 1)
    return "K" + digits[:insert] + str(rng.randint(0, 9)) + digits[insert:]


def _unknown_number(rng: random.Random) -> str:
    while True:
        number = f"K{rng.randint(200000, 299999):06d}"
        if number not in TRAINEES_BY_NUMBER:
            return number


def _justification(
    rng: random.Random, fake: "Faker", kind: RequestKind, gender: str, request_date: date
) -> str:
    template = rng.choice(_JUSTIFICATIONS[kind])
    values = {
        "days": rng.choice((14, 21, 30, 60)),
        "until": _date_pl(request_date + timedelta(days=rng.choice((30, 45, 60)))),
        "amount": f"{rng.choice((450, 690, 890, 1250, 1490))},00",
        "new_date": _date_pl(request_date + timedelta(days=rng.randint(10, 40))),
        "address": f"{fake.street_address()}, {fake.postcode()} {fake.city()}",
    }
    return _gendered(template, gender).format(**values)


def _generate_one(
    fake: "Faker",
    seed: int,
    index: int,
    reference_date: date,
    defect: TraineeDefect | None,
) -> TraineeRequestDocument:
    rng = _rng(seed, index)
    fake.seed_instance(rng.getrandbits(64))
    trainee: RosterTrainee = rng.choice(TRAINEES)
    number, full_name, gender = trainee.number, trainee.full_name, trainee.gender
    course = rng.choice(trainee.courses)
    kind = rng.choices(list(_KIND_WEIGHTS), weights=list(_KIND_WEIGHTS.values()))[0]
    request_date = reference_date - timedelta(days=rng.randint(0, REQUEST_WINDOW_DAYS))
    justification = _justification(rng, fake, kind, gender, request_date)

    if defect is TraineeDefect.TRAINEE_NUMBER_FORMAT:
        number = _malformed_number(rng, number)
    elif defect is TraineeDefect.UNKNOWN_TRAINEE:
        number = _unknown_number(rng)
        female = rng.random() < 0.5
        first = fake.first_name_female() if female else fake.first_name_male()
        last = fake.last_name_female() if female else fake.last_name_male()
        full_name, gender = f"{first} {last}", "f" if female else "m"
        justification = _justification(rng, fake, kind, gender, request_date)
    elif defect is TraineeDefect.UNKNOWN_COURSE:
        prefix = course.split("-")[0]
        similar = [code for code in UNKNOWN_COURSE_CODES if code.startswith(prefix)]
        course = rng.choice(similar or list(UNKNOWN_COURSE_CODES))
    elif defect is TraineeDefect.TRAINEE_COURSE_MISMATCH:
        others = [c.code for c in COURSES if c.code not in trainee.courses]
        course = rng.choice(others)

    record = TraineeRequestRecord(
        full_name=full_name,
        trainee_number=number,
        course_code=course,
        request_kind=kind.value,
        justification=justification,
        request_date=request_date,
        defects=(defect,) if defect is not None else (),
    )
    known = COURSES_BY_CODE.get(course)
    return TraineeRequestDocument(
        record=record,
        reference=reference_for(seed, index, reference_date),
        course_name=known.name if known is not None else None,
        place=ORGANIZATION_CITY if rng.random() < 0.6 else fake.city(),
    )


def generate_trainee_requests(
    seed: int,
    count: int,
    reference_date: date,
    *,
    defects: Sequence[TraineeDefect | None] | None = None,
) -> list[TraineeRequestDocument]:
    """`count` requests; record `i` has `defects[i]` when given, else `defect_for(seed, i)`.

    Request dates fall within `REQUEST_WINDOW_DAYS` days before `reference_date`.
    """
    if count < 0:
        raise ValueError("count must not be negative")
    if defects is not None and len(defects) != count:
        raise ValueError("defects must give one entry per record")
    from faker import Faker  # synth group only

    fake = Faker("pl_PL")
    return [
        _generate_one(
            fake,
            seed,
            index,
            reference_date,
            defects[index] if defects is not None else defect_for(seed, index),
        )
        for index in range(count)
    ]
