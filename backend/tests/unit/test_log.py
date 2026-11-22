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


@pytest.mark.usefixtures("restore_logging")
def test_broker_client_loggers_are_quietened() -> None:
    configure_logging("INFO")

    # aiormq reports every failed attempt at ERROR; aio-pika adds an INFO line per drop.
    assert logging.getLogger("aiormq.connection").getEffectiveLevel() == logging.CRITICAL
    assert logging.getLogger("aio_pika.robust_connection").getEffectiveLevel() == logging.WARNING
    assert not logging.getLogger("aiormq.connection").isEnabledFor(logging.ERROR)
    assert not logging.getLogger("aio_pika.robust_connection").isEnabledFor(logging.INFO)
    assert logging.getLogger("aio_pika.robust_connection").isEnabledFor(logging.WARNING)


@pytest.mark.usefixtures("restore_logging")
def test_application_info_logs_still_come_through(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")

    get_logger("digital_mailroom.messaging.connection").info("broker_connected")

    assert _last_json_line(capsys.readouterr().out)["event"] == "broker_connected"
