"""Sign-in rate limit: failed attempts per e-mail and per client address.

`docs/api/README.md`, "Authentication": after 5 failed attempts for one e-mail, or 20
from one client address, within 15 minutes, `POST /api/auth/login` and
`POST /api/auth/token` answer `429 too_many_requests` (with `Retry-After` and
`details.retryAfter`, seconds) until the window has passed. A successful sign-in clears
the count of that e-mail. Both endpoints share the counters.

The failures live in PostgreSQL (`login_failures`), so every API instance sees the same
counts and a restart forgets nothing. Refused (429) attempts are not recorded: the
window is measured from the failures themselves, so it ends 15 minutes after the
attempt that hit the limit, whatever a client does in the meantime. Concurrent attempts
may each pass the check before either records its failure; the limit is therefore
approximate by the number of parallel requests, which does not matter against guessing.
"""

import dataclasses
import math
from datetime import datetime, timedelta
from typing import Final

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from digital_mailroom.api.auth import normalise_email
from digital_mailroom.db.models import LoginFailure

MAX_FAILURES_PER_EMAIL: Final = 5
MAX_FAILURES_PER_ADDRESS: Final = 20
WINDOW: Final = timedelta(minutes=15)


@dataclasses.dataclass(frozen=True, slots=True)
class LoginLimits:
    per_email: int = MAX_FAILURES_PER_EMAIL
    per_address: int = MAX_FAILURES_PER_ADDRESS
    window: timedelta = WINDOW


DEFAULT_LIMITS: Final = LoginLimits()


async def _recent(
    session: AsyncSession,
    column: InstrumentedAttribute[str],
    value: str,
    since: datetime,
) -> list[datetime]:
    rows = await session.scalars(
        select(LoginFailure.attempted_at)
        .where(column == value, LoginFailure.attempted_at > since)
        .order_by(LoginFailure.attempted_at)
    )
    return list(rows)


def _wait(times: list[datetime], limit: int, now: datetime, window: timedelta) -> int:
    """Seconds until fewer than `limit` of `times` are inside the window (0: not limited)."""
    if len(times) < limit:
        return 0
    # The attempt that must leave the window before the count drops below the limit.
    leaves_at = times[len(times) - limit] + window
    return max(1, math.ceil((leaves_at - now).total_seconds()))


async def retry_after(
    session: AsyncSession,
    *,
    email: str,
    address: str,
    now: datetime,
    limits: LoginLimits = DEFAULT_LIMITS,
) -> int:
    """Seconds the caller must wait before the next attempt; 0 when it may try now."""
    since = now - limits.window
    by_email = await _recent(session, LoginFailure.email, normalise_email(email), since)
    by_address = await _recent(session, LoginFailure.address, address, since)
    return max(
        _wait(by_email, limits.per_email, now, limits.window),
        _wait(by_address, limits.per_address, now, limits.window),
    )


async def record_failure(
    session: AsyncSession,
    *,
    email: str,
    address: str,
    now: datetime,
    limits: LoginLimits = DEFAULT_LIMITS,
) -> None:
    """Count one failed attempt and drop failures that left the window (caller commits)."""
    await session.execute(
        delete(LoginFailure).where(LoginFailure.attempted_at <= now - limits.window)
    )
    session.add(
        LoginFailure(email=normalise_email(email)[:320], address=address[:64], attempted_at=now)
    )


async def clear_failures(session: AsyncSession, *, email: str) -> None:
    """Forget the failures of `email` after a successful sign-in (caller commits)."""
    await session.execute(delete(LoginFailure).where(LoginFailure.email == normalise_email(email)))
