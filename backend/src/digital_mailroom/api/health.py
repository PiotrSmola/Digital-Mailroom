"""`GET /health`: readiness of the API and the services it depends on."""

import asyncio
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Annotated

import aio_pika
from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from digital_mailroom import __version__
from digital_mailroom.config import Settings
from digital_mailroom.log import get_logger

CHECK_TIMEOUT_SECONDS = 3.0

logger = get_logger(__name__)
router = APIRouter(tags=["health"])


class CheckStatus(StrEnum):
    OK = "ok"
    ERROR = "error"


class DependencyCheck(BaseModel):
    status: CheckStatus
    # Short, non-sensitive reason code (exception class name or "timeout").
    error: str | None = None


class HealthReport(BaseModel):
    status: CheckStatus
    version: str
    checks: dict[str, DependencyCheck]


async def check_database(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


async def check_broker(settings: Settings) -> None:
    connection = await aio_pika.connect(settings.rabbitmq_url, timeout=CHECK_TIMEOUT_SECONDS)
    await connection.close()


async def _run_check(name: str, probe: Callable[[], Awaitable[None]]) -> DependencyCheck:
    try:
        await asyncio.wait_for(probe(), timeout=CHECK_TIMEOUT_SECONDS)
    except TimeoutError:
        logger.warning("health_check_failed", dependency=name, error="timeout")
        return DependencyCheck(status=CheckStatus.ERROR, error="timeout")
    except Exception as exc:  # any failure means "not ready"; the reason is logged
        logger.warning("health_check_failed", dependency=name, error=repr(exc))
        return DependencyCheck(status=CheckStatus.ERROR, error=type(exc).__name__)
    return DependencyCheck(status=CheckStatus.OK)


def _engine(request: Request) -> AsyncEngine:
    engine: AsyncEngine = request.app.state.engine
    return engine


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


@router.get(
    "/health",
    response_model=HealthReport,
    summary="Service health",
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": HealthReport}},
)
async def health(
    response: Response,
    engine: Annotated[AsyncEngine, Depends(_engine)],
    settings: Annotated[Settings, Depends(_settings)],
) -> HealthReport:
    """Report whether the API can reach PostgreSQL and RabbitMQ.

    Returns 200 when every dependency answers and 503 otherwise, so container
    healthchecks and load balancers can use the status code alone.
    """
    database, broker = await asyncio.gather(
        _run_check("database", lambda: check_database(engine)),
        _run_check("broker", lambda: check_broker(settings)),
    )
    checks = {"database": database, "broker": broker}
    healthy = all(check.status is CheckStatus.OK for check in checks.values())
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthReport(
        status=CheckStatus.OK if healthy else CheckStatus.ERROR,
        version=__version__,
        checks=checks,
    )
