"""FastAPI application factory.

Run with `uvicorn digital_mailroom.api.app:create_app --factory`.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from digital_mailroom import __version__
from digital_mailroom.api.health import router as health_router
from digital_mailroom.api.rest import api_router
from digital_mailroom.config import Settings, get_settings
from digital_mailroom.db.session import create_engine
from digital_mailroom.log import configure_logging, get_logger
from digital_mailroom.messaging.connection import BrokerConnection

logger = get_logger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the application. `settings` defaults to the values from the environment."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings)
        broker = BrokerConnection(settings.rabbitmq_url)
        broker.start()  # connects (and reconnects) in the background
        app.state.settings = settings
        app.state.engine = engine
        app.state.broker = broker
        logger.info("api_started", version=__version__, llm_provider=settings.llm_provider)
        try:
            yield
        finally:
            await broker.close()
            await engine.dispose()
            logger.info("api_stopped")

    app = FastAPI(
        title="Digital Mailroom API",
        version=__version__,
        description="Intake, classification and routing of incoming business documents.",
        docs_url="/docs",
        redoc_url=None,
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )
    app.include_router(health_router)
    app.include_router(api_router)
    return app
