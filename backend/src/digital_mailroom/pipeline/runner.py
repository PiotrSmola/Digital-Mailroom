"""The stage runner: turns one delivery on `q.<stage>` into one database transaction.

For each delivery (see README.md, "The runner"):

1. parse the body (`parse_stage_message`); a body that does not parse, or names another
   stage than the queue it came from, is rejected without requeue (-> `q.dead`);
2. read the document; a missing document, one not in `STAGE_INPUT[stage]` or one whose
   version is not `message.version` means a duplicate or outdated message: record a
   `skipped` stage run, acknowledge, done;
3. call the stage handler outside any transaction, within the stage timeout (model
   stages one at a time per process); an exception is `Retry(UNEXPECTED_ERROR)`, a
   timeout `Retry(STAGE_TIMEOUT)`;
4. write the result in ONE transaction: guarded `UPDATE documents ... WHERE id AND status
   AND version = message.version` (version + 1), the stage run, the findings, and the
   outbox rows (the next stage or the retry, carrying the new version; the status event;
   a copy for `dead`);
5. acknowledge only after the commit. A guarded update that matches no row means another
   delivery won: roll back and acknowledge. A connection problem (`is_connection_error`)
   leaves nothing written: the delivery is requeued after a growing pause. Anything else
   (a result the database or the driver refuses, `is_data_error`, or a bug) would fail
   the same way again: the document goes to FAILED (`INVALID_STAGE_RESULT`) in a fresh
   transaction, so it can never loop.

Stage timeouts come from the settings (`STAGE_TIMEOUT_<STAGE>`, `configured_stage_timeouts`).

`StageRunner.process` holds the logic and returns what to do with the delivery, so it can
be tested without a broker; `StageRunner.handle_delivery` applies that to an aio-pika
message. Consumers are set up by `pipeline.worker`.
"""

import asyncio
import dataclasses
import enum
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, Final

import pydantic
import structlog
from aio_pika.abc import AbstractIncomingMessage
from sqlalchemy import delete, select, update
from sqlalchemy.exc import (
    DataError,
    DBAPIError,
    DisconnectionError,
    IntegrityError,
    InterfaceError,
    OperationalError,
    StatementError,
)
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom.config import Settings
from digital_mailroom.db.models import (
    CODE_LENGTH,
    Department,
    Document,
    ExportStatus,
    StageRun,
    User,
    ValidationResult,
    invoice_number,
    invoice_seller_nip,
)
from digital_mailroom.db.trainees import Trainee
from digital_mailroom.domain.document import DocType, FindingTarget
from digital_mailroom.domain.rules.trainee_request import TraineeEnrolment
from digital_mailroom.domain.status import (
    STAGE_INPUT,
    DocumentStatus,
    Stage,
    StageOutcome,
    is_stage_success,
    next_stage,
)
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.export import has_exporter
from digital_mailroom.export.data import APPROVAL_TIME
from digital_mailroom.export.schedule import enqueue_export, record_export_attempt
from digital_mailroom.log import get_logger
from digital_mailroom.messaging.events import status_changed
from digital_mailroom.messaging.messages import (
    DocumentEvent,
    StageMessage,
    parse_stage_message,
)
from digital_mailroom.messaging.outbox import enqueue, enqueue_event, enqueue_stage
from digital_mailroom.messaging.topology import (
    DEAD_EXCHANGE,
    RETRY_DELAYS_SECONDS,
    retry_exchange,
    retry_exchange_for,
    stage_routing_key,
)
from digital_mailroom.pipeline.contracts import (
    INVALID_STAGE_RESULT,
    STAGE_TIMEOUT,
    UNEXPECTED_ERROR,
    Advance,
    Approval,
    DocumentSnapshot,
    Fail,
    Finding,
    Retry,
    StageContext,
    StageHandler,
    StageInterrupted,
    StageResult,
)
from digital_mailroom.review.bank_history import invoice_supplier_findings

logger = get_logger(__name__)

# Longest error message stored in `documents.last_error` / `stage_runs.error_message`.
MAX_ERROR_MESSAGE_LENGTH: Final = 2000
# Header on the copy of a failed message in `q.dead`.
ERROR_CODE_HEADER: Final = "x-error-code"
# Pause before a delivery is requeued after a database connection error; it doubles with
# every further error in a row (up to the maximum), so an outage is not a hot loop.
DEFAULT_REQUEUE_DELAY_SECONDS: Final = 1.0
MAX_REQUEUE_DELAY_SECONDS: Final = 30.0
# Stages that call a language model: one handler call at a time per process, so the
# model serves one request at once whatever the prefetch.
MODEL_STAGES: Final = frozenset({Stage.CLASSIFY, Stage.EXTRACT})
# SQLSTATE classes of errors about the data itself: 22 data exception (a value too long,
# invalid text or JSON, a character the encoding cannot hold), 23 integrity constraint
# violation.
DATA_SQLSTATE_CLASSES: Final = frozenset({"22", "23"})
# SQLSTATE classes of errors that go away by themselves: 08 connection exception, 40
# transaction rollback (serialization failure, deadlock), 53 insufficient resources, 55
# object not in prerequisite state (lock not available), 57 operator intervention
# (shutdown, query cancelled), 58 system error.
TRANSIENT_SQLSTATE_CLASSES: Final = frozenset({"08", "40", "53", "55", "57", "58"})

_STAGE_ORDER: Final = tuple(Stage)


def configured_stage_timeouts(settings: Settings) -> Mapping[Stage, float]:
    """Longest a handler may run, per stage (`Settings.stage_timeout_<stage>`)."""
    return MappingProxyType(
        {stage: float(getattr(settings, f"stage_timeout_{stage.value}")) for stage in Stage}
    )


class Disposition(enum.Enum):
    """What to do with a delivery once `StageRunner.process` is done with it."""

    ACK = "ack"  # done (processed, skipped as a duplicate, or lost a race)
    REJECT = "reject"  # unusable body: reject without requeue, the queue dead-letters it
    REQUEUE = "requeue"  # nothing was written (database unavailable): deliver it again
    RELEASE = "release"  # the worker is stopping: nothing was written, deliver it again now


class _StaleWrite(Exception):
    """The guarded update matched no row: another delivery changed the document first."""


def _now() -> datetime:
    return datetime.now(UTC)


def _clean(text: str, limit: int = MAX_ERROR_MESSAGE_LENGTH) -> str:
    """Text safe for a TEXT column: no NUL characters, at most `limit` characters."""
    text = text.replace("\x00", "")
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _code(code: str) -> str:
    """Codes are at most CODE_LENGTH characters (the column size); never fail on one."""
    return code[:CODE_LENGTH]


def _stage_and_later(stage: Stage) -> tuple[Stage, ...]:
    return _STAGE_ORDER[_STAGE_ORDER.index(stage) :]


def retry_exchange_after(attempt: int, retry_after: float | None) -> str | None:
    """`retry_exchange_for(attempt)`, or a longer wait when the handler asked for one.

    With `retry_after` (an HTTP `Retry-After`) longer than the scheduled delay, the first
    retry delay at least that long is used, or the longest one when none is. None once
    retries are exhausted, whatever `retry_after` says.
    """
    scheduled = retry_exchange_for(attempt)
    if scheduled is None or retry_after is None:
        return scheduled
    if retry_after <= RETRY_DELAYS_SECONDS[attempt - 1]:
        return scheduled
    for delay in RETRY_DELAYS_SECONDS:
        if delay >= retry_after:
            return retry_exchange(delay)
    return retry_exchange(RETRY_DELAYS_SECONDS[-1])


def _causes(exc: BaseException) -> list[BaseException]:
    """`exc` and everything behind it: the driver error (`.orig`), `__cause__`,
    `__context__`, transitively (each exception once)."""
    found: list[BaseException] = []
    pending: list[BaseException | None] = [exc]
    while pending and len(found) < 32:
        current = pending.pop(0)
        if current is None or any(current is seen for seen in found):
            continue
        found.append(current)
        orig = getattr(current, "orig", None)
        pending += [
            orig if isinstance(orig, BaseException) else None,
            current.__cause__,
            current.__context__,
        ]
    return found


def _sqlstate_class(exc: BaseException) -> str | None:
    # asyncpg's errors carry `sqlstate`; SQLAlchemy's adapter copies it to the DB-API
    # error as `sqlstate` and `pgcode`.
    for name in ("sqlstate", "pgcode"):
        value = getattr(exc, name, None)
        if isinstance(value, str) and len(value) == 5:
            return value[:2]
    return None


def is_data_error(exc: BaseException) -> bool:
    """Whether the database (or the driver) refused the data itself, so retrying the same
    write cannot help.

    Classified by what is behind the error, not by SQLAlchemy's wrapper class: the asyncpg
    adapter turns only integrity errors into `IntegrityError`; a value too long or invalid
    JSON arrives as a plain `DBAPIError`. Data errors are SQLSTATE class 22 or 23
    (asyncpg's `DataError` and `IntegrityConstraintViolationError` families), a value the
    driver could not encode (a lone surrogate: `UnicodeEncodeError`, or another
    `ValueError`, in the cause chain), and a value SQLAlchemy could not even bind
    (`StatementError` that is not a driver error).
    """
    for cause in _causes(exc):
        if isinstance(cause, DataError | IntegrityError | ValueError):
            return True
        if _sqlstate_class(cause) in DATA_SQLSTATE_CLASSES:
            return True
    return isinstance(exc, StatementError) and not isinstance(exc, DBAPIError)


def is_connection_error(exc: BaseException) -> bool:
    """Whether `exc` is the database being unreachable or briefly unable to serve: a
    refused, reset or closed connection, a timeout, a transient SQLSTATE class (see
    `TRANSIENT_SQLSTATE_CLASSES`). Nothing was written; the same work may succeed later.

    A data error (`is_data_error`) is never one, even when the driver reports it as an
    `InterfaceError`.
    """
    if is_data_error(exc):
        return False
    for cause in _causes(exc):
        if isinstance(cause, DBAPIError) and cause.connection_invalidated:
            return True
        if isinstance(
            cause,
            OperationalError
            | InterfaceError
            | DisconnectionError
            | SQLAlchemyTimeoutError
            | OSError
            | TimeoutError,
        ):
            return True
        if _sqlstate_class(cause) in TRANSIENT_SQLSTATE_CLASSES:
            return True
    return False


# ------------------------------------------------------------------------- lookups


class DatabaseLookups:
    """`DocumentLookups` on the database: each query in its own short read transaction."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def invoice_duplicates(
        self, *, seller_nip: str, number: str, exclude: uuid.UUID
    ) -> Sequence[uuid.UUID]:
        statement = (
            select(Document.id)
            .where(
                Document.id != exclude,
                Document.doc_type == DocType.INVOICE,
                Document.status != DocumentStatus.REJECTED,
                invoice_seller_nip() == seller_nip,
                invoice_number() == number,
            )
            .order_by(Document.created_at, Document.id)
        )
        async with self._session_factory() as session:
            return list((await session.scalars(statement)).all())

    async def approval(self, document_id: uuid.UUID) -> Approval:
        statement = (
            select(APPROVAL_TIME, User.email)
            .select_from(Document)
            .outerjoin(User, User.id == Document.reviewer_id)
            .where(Document.id == document_id)
        )
        async with self._session_factory() as session:
            row = (await session.execute(statement)).one_or_none()
        if row is None:
            raise LookupError(f"document {document_id} does not exist")
        return Approval(approved_at=row.approved_at, approved_by=row.email)

    async def invoice_supplier_findings(
        self, invoice: Invoice, *, exclude: uuid.UUID
    ) -> Sequence[Finding]:
        async with self._session_factory() as session:
            return await invoice_supplier_findings(session, invoice, exclude=exclude)

    async def trainee_enrolments(self, *, trainee_number: str) -> Sequence[TraineeEnrolment]:
        statement = (
            select(Trainee.trainee_number, Trainee.full_name, Trainee.course_code)
            .where(Trainee.trainee_number == trainee_number)
            .order_by(Trainee.course_code)
        )
        async with self._session_factory() as session:
            rows = (await session.execute(statement)).all()
        return [TraineeEnrolment(*row) for row in rows]

    async def course_known(self, *, course_code: str) -> bool:
        statement = select(Trainee.id).where(Trainee.course_code == course_code).limit(1)
        async with self._session_factory() as session:
            return (await session.scalar(statement)) is not None


# -------------------------------------------------------------------------- runner


@dataclasses.dataclass(frozen=True, slots=True)
class _Run:
    """What the runner knows about the delivery being processed."""

    message: StageMessage
    snapshot: DocumentSnapshot
    started_at: datetime

    @property
    def new_version(self) -> int:
        """The document version after this run's update (the next message carries it)."""
        return self.message.version + 1


@dataclasses.dataclass(frozen=True, slots=True)
class _Written:
    """The document right after a guarded update: what its status event carries."""

    version: int
    department: Department | None
    uploaded_by: uuid.UUID | None
    assignment_version: int


class StageRunner:
    """Runs stage handlers for deliveries and records their results (see module doc)."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        handlers: Mapping[Stage, StageHandler],
        stage_timeouts: Mapping[Stage, float] | None = None,
        requeue_delay: float = DEFAULT_REQUEUE_DELAY_SECONDS,
        max_requeue_delay: float = MAX_REQUEUE_DELAY_SECONDS,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        """`stage_timeouts` overrides the settings' timeouts of the stages it names."""
        self._settings = settings
        self._session_factory = session_factory
        self._handlers = dict(handlers)
        self._stage_timeouts = {**configured_stage_timeouts(settings), **(stage_timeouts or {})}
        self._requeue_delay = requeue_delay
        self._max_requeue_delay = max(requeue_delay, max_requeue_delay)
        self._clock = clock
        self._lookups = DatabaseLookups(session_factory)
        self._model_lock = asyncio.Semaphore(1)
        # Database connection errors in a row (for the requeue pause).
        self._database_errors = 0

    @property
    def stages(self) -> frozenset[Stage]:
        """The stages this runner has a handler for."""
        return frozenset(self._handlers)

    def begin_shutdown(self) -> None:
        """The worker is stopping: tell the handlers that can give up waiting work
        (`begin_shutdown()`, e.g. the text stage's OCR queue). A handler that gives a
        message up raises `StageInterrupted`, and the message goes back to the queue."""
        for handler in self._handlers.values():
            stop = getattr(handler, "begin_shutdown", None)
            if callable(stop):
                stop()

    def requeue_pause(self) -> float:
        """How long to wait before requeueing after the current run of database errors."""
        if self._database_errors == 0 or self._requeue_delay <= 0:
            return 0.0
        pause = self._requeue_delay * 2 ** min(self._database_errors - 1, 16)
        return float(min(pause, self._max_requeue_delay))

    # ------------------------------------------------------------------ broker glue

    async def handle_delivery(self, stage: Stage, delivery: AbstractIncomingMessage) -> None:
        """Process one delivery from `q.<stage>` and ack, reject or requeue it."""
        disposition = await self.process(stage, delivery.body)
        try:
            match disposition:
                case Disposition.ACK:
                    await delivery.ack()
                case Disposition.REJECT:
                    await delivery.reject(requeue=False)
                case Disposition.REQUEUE:
                    await asyncio.sleep(self.requeue_pause())
                    await delivery.nack(requeue=True)
                case Disposition.RELEASE:
                    await delivery.nack(requeue=True)
        except Exception as exc:
            # The channel went away: the broker redelivers the message, and the status
            # and version guard turn a repeat of committed work into a skipped run.
            logger.warning(
                "stage_delivery_settle_failed",
                stage=stage.value,
                disposition=disposition.value,
                error=type(exc).__name__,
            )

    # ------------------------------------------------------------------------ logic

    async def process(self, stage: Stage, body: bytes) -> Disposition:
        """Process one message body taken from `q.<stage>`; return what to do with it."""
        try:
            message = parse_stage_message(body)
        except pydantic.ValidationError as exc:
            logger.error(
                "stage_message_rejected",
                stage=stage.value,
                reason="invalid_body",
                errors=exc.error_count(),
            )
            return Disposition.REJECT
        if message.stage is not stage:
            logger.error(
                "stage_message_rejected",
                stage=stage.value,
                reason="wrong_stage",
                message_stage=message.stage.value,
            )
            return Disposition.REJECT

        with structlog.contextvars.bound_contextvars(
            correlation_id=str(message.correlation_id),
            document_id=str(message.document_id),
            stage=stage.value,
            attempt=message.attempt,
        ):
            disposition = await self._process(message)
        if disposition is Disposition.REQUEUE:
            self._database_errors += 1
        elif disposition is not Disposition.RELEASE:
            self._database_errors = 0
        return disposition

    async def _process(self, message: StageMessage) -> Disposition:
        stage = message.stage
        handler = self._handlers.get(stage)
        if handler is None:  # a consumer is only set up for stages with a handler
            logger.error("stage_without_handler")
            return Disposition.REQUEUE

        started_at = self._clock()
        try:
            snapshot = await self._read(message.document_id)
        except Exception as exc:
            logger.error("stage_read_failed", error=type(exc).__name__)
            return Disposition.REQUEUE
        if snapshot is None:
            logger.warning("stage_skipped", reason="document_missing")
            return Disposition.ACK
        if snapshot.status is not STAGE_INPUT[stage]:
            return await self._skip(message, started_at, "status_mismatch", snapshot)
        if snapshot.version != message.version:
            return await self._skip(message, started_at, "version_mismatch", snapshot)

        run = _Run(message=message, snapshot=snapshot, started_at=started_at)
        try:
            result = await self._call(handler, run)
        except StageInterrupted:
            logger.info("stage_released", reason="worker_stopping")
            return Disposition.RELEASE
        try:
            outcome = await self._record(run, result)
        except _StaleWrite:
            logger.info("stage_result_discarded", reason="document_changed")
            return Disposition.ACK
        except Exception as exc:
            if is_connection_error(exc):
                logger.error("stage_commit_failed", error=type(exc).__name__)
                return Disposition.REQUEUE
            # Refused data or a bug: the same write would fail again, so never requeue.
            # Never log the exception text: database messages can echo the data.
            logger.error(
                "stage_result_refused", error=type(exc).__name__, data_error=is_data_error(exc)
            )
            return await self._record_refused(run, exc)
        if outcome["outcome"] == StageOutcome.OK.value:
            logger.info("stage_finished", **outcome)
        else:
            logger.warning("stage_finished", **outcome)
        return Disposition.ACK

    async def _record_refused(self, run: _Run, exc: Exception) -> Disposition:
        """The database refused the result: FAILED in a fresh transaction, then ack."""
        failure = Fail(
            INVALID_STAGE_RESULT,
            f"the database refused the stage result ({type(exc).__name__})",
        )
        try:
            await self._record_failure(run, failure)
        except _StaleWrite:
            return Disposition.ACK
        except Exception as second:
            if is_connection_error(second):
                logger.error("stage_commit_failed", error=type(second).__name__)
                return Disposition.REQUEUE
            # Cannot happen with the runner's own values; never loop on it either.
            logger.error("stage_result_dropped", error=type(second).__name__)
            return Disposition.ACK
        logger.warning(
            "stage_finished",
            outcome=StageOutcome.FAILED.value,
            status=DocumentStatus.FAILED.value,
            error_code=INVALID_STAGE_RESULT,
        )
        return Disposition.ACK

    async def _read(self, document_id: uuid.UUID) -> DocumentSnapshot | None:
        async with self._session_factory() as session:
            document = await session.get(Document, document_id)
            return None if document is None else DocumentSnapshot.from_model(document)

    async def _skip(
        self,
        message: StageMessage,
        started_at: datetime,
        reason: str,
        snapshot: DocumentSnapshot,
    ) -> Disposition:
        logger.info(
            "stage_skipped",
            reason=reason,
            status=snapshot.status.value,
            version=snapshot.version,
            message_version=message.version,
        )
        try:
            async with self._session_factory() as session, session.begin():
                session.add(
                    StageRun(
                        document_id=message.document_id,
                        stage=message.stage,
                        attempt=message.attempt,
                        correlation_id=message.correlation_id,
                        started_at=started_at,
                        finished_at=max(started_at, self._clock()),
                        outcome=StageOutcome.SKIPPED,
                    )
                )
        except Exception as exc:
            if not is_connection_error(exc):  # e.g. the document was deleted meanwhile
                logger.warning("stage_skip_not_recorded", error=type(exc).__name__)
                return Disposition.ACK
            logger.error("stage_commit_failed", error=type(exc).__name__)
            return Disposition.REQUEUE
        return Disposition.ACK

    async def _call(self, handler: StageHandler, run: _Run) -> StageResult:
        message = run.message
        context = StageContext(
            stage=message.stage,
            attempt=message.attempt,
            correlation_id=message.correlation_id,
            settings=self._settings,
            lookups=self._lookups,
        )
        limit = self._stage_timeouts[message.stage]
        try:
            if message.stage in MODEL_STAGES:
                async with self._model_lock:
                    result = await self._call_with_timeout(handler, context, run, limit)
            else:
                result = await self._call_with_timeout(handler, context, run, limit)
        except _StageTimeout:
            logger.error("stage_timed_out", timeout_seconds=limit)
            return Retry(STAGE_TIMEOUT, f"the stage took longer than {limit:g} s")
        except StageInterrupted:
            raise
        except Exception as exc:
            # The traceback is rendered without frame locals (see digital_mailroom.log).
            logger.error("stage_handler_raised", error=type(exc).__name__, exc_info=exc)
            return Retry(UNEXPECTED_ERROR, _clean(repr(exc)))
        if not isinstance(result, Advance | Retry | Fail):
            return Fail(INVALID_STAGE_RESULT, f"handler returned {type(result).__name__}")
        if isinstance(result, Advance) and not is_stage_success(message.stage, result.status):
            return Fail(
                INVALID_STAGE_RESULT,
                f"stage {message.stage.value} may not produce status {result.status.value}",
                model=result.model,
            )
        return result

    @staticmethod
    async def _call_with_timeout(
        handler: StageHandler, context: StageContext, run: _Run, limit: float
    ) -> object:
        try:
            async with asyncio.timeout(limit) as scope:
                return await handler(context, run.snapshot)
        except TimeoutError:
            if scope.expired():
                raise _StageTimeout from None
            raise  # the handler's own TimeoutError: an ordinary exception

    # ------------------------------------------------------------------- recording

    async def _record(self, run: _Run, result: StageResult) -> dict[str, Any]:
        """Write `result` in one transaction; return log fields. Raises _StaleWrite."""
        if isinstance(result, Retry):
            exchange = retry_exchange_after(run.message.attempt, result.retry_after)
            if exchange is None:  # retries exhausted
                result = Fail(
                    result.error_code,
                    result.message,
                    model=result.model,
                    http_status=result.http_status,
                )
            else:
                return await self._record_retry(run, result, exchange)
        if isinstance(result, Fail):
            return await self._record_failure(run, result)
        return await self._record_advance(run, result)

    def _stage_run(
        self,
        run: _Run,
        outcome: StageOutcome,
        *,
        model: str | None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> StageRun:
        return StageRun(
            document_id=run.message.document_id,
            stage=run.message.stage,
            attempt=run.message.attempt,
            correlation_id=run.message.correlation_id,
            started_at=run.started_at,
            finished_at=max(run.started_at, self._clock()),
            outcome=outcome,
            error_code=error_code,
            error_message=error_message,
            model=model,
        )

    async def _guarded_update(
        self, session: AsyncSession, run: _Run, values: Mapping[str, Any]
    ) -> _Written:
        """UPDATE the document if it is still as read; return what the event needs."""
        statement = (
            update(Document)
            .where(
                Document.id == run.message.document_id,
                Document.status == run.snapshot.status,
                Document.version == run.message.version,
            )
            .values(**values, version=Document.version + 1)
            .returning(
                Document.version,
                Document.department,
                Document.uploaded_by,
                Document.assignment_version,
            )
            .execution_options(synchronize_session=False)
        )
        row = (await session.execute(statement)).one_or_none()
        if row is None:
            raise _StaleWrite
        return _Written(
            version=row.version,
            department=row.department,
            uploaded_by=row.uploaded_by,
            assignment_version=row.assignment_version,
        )

    @staticmethod
    def _event(run: _Run, status: DocumentStatus, written: _Written) -> DocumentEvent:
        # The guarded UPDATE matched the version the snapshot was read at, so the
        # snapshot's department is the one the document had right before this change.
        return status_changed(
            run.message.document_id,
            status=status,
            version=written.version,
            department=written.department,
            previous_department=run.snapshot.department,
            uploaded_by=written.uploaded_by,
            assignment_version=written.assignment_version,
        )

    async def _record_advance(self, run: _Run, result: Advance) -> dict[str, Any]:
        message = run.message
        values = result.updates.values()
        if "source_text" in values:  # text layers and OCR output may carry NUL characters
            values["source_text"] = values["source_text"].replace("\x00", "")
        async with self._session_factory() as session, session.begin():
            written = await self._guarded_update(
                session, run, {**values, "status": result.status, "failed_stage": None}
            )
            # Findings of later stages describe data this run may have replaced. Only the
            # pipeline's own rows: findings about approved `final` data are kept.
            await session.execute(
                delete(ValidationResult).where(
                    ValidationResult.document_id == message.document_id,
                    ValidationResult.target == FindingTarget.EXTRACTED,
                    ValidationResult.stage.in_(_stage_and_later(message.stage)),
                )
            )
            session.add_all(
                ValidationResult(
                    document_id=message.document_id,
                    stage=message.stage,
                    code=finding.code,
                    kind=finding.kind,
                    field=finding.field,
                    passed=finding.passed,
                    params=dict(finding.params),
                    field_state=finding.field_state,
                )
                for finding in result.findings
            )
            session.add(self._stage_run(run, StageOutcome.OK, model=result.model))
            if message.stage is Stage.EXPORT:
                await self._record_export(
                    session, run, ExportStatus.DELIVERED, http_status=result.http_status
                )
            await enqueue_event(session, self._event(run, result.status, written))
            doc_type = result.updates.doc_type or run.snapshot.doc_type
            following = next_stage(result.status, has_exporter=has_exporter(doc_type))
            if following is Stage.EXPORT:
                # Also creates the `exports` row (`pending`) in this transaction.
                await enqueue_export(
                    session,
                    document_id=message.document_id,
                    correlation_id=message.correlation_id,
                    version=run.new_version,
                )
            elif following is not None:
                await enqueue_stage(
                    session,
                    StageMessage(
                        document_id=message.document_id,
                        stage=following,
                        attempt=1,
                        correlation_id=message.correlation_id,
                        version=run.new_version,
                    ),
                )
        return {
            "outcome": StageOutcome.OK.value,
            "status": result.status.value,
            "next_stage": following.value if following is not None else None,
            "findings": len(result.findings),
        }

    async def _record_retry(self, run: _Run, result: Retry, exchange: str) -> dict[str, Any]:
        message = run.message
        error_message = _clean(result.message)
        async with self._session_factory() as session, session.begin():
            await self._guarded_update(
                session,
                run,
                {"last_error_code": _code(result.error_code), "last_error": error_message},
            )
            session.add(
                self._stage_run(
                    run,
                    StageOutcome.RETRY,
                    model=result.model,
                    error_code=_code(result.error_code),
                    error_message=error_message,
                )
            )
            if message.stage is Stage.EXPORT:
                await self._record_export(
                    session,
                    run,
                    ExportStatus.RETRYING,
                    http_status=result.http_status,
                    error_code=_code(result.error_code),
                    error_message=error_message,
                )
            await enqueue_stage(
                session, message.retried(version=run.new_version), exchange=exchange
            )
        return {
            "outcome": StageOutcome.RETRY.value,
            "error_code": result.error_code,
            "retry_exchange": exchange,
        }

    async def _record_failure(self, run: _Run, result: Fail) -> dict[str, Any]:
        message = run.message
        error_message = _clean(result.message)
        async with self._session_factory() as session, session.begin():
            written = await self._guarded_update(
                session,
                run,
                {
                    "status": DocumentStatus.FAILED,
                    "failed_stage": message.stage,
                    "last_error_code": _code(result.error_code),
                    "last_error": error_message,
                },
            )
            session.add(
                self._stage_run(
                    run,
                    StageOutcome.FAILED,
                    model=result.model,
                    error_code=_code(result.error_code),
                    error_message=error_message,
                )
            )
            if message.stage is Stage.EXPORT:
                await self._record_export(
                    session,
                    run,
                    ExportStatus.FAILED,
                    http_status=result.http_status,
                    error_code=_code(result.error_code),
                    error_message=error_message,
                )
            await enqueue_event(session, self._event(run, DocumentStatus.FAILED, written))
            await enqueue(
                session,
                exchange=DEAD_EXCHANGE,
                routing_key=stage_routing_key(message.stage),
                payload=message,
                headers={ERROR_CODE_HEADER: _code(result.error_code)},
            )
        return {
            "outcome": StageOutcome.FAILED.value,
            "status": DocumentStatus.FAILED.value,
            "error_code": result.error_code,
        }

    async def _record_export(
        self,
        session: AsyncSession,
        run: _Run,
        status: ExportStatus,
        *,
        http_status: int | None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        """Count an `export` attempt in `exports`, in the transaction recording the run."""
        await record_export_attempt(
            session,
            document_id=run.message.document_id,
            status=status,
            at=max(run.started_at, self._clock()),
            http_status=http_status,
            error_code=error_code,
            error_message=error_message,
        )


class _StageTimeout(Exception):
    """The stage timeout expired while the handler ran."""
