"""Structured JSON logging for every process (API, one-shot tools, later the workers).

structlog renders one JSON object per line on stdout. Records from the standard library
(uvicorn, SQLAlchemy, aio-pika) go through the same renderer, so `docker compose logs`
shows a single consistent format.
"""

import logging
import sys
from http import HTTPStatus
from typing import Any

import structlog
from structlog.tracebacks import ExceptionDictTransformer

_QUIET_ACCESS_PATHS = frozenset({"/health"})
_ACCESS_ARGS_LENGTH = 5

_exception_renderer = structlog.processors.ExceptionRenderer(
    ExceptionDictTransformer(show_locals=False)
)


class _HealthAccessFilter(logging.Filter):
    """Drop successful health-check lines from the uvicorn access log.

    Compose polls `/health` every few seconds; logging each poll would bury real traffic.
    Failed checks are still logged.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        # uvicorn formats access lines from (client, method, path, http_version, status).
        args = record.args
        if isinstance(args, tuple) and len(args) == _ACCESS_ARGS_LENGTH:
            path, status = args[2], args[4]
            if path in _QUIET_ACCESS_PATHS and status == HTTPStatus.OK:
                return False
        return True


def configure_logging(level: str = "INFO") -> None:
    """Route structlog and standard-library logging to a JSON renderer on stdout."""
    shared_processors: list[structlog.typing.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
    ]

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            *shared_processors,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            # Structured tracebacks for both structlog and standard-library records
            # (uvicorn's "Exception in ASGI application" included). Frame locals are never
            # rendered: they can hold secrets such as the database password passed to
            # asyncpg.connect().
            _exception_renderer,
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ],
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)

    # uvicorn installs its own handlers before importing the app; hand its records to root.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
    # A failed broker connect attempt is reported by aiormq (ERROR), and by aio-pika twice
    # (INFO "closed, reconnecting" and WARNING "attempt failed"). Keep only aio-pika's
    # warning, which carries the reason; together with the reconnect back-off in
    # messaging.connection an outage logs a few lines a minute instead of three every 5 s.
    logging.getLogger("aiormq.connection").setLevel(logging.CRITICAL)
    logging.getLogger("aio_pika.robust_connection").setLevel(logging.WARNING)

    access_logger = logging.getLogger("uvicorn.access")
    for existing in list(access_logger.filters):
        if isinstance(existing, _HealthAccessFilter):
            access_logger.removeFilter(existing)
    access_logger.addFilter(_HealthAccessFilter())


def get_logger(name: str | None = None, **initial_values: Any) -> structlog.stdlib.BoundLogger:
    """Return a structlog logger bound to `name`."""
    logger: structlog.stdlib.BoundLogger = structlog.stdlib.get_logger(name, **initial_values)
    return logger
