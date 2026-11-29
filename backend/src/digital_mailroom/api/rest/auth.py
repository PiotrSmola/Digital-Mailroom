"""`/api/auth/...`: sign-in and sign-out for the panel, tokens for integrations.

- `POST /api/auth/login {email, password}`: sets the `dm_session` cookie, returns `User`.
- `POST /api/auth/token` (OAuth2 password grant, form-encoded): returns the same JWT as
  `{access_token, token_type, expires_in}`; no cookie.
- `POST /api/auth/logout`: clears the cookie; always 204.
- `GET /api/auth/me`: the signed-in user, or `401 not_authenticated`.

Wrong e-mail and wrong password give the same `401 invalid_credentials`; too many
failures give `429 too_many_requests` (`api/ratelimit.py`). The `Origin` check of every
POST runs before these routes (`api/origin.py`).
"""

from datetime import UTC, datetime
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Form, Request, Response, status
from pydantic import BaseModel, Field

from digital_mailroom.api.auth import (
    TOKEN_LIFETIME,
    CurrentUser,
    authenticate,
    clear_session_cookie,
    issue_token,
    set_session_cookie,
)
from digital_mailroom.api.deps import CurrentUserDep, SessionDep, SettingsDep
from digital_mailroom.api.errors import ApiError, ErrorCode
from digital_mailroom.api.ratelimit import clear_failures, record_failure, retry_after
from digital_mailroom.api.schemas import CamelModel
from digital_mailroom.db.models import Department, UserRole
from digital_mailroom.log import get_logger

logger = get_logger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

EMAIL_MAX_LENGTH: Final = 320
PASSWORD_MAX_LENGTH: Final = 256
# Stands in for the client address when the server does not know it (never in Compose).
UNKNOWN_ADDRESS: Final = "unknown"


# ------------------------------------------------------------------------- schemas


class UserOut(CamelModel):
    """`User` of the contract."""

    id: str
    email: str
    display_name: str
    role: UserRole
    department: Department | None

    @classmethod
    def of(cls, user: CurrentUser) -> "UserOut":
        return cls(
            id=str(user.id),
            email=user.email,
            display_name=user.display_name,
            role=user.role,
            department=Department(user.department) if user.department else None,
        )


class LoginRequest(CamelModel):
    email: Annotated[str, Field(max_length=EMAIL_MAX_LENGTH)]
    password: Annotated[str, Field(min_length=1, max_length=PASSWORD_MAX_LENGTH)]


class TokenResponse(BaseModel):
    """OAuth2 token response: snake_case by RFC 6749, the contract's one exception."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 (the OAuth2 token type)
    expires_in: int


_ERROR_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    status.HTTP_401_UNAUTHORIZED: {"description": "`invalid_credentials`."},
    status.HTTP_429_TOO_MANY_REQUESTS: {
        "description": "`too_many_requests`; `details.retryAfter` and `Retry-After` (s)."
    },
}


# ------------------------------------------------------------------------- helpers


def _client_address(request: Request) -> str:
    return request.client.host if request.client else UNKNOWN_ADDRESS


async def _sign_in(request: Request, session: SessionDep, email: str, password: str) -> CurrentUser:
    """Check the rate limit and the credentials; the user, or an ApiError (401/429)."""
    now = datetime.now(UTC)
    address = _client_address(request)
    wait = await retry_after(session, email=email, address=address, now=now)
    if wait:
        await session.rollback()
        logger.info("login_rate_limited", address=address, retry_after=wait)
        raise ApiError(
            status.HTTP_429_TOO_MANY_REQUESTS,
            ErrorCode.TOO_MANY_REQUESTS,
            headers={"Retry-After": str(wait)},
            retry_after=wait,
        )
    user = await authenticate(session, email, password)
    if user is None:
        await record_failure(session, email=email, address=address, now=now)
        await session.commit()
        logger.info("login_failed", address=address)
        raise ApiError(status.HTTP_401_UNAUTHORIZED, ErrorCode.INVALID_CREDENTIALS)
    current = CurrentUser.from_row(user)
    await clear_failures(session, email=email)
    await session.commit()  # also stores an upgraded password hash
    logger.info("login_succeeded", user_id=str(current.id))
    return current


# -------------------------------------------------------------------------- routes


@router.post(
    "/login", response_model=UserOut, summary="Sign in (panel)", responses=_ERROR_RESPONSES
)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
) -> UserOut:
    """Check the credentials and set the `dm_session` cookie; returns the user."""
    user = await _sign_in(request, session, body.email, body.password)
    set_session_cookie(response, issue_token(user.id, settings), settings)
    return UserOut.of(user)


@router.post(
    "/token",
    response_model=TokenResponse,
    summary="Get a bearer token (integrations, /docs Authorize)",
    responses=_ERROR_RESPONSES,
)
async def issue_bearer_token(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    username: Annotated[str, Form(max_length=EMAIL_MAX_LENGTH)],
    password: Annotated[str, Form(min_length=1, max_length=PASSWORD_MAX_LENGTH)],
    grant_type: Annotated[Literal["password"] | None, Form()] = None,
) -> TokenResponse:
    """OAuth2 password grant: the same JWT as the cookie, for `Authorization: Bearer`."""
    user = await _sign_in(request, session, username, password)
    return TokenResponse(
        access_token=issue_token(user.id, settings),
        expires_in=int(TOKEN_LIFETIME.total_seconds()),
    )


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Sign out (panel)",
)
async def logout(settings: SettingsDep) -> Response:
    """Clear the session cookie. Always 204, with or without a valid session."""
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    clear_session_cookie(response, settings)
    return response


@router.get(
    "/me",
    response_model=UserOut,
    summary="The signed-in user",
    responses={status.HTTP_401_UNAUTHORIZED: {"description": "`not_authenticated`."}},
)
async def me(user: CurrentUserDep) -> UserOut:
    """The panel calls it on start to choose between the login screen and the app."""
    return UserOut.of(user)
