"""Load demo data. Idempotent: running it again changes nothing that is already correct.

Usage:
    python -m digital_mailroom.tools.seed           # upsert demo users
    python -m digital_mailroom.tools.seed --list    # print demo logins, no database access
"""

import argparse
import asyncio
import sys
from dataclasses import dataclass

from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.config import Settings, get_settings
from digital_mailroom.db.models import Department, User, UserRole
from digital_mailroom.db.session import create_engine, create_session_factory, session_scope
from digital_mailroom.domain.organization import ORGANIZATION_EMAIL_DOMAIN
from digital_mailroom.log import configure_logging, get_logger

MIN_DEMO_PASSWORD_LENGTH = 12

# Explicit name: run as `python -m`, __name__ would be "__main__".
logger = get_logger("digital_mailroom.tools.seed")


@dataclass(frozen=True, slots=True)
class DemoUser:
    local_part: str
    display_name: str
    role: UserRole
    department: Department | None = None

    @property
    def email(self) -> str:
        return f"{self.local_part}@{ORGANIZATION_EMAIL_DOMAIN}"


DEMO_USERS: tuple[DemoUser, ...] = (
    DemoUser("admin", "Tomasz Lewandowski", UserRole.ADMIN),
    DemoUser("accounting", "Anna Nowak", UserRole.REVIEWER, Department.ACCOUNTING),
    DemoUser("trainee-office", "Marek Wiśniewski", UserRole.REVIEWER, Department.TRAINEE_OFFICE),
    DemoUser("customer-service", "Ewa Kowalczyk", UserRole.REVIEWER, Department.CUSTOMER_SERVICE),
)


@dataclass(slots=True)
class SeedSummary:
    created: int = 0
    updated: int = 0
    unchanged: int = 0


async def seed_users(
    session: AsyncSession, password: str, hasher: PasswordHash | None = None
) -> SeedSummary:
    """Insert missing demo users and bring existing ones back to their demo definition."""
    hasher = hasher or PasswordHash.recommended()
    summary = SeedSummary()
    for demo in DEMO_USERS:
        existing = await session.scalar(select(User).where(User.email == demo.email))
        if existing is None:
            statement = (
                insert(User)
                .values(
                    email=demo.email,
                    password_hash=hasher.hash(password),
                    role=demo.role,
                    department=demo.department,
                    display_name=demo.display_name,
                )
                .on_conflict_do_nothing(index_elements=[User.email])
            )
            await session.execute(statement)
            summary.created += 1
            continue

        changed = False
        if existing.role != demo.role:
            existing.role = demo.role
            changed = True
        if existing.department != demo.department:
            existing.department = demo.department
            changed = True
        if existing.display_name != demo.display_name:
            existing.display_name = demo.display_name
            changed = True
        # Re-hash only when the configured password no longer matches (or the hash is old).
        valid, new_hash = hasher.verify_and_update(password, existing.password_hash)
        if not valid:
            existing.password_hash = hasher.hash(password)
            changed = True
        elif new_hash is not None:
            existing.password_hash = new_hash
            changed = True

        if changed:
            summary.updated += 1
        else:
            summary.unchanged += 1
    return summary


def _demo_password(settings: Settings) -> str:
    if settings.demo_user_password is None:
        raise SystemExit("DEMO_USER_PASSWORD is not set; run scripts/setup to create .env")
    password = settings.demo_user_password.get_secret_value()
    if len(password) < MIN_DEMO_PASSWORD_LENGTH:
        raise SystemExit(
            f"DEMO_USER_PASSWORD must be at least {MIN_DEMO_PASSWORD_LENGTH} characters long"
        )
    return password


async def run(settings: Settings) -> SeedSummary:
    password = _demo_password(settings)
    engine = create_engine(settings)
    try:
        async with session_scope(create_session_factory(engine)) as session:
            summary = await seed_users(session, password)
    finally:
        await engine.dispose()
    logger.info(
        "seed_users_done",
        created=summary.created,
        updated=summary.updated,
        unchanged=summary.unchanged,
    )
    return summary


def print_logins() -> None:
    width = max(len(user.email) for user in DEMO_USERS)
    for user in DEMO_USERS:
        scope = user.department.value if user.department else "all departments"
        print(f"  {user.email:<{width}}  {user.role.value:<8}  {scope}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument(
        "--list", action="store_true", help="print the demo logins and exit (no database access)"
    )
    args = parser.parse_args(argv)
    if args.list:
        print_logins()
        return 0

    settings = get_settings()
    configure_logging(settings.log_level)
    asyncio.run(run(settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
