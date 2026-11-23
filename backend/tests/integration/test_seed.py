import pytest
from pwdlib import PasswordHash
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department, User, UserRole
from digital_mailroom.tools import seed
from digital_mailroom.tools.seed import DEMO_USERS, MIN_DEMO_PASSWORD_LENGTH, seed_users

PASSWORD = "demo-password-123"  # noqa: S105
HASHER = PasswordHash.recommended()


async def _users(session: AsyncSession) -> dict[str, User]:
    rows = (await session.scalars(select(User))).all()
    return {user.email: user for user in rows}


async def test_first_run_creates_one_admin_and_one_reviewer_per_department(
    db_session: AsyncSession,
) -> None:
    summary = await seed_users(db_session, PASSWORD)
    await db_session.commit()

    assert (summary.created, summary.updated, summary.unchanged) == (4, 0, 0)
    users = await _users(db_session)
    assert len(users) == 4
    admins = [user for user in users.values() if user.role is UserRole.ADMIN]
    reviewers = [user for user in users.values() if user.role is UserRole.REVIEWER]
    assert len(admins) == 1
    assert admins[0].department is None
    assert sorted(user.department.value for user in reviewers if user.department) == sorted(
        department.value for department in Department
    )
    assert all(user.email.endswith("@wektra.example") for user in users.values())


async def test_seeded_passwords_are_argon2_hashes_that_verify(db_session: AsyncSession) -> None:
    await seed_users(db_session, PASSWORD)
    await db_session.commit()

    for user in (await _users(db_session)).values():
        assert user.password_hash.startswith("$argon2id$")
        assert HASHER.verify(PASSWORD, user.password_hash)
        assert not HASHER.verify("something-else-123", user.password_hash)


async def test_second_run_changes_nothing(db_session: AsyncSession) -> None:
    await seed_users(db_session, PASSWORD)
    await db_session.commit()
    before = await _snapshot(db_session)

    summary = await seed_users(db_session, PASSWORD)
    await db_session.commit()

    assert (summary.created, summary.updated, summary.unchanged) == (0, 0, 4)
    db_session.expire_all()
    after = await _snapshot(db_session)
    assert after == before
    assert await db_session.scalar(select(func.count()).select_from(User)) == 4


async def test_changed_demo_password_rehashes_every_account(db_session: AsyncSession) -> None:
    await seed_users(db_session, PASSWORD)
    await db_session.commit()
    before = {email: u.password_hash for email, u in (await _users(db_session)).items()}

    summary = await seed_users(db_session, "a-brand-new-password-9")
    await db_session.commit()

    assert (summary.created, summary.updated, summary.unchanged) == (0, 4, 0)
    db_session.expire_all()
    for email, user in (await _users(db_session)).items():
        assert user.password_hash != before[email]
        assert HASHER.verify("a-brand-new-password-9", user.password_hash)
        assert not HASHER.verify(PASSWORD, user.password_hash)


async def test_drifted_role_department_and_name_are_restored(db_session: AsyncSession) -> None:
    await seed_users(db_session, PASSWORD)
    await db_session.commit()
    users = await _users(db_session)
    users["accounting@wektra.example"].department = Department.CUSTOMER_SERVICE
    users["admin@wektra.example"].display_name = "Renamed"
    await db_session.commit()

    summary = await seed_users(db_session, PASSWORD)
    await db_session.commit()

    assert (summary.created, summary.updated, summary.unchanged) == (0, 2, 2)
    db_session.expire_all()
    users = await _users(db_session)
    assert users["accounting@wektra.example"].department is Department.ACCOUNTING
    assert users["admin@wektra.example"].display_name == "Tomasz Lewandowski"


async def test_missing_demo_user_is_recreated_without_touching_others(
    db_session: AsyncSession,
) -> None:
    await seed_users(db_session, PASSWORD)
    await db_session.commit()
    users = await _users(db_session)
    await db_session.delete(users["trainee-office@wektra.example"])
    await db_session.commit()

    summary = await seed_users(db_session, PASSWORD)
    await db_session.commit()

    assert (summary.created, summary.updated, summary.unchanged) == (1, 0, 3)


def test_demo_user_list_matches_the_departments() -> None:
    assert len({user.email for user in DEMO_USERS}) == len(DEMO_USERS)
    assert {user.department for user in DEMO_USERS if user.role is UserRole.REVIEWER} == set(
        Department
    )


def test_list_flag_prints_logins_without_needing_settings(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("POSTGRES_PASSWORD", "JWT_SECRET", "DEMO_USER_PASSWORD"):
        monkeypatch.delenv(name, raising=False)

    assert seed.main(["--list"]) == 0

    out = capsys.readouterr().out
    for user in DEMO_USERS:
        assert user.email in out


def test_missing_demo_password_exits_with_a_clear_message(settings: Settings) -> None:
    with pytest.raises(SystemExit) as excinfo:
        seed._demo_password(settings.model_copy(update={"demo_user_password": None}))

    assert "DEMO_USER_PASSWORD is not set" in str(excinfo.value)


def test_too_short_demo_password_is_rejected(settings: Settings) -> None:
    from pydantic import SecretStr

    short = SecretStr("x" * (MIN_DEMO_PASSWORD_LENGTH - 1))
    with pytest.raises(SystemExit) as excinfo:
        seed._demo_password(settings.model_copy(update={"demo_user_password": short}))

    assert str(MIN_DEMO_PASSWORD_LENGTH) in str(excinfo.value)


async def _snapshot(session: AsyncSession) -> dict[str, tuple[object, str, object]]:
    return {
        email: (user.id, user.password_hash, user.created_at)
        for email, user in (await _users(session)).items()
    }
