"""The outbox relay: publishes committed outbox rows to RabbitMQ.

    python -m digital_mailroom.messaging.relay

One pass takes a small batch of unpublished rows in its own transaction::

    SELECT ... FROM outbox WHERE published_at IS NULL
    ORDER BY attempts, id LIMIT :batch FOR UPDATE SKIP LOCKED

publishes them one by one on a channel with publisher confirms (persistent,
`content_type=application/json`, `message_id="outbox-<id>"`, the payload's
`correlation_id` when it has one, the row's headers), and sets `published_at` in the same
transaction. `SKIP LOCKED` lets several relays run side by side without publishing a row
twice; a relay that dies after publishing but before its commit leaves the rows
unpublished, so they go out again (at least once; consumers are idempotent).

A publish that fails (no confirm, the link dropped, the broker refused it) increments the
row's `attempts`, keeps the error in `last_error` and ends the pass; the row stays
unpublished. Ordering by `attempts` first lets rows that never failed overtake one that
keeps failing, so a single bad row cannot block the outbox. A row naming an exchange the
topology does not have (only possible by bypassing `messaging.outbox`) is recorded the
same way but then left alone until the relay restarts. While the broker link is down the
relay does not touch the outbox at all.

When a pass finds nothing to do the relay waits, doubling the pause from
`idle_interval` up to `max_idle_interval`; a full batch is followed at once by the next.
"""

import argparse
import asyncio
import contextlib
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

import aio_pika
from aio_pika.abc import AbstractChannel, AbstractExchange
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom import __version__
from digital_mailroom.config import Settings, get_settings
from digital_mailroom.db.models import OutboxMessage
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.liveness import DEFAULT_HEARTBEAT_FILE, Heartbeat, stop_on_signals
from digital_mailroom.log import configure_logging, get_logger
from digital_mailroom.messaging.connection import CHANNEL_CLOSE_TIMEOUT_SECONDS, BrokerConnection
from digital_mailroom.messaging.messages import JSON_CONTENT_TYPE, utc_now
from digital_mailroom.messaging.topology import ALL_EXCHANGES, declare_topology

# Explicit name: run as `python -m`, __name__ would be "__main__".
logger = get_logger("digital_mailroom.messaging.relay")

DEFAULT_BATCH_SIZE: Final = 100
DEFAULT_IDLE_INTERVAL_SECONDS: Final = 0.2
DEFAULT_MAX_IDLE_INTERVAL_SECONDS: Final = 2.0
DEFAULT_ERROR_BACKOFF_SECONDS: Final = 2.0
DEFAULT_PUBLISH_TIMEOUT_SECONDS: Final = 10.0
# How long to wait for the broker link before looking at `stop` again.
BROKER_WAIT_SECONDS: Final = 1.0
SHUTDOWN_TIMEOUT_SECONDS: Final = 10.0
MAX_LAST_ERROR_LENGTH: Final = 500


def message_id(row_id: int) -> str:
    return f"outbox-{row_id}"


def _error_text(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
    return text if len(text) <= MAX_LAST_ERROR_LENGTH else text[: MAX_LAST_ERROR_LENGTH - 3] + "..."


def build_message(row: OutboxMessage) -> aio_pika.Message:
    """The AMQP message for an outbox row."""
    payload: Mapping[str, Any] = row.payload
    correlation_id = payload.get("correlation_id")
    return aio_pika.Message(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(),
        content_type=JSON_CONTENT_TYPE,
        content_encoding="utf-8",
        delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        message_id=message_id(row.id),
        correlation_id=str(correlation_id) if correlation_id is not None else None,
        headers=dict(row.headers or {}),
        timestamp=row.created_at,
    )


class UnknownExchangeError(Exception):
    """The row names an exchange the topology does not have (never published)."""


class OutboxRelay:
    """Publishes outbox rows; see the module documentation."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        broker: BrokerConnection,
        *,
        batch_size: int = DEFAULT_BATCH_SIZE,
        idle_interval: float = DEFAULT_IDLE_INTERVAL_SECONDS,
        max_idle_interval: float = DEFAULT_MAX_IDLE_INTERVAL_SECONDS,
        error_backoff: float = DEFAULT_ERROR_BACKOFF_SECONDS,
        publish_timeout: float = DEFAULT_PUBLISH_TIMEOUT_SECONDS,
        heartbeat: Heartbeat | None = None,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        self._session_factory = session_factory
        self._broker = broker
        self._batch_size = batch_size
        self._idle_interval = idle_interval
        self._max_idle_interval = max(idle_interval, max_idle_interval)
        self._error_backoff = error_backoff
        self._publish_timeout = publish_timeout
        self._heartbeat = heartbeat or Heartbeat(None)
        self._channel: AbstractChannel | None = None
        self._exchanges: dict[str, AbstractExchange] = {}
        # Rows that can never be published (unknown exchange): skipped until a restart.
        self._unpublishable: set[int] = set()
        self.published_total = 0

    # -------------------------------------------------------------------- channel

    async def _ensure_exchanges(self) -> Mapping[str, AbstractExchange]:
        channel = self._channel
        if channel is not None and not channel.is_closed:
            return self._exchanges

        async def setup(connection: aio_pika.RobustConnection) -> AbstractChannel:
            opened = await connection.channel(publisher_confirms=True)
            topology = await declare_topology(opened)
            self._exchanges = dict(topology.exchanges)
            return opened

        self._channel = await self._broker.run_setup(setup)
        return self._exchanges

    async def _drop_channel(self) -> None:
        channel, self._channel = self._channel, None
        self._exchanges = {}
        if channel is not None:
            # Bounded: a close on a half-dead link must not hold up the next pass or the
            # shutdown (the broker drops the channel with the connection anyway).
            with contextlib.suppress(Exception):
                await asyncio.wait_for(channel.close(), timeout=CHANNEL_CLOSE_TIMEOUT_SECONDS)

    # ----------------------------------------------------------------------- pass

    async def run_once(self) -> tuple[int, int]:
        """Publish one batch. Returns (rows selected, rows published).

        Database errors propagate (nothing was marked); broker errors are recorded on the
        row that failed and end the pass.
        """
        exchanges = await self._ensure_exchanges()
        failed = False
        async with self._session_factory() as session, session.begin():
            statement = (
                select(OutboxMessage)
                .where(OutboxMessage.published_at.is_(None))
                .order_by(OutboxMessage.attempts, OutboxMessage.id)
                .limit(self._batch_size)
                .with_for_update(skip_locked=True)
            )
            if self._unpublishable:
                statement = statement.where(OutboxMessage.id.not_in(self._unpublishable))
            rows = list((await session.scalars(statement)).all())
            published = 0
            for row in rows:
                try:
                    exchange = exchanges.get(row.exchange)
                    if exchange is None or row.exchange not in ALL_EXCHANGES:
                        raise UnknownExchangeError(f"unknown exchange {row.exchange!r}")
                    await exchange.publish(
                        build_message(row),
                        routing_key=row.routing_key,
                        mandatory=False,
                        timeout=self._publish_timeout,
                    )
                except Exception as exc:
                    row.attempts += 1
                    row.last_error = _error_text(exc)
                    logger.warning(
                        "outbox_publish_failed",
                        outbox_id=row.id,
                        exchange=row.exchange,
                        routing_key=row.routing_key,
                        attempts=row.attempts,
                        error=type(exc).__name__,
                    )
                    if isinstance(exc, UnknownExchangeError):
                        # A bug, not an outage: never retried by this process (the row
                        # stays in the table for diagnosis); the others still go out.
                        self._unpublishable.add(row.id)
                        continue
                    failed = True
                    break
                row.published_at = utc_now()
                published += 1
        if failed:
            await self._drop_channel()  # start the next pass on a fresh channel
        self.published_total += published
        return len(rows), published

    async def run(self, stop: asyncio.Event) -> None:
        """Publish until `stop` is set; the batch in progress is finished first."""
        idle = self._idle_interval
        while not stop.is_set():
            if not self._broker.is_connected:
                await self._broker.wait_connected(BROKER_WAIT_SECONDS)
                continue
            try:
                selected, published = await self.run_once()
            except Exception as exc:
                logger.error("outbox_pass_failed", error=type(exc).__name__)
                await self._wait(stop, self._error_backoff)
                continue
            self._heartbeat.beat()
            if published:
                logger.debug("outbox_published", rows=published)
            if published < selected:  # the broker refused something: give it a moment
                await self._wait(stop, self._error_backoff)
            elif selected >= self._batch_size:
                idle = self._idle_interval  # more is waiting: go on at once
            elif selected:
                idle = self._idle_interval
                await self._wait(stop, idle)
            else:
                await self._wait(stop, idle)
                idle = min(idle * 2, self._max_idle_interval)
        await self._drop_channel()

    @staticmethod
    async def _wait(stop: asyncio.Event, seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=seconds)


async def run_relay(
    settings: Settings, *, heartbeat: Heartbeat, stop: asyncio.Event | None = None
) -> int:
    """Run the relay until `stop` is set (by default on SIGTERM / SIGINT)."""
    if stop is None:
        stop = asyncio.Event()
        stop_on_signals(stop)
    engine = create_engine(settings)
    broker = BrokerConnection(settings.rabbitmq_url)
    broker.start()
    relay = OutboxRelay(create_session_factory(engine), broker, heartbeat=heartbeat)
    logger.info("relay_started", version=__version__)
    task = asyncio.create_task(relay.run(stop), name="outbox-relay")
    stopped = asyncio.create_task(stop.wait(), name="stop")
    exit_code = 0
    try:
        await asyncio.wait({task, stopped}, return_when=asyncio.FIRST_COMPLETED)
        if task.done() and task.exception() is not None:
            logger.error("relay_crashed", exc_info=task.exception())
            exit_code = 1
        else:
            # Let the batch in progress commit; a relay stuck waiting for the broker is
            # cancelled (its open transaction rolls back, the rows stay unpublished).
            try:
                await asyncio.wait_for(task, timeout=SHUTDOWN_TIMEOUT_SECONDS)
            except TimeoutError:
                logger.warning("relay_stop_timeout")
    finally:
        for pending in (task, stopped):
            pending.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await pending
        heartbeat.clear()
        try:
            await asyncio.wait_for(broker.close(), timeout=SHUTDOWN_TIMEOUT_SECONDS)
        except Exception as exc:
            logger.warning("broker_close_failed", error=repr(exc))
        await engine.dispose()
        logger.info("relay_stopped", published=relay.published_total)
    return exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m digital_mailroom.messaging.relay")
    parser.add_argument(
        "--heartbeat-file",
        type=Path,
        default=DEFAULT_HEARTBEAT_FILE,
        help="file touched after every successful pass (default: %(default)s)",
    )
    args = parser.parse_args(argv)
    settings = get_settings()
    configure_logging(settings.log_level)
    return asyncio.run(run_relay(settings, heartbeat=Heartbeat(args.heartbeat_file)))


if __name__ == "__main__":
    sys.exit(main())
