"""`stats(range)`: processing statistics over the documents received in a range of days.

The population is the documents in the caller's scope (`scope_documents`) received on the
Europe/Warsaw days `from`..`to`. Everything is about them:

- `received`, `throughput[].received`: by the day they were received;
- `throughput[].approved`, `.rejected`: by the day of the decision; `.failed`: by the day
  a stage run of theirs ended in `failed` (a document counts once per day). Decisions and
  failures after `to` are outside the days listed;
- `stageDurations`: their stage runs with outcome `ok`, per stage in `Stage` order;
- `failureRate`: those with at least one `failed` stage run, out of all;
- `manualReviewRate`: those that needed a person (NEEDS_REVIEW or REJECTED now, or
  approved by a person) out of those that left automatic processing (NEEDS_REVIEW,
  APPROVED, REJECTED, EXPORTED);
- `meanTimeToDecisionMs`: mean of decision time minus `receivedAt` over the decided.

When was a document decided: a person's decision at `reviewed_at`; an automatic approval
when its last successful `validate` run finished (`updated_at` if there is none). APPROVED
and EXPORTED documents were approved, and so were documents that failed in `export`
(their approval stands). Means are rounded half away from zero (PostgreSQL `round`).
"""

import dataclasses
from datetime import date, timedelta
from typing import Any, Final

import strawberry
from sqlalchemy import SQLColumnExpression, and_, case, exists, extract, func, or_, select
from sqlalchemy.sql.elements import ColumnElement

from digital_mailroom.api.auth import CurrentUser
from digital_mailroom.api.errors import ErrorCode
from digital_mailroom.api.graphql import enums
from digital_mailroom.api.graphql.context import Database
from digital_mailroom.api.graphql.documents import received_between
from digital_mailroom.api.graphql.errors import request_error
from digital_mailroom.api.graphql.scalars import Date
from digital_mailroom.api.scope import scope_documents
from digital_mailroom.db.models import Document, StageRun
from digital_mailroom.domain.status import DocumentStatus, Stage, StageOutcome
from digital_mailroom.pipeline.contracts import BUSINESS_TIME_ZONE

MAX_RANGE_DAYS: Final = 366  # `to` at most this many days after `from`
# GraphQL `Int` is 32-bit signed.
GRAPHQL_INT_MAX: Final = 2**31 - 1

_S = DocumentStatus
DECIDED_APPROVED: Final = (_S.APPROVED, _S.EXPORTED)
LEFT_AUTOMATIC: Final = (_S.NEEDS_REVIEW, _S.APPROVED, _S.REJECTED, _S.EXPORTED)


@strawberry.input(name="DateRange")
class DateRangeInput:
    from_: Date = strawberry.field(name="from")
    to: Date


@strawberry.type(name="DateRangeValue")
class DateRangeValue:
    from_: Date = strawberry.field(name="from")
    to: Date


@strawberry.type(name="DailyThroughput")
class DailyThroughput:
    date: Date
    received: int
    approved: int
    rejected: int
    failed: int


@strawberry.type(name="StageDuration")
class StageDuration:
    stage: enums.Stage
    runs: int
    mean_ms: int | None


@strawberry.type(name="Ratio")
class Ratio:
    count: int
    total: int


@strawberry.type(name="Stats")
class Stats:
    range: DateRangeValue
    received: int
    throughput: list[DailyThroughput]
    stage_durations: list[StageDuration]
    failure_rate: Ratio
    manual_review_rate: Ratio
    mean_time_to_decision_ms: int | None


def check_range(first: date, last: date) -> None:
    if first > last:
        raise request_error(ErrorCode.INVALID_DATE_RANGE, "from is after to")
    if (last - first).days > MAX_RANGE_DAYS:
        raise request_error(
            ErrorCode.INVALID_DATE_RANGE, f"the range exceeds {MAX_RANGE_DAYS} days"
        )


def _warsaw_day(column: SQLColumnExpression[Any]) -> ColumnElement[date]:
    return func.date(func.timezone(BUSINESS_TIME_ZONE.key, column))


def _millis(interval: ColumnElement[Any]) -> ColumnElement[Any]:
    return extract("epoch", interval) * 1000


def _mean_ms(interval: ColumnElement[Any]) -> ColumnElement[Any]:
    return func.round(func.avg(_millis(interval)))


def _int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    return min(int(value), GRAPHQL_INT_MAX)


@dataclasses.dataclass(frozen=True, slots=True)
class _Day:
    received: int = 0
    approved: int = 0
    rejected: int = 0
    failed: int = 0


async def compute_stats(db: Database, user: CurrentUser, first: date, last: date) -> Stats:
    check_range(first, last)
    population = scope_documents(
        select(
            Document.id,
            Document.created_at,
            Document.updated_at,
            Document.status,
            Document.failed_stage,
            Document.reviewed_at,
        ).where(*received_between(first, last)),
        user,
    ).cte("population")
    docs = population.c

    auto_approved_at = (
        select(func.max(StageRun.finished_at))
        .where(
            StageRun.document_id == docs.id,
            StageRun.stage == Stage.VALIDATE,
            StageRun.outcome == StageOutcome.OK,
        )
        .scalar_subquery()
    )
    approved = or_(
        docs.status.in_(DECIDED_APPROVED),
        and_(docs.status == _S.FAILED, docs.failed_stage == Stage.EXPORT),
    )
    rejected = docs.status == _S.REJECTED
    decision_kind = case((rejected, "rejected"), (approved, "approved"), else_=None)
    decided_at = case(
        (rejected, func.coalesce(docs.reviewed_at, docs.updated_at)),
        (approved, func.coalesce(docs.reviewed_at, auto_approved_at, docs.updated_at)),
        else_=None,
    )
    decisions = select(
        docs.id,
        docs.created_at,
        docs.status,
        docs.reviewed_at,
        decision_kind.label("kind"),
        decided_at.label("decided_at"),
        exists()
        .where(StageRun.document_id == docs.id, StageRun.outcome == StageOutcome.FAILED)
        .label("has_failed_run"),
    ).cte("decisions")
    d = decisions.c

    needed_person = or_(
        d.status.in_((_S.NEEDS_REVIEW, _S.REJECTED)),
        and_(d.status.in_(DECIDED_APPROVED), d.reviewed_at.is_not(None)),
    )
    totals = (
        await db.rows(
            select(
                func.count(),
                func.count().filter(d.has_failed_run),
                func.count().filter(d.status.in_(LEFT_AUTOMATIC)),
                func.count().filter(d.status.in_(LEFT_AUTOMATIC), needed_person),
                # avg() skips the undecided (NULL decision time).
                _mean_ms(d.decided_at - d.created_at),
            ).select_from(decisions)
        )
    )[0]
    received, failed_docs, left_automatic, manual, mean_decision = totals

    days: dict[date, _Day] = {}

    def bump(day: date, **counts: int) -> None:
        current = days.get(day, _Day())
        days[day] = dataclasses.replace(
            current, **{key: getattr(current, key) + value for key, value in counts.items()}
        )

    for day, count in await db.rows(
        select(_warsaw_day(d.created_at).label("day"), func.count())
        .select_from(decisions)
        .group_by("day")
    ):
        bump(day, received=int(count))
    for day, kind, count in await db.rows(
        select(_warsaw_day(d.decided_at).label("day"), d.kind, func.count())
        .select_from(decisions)
        .where(d.decided_at.is_not(None))
        .group_by("day", d.kind)
    ):
        bump(day, **{str(kind): int(count)})
    for day, count in await db.rows(
        select(
            _warsaw_day(StageRun.finished_at).label("day"),
            func.count(func.distinct(StageRun.document_id)),
        )
        .join(population, population.c.id == StageRun.document_id)
        .where(StageRun.outcome == StageOutcome.FAILED)
        .group_by("day")
    ):
        bump(day, failed=int(count))

    durations: dict[Stage, tuple[int, int | None]] = {}
    for stage, runs, mean_ms in await db.rows(
        select(
            StageRun.stage,
            func.count(),
            _mean_ms(StageRun.finished_at - StageRun.started_at),
        )
        .join(population, population.c.id == StageRun.document_id)
        .where(StageRun.outcome == StageOutcome.OK)
        .group_by(StageRun.stage)
    ):
        durations[Stage(stage)] = (int(runs), _int_or_none(mean_ms))

    throughput = []
    day = first
    while day <= last:
        counts = days.get(day, _Day())
        throughput.append(
            DailyThroughput(
                date=Date(day),
                received=counts.received,
                approved=counts.approved,
                rejected=counts.rejected,
                failed=counts.failed,
            )
        )
        day += timedelta(days=1)

    return Stats(
        range=DateRangeValue(from_=Date(first), to=Date(last)),
        received=int(received),
        throughput=throughput,
        stage_durations=[
            StageDuration(
                stage=enums.Stage(stage.value),
                runs=durations.get(stage, (0, None))[0],
                mean_ms=durations.get(stage, (0, None))[1],
            )
            for stage in Stage
        ],
        failure_rate=Ratio(count=int(failed_docs), total=int(received)),
        manual_review_rate=Ratio(count=int(manual), total=int(left_automatic)),
        mean_time_to_decision_ms=_int_or_none(mean_decision),
    )
