"""Liveness and shutdown helpers for the long-running background processes (workers, relay).

A process that is working touches a heartbeat file every few seconds; the Compose
healthcheck asks whether that file is fresh:

    python -m digital_mailroom.liveness /tmp/heartbeat --max-age 30

exits 0 when the file was touched within the last 30 seconds and 1 otherwise. A process
only beats while it can do its job (broker link up, consumers running; for the relay, a
pass over the outbox succeeded), so a stale file means "stuck or cut off", not only
"crashed".
"""

import argparse
import asyncio
import contextlib
import signal
import sys
import time
from pathlib import Path
from typing import Final

DEFAULT_HEARTBEAT_FILE: Final = Path("/tmp/heartbeat")  # noqa: S108 - container-local file
DEFAULT_MAX_AGE_SECONDS: Final = 30.0
# Touch the file at most this often, however often `beat()` is called.
MIN_BEAT_INTERVAL_SECONDS: Final = 1.0


class Heartbeat:
    """Touches `path` (if set) to show the process is alive; never raises."""

    def __init__(self, path: Path | None) -> None:
        self._path = path
        self._last = float("-inf")

    @property
    def path(self) -> Path | None:
        return self._path

    def beat(self) -> None:
        if self._path is None:
            return
        now = time.monotonic()
        if now - self._last < MIN_BEAT_INTERVAL_SECONDS:
            return
        # A full or read-only disk must not stop the process; the check then fails.
        with contextlib.suppress(OSError):
            self._path.touch()
            self._last = now

    def clear(self) -> None:
        """Remove the file (on shutdown), so a stopped process never looks alive."""
        if self._path is not None:
            with contextlib.suppress(OSError):
                self._path.unlink(missing_ok=True)


def is_fresh(path: Path, max_age: float) -> bool:
    """Whether `path` exists and was modified within the last `max_age` seconds."""
    try:
        modified = path.stat().st_mtime
    except OSError:
        return False
    return time.time() - modified <= max_age


def stop_on_signals(stop: asyncio.Event) -> None:
    """Set `stop` on SIGTERM (docker stop) and SIGINT (Ctrl+C, watchfiles reload)."""
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(signum, stop.set)
        except (NotImplementedError, RuntimeError):  # Windows event loops
            signal.signal(signum, lambda *_: loop.call_soon_threadsafe(stop.set))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m digital_mailroom.liveness",
        description="Exit 0 when the heartbeat file is fresh, 1 otherwise.",
    )
    parser.add_argument("path", type=Path, nargs="?", default=DEFAULT_HEARTBEAT_FILE)
    parser.add_argument("--max-age", type=float, default=DEFAULT_MAX_AGE_SECONDS)
    args = parser.parse_args(argv)
    if is_fresh(args.path, args.max_age):
        return 0
    print(f"heartbeat {args.path} is missing or older than {args.max_age:g} s", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
