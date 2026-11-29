"""An e-mail from a customer (a trainee, a prospective trainee, a company), as data.

The sender's address and the subject are in the message; the category, the urgency and
the summary are the reader's judgement of it (field kind `model_judgement`: no text can
confirm them, only their code lists). `CustomerEmail` checks types only: an address that
is not a valid e-mail address, or a category or urgency outside its codes, is kept as
written and reported by the rules (`domain.rules.customer_email`).
"""

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, Field

from digital_mailroom.domain.types.fields import (
    FROZEN,
    Text512,
    Text2000,
    as_code,
    code_schema,
    code_validator,
    collapse,
    text_schema,
)

# RFC 5321: a forward path holds at most 256 octets, so an address at most 254 characters;
# the field allows a little more so an over-long one reaches the rule.
EmailText = Annotated[str, collapse(320), text_schema(320)]


class EmailCategory(StrEnum):
    """What the e-mail is about: "enrolment" zapisy na kurs (enrolment, course dates and
    places); "payments" płatności, faktury, raty (payments); "platform" platforma
    e-learningowa, logowanie, dostęp do materiałów (the e-learning platform);
    "certificates" certyfikaty i zaświadczenia (certificates); "complaint" reklamacja,
    skarga (a complaint); "other" anything else."""

    # The docstring is the JSON Schema description read by the language model.

    ENROLMENT = "enrolment"
    PAYMENTS = "payments"
    PLATFORM = "platform"
    CERTIFICATES = "certificates"
    COMPLAINT = "complaint"
    OTHER = "other"


class Urgency(StrEnum):
    """How soon the e-mail needs an answer: "high" a deadline within days, a blocked
    exam or course, an escalated complaint; "normal" an ordinary question or request;
    "low" information only, no action needed soon."""

    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"


CategoryCode = Annotated[str, code_validator(), code_schema(EmailCategory)]
UrgencyCode = Annotated[str, code_validator(), code_schema(Urgency)]


class CustomerEmail(BaseModel):
    """An e-mail received by customer service."""

    model_config = FROZEN

    sender: EmailText = Field(
        description="The sender's e-mail address from the From header, without the display "
        "name and angle brackets, e.g. jan.kowalski@example.pl"
    )
    subject: Text512 | None = Field(
        default=None, description="The Subject header as written; null when there is none"
    )
    category: CategoryCode
    urgency: UrgencyCode
    summary: Text2000 = Field(
        description="One or two sentences in Polish: what the customer wants or reports"
    )

    @property
    def category_code(self) -> EmailCategory | None:
        return as_code(EmailCategory, self.category)

    @property
    def urgency_code(self) -> Urgency | None:
        return as_code(Urgency, self.urgency)
