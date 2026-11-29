"""`run_isolated`: a blocking call in a child process, killed when it takes too long.

The functions run in the child are standard-library ones (picklable by reference).
"""

import asyncio
import multiprocessing
import os
import threading
import time
from multiprocessing.process import BaseProcess

import pytest

from digital_mailroom.pipeline import isolation
from digital_mailroom.pipeline.isolation import IsolatedCrash, IsolatedTimeout, run_isolated


def _no_children_left() -> bool:
    return multiprocessing.active_children() == []


async def test_the_result_comes_from_another_process() -> None:
    assert await run_isolated(os.getpid, time_limit=30) != os.getpid()
    assert await run_isolated(divmod, 7, 2, time_limit=30) == (3, 1)
    assert _no_children_left()


async def test_a_call_that_takes_too_long_is_killed() -> None:
    started = time.monotonic()
    with pytest.raises(IsolatedTimeout):
        await run_isolated(time.sleep, 30, time_limit=0.5)
    assert time.monotonic() - started < 10
    assert _no_children_left()


async def test_the_call_budget_includes_process_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    allow_start = threading.Event()
    disposed = threading.Event()
    start = BaseProcess.start
    discard = isolation._discard_child

    def delayed_start(process: BaseProcess) -> None:
        assert allow_start.wait(timeout=10)
        start(process)

    def record_disposal(
        process: BaseProcess,
        receiver: multiprocessing.connection.Connection,
        sender: multiprocessing.connection.Connection,
    ) -> None:
        discard(process, receiver, sender)
        disposed.set()

    monkeypatch.setattr(BaseProcess, "start", delayed_start)
    monkeypatch.setattr(isolation, "_discard_child", record_disposal)
    try:
        with pytest.raises(IsolatedTimeout):
            await asyncio.wait_for(run_isolated(time.sleep, 30, time_limit=0.25), timeout=3)
    finally:
        allow_start.set()
    assert await asyncio.to_thread(disposed.wait, 15)
    assert _no_children_left()


async def test_an_exception_in_the_child_is_reported() -> None:
    with pytest.raises(IsolatedCrash, match="ZeroDivisionError"):
        await run_isolated(divmod, 1, 0, time_limit=30)


async def test_a_child_that_dies_is_reported() -> None:
    with pytest.raises(IsolatedCrash, match="exit code 3"):
        await run_isolated(os._exit, 3, time_limit=30)
    assert _no_children_left()


async def test_cancelling_the_caller_kills_the_child() -> None:
    """The runner's stage timeout cancels the handler: the child must not outlive it."""
    task = asyncio.create_task(run_isolated(time.sleep, 30, time_limit=60))
    await asyncio.sleep(0.5)
    task.cancel()
    started = time.monotonic()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert time.monotonic() - started < 10
    assert _no_children_left()


async def test_calls_run_side_by_side() -> None:
    started = time.monotonic()
    await asyncio.gather(*(run_isolated(time.sleep, 1, time_limit=30) for _ in range(4)))
    assert time.monotonic() - started < 3.5  # not 4 s one after another
