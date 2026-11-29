"""Rules of a trainee request: is it well formed, and is it the trainee and course we know?

- `trainee_number_format`: the trainee number is `K` + 6 digits (kind `invalid_format`);
- `request_kind`: the kind is one of `RequestKind` (kind `not_allowed`);
- `trainee_registry`: the trainee and the course match the `trainees` table: the number
  is known (`unknown_trainee`), the name is that trainee's (`name_mismatch`, compared
  without case, accents kept, words in any order), the course exists (`unknown_course`)
  and the trainee is enrolled in it (`not_enrolled`);
- `request_date`: the request date is not after the reference date (the intake date in
  Europe/Warsaw; rules never read the clock) (`after_reference_date`).

The pipeline looks the trainee up (`DocumentLookups.trainee_enrolments`, `course_known`)
and passes the rows in, so this module stays pure. Problems are `RuleProblem`s.
"""

import dataclasses
import unicodedata
from collections.abc import Sequence
from datetime import date
from enum import StrEnum

from digital_mailroom.domain.rules.problems import RuleProblem
from digital_mailroom.domain.types.trainee_request import (
    TRAINEE_NUMBER_PATTERN,
    RequestKind,
    TraineeRequest,
)


class TraineeRequestRule(StrEnum):
    """Codes of the trainee request rules (stable: stored in rule results)."""

    TRAINEE_NUMBER_FORMAT = "trainee_number_format"
    REQUEST_KIND = "request_kind"
    TRAINEE_REGISTRY = "trainee_registry"
    REQUEST_DATE = "request_date"


class TraineeRequestRuleKind(StrEnum):
    INVALID_FORMAT = "invalid_format"
    NOT_ALLOWED = "not_allowed"
    UNKNOWN_TRAINEE = "unknown_trainee"
    NAME_MISMATCH = "name_mismatch"
    UNKNOWN_COURSE = "unknown_course"
    NOT_ENROLLED = "not_enrolled"
    AFTER_REFERENCE_DATE = "after_reference_date"


@dataclasses.dataclass(frozen=True, slots=True)
class TraineeEnrolment:
    """One row of the `trainees` table: a trainee enrolled in one course."""

    trainee_number: str
    full_name: str
    course_code: str


def name_key(name: str) -> tuple[str, ...]:
    """A name compared without case and spacing, words in any order (`Nowak Anna`)."""
    normal = unicodedata.normalize("NFC", name).casefold()
    return tuple(sorted(normal.replace("-", " - ").split()))


def number_problems(request: TraineeRequest) -> list[RuleProblem]:
    if TRAINEE_NUMBER_PATTERN.fullmatch(request.trainee_number):
        return []
    return [
        RuleProblem(
            TraineeRequestRule.TRAINEE_NUMBER_FORMAT,
            TraineeRequestRuleKind.INVALID_FORMAT,
            "trainee_number",
            f"trainee number {request.trainee_number!r} is not K and six digits",
            {"trainee_number": request.trainee_number},
        )
    ]


def kind_problems(request: TraineeRequest) -> list[RuleProblem]:
    if request.kind is not None:
        return []
    return [
        RuleProblem(
            TraineeRequestRule.REQUEST_KIND,
            TraineeRequestRuleKind.NOT_ALLOWED,
            "request_kind",
            f"request kind {request.request_kind!r} is not one of the request kinds",
            {
                "request_kind": request.request_kind,
                "allowed": ",".join(kind.value for kind in RequestKind),
            },
        )
    ]


def registry_problems(
    request: TraineeRequest, *, enrolments: Sequence[TraineeEnrolment], course_known: bool
) -> list[RuleProblem]:
    """`enrolments`: the rows of `request.trainee_number`; `course_known`: whether any row
    has `request.course_code`."""
    code = TraineeRequestRule.TRAINEE_REGISTRY
    problems: list[RuleProblem] = []
    number, course = request.trainee_number, request.course_code
    if not enrolments:
        problems.append(
            RuleProblem(
                code,
                TraineeRequestRuleKind.UNKNOWN_TRAINEE,
                "trainee_number",
                f"no trainee with number {number!r}",
                {"trainee_number": number},
            )
        )
    elif all(name_key(row.full_name) != name_key(request.full_name) for row in enrolments):
        expected = enrolments[0].full_name
        problems.append(
            RuleProblem(
                code,
                TraineeRequestRuleKind.NAME_MISMATCH,
                "full_name",
                f"trainee {number} is {expected!r}, not {request.full_name!r}",
                {"trainee_number": number, "full_name": request.full_name, "expected": expected},
            )
        )
    if not course_known:
        problems.append(
            RuleProblem(
                code,
                TraineeRequestRuleKind.UNKNOWN_COURSE,
                "course_code",
                f"no course with code {course!r}",
                {"course_code": course},
            )
        )
    elif enrolments and course not in {row.course_code for row in enrolments}:
        enrolled = sorted({row.course_code for row in enrolments})
        problems.append(
            RuleProblem(
                code,
                TraineeRequestRuleKind.NOT_ENROLLED,
                "course_code",
                f"trainee {number} is not enrolled in {course} (enrolled: {', '.join(enrolled)})",
                {"trainee_number": number, "course_code": course, "enrolled": ",".join(enrolled)},
            )
        )
    return problems


def date_problems(request: TraineeRequest, *, reference_date: date) -> list[RuleProblem]:
    if request.request_date is None or request.request_date <= reference_date:
        return []
    return [
        RuleProblem(
            TraineeRequestRule.REQUEST_DATE,
            TraineeRequestRuleKind.AFTER_REFERENCE_DATE,
            "request_date",
            f"request date {request.request_date} is after the reference date {reference_date}",
            {
                "request_date": request.request_date.isoformat(),
                "reference_date": reference_date.isoformat(),
            },
        )
    ]


def trainee_request_problems(
    request: TraineeRequest,
    *,
    reference_date: date,
    enrolments: Sequence[TraineeEnrolment],
    course_known: bool,
) -> list[RuleProblem]:
    """Every problem of `request`, in `TraineeRequestRule` order (empty when all pass)."""
    return [
        *number_problems(request),
        *kind_problems(request),
        *registry_problems(request, enrolments=enrolments, course_known=course_known),
        *date_problems(request, reference_date=reference_date),
    ]
