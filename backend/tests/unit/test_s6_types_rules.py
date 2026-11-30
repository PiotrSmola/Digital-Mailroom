"""Stage 6: the trainee request and customer e-mail models and their rules."""

from datetime import date
from typing import Any

import pydantic
import pytest

from digital_mailroom.domain.rules.customer_email import (
    CustomerEmailRule,
    CustomerEmailRuleKind,
    customer_email_problems,
)
from digital_mailroom.domain.rules.email_address import is_valid_email_address
from digital_mailroom.domain.rules.trainee_request import (
    TraineeEnrolment,
    TraineeRequestRule,
    TraineeRequestRuleKind,
    name_key,
    trainee_request_problems,
)
from digital_mailroom.domain.types.customer_email import (
    CustomerEmail,
    EmailCategory,
    Urgency,
)
from digital_mailroom.domain.types.trainee_request import RequestKind, TraineeRequest

REFERENCE = date(2026, 11, 15)
ANNA = (
    TraineeEnrolment("K204517", "Anna Kowalczyk", "KSI-400"),
    TraineeEnrolment("K204517", "Anna Kowalczyk", "KAD-410"),
)


def request(**changes: Any) -> TraineeRequest:
    data: dict[str, Any] = {
        "full_name": "Anna Kowalczyk",
        "trainee_number": "K204517",
        "course_code": "KSI-400",
        "request_kind": "access_extension",
        "justification": "Proszę o przedłużenie dostępu o 14 dni.",
        "request_date": "2026-11-10",
    }
    return TraineeRequest.model_validate({**data, **changes})


def email(**changes: Any) -> CustomerEmail:
    data: dict[str, Any] = {
        "sender": "anna.kowalczyk@poczta.example",
        "subject": "Faktura za kurs KSI-400",
        "category": "payments",
        "urgency": "normal",
        "summary": "Kursantka prosi o fakturę.",
    }
    return CustomerEmail.model_validate({**data, **changes})


def codes(problems: list[Any]) -> list[tuple[str, str, str]]:
    return [(str(p.code), str(p.kind), p.field) for p in problems]


def trainee_codes(
    value: TraineeRequest,
    enrolments: tuple[TraineeEnrolment, ...] = ANNA,
    *,
    course_known: bool = True,
    reference_date: date = REFERENCE,
) -> list[tuple[str, str, str]]:
    return codes(
        trainee_request_problems(
            value, reference_date=reference_date, enrolments=enrolments, course_known=course_known
        )
    )


# ---------------------------------------------------------------- models


def test_models_are_lenient_about_codes_and_formats() -> None:
    value = request(trainee_number=" K 12345 ", request_kind="  Access_Extension ")
    assert value.trainee_number == "K 12345"
    assert value.request_kind == "access_extension"
    assert value.kind is RequestKind.ACCESS_EXTENSION
    assert request(request_kind="complaint").kind is None
    assert email(category="spam", urgency="URGENT").category_code is None
    assert email(urgency="High").urgency_code is Urgency.HIGH


def test_models_refuse_blank_text_unknown_keys_and_bad_dates() -> None:
    for changes in (
        {"full_name": "   "},
        {"request_date": "15.11.2026"},
        {"unexpected": "x"},
        {"request_kind": ""},
    ):
        with pytest.raises(pydantic.ValidationError):
            request(**changes)
    with pytest.raises(pydantic.ValidationError):
        email(summary=" ")


def test_optional_fields_may_be_absent() -> None:
    value = request(justification=None, request_date=None)
    assert value.justification is None and value.request_date is None
    assert email(subject=None).subject is None


def test_json_schema_lists_the_codes() -> None:
    trainee = TraineeRequest.model_json_schema()["properties"]
    assert trainee["request_kind"]["enum"] == [kind.value for kind in RequestKind]
    assert "przedłużenie" in trainee["request_kind"]["description"]
    mail = CustomerEmail.model_json_schema()["properties"]
    assert mail["category"]["enum"] == [c.value for c in EmailCategory]
    assert mail["urgency"]["enum"] == ["low", "normal", "high"]


# ------------------------------------------------------------ trainee rules


def test_a_clean_request_passes_every_rule() -> None:
    assert trainee_codes(request()) == []
    # The name in another order, case and spacing is the same trainee.
    assert trainee_codes(request(full_name="KOWALCZYK  anna")) == []


@pytest.mark.parametrize("number", ["K20451", "K2045177", "k204517", "K-204517", "204517"])
def test_trainee_number_format(number: str) -> None:
    found = trainee_codes(request(trainee_number=number), ())
    assert found[0] == ("trainee_number_format", "invalid_format", "trainee_number")
    assert ("trainee_registry", "unknown_trainee", "trainee_number") in found


def test_request_kind_outside_the_list() -> None:
    problems = trainee_request_problems(
        request(request_kind="complaint"),
        reference_date=REFERENCE,
        enrolments=ANNA,
        course_known=True,
    )
    assert codes(problems) == [("request_kind", "not_allowed", "request_kind")]
    assert problems[0].params["request_kind"] == "complaint"
    assert "access_extension" in problems[0].params["allowed"]


def test_registry_cases() -> None:
    assert trainee_codes(request(), ()) == [
        ("trainee_registry", "unknown_trainee", "trainee_number")
    ]
    assert trainee_codes(request(full_name="Anna Nowak")) == [
        ("trainee_registry", "name_mismatch", "full_name")
    ]
    assert trainee_codes(request(course_code="KSI-410"), course_known=False) == [
        ("trainee_registry", "unknown_course", "course_code")
    ]
    mismatch = trainee_request_problems(
        request(course_code="SQL-240"), reference_date=REFERENCE, enrolments=ANNA, course_known=True
    )
    assert codes(mismatch) == [("trainee_registry", "not_enrolled", "course_code")]
    assert mismatch[0].params == {
        "trainee_number": "K204517",
        "course_code": "SQL-240",
        "enrolled": "KAD-410,KSI-400",
    }


def test_request_date_uses_the_reference_date_not_the_clock() -> None:
    late = request(request_date="2026-11-16")
    assert trainee_codes(late) == [("request_date", "after_reference_date", "request_date")]
    assert trainee_codes(late, reference_date=date(2026, 11, 16)) == []
    assert trainee_codes(request(request_date=None)) == []


def test_problems_are_in_rule_order_and_carry_string_params() -> None:
    problems = trainee_request_problems(
        request(trainee_number="K1", request_kind="x", request_date="2027-01-01"),
        reference_date=REFERENCE,
        enrolments=(),
        course_known=True,
    )
    order = [str(problem.code) for problem in problems]
    assert order == sorted(order, key=[rule.value for rule in TraineeRequestRule].index)
    assert all(isinstance(v, str) for p in problems for v in p.params.values())
    assert {str(p.kind) for p in problems} <= {kind.value for kind in TraineeRequestRuleKind}


def test_name_key_ignores_case_spacing_and_order() -> None:
    assert name_key("Łukasz  Nowakowski") == name_key("nowakowski łukasz")
    assert name_key("Anna Kowalczyk-Nowak") != name_key("Anna Kowalczyk")


# -------------------------------------------------------------- e-mail rules


@pytest.mark.parametrize(
    "address",
    ["anna.kowalczyk@poczta.example", "a+tag@sub.firma.example", "jan_o'brien@mail.example"],
)
def test_valid_addresses(address: str) -> None:
    assert is_valid_email_address(address)


@pytest.mark.parametrize(
    "address",
    [
        "joanna.jankowska@mail",
        "joanna.jankowska.mail.example",
        "a@@b.example",
        "a b@mail.example",
        ".a@mail.example",
        "a.@mail.example",
        "a@mail..example",
        "a@-mail.example",
        "a@ma_il.example",
        "a@mail.e",
        "a@mail.123",
        "",
        "a" * 65 + "@mail.example",
    ],
)
def test_invalid_addresses(address: str) -> None:
    assert not is_valid_email_address(address)


def test_a_clean_email_passes() -> None:
    assert customer_email_problems(email(), reference_date=REFERENCE) == []


def test_email_rules_report_address_category_and_urgency() -> None:
    problems = customer_email_problems(
        email(sender="jan@poczta", category="spam", urgency="asap"), reference_date=REFERENCE
    )
    assert codes(problems) == [
        ("sender_address", "invalid_address", "sender"),
        ("email_category", "not_allowed", "category"),
        ("email_urgency", "not_allowed", "urgency"),
    ]
    assert problems[0].params == {"sender": "jan@poczta"}
    assert {str(p.code) for p in problems} == {rule.value for rule in CustomerEmailRule}
    assert {str(p.kind) for p in problems} == {kind.value for kind in CustomerEmailRuleKind}
