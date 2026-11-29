"""GraphQL errors with the contract's codes (`extensions.code`, `extensions.details`).

`docs/api/schema.graphql` (header) and `docs/api/README.md` ("Error codes"): errors inside
a valid request carry `invalid_request`, `invalid_cursor`, `invalid_date_range` or
`internal_error`. Resolvers raise `request_error(...)`; `normalise_error` gives every
other error a code on its way out:

- an error without a path (syntax, validation, a variable that does not coerce, the depth
  and cost limits) is the client's: `invalid_request`;
- an error with a path and no code is an exception in a resolver: `internal_error`, with
  a generic message (the original is logged with a correlation id, never returned).

Authentication happens before GraphQL runs (HTTP 401 `not_authenticated`, `api/deps.py`).
"""

import uuid
from collections.abc import Mapping
from typing import Any, Final

from graphql import GraphQLError

from digital_mailroom.api.errors import ErrorCode
from digital_mailroom.log import get_logger

logger = get_logger(__name__)

GRAPHQL_ERROR_CODES: Final = frozenset(
    {
        ErrorCode.INVALID_REQUEST,
        ErrorCode.INVALID_CURSOR,
        ErrorCode.INVALID_DATE_RANGE,
        ErrorCode.INTERNAL_ERROR,
    }
)
INTERNAL_MESSAGE: Final = "Internal error."


def request_error(
    code: ErrorCode, message: str, details: Mapping[str, Any] | None = None
) -> GraphQLError:
    """An error the client caused, with `extensions.code` (and `details` when given)."""
    if code not in GRAPHQL_ERROR_CODES:
        raise ValueError(f"{code} is not a GraphQL error code")
    extensions: dict[str, Any] = {"code": code.value}
    if details:
        extensions["details"] = dict(details)
    return GraphQLError(message, extensions=extensions)


def field_error(code: ErrorCode, message: str, path: str, error_type: str) -> GraphQLError:
    """`request_error` with `details.errors = [{path, type}]` (REST's 422 shape)."""
    return request_error(code, message, {"errors": [{"path": path, "type": error_type}]})


def _has_code(error: GraphQLError) -> bool:
    if error.extensions and "code" in error.extensions:
        return True
    original = error.original_error
    return isinstance(original, GraphQLError) and bool(
        original.extensions and "code" in original.extensions
    )


def normalise_error(error: GraphQLError) -> GraphQLError:
    """`error` with a contract code; unexpected resolver errors are masked and logged."""
    if _has_code(error):
        original = error.original_error
        if isinstance(original, GraphQLError) and not (error.extensions or {}).get("code"):
            error.extensions = dict(original.extensions or {})
        return error
    if error.path is None:
        return GraphQLError(
            error.message,
            nodes=error.nodes,
            source=error.source,
            positions=error.positions,
            path=None,
            extensions={"code": ErrorCode.INVALID_REQUEST.value},
        )
    correlation_id = str(uuid.uuid4())
    original = error.original_error
    logger.error(
        "graphql_resolver_failed",
        correlation_id=correlation_id,
        path=".".join(str(part) for part in error.path),
        error=repr(original) if original is not None else error.message,
        exc_info=original,
    )
    return GraphQLError(
        INTERNAL_MESSAGE,
        nodes=error.nodes,
        source=error.source,
        positions=error.positions,
        path=error.path,
        extensions={"code": ErrorCode.INTERNAL_ERROR.value, "correlationId": correlation_id},
    )
