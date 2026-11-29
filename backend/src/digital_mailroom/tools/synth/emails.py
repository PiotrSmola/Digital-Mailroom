"""Ground-truth customer e-mails, rendered as `.eml` messages (standard library `email`).

A `CustomerEmailRecord` is the domain `CustomerEmail` with a subject and `defects`; it is
the expected extraction result. The category, the urgency and the summary come with the
scenario the message is written from (`_SCENARIOS`): the reader's judgement a model
should arrive at. A `CustomerEmailDocument` adds what the message carries but nobody
extracts: the sender's display name, the date, the message id, the body and, for some
messages, an HTML alternative (no attachments).

Senders are trainees of the roster (questions about their course) or prospective
customers (Faker names at `.example` domains). The one defect is an unusable sender
address (`invalid_sender_address`: a comma for the dot, or a missing `@`).

`render_eml` writes RFC 5322 bytes with CRLF line ends: headers like a real mail server
hands them over (Return-Path, Received, Message-ID, Date, From, To, Subject, MIME), UTF-8
text in quoted-printable, a fixed MIME boundary. Same document, same bytes.
"""

import dataclasses
import hashlib
import random
import re
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime
from enum import StrEnum
from html import escape
from typing import TYPE_CHECKING, Any, Final, Literal, Self
from zoneinfo import ZoneInfo

from pydantic import Field, model_validator

from digital_mailroom.domain.organization import ORGANIZATION_EMAIL_DOMAIN, ORGANIZATION_NAME
from digital_mailroom.domain.rules.email_address import is_valid_email_address
from digital_mailroom.domain.types.customer_email import (
    CustomerEmail,
    EmailCategory,
    Urgency,
)
from digital_mailroom.domain.types.fields import Text512
from digital_mailroom.tools.synth.trainees import (
    COURSES,
    COURSES_BY_CODE,
    TRAINEES,
    ascii_slug,
)

if TYPE_CHECKING:
    from faker import Faker

TIME_ZONE: Final = ZoneInfo("Europe/Warsaw")
# Messages are dated within this many days before the reference date.
EMAIL_WINDOW_DAYS: Final = 14
DEFECT_PERCENT: Final = 15
# Share of messages with an HTML alternative to the plain text.
HTML_PERCENT: Final = 40
CUSTOMER_SERVICE_ADDRESS: Final = f"kontakt@{ORGANIZATION_EMAIL_DOMAIN}"
MAIL_HOST: Final = f"mx.{ORGANIZATION_EMAIL_DOMAIN}"
_PROSPECT_DOMAINS: Final = ("poczta.example", "skrzynka.example", "mail.example", "firma.example")
_AGENTS: Final = (
    "Poczta.example Webmail/4.2",
    "Skrzynka Mail 2.7 (Android)",
    "Mail.example Desktop 11.0",
)


class EmailDefect(StrEnum):
    """Deliberate defects of a customer e-mail (stable: stored in manifests)."""

    # The sender's address is unusable: a comma for a dot in the domain, or no `@`.
    INVALID_SENDER_ADDRESS = "invalid_sender_address"


class CustomerEmailRecord(CustomerEmail):
    """A generated e-mail: subject present, codes from their lists, defects declared."""

    subject: Text512
    defects: tuple[EmailDefect, ...] = Field(default=(), max_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.category_code is None or self.urgency_code is None:
            raise ValueError(f"unknown category or urgency: {self.category}, {self.urgency}")
        invalid = not is_valid_email_address(self.sender)
        if invalid != (EmailDefect.INVALID_SENDER_ADDRESS in self.defects):
            raise ValueError(f"sender {self.sender!r} vs defects {list(self.defects)}")
        return self


@dataclasses.dataclass(frozen=True, slots=True)
class CustomerEmailDocument:
    record: CustomerEmailRecord
    display_name: str
    sent_at: datetime  # aware, Europe/Warsaw
    message_id: str  # without angle brackets
    body: str  # plain text
    html: bool  # with an HTML alternative
    user_agent: str
    boundary: str


def record_to_json(record: CustomerEmailRecord) -> dict[str, Any]:
    return record.model_dump(mode="json")


def record_from_json(data: dict[str, Any]) -> CustomerEmailRecord:
    return CustomerEmailRecord.model_validate(data)


# ----------------------------------------------------------------- scenarios

Sender = Literal["trainee", "prospect"]


@dataclasses.dataclass(frozen=True, slots=True)
class _Scenario:
    sender: Sender
    category: EmailCategory
    urgency: Urgency
    subject: str
    # Paragraphs between the greeting and the sign-off; `[m|f]` by the sender's gender.
    body: tuple[str, ...]
    summary: str


_C, _U = EmailCategory, Urgency

_SCENARIOS: Final[tuple[_Scenario, ...]] = (
    _Scenario(
        "prospect",
        _C.ENROLMENT,
        _U.NORMAL,
        "Zapisy na kurs {course_name}",
        (
            "[chciałbym|chciałabym] zapisać się na kurs {course_name} ({course}). Czy są "
            "jeszcze wolne miejsca w grupie, która zaczyna zajęcia w {month}?",
            "Proszę też o informację, czy kurs można opłacić w dwóch ratach.",
        ),
        "Osoba zainteresowana pyta o wolne miejsca na kursie {course_name} w grupie "
        "zaczynającej zajęcia w {month} i o możliwość zapłaty w dwóch ratach.",
    ),
    _Scenario(
        "prospect",
        _C.ENROLMENT,
        _U.LOW,
        "Pytanie o kolejną edycję kursu {course}",
        (
            "interesuje mnie kurs {course_name}. Kiedy planują Państwo kolejną edycję? Na "
            "razie nie mogę się zapisać, ale chcę zaplanować urlop.",
        ),
        "Pytanie o termin kolejnej edycji kursu {course_name}; nadawca nie zapisuje się jeszcze.",
    ),
    _Scenario(
        "prospect",
        _C.ENROLMENT,
        _U.HIGH,
        "Pilne: zapis na kurs od poniedziałku",
        (
            "pracodawca skierował mnie na kurs {course_name}, który zaczyna się w najbliższy "
            "poniedziałek. Czy mogę jeszcze dołączyć do grupy? Potrzebuję potwierdzenia do "
            "piątku, inaczej stracę dofinansowanie.",
        ),
        "Pilna prośba o przyjęcie na kurs {course_name} od najbliższego poniedziałku; "
        "potwierdzenie potrzebne do piątku ze względu na dofinansowanie.",
    ),
    _Scenario(
        "trainee",
        _C.PAYMENTS,
        _U.NORMAL,
        "Faktura za kurs {course}",
        (
            "proszę o wystawienie faktury za kurs {course_name} na firmę, w której pracuję. "
            "Dane firmy prześlę w osobnej wiadomości, jeśli będą potrzebne.",
        ),
        "Kursant prosi o wystawienie faktury za kurs {course_name} na swojego pracodawcę.",
    ),
    _Scenario(
        "trainee",
        _C.PAYMENTS,
        _U.HIGH,
        "Podwójne obciążenie karty",
        (
            "moja karta została dziś dwukrotnie obciążona kwotą {amount} zł za kurs "
            "{course_name}. Proszę o pilny zwrot jednej z płatności, bo brakuje mi środków "
            "na koncie.",
        ),
        "Kursant zgłasza podwójne obciążenie karty kwotą {amount} zł za kurs "
        "{course_name} i prosi o pilny zwrot jednej płatności.",
    ),
    _Scenario(
        "trainee",
        _C.PAYMENTS,
        _U.NORMAL,
        "Przesunięcie terminu drugiej raty",
        (
            "czy mogę zapłacić drugą ratę za kurs {course_name} dwa tygodnie później niż w "
            "harmonogramie? Wypłatę dostanę dopiero w połowie miesiąca.",
        ),
        "Prośba o przesunięcie terminu zapłaty drugiej raty za kurs {course_name} o dwa tygodnie.",
    ),
    _Scenario(
        "trainee",
        _C.PLATFORM,
        _U.HIGH,
        "Nie mogę zalogować się na platformę",
        (
            "od wczoraj nie mogę zalogować się na platformę kursu {course_name}: po wpisaniu "
            "hasła strona wraca do ekranu logowania. W piątek mam test końcowy.",
            "Resetowanie hasła nie pomogło.",
        ),
        "Kursant nie może zalogować się na platformę kursu {course_name} (reset hasła nie "
        "pomaga), a w piątek ma test końcowy.",
    ),
    _Scenario(
        "trainee",
        _C.PLATFORM,
        _U.NORMAL,
        "Nagrania zajęć się nie odtwarzają",
        (
            "nagrania z modułu trzeciego kursu {course_name} zatrzymują się po kilku "
            "sekundach. Pozostałe moduły działają bez problemu.",
        ),
        "Zgłoszenie, że nagrania z modułu trzeciego kursu {course_name} nie odtwarzają się.",
    ),
    _Scenario(
        "trainee",
        _C.CERTIFICATES,
        _U.NORMAL,
        "Kiedy otrzymam certyfikat?",
        (
            "egzamin z kursu {course_name} zdał[em|am] dwa tygodnie temu, a certyfikatu "
            "nadal nie ma w moim panelu. Kiedy mogę się go spodziewać?",
        ),
        "Kursant pyta, kiedy otrzyma certyfikat ukończenia kursu {course_name}; egzamin "
        "zdał dwa tygodnie temu.",
    ),
    _Scenario(
        "trainee",
        _C.CERTIFICATES,
        _U.LOW,
        "Certyfikat w języku angielskim",
        (
            "czy oprócz polskiej wersji certyfikatu z kursu {course_name} mogę otrzymać "
            "także wersję angielską? Nie jest mi pilnie potrzebna.",
        ),
        "Pytanie o angielską wersję certyfikatu z kursu {course_name}; sprawa niepilna.",
    ),
    _Scenario(
        "trainee",
        _C.COMPLAINT,
        _U.HIGH,
        "Reklamacja – odwołane zajęcia",
        (
            "sobotnie zajęcia praktyczne z kursu {course_name} zostały odwołane bez "
            "uprzedzenia. [Przyjechałem|Przyjechałam] z innego miasta i nikt na mnie nie "
            "czekał.",
            "Proszę o zwrot kosztów dojazdu i wyznaczenie nowego terminu zajęć.",
        ),
        "Reklamacja odwołanych bez uprzedzenia zajęć praktycznych kursu {course_name}; "
        "kursant żąda zwrotu kosztów dojazdu i nowego terminu.",
    ),
    _Scenario(
        "trainee",
        _C.COMPLAINT,
        _U.NORMAL,
        "Uwagi do zajęć praktycznych",
        (
            "na zajęciach praktycznych kursu {course_name} było nas dwanaścioro na cztery "
            "stanowiska, więc każdy ćwiczył tylko kilka minut. Proszę o zmianę organizacji "
            "kolejnych zajęć.",
        ),
        "Skarga na zbyt małą liczbę stanowisk na zajęciach praktycznych kursu "
        "{course_name} i prośba o lepszą organizację.",
    ),
    _Scenario(
        "prospect",
        _C.OTHER,
        _U.LOW,
        "Parking przy ośrodku szkoleniowym",
        ("czy przy ośrodku, w którym odbywają się zajęcia, jest parking dla kursantów?",),
        "Pytanie, czy przy ośrodku szkoleniowym jest parking dla kursantów.",
    ),
    _Scenario(
        "prospect",
        _C.OTHER,
        _U.NORMAL,
        "Szkolenie zamknięte dla firmy",
        (
            "szukamy szkolenia {course_name} dla ośmiu pracowników naszej firmy. Czy "
            "prowadzą Państwo szkolenia zamknięte w siedzibie klienta?",
        ),
        "Firma pyta o szkolenie zamknięte {course_name} dla ośmiu pracowników w swojej siedzibie.",
    ),
)

_MONTHS_LOCATIVE: Final = (
    "styczniu",
    "lutym",
    "marcu",
    "kwietniu",
    "maju",
    "czerwcu",
    "lipcu",
    "sierpniu",
    "wrześniu",
    "październiku",
    "listopadzie",
    "grudniu",
)


def _gendered(text: str, gender: str) -> str:
    return re.sub(
        r"\[([^\[\]|]*)\|([^\[\]|]*)\]",
        lambda match: match[1] if gender == "m" else match[2],
        text,
    )


# ------------------------------------------------------------------ generation


def _rng(seed: int, index: int) -> random.Random:
    return random.Random(f"digital-mailroom:customer_email:{seed}:{index}")


def _digest(*parts: object) -> int:
    text = ":".join(["digital-mailroom", "customer_email", *map(str, parts)])
    return int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")


def defect_for(seed: int, index: int) -> EmailDefect | None:
    return (
        EmailDefect.INVALID_SENDER_ADDRESS
        if _digest("defect", seed, index) % 100 < DEFECT_PERCENT
        else None
    )


def html_for(seed: int, index: int) -> bool:
    return _digest("html", seed, index) % 100 < HTML_PERCENT


def _broken_address(rng: random.Random, address: str) -> str:
    """A typo a header parser still takes as one address: the top-level domain left off
    (`jan.nowak@poczta`), or a dot typed for the `@` (`jan.nowak.poczta.example`)."""
    local, domain = address.split("@")
    if rng.random() < 0.5:
        return f"{local}@{domain.rsplit('.', 1)[0]}"
    return f"{local}.{domain}"


def _generate_one(
    fake: "Faker",
    seed: int,
    index: int,
    reference_date: date,
    defect: EmailDefect | None,
    html: bool,
) -> CustomerEmailDocument:
    rng = _rng(seed, index)
    fake.seed_instance(rng.getrandbits(64))
    scenario = rng.choice(_SCENARIOS)
    if scenario.sender == "trainee":
        trainee = rng.choice(TRAINEES)
        name, gender, address = trainee.full_name, trainee.gender, trainee.email
        course = COURSES_BY_CODE[rng.choice(trainee.courses)]
    else:
        female = rng.random() < 0.5
        first = fake.first_name_female() if female else fake.first_name_male()
        last = fake.last_name_female() if female else fake.last_name_male()
        name, gender = f"{first} {last}", "f" if female else "m"
        address = f"{ascii_slug(first)}.{ascii_slug(last)}@{rng.choice(_PROSPECT_DOMAINS)}"
        course = rng.choice(COURSES)
    # The mail server and message id name the real domain, whatever the From header says.
    domain = address.rpartition("@")[2]
    if defect is EmailDefect.INVALID_SENDER_ADDRESS:
        address = _broken_address(rng, address)

    day = reference_date - timedelta(days=rng.randint(0, EMAIL_WINDOW_DAYS))
    sent_at = datetime.combine(
        day, time(rng.randint(7, 21), rng.randint(0, 59), rng.randint(0, 59)), TIME_ZONE
    )
    values = {
        "course": course.code,
        "course_name": course.name,
        "month": _MONTHS_LOCATIVE[(day.month % 12)],  # the next month
        "amount": f"{rng.choice((450, 690, 890, 1250, 1490))},00",
    }

    def fill(text: str) -> str:
        return _gendered(text, gender).format(**values)

    greeting = rng.choice(("Dzień dobry,", "Szanowni Państwo,", "Witam,"))
    closing = rng.choice(("Pozdrawiam", "Z poważaniem", "Dziękuję i pozdrawiam"))
    paragraphs = [fill(paragraph) for paragraph in scenario.body]
    body = "\n\n".join([greeting, *paragraphs, f"{closing}\n{name}"]) + "\n"
    record = CustomerEmailRecord(
        sender=address,
        subject=fill(scenario.subject),
        category=scenario.category.value,
        urgency=scenario.urgency.value,
        summary=fill(scenario.summary),
        defects=(defect,) if defect is not None else (),
    )
    token = f"{_digest('message', seed, index):016x}"
    return CustomerEmailDocument(
        record=record,
        display_name=name,
        sent_at=sent_at,
        message_id=f"{token}.{index}@{domain}",
        body=body,
        html=html,
        user_agent=rng.choice(_AGENTS),
        boundary=f"=_alt_{token}",
    )


def generate_customer_emails(
    seed: int,
    count: int,
    reference_date: date,
    *,
    defects: Sequence[EmailDefect | None] | None = None,
    html: Sequence[bool] | None = None,
) -> list[CustomerEmailDocument]:
    """`count` e-mails; message `i` has `defects[i]` / `html[i]` when given, else drawn by
    hash of `(seed, i)` (about `DEFECT_PERCENT` % defective, `HTML_PERCENT` % with HTML).
    Dates fall within `EMAIL_WINDOW_DAYS` days before `reference_date`."""
    if count < 0:
        raise ValueError("count must not be negative")
    for name, values in (("defects", defects), ("html", html)):
        if values is not None and len(values) != count:
            raise ValueError(f"{name} must give one entry per message")
    from faker import Faker  # synth group only

    fake = Faker("pl_PL")
    return [
        _generate_one(
            fake,
            seed,
            index,
            reference_date,
            defects[index] if defects is not None else defect_for(seed, index),
            html[index] if html is not None else html_for(seed, index),
        )
        for index in range(count)
    ]


# ------------------------------------------------------------------- rendering


def _html_body(document: CustomerEmailDocument) -> str:
    paragraphs = document.body.strip().split("\n\n")
    rendered = "\n".join(
        "<p>" + "<br>\n".join(escape(line) for line in paragraph.split("\n")) + "</p>"
        for paragraph in paragraphs
    )
    return (
        '<!DOCTYPE html>\n<html lang="pl">\n<head><meta charset="utf-8"></head>\n'
        '<body style="font-family: Arial, sans-serif; font-size: 14px;">\n'
        f"{rendered}\n</body>\n</html>\n"
    )


def _sender_header(document: CustomerEmailDocument) -> str:
    address = document.record.sender
    if "@" in address and is_valid_email_address(address):
        local, domain = address.split("@")
        return str(Address(document.display_name, local, domain))
    # An unusable address cannot be an `Address`: written as the sender's program would.
    return f"{document.display_name} <{address}>"


def render_eml(document: CustomerEmailDocument) -> bytes:
    """The message as RFC 5322 bytes (CRLF), deterministic for the same document."""
    message = EmailMessage(policy=SMTP)
    sent = format_datetime(document.sent_at)
    relay = document.sent_at - timedelta(seconds=2)
    sender_domain = document.message_id.rpartition("@")[2]
    message["Return-Path"] = f"<{document.record.sender}>"
    message["Received"] = (
        f"from smtp.{sender_domain} (smtp.{sender_domain} [192.0.2.{10 + len(sender_domain)}]) "
        f"by {MAIL_HOST} with ESMTPS; {format_datetime(relay)}"
    )
    message["Message-ID"] = f"<{document.message_id}>"
    message["Date"] = sent
    message["From"] = _sender_header(document)
    message["To"] = str(
        Address(f"{ORGANIZATION_NAME} – Obsługa Klienta", *CUSTOMER_SERVICE_ADDRESS.split("@"))
    )
    message["Subject"] = document.record.subject
    message["User-Agent"] = document.user_agent
    message["Content-Language"] = "pl"
    message.set_content(document.body, charset="utf-8", cte="quoted-printable")
    if document.html:
        message.add_alternative(
            _html_body(document), subtype="html", charset="utf-8", cte="quoted-printable"
        )
        message.set_boundary(document.boundary)
    return message.as_bytes(policy=SMTP)
