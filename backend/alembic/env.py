"""Alembic environment: async migrations against the configured PostgreSQL database.

The database URL is built from the same environment variables as the application.
"""

import asyncio

from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.schema import SchemaItem

from digital_mailroom.config import get_settings
from digital_mailroom.db.models import EXPRESSION_INDEXES, Base
from digital_mailroom.db.trainees import Trainee  # noqa: F401  (registers the table on Base)
from digital_mailroom.log import configure_logging

# Same JSON log format as the rest of the backend.
configure_logging(get_settings().log_level)

target_metadata = Base.metadata


def _include_object(
    obj: SchemaItem, name: str | None, type_: str, reflected: bool, compare_to: SchemaItem | None
) -> bool:
    """Leave expression indexes out of autogenerate (`alembic check`).

    Alembic cannot compare an index on expressions with its reflected form (PostgreSQL
    normalises the SQL), so it would always report them as changed. They are created by
    hand in the migrations; `tests/integration/test_s4_db.py` checks they exist.
    """
    return not (type_ == "index" and name in EXPRESSION_INDEXES)


def run_migrations_offline() -> None:
    """Emit SQL to stdout instead of executing it (`alembic upgrade head --sql`)."""
    url = get_settings().database_url.render_as_string(hide_password=False)
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        include_object=_include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run_sync_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        include_object=_include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(get_settings().database_url)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_run_sync_migrations)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
