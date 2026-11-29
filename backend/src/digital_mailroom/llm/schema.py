"""JSON Schemas sent as `response_format: json_schema` (constrained decoding).

LM Studio and Ollama turn the schema into a grammar (llama.cpp) or a state machine
(MLX/outlines) that every generated token must follow. `response_schema(model)` adapts a
Pydantic model's schema to that use; the Pydantic model itself still validates the
answer, so nothing it checks is lost:

- `$ref`s are inlined (the models are not recursive), so engines without `$ref` support
  get the same schema;
- every property is required and `additionalProperties` is false: the model writes an
  explicit `null` for what a document does not state, the grammar has one fixed key
  order (smaller and faster than optional keys in any order), and OpenAI's `strict`
  mode rules are met;
- `minLength`/`maxLength` are dropped from strings that have a `pattern`: llama.cpp
  ignores them there anyway, and an engine that honours them expands `maxLength: 512`
  into hundreds of grammar states, which slows sampling (Pydantic checks the length);
- `title` and `default` are dropped (noise for the model; defaults mean nothing once
  every key is required).

Descriptions and enum docstrings stay: they are the field instructions the model reads.
"""

import copy
from collections.abc import Mapping
from typing import Any, Final

from pydantic import BaseModel

from digital_mailroom.domain.document import DocType

# Keywords whose value is one schema / a list of schemas / a name -> schema mapping.
_SUBSCHEMA_KEYS: Final = ("items", "additionalProperties", "not")
_SUBSCHEMA_LIST_KEYS: Final = ("anyOf", "oneOf", "allOf", "prefixItems")
_DROPPED_KEYS: Final = ("title", "default")
_REF_PREFIX: Final = "#/$defs/"


def _inline(node: Any, defs: Mapping[str, Any], seen: tuple[str, ...] = ()) -> Any:
    if isinstance(node, list):
        return [_inline(item, defs, seen) for item in node]
    if not isinstance(node, dict):
        return node
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith(_REF_PREFIX):
        name = ref.removeprefix(_REF_PREFIX)
        if name in seen:
            raise ValueError(f"recursive schema at {name!r}; cannot inline")
        target = dict(_inline(defs[name], defs, (*seen, name)))
        # Keywords next to the `$ref` (a description) win over the definition's.
        siblings = {key: value for key, value in node.items() if key != "$ref"}
        target.update(_inline(siblings, defs, seen))
        return target
    return {key: _inline(value, defs, seen) for key, value in node.items() if key != "$defs"}


def _tighten(node: Any) -> Any:
    if isinstance(node, list):
        return [_tighten(item) for item in node]
    if not isinstance(node, dict):
        return node
    result: dict[str, Any] = {}
    for key, value in node.items():
        if key in _DROPPED_KEYS:
            continue
        if key == "properties" and isinstance(value, dict):
            result[key] = {name: _tighten(schema) for name, schema in value.items()}
        elif key in _SUBSCHEMA_KEYS or key in _SUBSCHEMA_LIST_KEYS:
            result[key] = _tighten(value)
        else:
            result[key] = value
    if isinstance(result.get("properties"), dict):
        result["required"] = list(result["properties"])
        result["additionalProperties"] = False
    if "pattern" in result:
        result.pop("minLength", None)
        result.pop("maxLength", None)
    return result


def response_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The schema of `model` prepared for constrained decoding (see the module doc)."""
    schema = copy.deepcopy(model.model_json_schema())
    defs = schema.pop("$defs", {})
    tightened: dict[str, Any] = _tighten(_inline(schema, defs))
    return tightened


CLASSIFICATION_KEY: Final = "doc_type"


def classification_schema() -> dict[str, Any]:
    """`{"doc_type": <one of the DocType values>}` and nothing else."""
    return {
        "type": "object",
        "properties": {
            CLASSIFICATION_KEY: {
                "type": "string",
                "enum": [doc_type.value for doc_type in DocType],
            }
        },
        "required": [CLASSIFICATION_KEY],
        "additionalProperties": False,
    }
