"""FastAPI dependencies shared by every router: settings, database session, the user.

    @router.post("/{id}/approve")
    async def approve(user: CurrentUserDep, session: SessionDep, ...) -> ...:

- `current_user`: the user of the `dm_session` cookie or of an `Authorization: Bearer`
  token, loaded from the database on every request; `401 not_authenticated` otherwise
  (no credentials, a bad or expired token, a deleted user). When both are sent, the
  bearer token wins (an integration client never relies on a browser cookie).
- `require_admin`: the same, plus `403 forbidden` for a reviewer.
- `db_session`: one `AsyncSession` per request (no transaction opened; commit
  explicitly). FastAPI caches it per request, so `current_user` and the route share it
  (one connection); `current_user` ends its own read transaction, so the route starts
  with no transaction in progress.

The Origin check for state-changing requests is not a dependency: it runs for every POST
as middleware (`api/origin.py`), before any route.
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request, status
from fastapi.security import APIKeyCookie, OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom.api.auth import AUTH_COOKIE_NAME, CurrentUser, user_from_token
from digital_mailroom.api.errors import ApiError, ErrorCode
from digital_mailroom.config import Settings
from digital_mailroom.db.session import create_session_factory

__all__ = [
    "AdminDep",
    "CurrentUser",
    "CurrentUserDep",
    "SessionDep",
    "SettingsDep",
    "bearer_token",
    "current_user",
    "db_session",
    "get_app_settings",
    "require_admin",
    "session_factory",
]


def get_app_settings(request: Request) -> Settings:
    """The settings the application was created with (`app.state.settings`)."""
    settings: Settings = request.app.state.settings
    return settings


def session_factory(request: Request) -> async_sessionmaker[AsyncSession]:
    """The application's session factory (built once in the lifespan)."""
    factory: async_sessionmaker[AsyncSession] | None = getattr(
        request.app.state, "session_factory", None
    )
    if factory is None:
        factory = create_session_factory(request.app.state.engine)
        request.app.state.session_factory = factory
    return factory


async def db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request, closed (and rolled back if left open) afterwards."""
    async with session_factory(request)() as session:
        yield session


SettingsDep = Annotated[Settings, Depends(get_app_settings)]
SessionDep = Annotated[AsyncSession, Depends(db_session)]


def bearer_token(request: Request) -> str | None:
    """The token of an `Authorization: Bearer <token>` header, if there is one."""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer":
        return None
    return token.strip() or None


def _not_authenticated() -> ApiError:
    return ApiError(status.HTTP_401_UNAUTHORIZED, ErrorCode.NOT_AUTHENTICATED)


# Declared for the OpenAPI document only (the "Authorize" button of /docs uses the token
# endpoint); the values are read by `current_user` itself.
_bearer_scheme = OAuth2PasswordBearer(
    tokenUrl="/api/auth/token", scheme_name="bearerAuth", auto_error=False
)
_cookie_scheme = APIKeyCookie(name=AUTH_COOKIE_NAME, scheme_name="cookieAuth", auto_error=False)


async def current_user(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    _bearer: Annotated[str | None, Depends(_bearer_scheme)],
    _cookie: Annotated[str | None, Depends(_cookie_scheme)],
) -> CurrentUser:
    """The signed-in user (cookie or bearer); `401 not_authenticated` otherwise."""
    token = bearer_token(request) or request.cookies.get(AUTH_COOKIE_NAME)
    if not token:
        raise _not_authenticated()
    began = not session.in_transaction()
    user = await user_from_token(session, token, settings)
    if began:
        # End the read transaction of the lookup, so the route gets the session as it
        # would without authentication: no transaction in progress (`intake.ingest`
        # requires that), nothing expired (`expire_on_commit=False`).
        await session.commit()
    if user is None:
        raise _not_authenticated()
    # Let middleware and logs know who acted (never the token).
    request.state.user_id = user.id
    return user


CurrentUserDep = Annotated[CurrentUser, Depends(current_user)]


async def require_admin(user: CurrentUserDep) -> CurrentUser:
    """The signed-in user if an admin; `403 forbidden` for a reviewer."""
    if not user.is_admin:
        raise ApiError(status.HTTP_403_FORBIDDEN, ErrorCode.FORBIDDEN)
    return user


AdminDep = Annotated[CurrentUser, Depends(require_admin)]
