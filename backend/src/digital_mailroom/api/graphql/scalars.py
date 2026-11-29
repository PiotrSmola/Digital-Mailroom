"""The custom scalars of `docs/api/schema.graphql`.

- `DateTime`: RFC 3339 in UTC with milliseconds and `Z` (`2026-11-23T10:41:07.212Z`).
  Output only. Sub-millisecond digits are cut (not rounded), so `durationMs` computed
  from two shown instants is exactly their difference.
- `Date`: `YYYY-MM-DD`, in and out.
- `Decimal`, `VatRate`, `PaymentForm`: strings exactly as stored (the backend writes
  their canonical forms).
- `JSON`: any JSON value, passed through (`Finding.params`).

Each is a `NewType` (so mypy checks the resolvers) mapped to its definition in
`SCALAR_MAP` (`StrawberryConfig.scalar_map`). Strawberry's own `DateTime`, `Date`,
`Decimal` and `JSON` scalars use other formats (`+00:00`, microseconds, a
`@specifiedBy` URL) and are not used.
"""

import re
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any, Final, NewType

import strawberry
from strawberry.types.scalar import ScalarDefinition

DateTime = NewType("DateTime", datetime)
Date = NewType("Date", date)
Decimal = NewType("Decimal", str)
JSON = NewType("JSON", object)
VatRate = NewType("VatRate", str)
PaymentForm = NewType("PaymentForm", str)

_DATE_PATTERN: Final = re.compile(r"\d{4}-\d{2}-\d{2}")


def serialize_datetime(value: object) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise TypeError("DateTime needs a time-zone aware datetime")
    utc = value.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


def _parse_datetime(_: object) -> datetime:
    raise ValueError("DateTime is not accepted as input")


def serialize_date(value: object) -> str:
    if isinstance(value, datetime):
        raise TypeError("Date needs a date, not a datetime")
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError("Date needs a date")


def parse_date(value: object) -> date:
    """A `YYYY-MM-DD` string as a date; anything else is refused (`invalid_request`)."""
    if not isinstance(value, str) or not _DATE_PATTERN.fullmatch(value):
        raise ValueError("expected a date as YYYY-MM-DD")
    return date.fromisoformat(value)


def _serialize_string(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("expected a string")
    return value


def _parse_string(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("expected a string")
    return value


def _identity(value: Any) -> Any:
    return value


def _string_scalar(name: str) -> ScalarDefinition:
    return strawberry.scalar(name=name, serialize=_serialize_string, parse_value=_parse_string)


SCALAR_MAP: Final[Mapping[object, ScalarDefinition]] = {
    DateTime: strawberry.scalar(
        name="DateTime", serialize=serialize_datetime, parse_value=_parse_datetime
    ),
    Date: strawberry.scalar(name="Date", serialize=serialize_date, parse_value=parse_date),
    Decimal: _string_scalar("Decimal"),
    JSON: strawberry.scalar(name="JSON", serialize=_identity, parse_value=_identity),
    VatRate: _string_scalar("VatRate"),
    PaymentForm: _string_scalar("PaymentForm"),
}
