"""Shared Pydantic bases and converters for the API boundary.

The API speaks camelCase (`docs/api/README.md`, "Naming and data conventions"); the
database, the broker and the domain models stay snake_case. Every REST request and
response model derives from `CamelModel`, which reads and writes camelCase while the
Python attributes stay snake_case:

    class ActionResult(CamelModel):
        resumed_stage: Stage | None          # JSON: "resumedStage"

FastAPI serialises a `response_model` by alias, so returning such a model (or declaring
it as `response_model`) gives camelCase JSON. Request models refuse unknown members
(`extra="forbid"`, the contract's `additionalProperties: false`). Clients send the
camelCase names; the snake_case attribute names are accepted too (`populate_by_name`,
so server code can build instances by attribute name), but are not part of the contract.

Exceptions to camelCase, by contract: the OAuth2 token response (`access_token`, ...)
and `Finding.params`, whose keys are passed verbatim.
"""

import re
from typing import Final

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel as _pydantic_to_camel

_SNAKE_SEGMENT: Final = re.compile(r"^[a-z0-9]+(_[a-z0-9]+)*$")
_PATH_TOKEN: Final = re.compile(r"([^.\[\]]+)|(\[\d+\])|(\.)")


def to_camel(name: str) -> str:
    """`net_value` -> `netValue`; a name that is not snake_case is returned unchanged."""
    if not _SNAKE_SEGMENT.match(name) or "_" not in name:
        return name
    return _pydantic_to_camel(name)


def camel_path(path: str) -> str:
    """A stored field path in the API's spelling: `lines[0].net_value` -> `lines[0].netValue`.

    Used for `Finding.field`, `FieldStateEntry.path` and `Review.correctedFields`.
    """
    return "".join(
        to_camel(name) if name else (index or dot) for name, index, dot in _PATH_TOKEN.findall(path)
    )


def camel_keys(value: object) -> object:
    """Convert every dict key of JSON-like data to camelCase, recursively.

    For document data stored snake_case (`extracted`, `final`); do not use it on
    `Finding.params`, which the contract passes verbatim.
    """
    if isinstance(value, dict):
        return {
            to_camel(key) if isinstance(key, str) else key: camel_keys(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [camel_keys(item) for item in value]
    return value


class CamelModel(BaseModel):
    """Base of every REST body: camelCase in JSON, snake_case attributes in Python.

    `populate_by_name=True` lets server code build instances with the Python names
    (`ActionResult(resumed_stage=...)`).
    """

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        serialize_by_alias=True,
        extra="forbid",
        frozen=True,
    )
