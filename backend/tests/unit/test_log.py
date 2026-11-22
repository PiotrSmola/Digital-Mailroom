import json
import logging
from collections.abc import Iterator

import pytest

from digital_mailroom.log import configure_logging, get_logger

SECRET = "frame-local-secret-value"  # noqa: S105


def _fail_with_secret_in_locals() -> None:
    password = SECRET
    raise ConnectionError(f"cannot connect ({len(password)} chars)")


def _last_json_line(output: str) -> dict[str, object]:
    line = [text for text in output.splitlines() if text.strip()][-1]
    record: dict[str, object] = json.loads(line)
    return record


@pytest.mark.parametrize("source", ["structlog", "stdlib"])
def test_exception_logs_are_structured_and_never_contain_frame_locals(
    capsys: pytest.CaptureFixture[str], source: str
) -> None:
    configure_logging("INFO")
    try:
        _fail_with_secret_in_locals()
    except ConnectionError:
        if source == "structlog":
            get_logger("test").exception("boom")
        else:
            # The path uvicorn uses for "Exception in ASGI application".
            logging.getLogger("uvicorn.error").exception("boom")

    output = capsys.readouterr().out
    assert SECRET not in output
    record = _last_json_line(output)
    assert record["event"] == "boom"
    assert isinstance(record["exception"], list)
    assert "ConnectionError" in json.dumps(record["exception"])


@pytest.fixture
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    names = ("aiormq.connection", "aio_pika.robust_connection")
    levels = {name: logging.getLogger(name).level for name in names}
    try:
        yield
    finally:
        root.handlers, root.level = handlers, level
        for name, saved in levels.items():
            logging.getLogger(name).setLevel(saved)


def _record(name: str, level: int, msg: str) -> logging.LogRecord:
    return logging.LogRecord(name, level, __file__, 1, msg, (), None)


@pytest.mark.usefixtures("restore_logging")
def test_broker_client_loggers_keep_their_level_and_only_drop_per_attempt_noise() -> None:
    configure_logging("INFO")
    aiormq = logging.getLogger("aiormq.connection")
    aio_pika = logging.getLogger("aio_pika.robust_connection")

    # Levels are untouched: forced closes, resource alarms, heartbeat problems still log.
    assert aiormq.isEnabledFor(logging.WARNING)
    assert aio_pika.isEnabledFor(logging.INFO)

    def passes(logger: logging.Logger, level: int, msg: str) -> bool:
        return logger.filter(_record(logger.name, level, msg)) is not False

    assert not passes(aiormq, logging.ERROR, "error when creating transport: %r")
    assert passes(aiormq, logging.WARNING, "Connection %r was blocked by: %r")
    assert not passes(aio_pika, logging.INFO, "Connection to %s closed. Reconnecting after %r s.")
    # The per-attempt warning is rate-limited: the first passes, a repeat right after not.
    attempt = 'Connection attempt to "%s" failed: %s. Reconnecting after %r seconds.'
    assert passes(aio_pika, logging.WARNING, attempt)
    assert not passes(aio_pika, logging.WARNING, attempt)


@pytest.mark.usefixtures("restore_logging")
def test_application_info_logs_still_come_through(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")

    get_logger("digital_mailroom.messaging.connection").info("broker_connected")

    assert _last_json_line(capsys.readouterr().out)["event"] == "broker_connected"
