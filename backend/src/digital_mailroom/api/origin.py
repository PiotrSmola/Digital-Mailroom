"""Cross-site protection: the `Origin` allow-list for POST requests and the WebSocket.

`docs/api/README.md`, "Authentication" (cross-site protection) and `events.md`
("Connection"):

- A POST whose `Origin` is not in `ALLOWED_ORIGINS` is refused with
  `403 origin_not_allowed`; so is a cookie-authenticated POST without `Origin` (browsers
  always send it on POST). A request with an `Authorization` header and no `Origin`
  (an integration client) passes: it cannot ride on a browser's cookie.
- The WebSocket handshake needs an `Origin` from the list (missing or foreign: HTTP 403
  before accepting). Bearer tokens are not accepted there, so no exception applies.

Origins are compared exactly (scheme, host and port), after normalising both sides
(lower case, default ports dropped, no trailing slash), so `http://Panel.lan:80` equals
`http://panel.lan`. The hosts of `ALLOWED_ORIGINS` are accepted as Host headers too
(`Settings.allowed_hosts`), so the two allow-lists cannot contradict each other.
"""

from collections.abc import Iterable
from typing import Final

from starlette.requests import cookie_parser
from starlette.types import ASGIApp, Receive, Scope, Send

from digital_mailroom.api.auth import AUTH_COOKIE_NAME
from digital_mailroom.api.errors import ErrorCode, error_response
from digital_mailroom.config import Settings, normalise_origin

# Requests that change state and therefore need the check.
CHECKED_METHODS: Final = frozenset({"POST", "PUT", "PATCH", "DELETE"})

__all__ = ["CHECKED_METHODS", "OriginCheckMiddleware", "normalise_origin", "origin_allowed"]


def _normalised(origin: str) -> str | None:
    try:
        return normalise_origin(origin)
    except ValueError:
        return None


def origin_allowed(origin: str | None, settings: Settings) -> bool:
    """Whether `origin` (an `Origin` header value) is one of `ALLOWED_ORIGINS`."""
    if not origin or origin == "null":
        return False
    normalised = _normalised(origin)
    return normalised is not None and normalised in settings.allowed_origins


def _header(headers: Iterable[tuple[bytes, bytes]], name: bytes) -> str | None:
    for key, value in headers:
        if key == name:
            return value.decode("latin-1")
    return None


class OriginCheckMiddleware:
    """Refuse cross-site state-changing HTTP requests (`403 origin_not_allowed`).

    Pure ASGI (not `BaseHTTPMiddleware`), so streaming upload bodies pass untouched.
    WebSocket scopes are left to the `/ws` handler, which calls `origin_allowed` itself.
    """

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self._app = app
        self._settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in CHECKED_METHODS:
            await self._app(scope, receive, send)
            return
        headers = scope["headers"]
        origin = _header(headers, b"origin")
        if origin is None:
            # No Origin: only a request without a browser session may pass. A request
            # with an Authorization header is an integration client (the bearer token
            # wins over a cookie, `api/deps.py`); one with neither is anonymous (login,
            # token) or gets its 401 from the route.
            allowed = _has_bearer(headers) or not _has_session_cookie(headers)
        else:
            allowed = origin_allowed(origin, self._settings)
        if allowed:
            await self._app(scope, receive, send)
            return
        response = error_response(403, ErrorCode.ORIGIN_NOT_ALLOWED)
        await response(scope, receive, send)


def _has_session_cookie(headers: Iterable[tuple[bytes, bytes]]) -> bool:
    cookie = _header(headers, b"cookie")
    return cookie is not None and AUTH_COOKIE_NAME in cookie_parser(cookie)


def _has_bearer(headers: Iterable[tuple[bytes, bytes]]) -> bool:
    """`Authorization: Bearer <token>`: what `api/deps.py` authenticates before a cookie."""
    scheme, _, token = (_header(headers, b"authorization") or "").partition(" ")
    return scheme.lower() == "bearer" and bool(token.strip())
