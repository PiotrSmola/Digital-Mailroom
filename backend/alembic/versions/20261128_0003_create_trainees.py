"""create trainees: the enrolments the trainee request rules check against

Revision ID: 0003_trainees
Revises: 0002
Create Date: 2026-11-28 00:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_trainees"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "trainees",
        sa.Column("id", sa.Integer(), sa.Identity(always=True), nullable=False),
        sa.Column("trainee_number", sa.String(length=7), nullable=False),
        sa.Column("full_name", sa.String(length=200), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("course_code", sa.String(length=16), nullable=False),
        sa.Column("course_name", sa.String(length=200), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "trainee_number ~ '^K[0-9]{6}$'", name=op.f("ck_trainees_trainee_number_format")
        ),
        sa.CheckConstraint("btrim(full_name) <> ''", name=op.f("ck_trainees_full_name_not_blank")),
        sa.CheckConstraint(
            "btrim(course_code) <> ''", name=op.f("ck_trainees_course_code_not_blank")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trainees")),
        sa.UniqueConstraint(
            "trainee_number", "course_code", name=op.f("uq_trainees_trainee_number")
        ),
    )
    op.create_index("ix_trainees_course_code", "trainees", ["course_code"])


def downgrade() -> None:
    op.drop_index("ix_trainees_course_code", table_name="trainees")
    op.drop_table("trainees")
