"""The heartbeat file behind the worker and relay healthchecks."""

import os
import time
from pathlib import Path

from digital_mailroom.liveness import Heartbeat, is_fresh, main


def test_a_beat_makes_the_file_fresh_and_clear_removes_it(tmp_path: Path) -> None:
    path = tmp_path / "heartbeat"
    heartbeat = Heartbeat(path)
    assert not is_fresh(path, 30)

    heartbeat.beat()
    assert is_fresh(path, 30)
    assert main([str(path), "--max-age", "30"]) == 0

    heartbeat.clear()
    assert not path.exists()
    assert main([str(path)]) == 1


def test_an_old_file_is_stale(tmp_path: Path) -> None:
    path = tmp_path / "heartbeat"
    path.touch()
    old = time.time() - 120
    os.utime(path, (old, old))
    assert not is_fresh(path, 30)
    assert main([str(path), "--max-age", "30"]) == 1


def test_beats_are_rate_limited_and_never_raise(tmp_path: Path) -> None:
    path = tmp_path / "heartbeat"
    heartbeat = Heartbeat(path)
    heartbeat.beat()
    old = time.time() - 120
    os.utime(path, (old, old))
    heartbeat.beat()  # within a second of the first: not touched again
    assert not is_fresh(path, 30)

    Heartbeat(tmp_path / "missing-dir" / "heartbeat").beat()  # an OSError is swallowed
    Heartbeat(None).beat()
    Heartbeat(None).clear()
