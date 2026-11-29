"""The `trainees` table: who is enrolled in which course (the trainee request rules).

One row per enrolment: a trainee in two courses has two rows with the same number and
name. Kept in its own module next to `db.models` (it shares `Base`); `alembic/env.py`
imports it so autogenerate and `alembic check` see the table. The demo rows come from
`tools/seed.py` (`tools/synth/trainees.py`).
"""

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Identity,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from digital_mailroom.db.models import Base

TRAINEE_NUMBER_LENGTH = 7  # K + 6 digits
COURSE_CODE_LENGTH = 16


class Trainee(Base):
    __tablename__ = "trainees"
    __table_args__ = (
        CheckConstraint("trainee_number ~ '^K[0-9]{6}$'", name="trainee_number_format"),
        CheckConstraint("btrim(full_name) <> ''", name="full_name_not_blank"),
        CheckConstraint("btrim(course_code) <> ''", name="course_code_not_blank"),
        # Named by the convention: uq_trainees_trainee_number (the first column).
        UniqueConstraint("trainee_number", "course_code"),
        Index("ix_trainees_course_code", "course_code"),
    )

    id: Mapped[int] = mapped_column(Integer, Identity(always=True), primary_key=True)
    trainee_number: Mapped[str] = mapped_column(String(TRAINEE_NUMBER_LENGTH))
    full_name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(254))
    course_code: Mapped[str] = mapped_column(String(COURSE_CODE_LENGTH))
    course_name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
