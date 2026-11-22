"""Shared fixtures.

Integration tests talk to the throwaway PostgreSQL and RabbitMQ from compose.test.yaml;
connection settings come from the environment of the `tests` service.
"""

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI

from digital_mailroom.api.app import create_app
from digital_mailroom.config import Settings, get_settings


@pytest.fixture(scope="session")
def settings() -> Settings:
    return get_settings()


@pytest.fixture
async def app(settings: Settings) -> AsyncIterator[FastAPI]:
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
        yield http
