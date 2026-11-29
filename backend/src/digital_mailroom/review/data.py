"""Document data a person sends (`POST /approve`, `POST /validate`) and what it changed.

The API takes the invoice in camelCase (`InvoiceInput` in `docs/api/openapi.yaml`, the
camelCase `Invoice`); the backend model and the stored JSON are snake_case. The data is
validated with the same model as extraction (`domain.types.invoice.Invoice`), so the
approved data is a valid `Invoice` by construction.
"""

from collections.abc import Iterator, Mapping
from typing import Any, Final

import pydantic
from pydantic.alias_generators import to_camel

from digital_mailroom.domain.types.invoice import Invoice, InvoiceLine, Party, Payment, RateTotal
from digital_mailroom.review.errors import InvalidDocumentData

_MODELS: Final = (Invoice, Party, InvoiceLine, RateTotal, Payment)
# Every field name of the invoice models: camelCase (the API) -> snake_case (the model).
_SNAKE_FOR_CAMEL: Final[Mapping[str, str]] = {
    to_camel(name): name for model in _MODELS for name in model.model_fields
}
# Snake_case names that have another spelling at the API: refused there (the contract's
# `additionalProperties: false`), so `net_value` is not silently accepted next to `netValue`.
_SNAKE_ONLY: Final = frozenset(snake for camel, snake in _SNAKE_FOR_CAMEL.items() if camel != snake)


def _to_model_keys(
    value: Any, location: tuple[int | str, ...], errors: list[dict[str, Any]]
) -> Any:
    if isinstance(value, Mapping):
        converted: dict[Any, Any] = {}
        for key, item in value.items():
            if isinstance(key, str) and key in _SNAKE_ONLY:
                errors.append({"loc": (*location, key), "type": "extra_forbidden"})
                continue
            name = _SNAKE_FOR_CAMEL.get(key, key) if isinstance(key, str) else key
            converted[name] = _to_model_keys(item, (*location, name), errors)
        return converted
    if isinstance(value, list):
        return [
            _to_model_keys(item, (*location, index), errors) for index, item in enumerate(value)
        ]
    return value


def parse_invoice_input(data: Mapping[str, Any]) -> Invoice:
    """The `Invoice` a person sent (camelCase keys); `InvalidDocumentData` if refused.

    Error locations are relative to `data`, with the model's snake_case names (the API
    layer converts them to camelCase paths).
    """
    errors: list[dict[str, Any]] = []
    converted = _to_model_keys(data, (), errors)
    if errors:
        raise InvalidDocumentData(errors)
    try:
        return Invoice.model_validate(converted)
    except pydantic.ValidationError as error:
        raise InvalidDocumentData(
            [
                {"loc": tuple(entry["loc"]), "type": entry["type"]}
                for entry in error.errors(include_url=False, include_input=False)
            ]
        ) from None


def leaf_values(value: Any, prefix: str = "") -> Iterator[tuple[str, Any]]:
    """`(path, value)` of every non-null leaf of JSON data, paths like `lines[0].name`."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield from leaf_values(item, f"{prefix}.{key}" if prefix else str(key))
    elif isinstance(value, list | tuple):
        for index, item in enumerate(value):
            yield from leaf_values(item, f"{prefix}[{index}]")
    elif value is not None:
        yield prefix, value


def corrected_fields(
    extracted: Mapping[str, Any] | None, final: Mapping[str, Any] | None
) -> list[str]:
    """Leaf paths (snake_case, as stored) whose value in `final` differs from `extracted`.

    A leaf present on one side only counts as changed (a value typed in, or cleared).
    In the order of `final`, then the leaves only `extracted` had. Empty when `final` is
    None (nothing approved with data). GraphQL `Review.correctedFields` is this list in
    camelCase (`api.schemas.camel_path`).
    """
    if final is None:
        return []
    before = dict(leaf_values(extracted or {}))
    after = dict(leaf_values(final))
    changed = [path for path, value in after.items() if before.get(path) != value]
    changed += [path for path in before if path not in after]
    return changed
