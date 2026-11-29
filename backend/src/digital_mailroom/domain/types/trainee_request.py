"""A trainee's request to the trainee office, as the form states it.

The form names the trainee (full name and trainee number), the course (its code), the
kind of request, the trainee's justification and the date. `TraineeRequest` checks types
only: a trainee number that is not `K` + 6 digits, a request kind outside
`RequestKind` or a course the trainee is not enrolled in are kept as written and reported
by the rules (`domain.rules.trainee_request`).
"""

import re
from enum import StrEnum
from typing import Annotated, Final

from pydantic import BaseModel, Field

from digital_mailroom.domain.types.fields import (
    FROZEN,
    Text64,
    Text256,
    Text2000,
    as_code,
    code_schema,
    code_validator,
)
from digital_mailroom.domain.types.invoice import IsoDate

# `K` followed by six digits, e.g. K204517 (the format rule; the model does not enforce it).
TRAINEE_NUMBER_PATTERN: Final = re.compile(r"K[0-9]{6}")


class RequestKind(StrEnum):
    """Kind of request, from the box ticked on the form: "access_extension" przedłużenie
    dostępu do kursu lub platformy (access extension); "certificate_duplicate" duplikat
    certyfikatu lub zaświadczenia (certificate duplicate); "fee_refund" zwrot opłaty (fee
    refund); "date_change" zmiana terminu zajęć lub egzaminu (date change); "other" inny
    wniosek (anything else)."""

    # The docstring is the JSON Schema description read by the language model.

    ACCESS_EXTENSION = "access_extension"
    CERTIFICATE_DUPLICATE = "certificate_duplicate"
    FEE_REFUND = "fee_refund"
    DATE_CHANGE = "date_change"
    OTHER = "other"


RequestKindCode = Annotated[str, code_validator(), code_schema(RequestKind)]


class TraineeRequest(BaseModel):
    """A request form filled in by a trainee."""

    model_config = FROZEN

    full_name: Text256 = Field(description="Trainee's first name and surname, as written")
    trainee_number: Text64 = Field(
        description="Trainee number (numer kursanta) exactly as written, normally K and six "
        "digits, e.g. K204517"
    )
    course_code: Text64 = Field(description="Course code (kod kursu) exactly as written")
    request_kind: RequestKindCode
    justification: Text2000 | None = Field(
        default=None,
        description="The trainee's justification (uzasadnienie) as written; null when empty",
    )
    request_date: IsoDate | None = Field(
        default=None, description="Date of the request as written on the form; null when absent"
    )

    @property
    def kind(self) -> RequestKind | None:
        """`request_kind` as a `RequestKind`, or None when it is not one."""
        return as_code(RequestKind, self.request_kind)
