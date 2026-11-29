"""Write messages to the transactional outbox (never publish directly).

Whoever changes a document also records the messages that change implies (the next
stage, a retry, an event) with these helpers, in the same session and transaction. The
outbox relay publishes committed rows later; a crash before the commit loses both the
change and its messages, a crash after it loses neither.

The helpers only add rows to the caller's transaction: they never commit, never touch
the broker and never open a session of their own.
"""

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.db.models import OutboxMessage
from digital_mailroom.messaging.messages import DocumentEvent, StageMessage
from digital_mailroom.messaging.topology import (
    ALL_EXCHANGES,
    EVENTS_EXCHANGE,
    PIPELINE_EXCHANGE,
    stage_routing_key,
)


async def enqueue(
    session: AsyncSession,
    *,
    exchange: str,
    routing_key: str,
    payload: BaseModel | Mapping[str, Any],
    headers: Mapping[str, Any] | None = None,
) -> OutboxMessage:
    """Add one message to the outbox in the caller's transaction and return its row.

    `exchange` must be one of `messaging.topology.ALL_EXCHANGES`. A Pydantic `payload` is
    stored as `model_dump(mode="json")`; a mapping must already be JSON-compatible.
    The row is flushed, so its `id` is set; it becomes visible to the relay on commit.
    """
    if exchange not in ALL_EXCHANGES:
        raise ValueError(f"unknown exchange {exchange!r}")
    if not routing_key:
        raise ValueError("routing_key must not be empty")
    body = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else dict(payload)
    row = OutboxMessage(
        exchange=exchange,
        routing_key=routing_key,
        payload=body,
        headers=dict(headers or {}),
    )
    session.add(row)
    await session.flush()
    return row


async def enqueue_stage(
    session: AsyncSession, message: StageMessage, *, exchange: str = PIPELINE_EXCHANGE
) -> OutboxMessage:
    """Queue `message` for its stage: on `pipeline`, or on a `retry.*` exchange for a retry.

    The routing key is always the stage's (`stage.<name>`), so a retried message returns
    to the same stage when its wait expires.
    """
    return await enqueue(
        session,
        exchange=exchange,
        routing_key=stage_routing_key(message.stage),
        payload=message,
    )


async def enqueue_event(session: AsyncSession, event: DocumentEvent) -> OutboxMessage:
    """Queue a document event on `events` (routing key = the event type)."""
    return await enqueue(
        session, exchange=EVENTS_EXCHANGE, routing_key=event.routing_key, payload=event
    )
