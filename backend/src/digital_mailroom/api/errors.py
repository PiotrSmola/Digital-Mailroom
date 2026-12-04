"""Error codes and the `{code, details?}` error body of the REST API.

Every error the API returns has the contract's shape (`docs/api/openapi.yaml`, `Error`):

    {"code": "<ErrorCode>", "details": {...}}     # `details` only when there are any

with camelCase keys in `details`. The one exception is `duplicate_document`, which also
carries the existing document's `id` at the top level (as implemented in stage 2).

- Raise `ApiError(status, code, **details)` anywhere below a route (handlers,
  dependencies); `install_error_handlers` renders it.
- FastAPI's own errors are rendered the same way: an unknown route is `404 not_found`, a
  known route with the wrong method `405 method_not_allowed`, a request that does not
  match its schema `422 invalid_request` with `details.errors[] = {path, type}`, and any
  unexpected exception `500 internal_error` (logged with a correlation id that the
  response does not reveal beyond the `X-Correlation-Id` header).

`ErrorCode` is the single registry of REST error codes; a test asserts that it equals the
`ErrorCode` enum of `openapi.yaml`, so a new code cannot ship without the contract (and
the panel's translations).
"""

import uuid
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any, Final

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from digital_mailroom.api.schemas import to_camel
from digital_mailroom.log import get_logger

logger = get_logger(__name__)

CORRELATION_HEADER: Final = "X-Correlation-Id"


class ErrorCode(StrEnum):
    """Every REST error code (`ErrorCode` in `docs/api/openapi.yaml`), in contract order."""

    # any endpoint
    NOT_AUTHENTICATED = "not_authenticated"
    INVALID_CREDENTIALS = "invalid_credentials"
    TOO_MANY_REQUESTS = "too_many_requests"
    FORBIDDEN = "forbidden"
    ORIGIN_NOT_ALLOWED = "origin_not_allowed"
    NOT_FOUND = "not_found"
    METHOD_NOT_ALLOWED = "method_not_allowed"
    INVALID_REQUEST = "invalid_request"
    INTERNAL_ERROR = "internal_error"
    # upload
    MISSING_FILE = "missing_file"
    EMPTY_FILE = "empty_file"
    INVALID_UPLOAD = "invalid_upload"
    FILE_TOO_LARGE = "file_too_large"
    UNSUPPORTED_FILE_TYPE = "unsupported_file_type"
    DUPLICATE_DOCUMENT = "duplicate_document"
    # documents
    DOCUMENT_NOT_FOUND = "document_not_found"
    PAGE_NOT_FOUND = "page_not_found"
    DOCUMENT_VERSION_CONFLICT = "document_version_conflict"
    DOCUMENT_NOT_REVIEWABLE = "document_not_reviewable"
    DOCUMENT_NOT_REJECTABLE = "document_not_rejectable"
    DOCUMENT_NOT_RETRYABLE = "document_not_retryable"
    DOCUMENT_NOT_STUCK = "document_not_stuck"
    DOCUMENT_NOT_RECLASSIFIABLE = "document_not_reclassifiable"
    DOCUMENT_TYPE_REQUIRED = "document_type_required"
    INVALID_DOCUMENT_DATA = "invalid_document_data"
    DOCUMENT_DATA_REQUIRED = "document_data_required"
    DOCUMENT_DATA_NOT_SUPPORTED = "document_data_not_supported"
    NOTE_REQUIRED = "note_required"
    INVALID_REVIEW_ASSIGNEE = "invalid_review_assignee"
    ASSIGNMENT_VERSION_CONFLICT = "assignment_version_conflict"
    REVIEW_ASSIGNED_ELSEWHERE = "review_assigned_elsewhere"
    # lists, stats and exports
    INVALID_CURSOR = "invalid_cursor"
    INVALID_DATE_RANGE = "invalid_date_range"


class ApiError(Exception):
    """An error answer: `ApiError(404, ErrorCode.DOCUMENT_NOT_FOUND)`.

    `details` become the body's `details` object; their keys are converted to camelCase
    (`retry_after=60` -> `{"retryAfter": 60}`), values are passed through
    `jsonable`-style as they are (enums by value). `headers` are added to the response
    (e.g. `Retry-After`); `extra` adds top-level members (only `duplicate_document`
    uses it, for `id`).
    """

    def __init__(
        self,
        status: int,
        code: ErrorCode | str,
        /,
        *,
        headers: Mapping[str, str] | None = None,
        extra: Mapping[str, Any] | None = None,
        **details: Any,
    ) -> None:
        # `status` and `code` are positional-only, so `status=` is free for the details
        # (`document_version_conflict` reports the document's `status`).
        super().__init__(str(code))
        self.status = status
        self.code = ErrorCode(code)
        self.details = details
        self.headers = dict(headers or {})
        self.extra = dict(extra or {})

    def body(self) -> dict[str, Any]:
        return error_body(self.code, self.details, extra=self.extra)


def _plain(value: Any) -> Any:
    """Make a details value JSON-ready: enums by value, UUIDs as strings, recursively."""
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    return value


def error_body(
    code: ErrorCode | str,
    details: Mapping[str, Any] | None = None,
    *,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The contract's error body: `{"code", "details"?}` (+ `extra` top-level members)."""
    body: dict[str, Any] = {"code": ErrorCode(code).value}
    if details:
        body["details"] = {to_camel(key): _plain(value) for key, value in details.items()}
    if extra:
        body.update({key: _plain(value) for key, value in extra.items()})
    return body


def error_response(
    status_code: int,
    code: ErrorCode | str,
    details: Mapping[str, Any] | None = None,
    *,
    headers: Mapping[str, str] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> JSONResponse:
    """A JSONResponse with the contract's error body (for code that returns, not raises)."""
    return JSONResponse(
        status_code=status_code,
        content=error_body(code, details, extra=extra),
        headers=dict(headers) if headers else None,
    )


# ------------------------------------------------------------------ field errors


def field_path(location: Sequence[int | str], *, camel: bool = True) -> str:
    """`("body", "data", "lines", 0, "net_value")` -> `data.lines[0].netValue`.

    The leading `body`/`query`/`path`/`header`/`cookie` part of a FastAPI location is
    dropped; names are converted to camelCase (the API's spelling) unless `camel` is
    False, indexes become `[i]`. Pydantic's internal tags (union members, function
    names) are skipped.
    """
    parts = list(location)
    if parts and parts[0] in {"body", "query", "path", "header", "cookie"}:
        parts = parts[1:]
    path = ""
    for part in parts:
        if isinstance(part, int):
            path += f"[{part}]"
        elif _is_internal_tag(part):
            continue
        else:
            path += ("." if path else "") + (to_camel(part) if camel else part)
    return path


def _is_internal_tag(part: str) -> bool:
    # Pydantic adds the validator or union member to a location, e.g.
    # `function-after[_check(), str]`, `tagged-union[...]`, `literal['a']`.
    return "[" in part or "(" in part


def field_errors(
    errors: Sequence[Mapping[str, Any]], *, camel: bool = True
) -> list[dict[str, str]]:
    """Pydantic/FastAPI error dicts -> the contract's `[{path, type}]` (no input echoed).

    `camel=True` (default) converts snake_case names, for errors of models validated
    with their Python names (the invoice model behind `invalid_document_data`).
    """
    result: list[dict[str, str]] = []
    for error in errors:
        path = field_path(error.get("loc", ()), camel=camel)
        entry = {"path": path, "type": str(error.get("type", ""))}
        if entry not in result:
            result.append(entry)
    return result


# ---------------------------------------------------------------------- handlers


async def _api_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)  # noqa: S101 (registered for ApiError only)
    return JSONResponse(status_code=exc.status, content=exc.body(), headers=exc.headers or None)


_CODE_FOR_HTTP_STATUS: Final[Mapping[int, ErrorCode]] = {
    status.HTTP_401_UNAUTHORIZED: ErrorCode.NOT_AUTHENTICATED,
    status.HTTP_403_FORBIDDEN: ErrorCode.FORBIDDEN,
    status.HTTP_404_NOT_FOUND: ErrorCode.NOT_FOUND,
    status.HTTP_405_METHOD_NOT_ALLOWED: ErrorCode.METHOD_NOT_ALLOWED,
    status.HTTP_422_UNPROCESSABLE_CONTENT: ErrorCode.INVALID_REQUEST,
    status.HTTP_429_TOO_MANY_REQUESTS: ErrorCode.TOO_MANY_REQUESTS,
}


async def _http_exception(_: Request, exc: Exception) -> JSONResponse:
    """Starlette's 404 (no route), 405 (wrong method) and any other HTTPException."""
    assert isinstance(exc, StarletteHTTPException)  # noqa: S101
    code = _CODE_FOR_HTTP_STATUS.get(exc.status_code)
    if code is None:
        code = (
            ErrorCode.INTERNAL_ERROR
            if exc.status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR
            else ErrorCode.INVALID_REQUEST
        )
    return error_response(exc.status_code, code, headers=exc.headers)


async def _validation_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)  # noqa: S101
    # FastAPI reports request locations by their wire names: the camelCase aliases of
    # `CamelModel` bodies, query names, and the OAuth2 form's `grant_type`. Keep them.
    return error_response(
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        ErrorCode.INVALID_REQUEST,
        {"errors": field_errors(exc.errors(), camel=False)},
    )


async def _unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    correlation_id = str(uuid.uuid4())
    logger.error(
        "unhandled_exception",
        correlation_id=correlation_id,
        method=request.method,
        path=request.url.path,
        error=repr(exc),
        exc_info=exc,
    )
    return error_response(
        status.HTTP_500_INTERNAL_SERVER_ERROR,
        ErrorCode.INTERNAL_ERROR,
        headers={CORRELATION_HEADER: correlation_id},
    )


def install_error_handlers(app: FastAPI) -> None:
    """Render every error of `app` with the contract's `{code, details?}` body."""
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(StarletteHTTPException, _http_exception)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(Exception, _unexpected_error)
