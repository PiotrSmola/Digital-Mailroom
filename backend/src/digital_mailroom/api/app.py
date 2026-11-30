"""FastAPI application factory.

Run with `uvicorn digital_mailroom.api.app:create_app --factory`.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.middleware.trustedhost import TrustedHostMiddleware

from digital_mailroom import __version__
from digital_mailroom.api.errors import install_error_handlers
from digital_mailroom.api.graphql import create_graphql_router
from digital_mailroom.api.health import router as health_router
from digital_mailroom.api.origin import OriginCheckMiddleware
from digital_mailroom.api.rest import api_router
from digital_mailroom.api.ws import router as ws_router
from digital_mailroom.config import Settings, get_settings
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.log import configure_logging, get_logger
from digital_mailroom.messaging.connection import BrokerConnection

logger = get_logger(__name__)

SHUTDOWN_TIMEOUT_SECONDS = 5.0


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
        app.state.session_factory = create_session_factory(engine)
        app.state.broker = broker
        logger.info("api_started", version=__version__, llm_provider=settings.llm_provider)
        try:
            yield
        finally:
            # Each resource is released on its own: a hanging or failing broker close
            # must not keep the database pool open (or block shutdown forever).
            try:
                await asyncio.wait_for(broker.close(), timeout=SHUTDOWN_TIMEOUT_SECONDS)
            except Exception as exc:  # shutdown continues whatever happened
                logger.warning("broker_close_failed", error=repr(exc))
            finally:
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
    app.state.settings = settings
    # Every error has the contract's `{code, details?}` body (`api/errors.py`).
    install_error_handlers(app)
    # Middleware runs outermost-last-added: the Host check first, then the Origin check.
    # Refuse cross-site POSTs (403 origin_not_allowed) before any route runs.
    app.add_middleware(OriginCheckMiddleware, settings=settings)
    # Reject requests whose Host header is not ours (400) instead of reflecting it into
    # redirects and absolute URLs (e.g. /docs/ -> http://evil.example/docs).
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    app.include_router(health_router)
    app.include_router(api_router)
    app.include_router(create_graphql_router())  # POST /graphql (api/graphql/)
    # WebSocket /ws; its lifespan runs inside the one above (the broker exists by then).
    app.include_router(ws_router)
    return app
