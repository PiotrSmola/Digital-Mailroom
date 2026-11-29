"""Sessions and tokens: password checks, the JWT, and loading the user it names.

One JWT serves both clients (`docs/api/README.md`, "Authentication"):

- the panel gets it in the `dm_session` cookie from `POST /api/auth/login`
  (`HttpOnly`, `SameSite=Strict`, `Path=/`, 8 hours, `Secure` with `COOKIE_SECURE=true`);
- integrations get it from `POST /api/auth/token` and send `Authorization: Bearer ...`.

The token carries only the user id (`sub`), the issue and expiry times and a fixed
audience; the user is loaded from the database on every request (`load_user`), so a
deleted user or a changed role or department takes effect at once. Tokens are signed
with `JWT_SECRET` (HS256) and are stateless: signing out clears the cookie, an issued
token stays valid until it expires.
"""

import dataclasses
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import jwt
from fastapi import Response
from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.config import Settings
from digital_mailroom.db.models import User, UserRole

AUTH_COOKIE_NAME: Final = "dm_session"
TOKEN_LIFETIME: Final = timedelta(hours=8)
JWT_ALGORITHM: Final = "HS256"
# Tokens of this application only (a JWT for another service signed with the same secret
# by mistake is still refused).
JWT_AUDIENCE: Final = "digital-mailroom"
JWT_ISSUER: Final = "digital-mailroom"

_password_hash: Final = PasswordHash.recommended()  # argon2id, as the seed uses
# Verified when the e-mail is unknown, so an unknown e-mail takes as long as a wrong
# password (no user enumeration by timing).
_DUMMY_HASH: Final = _password_hash.hash("not-a-real-password-" + uuid.uuid4().hex)


@dataclasses.dataclass(frozen=True, slots=True)
class CurrentUser:
    """The signed-in user as the API needs it, loaded fresh for every request."""

    id: uuid.UUID
    email: str
    display_name: str
    role: UserRole
    department: str | None

    @property
    def is_admin(self) -> bool:
        return self.role is UserRole.ADMIN

    @classmethod
    def from_row(cls, user: User) -> "CurrentUser":
        return cls(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            role=user.role,
            department=user.department.value if user.department is not None else None,
        )


@dataclasses.dataclass(frozen=True, slots=True)
class TokenClaims:
    user_id: uuid.UUID
    issued_at: datetime
    expires_at: datetime


# ------------------------------------------------------------------------ passwords


def normalise_email(email: str) -> str:
    """The form e-mails are stored, looked up and rate-limited in."""
    return email.strip().lower()


def hash_password(password: str) -> str:
    return _password_hash.hash(password)


async def authenticate(session: AsyncSession, email: str, password: str) -> User | None:
    """The user with this e-mail and password, or None (same cost either way).

    E-mails are compared case-insensitively and without surrounding spaces. A hash in an
    outdated format is upgraded in place (the caller commits).
    """
    user = await session.scalar(select(User).where(User.email == normalise_email(email)))
    if user is None:
        _password_hash.verify(password, _DUMMY_HASH)
        return None
    valid, new_hash = _password_hash.verify_and_update(password, user.password_hash)
    if not valid:
        return None
    if new_hash is not None:
        user.password_hash = new_hash
    return user


# --------------------------------------------------------------------------- tokens


def issue_token(user_id: uuid.UUID, settings: Settings, *, now: datetime | None = None) -> str:
    """A signed JWT for `user_id`, valid for `TOKEN_LIFETIME` from `now`."""
    issued_at = now or datetime.now(UTC)
    claims: dict[str, Any] = {
        "sub": str(user_id),
        "iat": issued_at,
        "exp": issued_at + TOKEN_LIFETIME,
        "aud": JWT_AUDIENCE,
        "iss": JWT_ISSUER,
    }
    return jwt.encode(claims, settings.jwt_secret.get_secret_value(), algorithm=JWT_ALGORITHM)


def decode_token(token: str, settings: Settings) -> TokenClaims | None:
    """The claims of a valid, unexpired token of this application; None otherwise.

    No database access: the WebSocket uses `expires_at` to schedule its 4401 close.
    """
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[JWT_ALGORITHM],
            audience=JWT_AUDIENCE,
            issuer=JWT_ISSUER,
            options={"require": ["sub", "iat", "exp", "aud", "iss"]},
        )
        user_id = uuid.UUID(str(claims["sub"]))
        return TokenClaims(
            user_id=user_id,
            issued_at=datetime.fromtimestamp(int(claims["iat"]), UTC),
            expires_at=datetime.fromtimestamp(int(claims["exp"]), UTC),
        )
    except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError):
        return None


async def load_user(session: AsyncSession, user_id: uuid.UUID) -> CurrentUser | None:
    """The user with this id (one primary-key lookup), or None when it no longer exists."""
    user = await session.get(User, user_id, populate_existing=True)
    return CurrentUser.from_row(user) if user is not None else None


async def user_from_token(
    session: AsyncSession, token: str, settings: Settings
) -> CurrentUser | None:
    """The user a token names: None for a bad or expired token or a deleted user."""
    claims = decode_token(token, settings)
    if claims is None:
        return None
    return await load_user(session, claims.user_id)


# --------------------------------------------------------------------------- cookie


def set_session_cookie(response: Response, token: str, settings: Settings) -> None:
    response.set_cookie(
        AUTH_COOKIE_NAME,
        token,
        max_age=int(TOKEN_LIFETIME.total_seconds()),
        path="/",
        secure=settings.cookie_secure,
        httponly=True,
        samesite="strict",
    )


def clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        AUTH_COOKIE_NAME,
        path="/",
        secure=settings.cookie_secure,
        httponly=True,
        samesite="strict",
    )
