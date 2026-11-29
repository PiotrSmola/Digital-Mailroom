"""Load demo data. Idempotent: running it again changes nothing that is already correct.

Usage:
    python -m digital_mailroom.tools.seed           # demo users and trainees, upload examples
    python -m digital_mailroom.tools.seed --list    # print demo logins, no database access

The demo trainees (`tools/synth/trainees.py`: about 30 fictional trainees and their
courses, written out, so every run gives the same rows) go into the `trainees` table
before the examples, so the trainee requests among them are checked against them.

The example documents (`settings.examples_dir / "manifest.jsonl"`, the committed
`datasets/examples` mounted read-only at /datasets/examples) go through the same intake
service as an upload, so they are processed by the pipeline like any other document.
Files received before are duplicates and are left alone. Without the mount the step is
skipped with a log line.
"""

import argparse
import asyncio
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from pwdlib import PasswordHash
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom.config import Settings, get_settings
from digital_mailroom.db.models import Department, User, UserRole
from digital_mailroom.db.session import create_engine, create_session_factory, session_scope
from digital_mailroom.db.trainees import Trainee
from digital_mailroom.domain.organization import ORGANIZATION_EMAIL_DOMAIN
from digital_mailroom.intake import IntakeError, ingest
from digital_mailroom.log import configure_logging, get_logger
from digital_mailroom.tools.synth.manifest import MANIFEST_NAME, ManifestEntry, read_manifest
from digital_mailroom.tools.synth.trainees import ROSTER_ROWS, RosterRow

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


async def seed_trainees(
    session: AsyncSession, rows: tuple[RosterRow, ...] = ROSTER_ROWS
) -> SeedSummary:
    """Insert missing roster rows and bring changed ones back to the roster.

    A row is one enrolment, keyed by (trainee number, course code). Rows that are not in
    the roster are left alone: they may be real data.
    """
    summary = SeedSummary()
    existing = {
        (row.trainee_number, row.course_code): row
        for row in await session.scalars(
            select(Trainee).where(
                Trainee.trainee_number.in_(sorted({row.trainee_number for row in rows}))
            )
        )
    }
    for row in rows:
        current = existing.get((row.trainee_number, row.course_code))
        if current is None:
            statement = (
                insert(Trainee)
                .values(
                    trainee_number=row.trainee_number,
                    full_name=row.full_name,
                    email=row.email,
                    course_code=row.course_code,
                    course_name=row.course_name,
                )
                .on_conflict_do_nothing(
                    index_elements=[Trainee.trainee_number, Trainee.course_code]
                )
            )
            await session.execute(statement)
            summary.created += 1
            continue
        changed = False
        for name in ("full_name", "email", "course_name"):
            if getattr(current, name) != getattr(row, name):
                setattr(current, name, getattr(row, name))
                changed = True
        if changed:
            summary.updated += 1
        else:
            summary.unchanged += 1
    return summary


@dataclass(slots=True)
class ExamplesSummary:
    created: int = 0
    duplicates: int = 0
    # Listed in the manifest but missing, unreadable or refused by intake (logged).
    failed: int = 0
    # True when there was no manifest to read (the examples are not mounted).
    skipped: bool = False


def _display_name(entry: ManifestEntry) -> str:
    """`invoice/pdf/0001.pdf` -> `invoice-pdf-0001.pdf`: unique and readable in the inbox."""
    return "-".join(PurePosixPath(entry.path).parts)


async def seed_examples(
    factory: async_sessionmaker[AsyncSession],
    *,
    examples_dir: Path,
    data_dir: Path,
    max_bytes: int,
    now: datetime | None = None,
) -> ExamplesSummary:
    """Upload every file listed in `examples_dir/manifest.jsonl` through intake.

    Each file is its own transaction (`ingest` commits), so one bad entry does not undo
    the others. Already received files count as duplicates.
    """
    summary = ExamplesSummary()
    manifest = examples_dir / MANIFEST_NAME
    if not manifest.is_file():
        logger.info("seed_examples_skipped", reason="no_manifest", manifest=str(manifest))
        summary.skipped = True
        return summary
    try:
        entries = await asyncio.to_thread(read_manifest, manifest)
    except (OSError, ValueError, ValidationError) as exc:
        logger.error("seed_examples_manifest_invalid", manifest=str(manifest), error=repr(exc))
        summary.failed += 1
        return summary

    for entry in entries:
        path = examples_dir.joinpath(*PurePosixPath(entry.path).parts)
        try:
            content = await asyncio.to_thread(path.read_bytes)
        except OSError as exc:
            logger.error("seed_example_unreadable", path=entry.path, error=repr(exc))
            summary.failed += 1
            continue
        try:
            async with factory() as session:
                result = await ingest(
                    session,
                    data_dir=data_dir,
                    filename=_display_name(entry),
                    content=content,
                    content_type=None,
                    now=now or datetime.now(UTC),
                    max_bytes=max_bytes,
                )
        except IntakeError as exc:
            logger.error("seed_example_refused", path=entry.path, code=exc.code)
            summary.failed += 1
            continue
        if result.sha256 != entry.sha256:
            # Still uploaded; the fake model provider then finds it by its text only.
            logger.warning("seed_example_sha256_mismatch", path=entry.path)
        if result.duplicate:
            summary.duplicates += 1
        else:
            summary.created += 1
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
        factory = create_session_factory(engine)
        async with session_scope(factory) as session:
            summary = await seed_users(session, password)
        logger.info(
            "seed_users_done",
            created=summary.created,
            updated=summary.updated,
            unchanged=summary.unchanged,
        )
        async with session_scope(factory) as session:
            trainees = await seed_trainees(session)
        logger.info(
            "seed_trainees_done",
            created=trainees.created,
            updated=trainees.updated,
            unchanged=trainees.unchanged,
        )
        examples = await seed_examples(
            factory,
            examples_dir=settings.examples_dir,
            data_dir=settings.data_dir,
            max_bytes=settings.max_upload_bytes,
        )
    finally:
        await engine.dispose()
    if not examples.skipped:
        logger.info(
            "seed_examples_done",
            created=examples.created,
            duplicates=examples.duplicates,
            failed=examples.failed,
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
