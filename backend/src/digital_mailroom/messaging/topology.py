"""RabbitMQ topology: exchanges, queues and bindings, declared idempotently by the app.

    pipeline   (direct)  --stage.<name>-->  q.<name>        one durable queue per stage
    retry.5s   (fanout)  -->  q.retry.5s   (TTL 5 s,   dead-letter to `pipeline`)
    retry.30s  (fanout)  -->  q.retry.30s  (TTL 30 s,  dead-letter to `pipeline`)
    retry.120s (fanout)  -->  q.retry.120s (TTL 120 s, dead-letter to `pipeline`)
    dead       (fanout)  -->  q.dead       (TTL 7 days)
    events     (topic)       no queue here; each API instance binds its own exclusive one

Retries need no plugin: a message published to `retry.Xs` waits in its queue until the
TTL expires and is then dead-lettered back to `pipeline` with its original routing key
(no `x-dead-letter-routing-key` is set), so it returns to the stage it came from.
A stage queue dead-letters messages a consumer rejects without requeueing (an
unparseable body) to `dead`, so nothing is dropped silently.

Every process that publishes or consumes calls `declare_topology(channel)` at start-up.
Declarations are idempotent as long as the arguments below do not change; changing an
argument of an existing queue makes RabbitMQ refuse the declaration (PRECONDITION_FAILED),
so such a change needs the queue deleted first (or a new queue name).
"""

import dataclasses
from collections.abc import Mapping
from typing import Final

import aio_pika
from aio_pika.abc import AbstractChannel, AbstractExchange, AbstractQueue
from pamqp.common import Arguments

from digital_mailroom.domain.status import Stage

PIPELINE_EXCHANGE: Final = "pipeline"
DEAD_EXCHANGE: Final = "dead"
EVENTS_EXCHANGE: Final = "events"
DEAD_QUEUE: Final = "q.dead"
DEAD_LETTER_TTL_MS: Final = 7 * 24 * 60 * 60 * 1000

# Delay before each retry, in order: after the 1st failed attempt wait 5 s, after the
# 2nd 30 s, after the 3rd 120 s; a 4th failure is final (FAILED).
RETRY_DELAYS_SECONDS: Final[tuple[int, ...]] = (5, 30, 120)
MAX_RETRIES: Final = len(RETRY_DELAYS_SECONDS)
MAX_ATTEMPTS: Final = MAX_RETRIES + 1


def stage_routing_key(stage: Stage) -> str:
    return f"stage.{stage.value}"


def stage_queue(stage: Stage) -> str:
    return f"q.{stage.value}"


def retry_exchange(delay_seconds: int) -> str:
    return f"retry.{delay_seconds}s"


def retry_queue(delay_seconds: int) -> str:
    return f"q.retry.{delay_seconds}s"


RETRY_EXCHANGES: Final[tuple[str, ...]] = tuple(retry_exchange(d) for d in RETRY_DELAYS_SECONDS)
ALL_EXCHANGES: Final[frozenset[str]] = frozenset(
    {PIPELINE_EXCHANGE, DEAD_EXCHANGE, EVENTS_EXCHANGE, *RETRY_EXCHANGES}
)


def retry_exchange_for(attempt: int) -> str | None:
    """Where to send a message whose attempt number `attempt` just failed (retryably).

    Attempt 1 -> `retry.5s`, 2 -> `retry.30s`, 3 -> `retry.120s`; None once retries are
    exhausted (attempt >= MAX_ATTEMPTS): the document goes to FAILED and a copy of the
    message to `dead`. The retried message carries `attempt + 1`.
    """
    if attempt < 1:
        raise ValueError(f"attempt numbers start at 1, got {attempt}")
    if attempt > MAX_RETRIES:
        return None
    return retry_exchange(RETRY_DELAYS_SECONDS[attempt - 1])


@dataclasses.dataclass(frozen=True, slots=True)
class Topology:
    """What `declare_topology` declared, by name, on the channel it was given."""

    exchanges: Mapping[str, AbstractExchange]
    queues: Mapping[str, AbstractQueue]

    def stage_queue(self, stage: Stage) -> AbstractQueue:
        return self.queues[stage_queue(stage)]


async def declare_topology(channel: AbstractChannel) -> Topology:
    """Declare every exchange, queue and binding on `channel`. Safe to call repeatedly.

    Use a robust channel (`await connection.channel()` on the robust connection): aio-pika
    then re-declares all of it after a reconnect.
    """
    exchanges: dict[str, AbstractExchange] = {}
    queues: dict[str, AbstractQueue] = {}

    async def exchange(name: str, kind: aio_pika.ExchangeType) -> AbstractExchange:
        declared = await channel.declare_exchange(name, kind, durable=True)
        exchanges[name] = declared
        return declared

    async def queue(name: str, arguments: Arguments) -> AbstractQueue:
        declared = await channel.declare_queue(name, durable=True, arguments=arguments)
        queues[name] = declared
        return declared

    pipeline = await exchange(PIPELINE_EXCHANGE, aio_pika.ExchangeType.DIRECT)
    dead = await exchange(DEAD_EXCHANGE, aio_pika.ExchangeType.FANOUT)
    await exchange(EVENTS_EXCHANGE, aio_pika.ExchangeType.TOPIC)

    dead_queue = await queue(DEAD_QUEUE, {"x-message-ttl": DEAD_LETTER_TTL_MS})
    await dead_queue.bind(dead)

    for stage in Stage:
        stage_q = await queue(stage_queue(stage), {"x-dead-letter-exchange": DEAD_EXCHANGE})
        await stage_q.bind(pipeline, routing_key=stage_routing_key(stage))

    for delay in RETRY_DELAYS_SECONDS:
        retry = await exchange(retry_exchange(delay), aio_pika.ExchangeType.FANOUT)
        waiting = await queue(
            retry_queue(delay),
            {"x-message-ttl": delay * 1000, "x-dead-letter-exchange": PIPELINE_EXCHANGE},
        )
        await waiting.bind(retry)

    return Topology(exchanges=exchanges, queues=queues)
