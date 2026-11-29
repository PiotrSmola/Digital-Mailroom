"""Stage worker process: consumes the stage queues of one pool and runs their handlers.

    python -m digital_mailroom.pipeline.worker --pool io     # text, validate, export
    python -m digital_mailroom.pipeline.worker --pool llm    # classify, extract

Pools separate the slow model calls from the quick work: `llm` handles one message at a
time (one request to the model at once, so its memory is never shared), `io` up to ten.
Only stages with a handler (`pipeline.stages.build_handlers`) are consumed; in stage 2
there is no exporter yet, so `export` is skipped.

Shutdown (SIGTERM from `docker stop`, SIGINT): the consumers are cancelled, messages
already prefetched but not started are requeued, messages a handler is only holding (a
file waiting for an OCR slot) are given up and requeued too, and the messages being
processed are finished (committed and acknowledged) before the process exits. If
Docker's grace period runs out first, the unacknowledged messages are redelivered and
the status guard keeps that safe.

While the broker link is up and every consumer runs, the worker touches its heartbeat
file (`--heartbeat-file`); the Compose healthcheck reads it via `digital_mailroom.liveness`.
"""

import argparse
import asyncio
import contextlib
import dataclasses
import functools
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

import aio_pika
from aio_pika.abc import AbstractChannel, AbstractIncomingMessage, AbstractQueue, ConsumerTag

from digital_mailroom import __version__
from digital_mailroom.config import Settings, get_settings
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.status import Stage
from digital_mailroom.liveness import DEFAULT_HEARTBEAT_FILE, Heartbeat, stop_on_signals
from digital_mailroom.log import configure_logging, get_logger
from digital_mailroom.messaging.connection import CHANNEL_CLOSE_TIMEOUT_SECONDS, BrokerConnection
from digital_mailroom.messaging.topology import declare_topology
from digital_mailroom.pipeline.runner import StageRunner

# Explicit name: run as `python -m`, __name__ would be "__main__".
logger = get_logger("digital_mailroom.pipeline.worker")

HEARTBEAT_INTERVAL_SECONDS: Final = 5.0
BROKER_CLOSE_TIMEOUT_SECONDS: Final = 5.0
# How long cancelling one consumer on shutdown may take (like closing a channel).
CONSUMER_CANCEL_TIMEOUT_SECONDS: Final = 2.0


@dataclasses.dataclass(frozen=True, slots=True)
class Pool:
    name: str
    stages: tuple[Stage, ...]
    # Messages processed at once by one worker process (and the prefetch of each queue).
    concurrency: int


POOLS: Final[dict[str, Pool]] = {
    "io": Pool("io", (Stage.TEXT, Stage.VALIDATE, Stage.EXPORT), concurrency=10),
    "llm": Pool("llm", (Stage.CLASSIFY, Stage.EXTRACT), concurrency=1),
}


class StageConsumer:
    """Consumes `q.<stage>` for each of `stages` and hands deliveries to the runner.

    Each stage gets its own robust channel, set up through `BrokerConnection.run_setup`
    with `consume()` as the last step. At most `concurrency` deliveries are processed at
    once across all stages (each queue's prefetch is `concurrency` as well).
    """

    def __init__(
        self,
        broker: BrokerConnection,
        runner: StageRunner,
        stages: Sequence[Stage],
        *,
        concurrency: int,
    ) -> None:
        missing = [stage.value for stage in stages if stage not in runner.stages]
        if missing:
            raise ValueError(f"no handler for stage(s): {', '.join(missing)}")
        if concurrency < 1:
            raise ValueError("concurrency must be at least 1")
        self._broker = broker
        self._runner = runner
        self._stages = tuple(stages)
        self._concurrency = concurrency
        self._semaphore = asyncio.Semaphore(concurrency)
        self._channels: list[AbstractChannel] = []
        self._consumers: list[tuple[AbstractQueue, ConsumerTag]] = []
        self._in_flight = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._stopping = False
        self._started = False

    @property
    def started(self) -> bool:
        """Whether every consumer has been set up (and stop() was not called)."""
        return self._started and not self._stopping

    @property
    def in_flight(self) -> int:
        return self._in_flight

    async def start(self) -> None:
        """Set up one consumer per stage; waits for the broker link if it is down."""
        for stage in self._stages:
            if self._stopping:
                return
            await self._broker.run_setup(functools.partial(self._setup, stage))
            logger.info("stage_consumer_started", stage=stage.value)
        self._started = True

    async def _setup(self, stage: Stage, connection: aio_pika.RobustConnection) -> None:
        channel = await connection.channel()
        await channel.set_qos(prefetch_count=self._concurrency)
        topology = await declare_topology(channel)
        queue = topology.stage_queue(stage)
        callback = functools.partial(self._on_message, stage)
        tag = await queue.consume(callback)  # last: a failed setup leaves no consumer
        self._channels.append(channel)
        self._consumers.append((queue, tag))

    async def _on_message(self, stage: Stage, delivery: AbstractIncomingMessage) -> None:
        self._in_flight += 1
        self._idle.clear()
        try:
            async with self._semaphore:
                # Shutdown may have begun while this prefetched delivery waited.
                if self._stopping:
                    await self._requeue(delivery)
                    return
                await self._runner.handle_delivery(stage, delivery)
        finally:
            self._in_flight -= 1
            if self._in_flight == 0:
                self._idle.set()

    @staticmethod
    async def _requeue(delivery: AbstractIncomingMessage) -> None:
        with contextlib.suppress(Exception):  # a closed channel requeues it anyway
            await delivery.nack(requeue=True)

    async def stop(self) -> None:
        """Stop consuming, requeue what has not started, finish what is in progress
        (handlers may give up work that is only waiting: `StageRunner.begin_shutdown`)."""
        self._stopping = True
        self._runner.begin_shutdown()
        # Each broker call is bounded: on a half-dead link they would otherwise wait for
        # the heartbeat timeout and eat Docker's grace period. A consumer that could not
        # be cancelled stops with its channel; its prefetched messages are redelivered.
        for queue, tag in self._consumers:
            try:
                await asyncio.wait_for(queue.cancel(tag), timeout=CONSUMER_CANCEL_TIMEOUT_SECONDS)
            except Exception as exc:
                logger.warning("stage_consumer_cancel_failed", error=type(exc).__name__)
        self._consumers.clear()
        if self._in_flight:
            logger.info("worker_draining", in_flight=self._in_flight)
        await self._idle.wait()
        for channel in self._channels:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(channel.close(), timeout=CHANNEL_CLOSE_TIMEOUT_SECONDS)
        self._channels.clear()


async def _beat(broker: BrokerConnection, consumer: StageConsumer, heartbeat: Heartbeat) -> None:
    while True:
        if broker.is_connected and consumer.started:
            heartbeat.beat()
        await asyncio.sleep(HEARTBEAT_INTERVAL_SECONDS)


def _consumed_stages(pool: Pool, runner: StageRunner) -> list[Stage]:
    stages = [stage for stage in pool.stages if stage in runner.stages]
    for stage in pool.stages:
        if stage not in runner.stages:
            logger.info("stage_not_consumed", stage=stage.value, reason="no_handler")
    return stages


async def run_worker(
    settings: Settings, pool: Pool, *, heartbeat: Heartbeat, stop: asyncio.Event | None = None
) -> int:
    """Run the worker until `stop` is set (by default on SIGTERM / SIGINT)."""
    # Imported here: the handlers pull in the stage code (parsers, model clients), which
    # the rest of this module (and its tests with stub handlers) does not need.
    from digital_mailroom.pipeline.stages import build_handlers

    if stop is None:
        stop = asyncio.Event()
        stop_on_signals(stop)
    engine = create_engine(settings)
    broker = BrokerConnection(settings.rabbitmq_url)
    broker.start()
    runner = StageRunner(
        settings=settings,
        session_factory=create_session_factory(engine),
        handlers=build_handlers(settings),
    )
    stages = _consumed_stages(pool, runner)
    if not stages:
        logger.error("worker_has_nothing_to_do", pool=pool.name)
        await broker.close()
        await engine.dispose()
        return 1
    consumer = StageConsumer(broker, runner, stages, concurrency=pool.concurrency)
    logger.info(
        "worker_started",
        version=__version__,
        pool=pool.name,
        stages=[stage.value for stage in stages],
        concurrency=pool.concurrency,
        llm_provider=settings.llm_provider,
    )
    beat = asyncio.create_task(_beat(broker, consumer, heartbeat), name="heartbeat")
    start = asyncio.create_task(consumer.start(), name="consumer-start")
    stopped = asyncio.create_task(stop.wait(), name="stop")
    exit_code = 0
    try:
        await asyncio.wait({start, stopped}, return_when=asyncio.FIRST_COMPLETED)
        if start.done() and start.exception() is not None:
            logger.error("worker_setup_failed", exc_info=start.exception())
            exit_code = 1
        else:
            await stopped
            logger.info("worker_stopping", in_flight=consumer.in_flight)
    finally:
        for task in (start, stopped, beat):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        heartbeat.clear()
        await consumer.stop()
        try:
            await asyncio.wait_for(broker.close(), timeout=BROKER_CLOSE_TIMEOUT_SECONDS)
        except Exception as exc:
            logger.warning("broker_close_failed", error=repr(exc))
        await engine.dispose()
        logger.info("worker_stopped", pool=pool.name)
    return exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m digital_mailroom.pipeline.worker")
    parser.add_argument("--pool", choices=sorted(POOLS), required=True)
    parser.add_argument(
        "--heartbeat-file",
        type=Path,
        default=DEFAULT_HEARTBEAT_FILE,
        help="file touched while the worker is healthy (default: %(default)s)",
    )
    args = parser.parse_args(argv)
    settings = get_settings()
    configure_logging(settings.log_level)
    return asyncio.run(
        run_worker(settings, POOLS[args.pool], heartbeat=Heartbeat(args.heartbeat_file))
    )


if __name__ == "__main__":
    sys.exit(main())
