"""Field types shared by the document types other than the invoice.

Lenient in the same way as `domain.types.invoice`: a value is whitespace-collapsed and
must not be blank, but its format is not enforced, so a field holds what the document
says and the rules (`domain.rules`) report what is wrong with it. A code field (a request
kind, an e-mail category) is a plain string in Python whose JSON Schema lists the allowed
codes, so a schema-constrained model emits one of them while a value outside the list
still reaches the rule that names the problem:

    Kind = Annotated[str, code_validator(), code_schema(RequestKind)]
"""

import inspect
from enum import StrEnum
from typing import Annotated, Final

from pydantic import AfterValidator, ConfigDict, WithJsonSchema

# Non-blank text without surrounding whitespace (the same pattern as the invoice text).
TEXT_PATTERN: Final = r"^\S(.*\S)?$"
MAX_CODE_LENGTH: Final = 64

# Frozen, unknown keys refused: an extraction with an invented field is invalid.
FROZEN: Final = ConfigDict(frozen=True, extra="forbid")


def collapse(max_length: int) -> AfterValidator:
    """Whitespace collapsed, then 1..`max_length` characters."""

    def check(value: str) -> str:
        collapsed = " ".join(value.split())
        if not collapsed:
            raise ValueError("must not be blank")
        if len(collapsed) > max_length:
            raise ValueError(f"at most {max_length} characters")
        return collapsed

    return AfterValidator(check)


def text_schema(max_length: int) -> WithJsonSchema:
    return WithJsonSchema(
        {"type": "string", "minLength": 1, "maxLength": max_length, "pattern": TEXT_PATTERN}
    )


def code_validator() -> AfterValidator:
    """A code as the model wrote it, normalised: whitespace collapsed, lower case."""

    def check(value: str) -> str:
        code = " ".join(value.split()).lower()
        if not code:
            raise ValueError("must not be blank")
        if len(code) > MAX_CODE_LENGTH:
            raise ValueError(f"at most {MAX_CODE_LENGTH} characters")
        return code

    return AfterValidator(check)


def code_schema(codes: type[StrEnum]) -> WithJsonSchema:
    """The enum of `codes`, described by the enum's docstring (read by the model)."""
    return WithJsonSchema(
        {
            "type": "string",
            "enum": [code.value for code in codes],
            "description": inspect.cleandoc(codes.__doc__ or ""),
        }
    )


def as_code[E: StrEnum](codes: type[E], value: str) -> E | None:
    """`value` as a member of `codes`, or None when it is not one of them."""
    try:
        return codes(value)
    except ValueError:
        return None


Text64 = Annotated[str, collapse(64), text_schema(64)]
Text256 = Annotated[str, collapse(256), text_schema(256)]
Text512 = Annotated[str, collapse(512), text_schema(512)]
Text2000 = Annotated[str, collapse(2000), text_schema(2000)]
