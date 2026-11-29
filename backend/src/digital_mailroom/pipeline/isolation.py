"""Run a blocking function in a child process that is killed when it takes too long.

Native libraries (pdfium for PDF text and page rendering, Pillow; Tesseract) can hang
on a hostile or broken file, are not always thread-safe, and a thread running them cannot
be cancelled: `asyncio.timeout` around `asyncio.to_thread` stops waiting but leaves the
thread (and any lock it holds) busy for good. So each call gets a process of its own:

    result = await run_isolated(read_pdf_text, data, time_limit=60)

- The child is forked from a `forkserver` that has already imported the modules in
  `PRELOAD_MODULES` (pdfium, the PDF text reader, OCR, the page renderer, and what the
  worker's main module imports), so starting one takes tens of milliseconds and the
  worker's threads and event loop are never forked.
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
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Final, cast

# Imported once by the fork server, so every child starts with them loaded:
# - pdfium and the modules whose functions run isolated (the PDF text reader, OCR, the
#   page renderer for the vision model), which a child would otherwise import on every
#   call when it unpickles the function;
# - the imports of the worker's main module (`python -m digital_mailroom.pipeline.worker`):
#   multiprocessing runs the main module again in every child, and with its imports
#   cached that takes milliseconds instead of about a second. (Preloading the main module
#   itself makes runpy warn in every child, and fails them under `-W error`.)
# Measured per call in a worker: about 1.3 s with pdfium alone, 80 ms without the worker's
# imports, under 40 ms with this list.
PRELOAD_MODULES: Final = (
    "pypdfium2",
    "digital_mailroom.extraction.pdf_layer",
    "digital_mailroom.extraction.ocr",
    "digital_mailroom.llm.images",
    # What `pipeline.worker` imports (`test_text_stage_guards` keeps this in step).
    "aio_pika",
    "sqlalchemy",
    "digital_mailroom.config",
    "digital_mailroom.db.models",
    "digital_mailroom.db.session",
    "digital_mailroom.liveness",
    "digital_mailroom.log",
    "digital_mailroom.messaging.connection",
    "digital_mailroom.messaging.topology",
    "digital_mailroom.pipeline.runner",
    "digital_mailroom.pipeline.stages",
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


def _get_context() -> Any:
    global _context
    if _context is None:
        if "forkserver" in multiprocessing.get_all_start_methods():
            context = multiprocessing.get_context("forkserver")
            context.set_forkserver_preload(list(PRELOAD_MODULES))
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
    deadline = loop.time() + time_limit
    # Starting the fork server can take longer than a call's budget. If the caller
    # leaves while start() is running, let the startup thread finish before killing
    # the new process and closing the pipes.
    try:
        await _start_before_deadline(process, receiver, sender, deadline)
    except TimeoutError:
        raise IsolatedTimeout(f"no answer within {time_limit:g} s") from None
    sender.close()  # the child holds the write end now: its exit means EOF for us
    answer_future = loop.run_in_executor(_THREADS, _receive, receiver)
    try:
        async with asyncio.timeout_at(deadline):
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


async def _start_before_deadline(
    process: Any,
    receiver: multiprocessing.connection.Connection,
    sender: multiprocessing.connection.Connection,
    deadline: float,
) -> None:
    startup = _THREADS.submit(process.start)
    try:
        async with asyncio.timeout_at(deadline):
            await asyncio.shield(asyncio.wrap_future(startup))
    except (TimeoutError, asyncio.CancelledError):
        if startup.cancel():
            sender.close()
            receiver.close()
        else:
            startup.add_done_callback(
                lambda _: _THREADS.submit(_discard_child, process, receiver, sender)
            )
        raise
    except BaseException:
        sender.close()
        receiver.close()
        raise


def _discard_child(
    process: Any,
    receiver: multiprocessing.connection.Connection,
    sender: multiprocessing.connection.Connection,
) -> None:
    sender.close()
    receiver.close()
    if process.pid is not None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        process.join(REAP_TIMEOUT_SECONDS)


async def _reap(
    loop: asyncio.AbstractEventLoop,
    process: Any,
    answer_future: asyncio.Future[tuple[bool, object] | None],
) -> None:
    await asyncio.wait({answer_future}, timeout=REAP_TIMEOUT_SECONDS)
    await loop.run_in_executor(_THREADS, process.join, REAP_TIMEOUT_SECONDS)
