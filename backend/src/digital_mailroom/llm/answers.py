"""Reading a model's text answer as JSON.

With `response_format: json_schema` the server constrains the answer to the schema, so it
is plain JSON. A server that ignores the schema (or a request sent without one, after the
server refused it) may wrap the JSON in a Markdown code block, put a sentence around it or
prepend its reasoning; `parse_answer` copes with that and reports that it had to.

Numbers are read as `Decimal` (`parse_float=Decimal`), never as binary floats: an amount
the model wrote as a JSON number keeps its exact digits.
"""

import dataclasses
import json
import re
from decimal import Decimal
from typing import Any, Final

# Reasoning some servers leave in the answer text (`<think>...</think>`); also an
# unterminated block at the start (the answer was cut off while thinking).
_THINK_BLOCK: Final = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_THINK_OPEN: Final = re.compile(r"^\s*<think>.*", re.DOTALL | re.IGNORECASE)
_CODE_FENCE: Final = re.compile(r"```(?:json)?", re.IGNORECASE)


class AnswerNotJson(ValueError):
    """The answer holds no JSON value."""


@dataclasses.dataclass(frozen=True, slots=True)
class ParsedAnswer:
    value: Any
    # False when the JSON had to be dug out of other text (fences, prose, reasoning):
    # a sign that the server did not enforce the schema.
    clean: bool


def strip_reasoning(text: str) -> str:
    """The answer without `<think>` blocks."""
    return _THINK_OPEN.sub("", _THINK_BLOCK.sub("", text)).strip()


def _loads(text: str) -> Any:
    return json.loads(text, parse_float=Decimal)


def parse_answer(text: str) -> ParsedAnswer:
    """The JSON value in a model's answer; raises `AnswerNotJson` when there is none.

    Tries the whole answer first, then (after removing reasoning and code fences) the
    outermost `{...}`, then the outermost `[...]`.
    """
    try:
        return ParsedAnswer(_loads(text), clean=True)
    except ValueError:
        pass
    stripped = _CODE_FENCE.sub("", strip_reasoning(text)).strip()
    try:
        return ParsedAnswer(_loads(stripped), clean=False)
    except ValueError:
        pass
    for opening, closing in (("{", "}"), ("[", "]")):
        start, end = stripped.find(opening), stripped.rfind(closing)
        if start != -1 and end > start:
            try:
                return ParsedAnswer(_loads(stripped[start : end + 1]), clean=False)
            except ValueError:
                continue
    preview = " ".join(text.split())[:120]
    raise AnswerNotJson(f"the answer is not JSON: {preview!r}")


def to_json_data(value: Any) -> Any:
    """`value` with every `Decimal` written as a string (plain JSON data again)."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, list):
        return [to_json_data(item) for item in value]
    if isinstance(value, dict):
        return {key: to_json_data(item) for key, item in value.items()}
    return value
