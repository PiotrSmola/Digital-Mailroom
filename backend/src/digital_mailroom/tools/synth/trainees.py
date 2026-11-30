"""The demo trainee roster: fictional trainees, the courses they are enrolled in.

Plain data, written out (no Faker), so the seed (`tools/seed.py`, runtime image) and the
generator (`tools/synth`, tools image) read the same rows: the trainee requests and
e-mails the generator writes name these trainees, and the trainee request rules check a
request against the `trainees` table the seed fills from `ROSTER_ROWS`. People and
numbers are made up; e-mail addresses use the reserved `.example` top-level domain
(RFC 2606).
"""

import dataclasses
import unicodedata
from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, Literal


@dataclasses.dataclass(frozen=True, slots=True)
class Course:
    code: str
    name: str


@dataclasses.dataclass(frozen=True, slots=True)
class RosterTrainee:
    number: str
    first_name: str
    last_name: str
    # Grammatical gender, for the Polish text the generator writes in the trainee's name.
    gender: Literal["f", "m"]
    courses: tuple[str, ...]  # course codes
    mail_domain: str

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}"

    @property
    def email(self) -> str:
        return f"{ascii_slug(self.first_name)}.{ascii_slug(self.last_name)}@{self.mail_domain}"


@dataclasses.dataclass(frozen=True, slots=True)
class RosterRow:
    """One row of the `trainees` table."""

    trainee_number: str
    full_name: str
    email: str
    course_code: str
    course_name: str


_POLISH_LETTERS: Final = str.maketrans({"ł": "l", "Ł": "L"})


def ascii_slug(text: str) -> str:
    """`Łukasz` -> `lukasz`, `Dąbrowska` -> `dabrowska` (an e-mail local part)."""
    decomposed = unicodedata.normalize("NFKD", text.translate(_POLISH_LETTERS))
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    return "".join(char for char in plain.lower() if char.isalnum() or char == "-")


COURSES: Final[tuple[Course, ...]] = (
    Course("BHP-101", "Szkolenie okresowe BHP dla pracowników biurowych"),
    Course("SEP-210", "Uprawnienia elektryczne SEP grupy 1 – eksploatacja"),
    Course("UDT-310", "Operator wózków jezdniowych podnośnikowych"),
    Course("SPA-120", "Spawanie blach i rur metodą MAG"),
    Course("KSI-400", "Księgowość od podstaw"),
    Course("KAD-410", "Kadry i płace w praktyce"),
    Course("EXC-220", "Excel w pracy biurowej – poziom średniozaawansowany"),
    Course("PPM-130", "Pierwsza pomoc przedmedyczna"),
    Course("FOT-350", "Montaż instalacji fotowoltaicznych"),
    Course("ANG-230", "Język angielski w biznesie B1"),
    Course("KOP-320", "Operator koparko-ładowarki klasy III"),
    Course("SQL-240", "Bazy danych i SQL dla analityków"),
)
COURSES_BY_CODE: Final[Mapping[str, Course]] = MappingProxyType({c.code: c for c in COURSES})

_P, _S, _M = "poczta.example", "skrzynka.example", "mail.example"

TRAINEES: Final[tuple[RosterTrainee, ...]] = (
    RosterTrainee("K204517", "Anna", "Kowalczyk", "f", ("KSI-400", "KAD-410"), _P),
    RosterTrainee("K204533", "Piotr", "Zieliński", "m", ("SEP-210",), _S),
    RosterTrainee("K204568", "Katarzyna", "Wójcik", "f", ("EXC-220",), _M),
    RosterTrainee("K204592", "Tomasz", "Kamiński", "m", ("UDT-310", "BHP-101"), _P),
    RosterTrainee("K205014", "Magdalena", "Lewandowska", "f", ("KAD-410",), _S),
    RosterTrainee("K205037", "Michał", "Szymański", "m", ("SPA-120",), _M),
    RosterTrainee("K205061", "Agnieszka", "Dąbrowska", "f", ("ANG-230",), _P),
    RosterTrainee("K205088", "Krzysztof", "Kozłowski", "m", ("SEP-210", "FOT-350"), _S),
    RosterTrainee("K205102", "Joanna", "Jankowska", "f", ("PPM-130",), _M),
    RosterTrainee("K205129", "Paweł", "Mazur", "m", ("KOP-320",), _P),
    RosterTrainee("K205146", "Monika", "Krawczyk", "f", ("SQL-240", "EXC-220"), _S),
    RosterTrainee("K205173", "Marcin", "Piotrowski", "m", ("UDT-310",), _M),
    RosterTrainee("K205190", "Aleksandra", "Grabowska", "f", ("KSI-400",), _P),
    RosterTrainee("K205215", "Łukasz", "Nowakowski", "m", ("FOT-350",), _S),
    RosterTrainee("K205238", "Ewelina", "Pawłowska", "f", ("BHP-101",), _M),
    RosterTrainee("K205254", "Grzegorz", "Michalski", "m", ("SPA-120", "BHP-101"), _P),
    RosterTrainee("K205287", "Natalia", "Adamczyk", "f", ("ANG-230",), _S),
    RosterTrainee("K205301", "Dawid", "Dudek", "m", ("KOP-320",), _M),
    RosterTrainee("K205326", "Karolina", "Zając", "f", ("KAD-410", "EXC-220"), _P),
    RosterTrainee("K205349", "Jakub", "Wieczorek", "m", ("SQL-240",), _S),
    RosterTrainee("K205372", "Patrycja", "Jabłońska", "f", ("PPM-130",), _M),
    RosterTrainee("K205395", "Rafał", "Król", "m", ("SEP-210",), _P),
    RosterTrainee("K205418", "Justyna", "Majewska", "f", ("KSI-400",), _S),
    RosterTrainee("K205440", "Mateusz", "Olszewski", "m", ("UDT-310",), _M),
    RosterTrainee("K205463", "Weronika", "Jaworska", "f", ("ANG-230", "PPM-130"), _P),
    RosterTrainee("K205486", "Sebastian", "Malinowski", "m", ("FOT-350",), _S),
    RosterTrainee("K205509", "Zofia", "Stępień", "f", ("EXC-220",), _M),
    RosterTrainee("K205532", "Adrian", "Górski", "m", ("SPA-120",), _P),
    RosterTrainee("K205555", "Dominika", "Rutkowska", "f", ("SQL-240",), _S),
    RosterTrainee("K205578", "Bartosz", "Sikora", "m", ("KOP-320", "BHP-101"), _M),
)
TRAINEES_BY_NUMBER: Final[Mapping[str, RosterTrainee]] = MappingProxyType(
    {t.number: t for t in TRAINEES}
)

# Codes a hurried hand writes for a real course (one digit off): no course has them.
UNKNOWN_COURSE_CODES: Final[tuple[str, ...]] = (
    "BHP-102",
    "SEP-201",
    "UDT-301",
    "SPA-102",
    "KSI-410",
    "KAD-401",
    "EXC-202",
    "PPM-103",
)


def roster_rows() -> tuple[RosterRow, ...]:
    """The rows of the `trainees` table, one per enrolment, in roster order."""
    return tuple(
        RosterRow(
            trainee_number=trainee.number,
            full_name=trainee.full_name,
            email=trainee.email,
            course_code=code,
            course_name=COURSES_BY_CODE[code].name,
        )
        for trainee in TRAINEES
        for code in trainee.courses
    )


ROSTER_ROWS: Final = roster_rows()
