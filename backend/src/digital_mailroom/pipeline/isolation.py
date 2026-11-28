"""Run a blocking function in a child process that is killed when it takes too long.

Native libraries (pdfium for PDF text and page rendering, Pillow; Tesseract) can hang
on a hostile or broken file, are not always thread-safe, and a thread running them cannot
be cancelled: `asyncio.timeout` around `asyncio.to_thread` stops waiting but leaves the
thread (and any lock it holds) busy for good. So each call gets a process of its own:

    result = await run_isolated(read_pdf_text, data, time_limit=60)

- The child is forked from a `forkserver` that has already imported the modules in
  `PRELOAD_MODULES` (pdfium, the PDF text reader, the page renderer, OCR) and the
  process's main module, so starting one takes tens of milliseconds and the worker's
  threads and event loop are never forked.
- The call ends with the function's return value, or raises `IsolatedTimeout` after
  `time_limit` seconds, or `IsolatedCrash` when the child died without an answer (a crash
  in native code, the OOM killer) or the function raised (its type and message). The
  child is killed whenever the call ends without an answer, also when the awaiting task
  is cancelled (the stage timeout), so nothing outlives the call and no state is shared
  between calls.
- `fn` must be a module-level function and its arguments and result picklable. Let it
  return its expected failures as values (exceptions with custom constructors do not
  survive pickling).

Calls run side by side (one process each); a worker's prefetch bounds how many.
"""

import asyncio
import contextlib
import multiprocessing
import multiprocessing.connection
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Final, cast

# Imported once by the fork server, so every child starts with them loaded: pdfium and
# the modules whose functions run isolated (the PDF text reader of the text stage, the
# page renderer for the vision model, OCR), which a child would otherwise import on every
# call when it unpickles the function. The main module of the process is added
# (`_preload_modules`): multiprocessing runs it again in every child, so without its
# imports in the fork server each call paid for importing the worker (measured: about
# 1.3 s per call before, under 0.1 s after).
PRELOAD_MODULES: Final = (
    "pypdfium2",
    "digital_mailroom.extraction.ocr",
    "digital_mailroom.llm.images",
    "digital_mailroom.pipeline.stages.text",
)
# How long to wait for a killed child to be reaped.
REAP_TIMEOUT_SECONDS: Final = 5.0
# Threads that start children and wait for their answers (one per call in progress);
# their own pool, so waiting calls never take the threads `asyncio.to_thread` needs.
_THREADS: Final = ThreadPoolExecutor(max_workers=64, thread_name_prefix="isolated-call")

# The multiprocessing context (`forkserver`, or `spawn` where there is none).
_context: Any = None


class IsolatedTimeout(Exception):
    """The child did not answer within the timeout (it has been killed)."""


class IsolatedCrash(Exception):
    """The child died without an answer, or the function raised."""


def _preload_modules() -> list[str]:
    """`PRELOAD_MODULES` and the main module, when it was started by name (`python -m
    digital_mailroom.pipeline.worker`) and is not a package's `__main__` (`python -m
    pytest`: importing that would run it)."""
    main = sys.modules.get("__main__")
    name = getattr(getattr(main, "__spec__", None), "name", None)
    modules = list(PRELOAD_MODULES)
    if isinstance(name, str) and name != "__main__" and not name.endswith(".__main__"):
        modules.append(name)
    return modules


def _get_context() -> Any:
    global _context
    if _context is None:
        if "forkserver" in multiprocessing.get_all_start_methods():
            context = multiprocessing.get_context("forkserver")
            context.set_forkserver_preload(_preload_modules())
            _context = context
        else:  # not POSIX (a developer's Windows shell): slower, same behaviour
            _context = multiprocessing.get_context("spawn")
    return _context


def _child(
    sender: multiprocessing.connection.Connection,
    fn: Callable[..., object],
    args: tuple[object, ...],
) -> None:
    try:
        outcome: tuple[bool, object] = (True, fn(*args))
    except BaseException as error:  # reported to the parent, which decides
        outcome = (False, f"{type(error).__name__}: {error}")
    try:
        sender.send(outcome)
    finally:
        sender.close()


def _receive(receiver: multiprocessing.connection.Connection) -> tuple[bool, object] | None:
    """The child's answer, or None when it died first (blocking; run in a thread)."""
    try:
        return cast(tuple[bool, object], receiver.recv())
    except (EOFError, OSError):
        return None


async def run_isolated[T](fn: Callable[..., T], *args: Any, time_limit: float) -> T:
    """`fn(*args)` in a fresh child process; see the module documentation."""
    context = _get_context()
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(
        target=_child, args=(sender, fn, args), daemon=True, name="isolated-call"
    )
    loop = asyncio.get_running_loop()
    try:
        await loop.run_in_executor(_THREADS, process.start)
    except BaseException:
        sender.close()
        receiver.close()
        raise
    sender.close()  # the child holds the write end now: its exit means EOF for us
    answer_future = loop.run_in_executor(_THREADS, _receive, receiver)
    try:
        async with asyncio.timeout(time_limit):
            answer = await asyncio.shield(answer_future)
    except TimeoutError:
        raise IsolatedTimeout(f"no answer within {time_limit:g} s") from None
    finally:
        # Kill first: that ends a `recv` still waiting in the thread (EOF), so the
        # receiver can be closed safely afterwards.
        if process.exitcode is None:
            with contextlib.suppress(Exception):
                process.kill()
        with contextlib.suppress(BaseException):
            await asyncio.shield(_reap(loop, process, answer_future))
        receiver.close()
    if answer is None:
        raise IsolatedCrash(f"the child process died (exit code {process.exitcode})")
    ok, value = answer
    if not ok:
        raise IsolatedCrash(str(value))
    return cast(T, value)


async def _reap(
    loop: asyncio.AbstractEventLoop,
    process: Any,
    answer_future: asyncio.Future[tuple[bool, object] | None],
) -> None:
    await asyncio.wait({answer_future}, timeout=REAP_TIMEOUT_SECONDS)
    await loop.run_in_executor(_THREADS, process.join, REAP_TIMEOUT_SECONDS)
