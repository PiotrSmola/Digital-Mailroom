import json
import logging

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
