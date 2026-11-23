import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.db.models import Department, User, UserRole


def _user(
    email: str,
    role: UserRole,
    department: Department | None = None,
) -> User:
    return User(
        email=email,
        password_hash="hash",  # noqa: S106
        role=role,
        department=department,
        display_name="Test User",
    )


async def test_reviewer_without_department_is_rejected_by_the_database(
    db_session: AsyncSession,
) -> None:
    db_session.add(_user("r@wektra.example", UserRole.REVIEWER, None))

    with pytest.raises(IntegrityError) as excinfo:
        await db_session.flush()

    assert "ck_users_reviewer_has_department" in str(excinfo.value)


async def test_reviewer_with_department_is_accepted(db_session: AsyncSession) -> None:
    db_session.add(_user("r@wektra.example", UserRole.REVIEWER, Department.ACCOUNTING))

    await db_session.flush()

    stored = await db_session.scalar(select(User))
    assert stored is not None
    assert stored.department is Department.ACCOUNTING


async def test_admin_without_department_is_valid(db_session: AsyncSession) -> None:
    db_session.add(_user("a@wektra.example", UserRole.ADMIN, None))

    await db_session.flush()

    stored = await db_session.scalar(select(User))
    assert stored is not None
    assert stored.role is UserRole.ADMIN
    assert stored.department is None
    assert stored.id is not None
    assert stored.created_at is not None


async def test_email_must_be_unique(db_session: AsyncSession) -> None:
    db_session.add(_user("same@wektra.example", UserRole.ADMIN))
    await db_session.flush()
    db_session.add(_user("same@wektra.example", UserRole.ADMIN))

    with pytest.raises(IntegrityError) as excinfo:
        await db_session.flush()

    assert "uq_users_email" in str(excinfo.value)


async def test_unknown_role_is_rejected_by_check_constraint(db_session: AsyncSession) -> None:
    with pytest.raises(IntegrityError):
        await db_session.execute(
            text(
                "INSERT INTO users (email, password_hash, role, display_name) "
                "VALUES ('x@wektra.example', 'h', 'superuser', 'X')"
            )
        )


async def test_unknown_department_is_rejected_by_check_constraint(
    db_session: AsyncSession,
) -> None:
    with pytest.raises(IntegrityError):
        await db_session.execute(
            text(
                "INSERT INTO users (email, password_hash, role, department, display_name) "
                "VALUES ('x@wektra.example', 'h', 'reviewer', 'marketing', 'X')"
            )
        )
