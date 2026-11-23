"""`GET /health`: readiness of the API and the services it depends on."""

import asyncio
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from digital_mailroom import __version__
from digital_mailroom.log import get_logger
from digital_mailroom.messaging.connection import BrokerConnection

DATABASE_TIMEOUT_SECONDS = 3.0
# The broker link is kept open by the app; the check only waits briefly for it to be up
# (e.g. right after startup) instead of opening a new connection per request.
BROKER_TIMEOUT_SECONDS = 2.0

logger = get_logger(__name__)
router = APIRouter(tags=["health"])


class CheckStatus(StrEnum):
    OK = "ok"
    ERROR = "error"


class DependencyCheck(BaseModel):
    status: CheckStatus
    # Short, non-sensitive reason code (exception class name, "timeout", "disconnected").
    error: str | None = None


class HealthReport(BaseModel):
    status: CheckStatus
    version: str
    checks: dict[str, DependencyCheck]


class BrokerDisconnectedError(Exception):
    """The application's broker connection is not established (yet, or any more)."""


async def check_database(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


async def check_broker(broker: BrokerConnection) -> None:
    if not await broker.wait_connected(wait_seconds=BROKER_TIMEOUT_SECONDS):
        raise BrokerDisconnectedError


async def _run_check(
    name: str, probe: Callable[[], Awaitable[None]], limit_seconds: float
) -> DependencyCheck:
    try:
        await asyncio.wait_for(probe(), timeout=limit_seconds)
    except TimeoutError:
        logger.warning("health_check_failed", dependency=name, error="timeout")
        return DependencyCheck(status=CheckStatus.ERROR, error="timeout")
    except BrokerDisconnectedError:
        logger.warning("health_check_failed", dependency=name, error="disconnected")
        return DependencyCheck(status=CheckStatus.ERROR, error="disconnected")
    except Exception as exc:  # any failure means "not ready"; the reason is logged
        logger.warning("health_check_failed", dependency=name, error=repr(exc))
        return DependencyCheck(status=CheckStatus.ERROR, error=type(exc).__name__)
    return DependencyCheck(status=CheckStatus.OK)


def _engine(request: Request) -> AsyncEngine:
    engine: AsyncEngine = request.app.state.engine
    return engine


def _broker(request: Request) -> BrokerConnection:
    broker: BrokerConnection = request.app.state.broker
    return broker


@router.get(
    "/health",
    response_model=HealthReport,
    summary="Service health",
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": HealthReport}},
)
async def health(
    response: Response,
    engine: Annotated[AsyncEngine, Depends(_engine)],
    broker: Annotated[BrokerConnection, Depends(_broker)],
) -> HealthReport:
    """Report whether the API can reach PostgreSQL and RabbitMQ.

    Returns 200 when every dependency answers and 503 otherwise, so container
    healthchecks and load balancers can use the status code alone.
    """
    database, broker_check = await asyncio.gather(
        _run_check("database", lambda: check_database(engine), DATABASE_TIMEOUT_SECONDS),
        # A little longer than the broker wait, so it reports "disconnected", not "timeout".
        _run_check("broker", lambda: check_broker(broker), BROKER_TIMEOUT_SECONDS + 1),
    )
    checks = {"database": database, "broker": broker_check}
    healthy = all(check.status is CheckStatus.OK for check in checks.values())
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthReport(
        status=CheckStatus.OK if healthy else CheckStatus.ERROR,
        version=__version__,
        checks=checks,
    )
