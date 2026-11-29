"""Rules of a customer e-mail: a usable sender address, and codes from their lists.

- `sender_address`: the sender is a valid e-mail address (`email_address`) (kind
  `invalid_address`);
- `email_category`: the category is one of `EmailCategory` (kind `not_allowed`);
- `email_urgency`: the urgency is one of `Urgency` (kind `not_allowed`).

No rule here needs a date; `customer_email_problems` still takes the reference date, like
every rule entry point, so the pipeline calls all types alike and a later date rule
needs no new plumbing. Problems are `RuleProblem`s.
"""

from datetime import date
from enum import StrEnum

from digital_mailroom.domain.rules.email_address import is_valid_email_address
from digital_mailroom.domain.rules.problems import RuleProblem
from digital_mailroom.domain.types.customer_email import CustomerEmail, EmailCategory, Urgency


class CustomerEmailRule(StrEnum):
    """Codes of the customer e-mail rules (stable: stored in rule results)."""

    SENDER_ADDRESS = "sender_address"
    EMAIL_CATEGORY = "email_category"
    EMAIL_URGENCY = "email_urgency"


class CustomerEmailRuleKind(StrEnum):
    INVALID_ADDRESS = "invalid_address"
    NOT_ALLOWED = "not_allowed"


def sender_problems(email: CustomerEmail) -> list[RuleProblem]:
    if is_valid_email_address(email.sender):
        return []
    return [
        RuleProblem(
            CustomerEmailRule.SENDER_ADDRESS,
            CustomerEmailRuleKind.INVALID_ADDRESS,
            "sender",
            f"sender {email.sender!r} is not a valid e-mail address",
            {"sender": email.sender},
        )
    ]


def code_problems(email: CustomerEmail) -> list[RuleProblem]:
    problems: list[RuleProblem] = []
    if email.category_code is None:
        problems.append(
            RuleProblem(
                CustomerEmailRule.EMAIL_CATEGORY,
                CustomerEmailRuleKind.NOT_ALLOWED,
                "category",
                f"category {email.category!r} is not one of the e-mail categories",
                {"category": email.category, "allowed": ",".join(c.value for c in EmailCategory)},
            )
        )
    if email.urgency_code is None:
        problems.append(
            RuleProblem(
                CustomerEmailRule.EMAIL_URGENCY,
                CustomerEmailRuleKind.NOT_ALLOWED,
                "urgency",
                f"urgency {email.urgency!r} is not one of the urgency levels",
                {"urgency": email.urgency, "allowed": ",".join(u.value for u in Urgency)},
            )
        )
    return problems


def customer_email_problems(email: CustomerEmail, *, reference_date: date) -> list[RuleProblem]:
    """Every problem of `email`, in `CustomerEmailRule` order (empty when all pass)."""
    del reference_date  # no date rule yet (see the module documentation)
    return [*sender_problems(email), *code_problems(email)]
