"""Stage 3 end to end through the real pipeline (QA of stage 3).

The acceptance harness of stage 2 (`Stack`: API, outbox relay, broker, workers, real
handlers, scratch database) with three providers:

* `fake`: the 9 committed examples; final statuses, field-state rows and the model ids
  recorded on the stage runs;
* a stub OpenAI-compatible server standing in for LM Studio: which model each stage
  names on its run;
* opt-in live run (`LIVE_LLM=1`, marker `live_llm`): the 9 examples with the real
  LM Studio model; prints a table of final status and field accuracy per example and
  writes it to `$S3Q_LIVE_REPORT` (a JSON file) when that is set.
"""

import asyncio
import json
import os
import re
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from aio_pika.abc import AbstractRobustConnection
from fastapi import FastAPI
from sqlalchemy import select
from test_bank_history_support import seed_reviewed_example_accounts

# The harness of stage 2 lives next to this file (no package: imported by module name).
from test_s2q_acceptance import (
    EXAMPLES_DIR,
    PIPELINE_STAGES,
    TERMINAL,
    Stack,
    _example,
    _manifest,
    amqp,
    empty_stack,
    running,
    stack,
)

from digital_mailroom.api.app import create_app
from digital_mailroom.config import Settings
from digital_mailroom.db.models import StageRun
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.document import DocType, FieldState
from digital_mailroom.domain.status import DocumentStatus, Stage, StageOutcome
from digital_mailroom.extraction.grounding import leaf_values
from digital_mailroom.messaging.connection import BrokerConnection

__all__ = ["amqp", "empty_stack", "running", "stack"]  # fixtures used by name

TEXT_MODEL = "s3q/text-model"
VISION_MODEL = "s3q/vision-model"


class Stub:
    """A tiny OpenAI-compatible server: scripted answer contents, recorded request bodies."""

    def __init__(self) -> None:
        self.answers: list[str] = []
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self.url = ""

    def queue(self, *answers: str) -> None:
        with self.lock:
            self.answers.extend(answers)

    def next_answer(self, body: dict[str, Any]) -> str | None:
        with self.lock:
            self.requests.append(body)
            return self.answers.pop(0) if self.answers else None


def _handler(stub: Stub) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
            answer = stub.next_answer(body)
            payload: dict[str, Any]
            if answer is None:
                status, payload = 500, {"error": {"message": "no scripted answer left"}}
            else:
                status = 200
                payload = {
                    "id": "chatcmpl-s3q",
                    "object": "chat.completion",
                    "created": 0,
                    "model": body.get("model", ""),
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": answer},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                }
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            pass

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True


@pytest.fixture
def stub() -> Iterator[Stub]:
    stub = Stub()
    server = _Server(("127.0.0.1", 0), _handler(stub))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    stub.url = f"http://127.0.0.1:{server.server_port}/v1"
    try:
        yield stub
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


pytestmark = pytest.mark.skipif(
    not (EXAMPLES_DIR / "manifest.jsonl").exists(),
    reason="the committed examples are not mounted at /datasets/examples",
)

# What the README and the stage 2/3 tests claim for the nine examples with `fake`:
# XML and PDF are approved (every value is in the XML / the text layer); a photo is
# approved, or sent to a person with only `uncertain` fields (Tesseract misread a value).
APPROVED_FORMS = ("ksef_xml", "pdf")


def _expected_data(entry: dict[str, Any]) -> dict[str, Any]:
    expected = dict(entry["expected"])
    expected.pop("defects", None)
    return expected


def _invoice_examples() -> list[dict[str, Any]]:
    if not (EXAMPLES_DIR / "manifest.jsonl").is_file():
        return []
    return [entry for entry in _manifest() if entry["doc_type"] == DocType.INVOICE]


# ------------------------------------------------------------------------------ fake


@pytest.mark.parametrize("entry", _invoice_examples(), ids=lambda e: str(e["path"]))
async def test_the_examples_end_as_the_readme_claims(running: Stack, entry: dict[str, Any]) -> None:
    document_id = await running.accept(Path(entry["path"]).name, _example(entry["path"]))
    document = await running.wait(document_id, within=90)
    form = entry["form"]

    assert document.status in (DocumentStatus.APPROVED, DocumentStatus.NEEDS_REVIEW)
    assert document.doc_type is DocType.INVOICE
    assert document.extracted is not None
    assert dict(leaf_values(document.extracted)) == dict(leaf_values(_expected_data(entry)))

    rows = await running.findings(document_id, Stage.VALIDATE)
    states = {r.field: r for r in rows if r.code == "field_state" and r.field is not None}
    paths = {path for path, _ in leaf_values(document.extracted)}
    assert set(states) == paths  # exactly one state row per extracted leaf

    uncertain = {p for p, r in states.items() if r.field_state is FieldState.UNCERTAIN}
    failed_rules = [r for r in rows if not r.passed and r.code != "field_state"]
    print(f"RESULT {entry['path']}: {document.status.value}, uncertain={sorted(uncertain)}")
    if form in APPROVED_FORMS:
        assert document.status is DocumentStatus.APPROVED
        assert uncertain == set() and failed_rules == []
    elif document.status is DocumentStatus.APPROVED:
        assert uncertain == set()
    else:
        assert uncertain, "a photo goes to review only because of uncertain fields"
        assert failed_rules == []
        assert document.final is None

    for path, row in states.items():
        basis = row.params.get("basis")
        if form == "ksef_xml":
            assert row.field_state is FieldState.CONFIRMED and basis == "xml", path
        elif row.field_state is FieldState.CONFIRMED:
            assert basis in ("source_text", "rule"), path
            if basis == "source_text":
                assert document.source_text is not None
                start, end = int(row.params["start"]), int(row.params["end"])
                assert 0 <= start < end <= len(document.source_text), path
        elif row.field_state is FieldState.UNCERTAIN:
            assert row.params == {}, path


@pytest.mark.parametrize("entry", _invoice_examples(), ids=lambda e: str(e["path"]))
async def test_stage_runs_record_the_model_only_where_one_was_asked(
    running: Stack, entry: dict[str, Any]
) -> None:
    document_id = await running.accept(Path(entry["path"]).name, _example(entry["path"]))
    await running.wait(document_id, within=90)
    async with running.factory() as session:
        runs = list(
            await session.scalars(
                select(StageRun).where(StageRun.document_id == document_id).order_by(StageRun.id)
            )
        )
    assert [run.stage for run in runs] == list(PIPELINE_STAGES)
    assert {run.outcome for run in runs} == {StageOutcome.OK}
    by_stage = {run.stage: run.model for run in runs}
    assert by_stage[Stage.TEXT] is None and by_stage[Stage.VALIDATE] is None
    if entry["form"] == "ksef_xml":
        assert by_stage[Stage.CLASSIFY] is None and by_stage[Stage.EXTRACT] is None
    else:
        assert by_stage[Stage.CLASSIFY] == "fake" and by_stage[Stage.EXTRACT] == "fake"


# ---------------------------------------------------------- a stub standing in for LM Studio


@asynccontextmanager
async def make_stack(
    settings: Settings, amqp: AbstractRobustConnection, admin_headers: dict[str, str]
) -> AsyncIterator[Stack]:
    application: FastAPI = create_app(settings)
    engine = create_engine(settings)
    broker = BrokerConnection(settings.rabbitmq_url, reconnect_interval=0.2)
    broker.start()
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", headers=admin_headers
        ) as client:
            current = Stack(settings, create_session_factory(engine), client, broker, amqp)
            await seed_reviewed_example_accounts(current.factory, EXAMPLES_DIR)
            try:
                await current.start_workers()
                await current.start_relays(1)
                yield current
            finally:
                await current.close()
                await broker.close()
                await engine.dispose()


async def _runs(current: Stack, document_id: Any) -> dict[Stage, str | None]:
    async with current.factory() as session:
        rows = await session.scalars(select(StageRun).where(StageRun.document_id == document_id))
        return {run.stage: run.model for run in rows}


async def test_the_models_of_a_real_provider_are_recorded_on_the_stage_runs(
    migrated_database: Settings,
    tmp_path: Path,
    amqp: AbstractRobustConnection,
    stub: Stub,
    admin_headers: dict[str, str],
) -> None:
    settings = migrated_database.model_copy(
        update={
            "data_dir": tmp_path,
            "llm_provider": "lmstudio",
            "lmstudio_base_url": stub.url,
            "llm_text_model": TEXT_MODEL,
            "llm_vision_model": VISION_MODEL,
            "llm_request_timeout_seconds": 30.0,
        }
    )
    pdf = next(e for e in _invoice_examples() if e["form"] == "pdf")
    xml = next(e for e in _invoice_examples() if e["form"] == "ksef_xml")
    stub.queue('{"doc_type": "invoice"}', json.dumps(_expected_data(pdf)))
    async with make_stack(settings, amqp, admin_headers) as current:
        document_id = await current.accept("scan.pdf", _example(pdf["path"]))
        document = await current.wait(document_id)
        assert document.status is DocumentStatus.APPROVED, document.last_error
        models = await _runs(current, document_id)
        # classify read the text; extract also sent the page images: the vision model.
        assert models == {
            Stage.TEXT: None,
            Stage.CLASSIFY: TEXT_MODEL,
            Stage.EXTRACT: VISION_MODEL,
            Stage.VALIDATE: None,
        }
        assert [r["model"] for r in stub.requests] == [TEXT_MODEL, VISION_MODEL]

        # KSeF XML never reaches the model.
        before = len(stub.requests)
        xml_id = await current.accept("faktura.xml", _example(xml["path"]))
        assert (await current.wait(xml_id)).status is DocumentStatus.APPROVED
        assert len(stub.requests) == before
        assert set((await _runs(current, xml_id)).values()) == {None}


async def test_a_model_server_that_is_down_is_retried_and_the_model_still_recorded(
    migrated_database: Settings,
    tmp_path: Path,
    amqp: AbstractRobustConnection,
    admin_headers: dict[str, str],
) -> None:
    settings = migrated_database.model_copy(
        update={
            "data_dir": tmp_path,
            "llm_provider": "lmstudio",
            "lmstudio_base_url": "http://127.0.0.1:1/v1",
            "llm_text_model": TEXT_MODEL,
        }
    )
    pdf = next(e for e in _invoice_examples() if e["form"] == "pdf")
    async with make_stack(settings, amqp, admin_headers) as current:
        current.expire_retries_at_once()
        document_id = await current.accept("a.pdf", _example(pdf["path"]))
        document = await current.wait(document_id, within=60)
        assert document.status is DocumentStatus.FAILED
        assert document.failed_stage is Stage.CLASSIFY
        assert document.last_error_code == "llm_provider_unavailable"
        async with current.factory() as session:
            rows = list(
                await session.scalars(
                    select(StageRun).where(
                        StageRun.document_id == document_id, StageRun.stage == Stage.CLASSIFY
                    )
                )
            )
        assert [r.outcome for r in rows] == [StageOutcome.RETRY] * 3 + [StageOutcome.FAILED]
        assert {r.model for r in rows} == {TEXT_MODEL}


# -------------------------------------------------------------------------------- live


def _numeric_equal(left: str, right: str) -> bool:
    try:
        return Decimal(left) == Decimal(right)
    except InvalidOperation:
        return False


def _same(expected: Any, got: Any) -> bool:
    if isinstance(expected, bool) or isinstance(got, bool):
        return expected is got
    if str(expected) == str(got):
        return True
    return bool(re.fullmatch(r"-?\d+(\.\d+)?", str(expected))) and _numeric_equal(
        str(expected), str(got)
    )


def accuracy(expected: dict[str, Any], got: dict[str, Any] | None) -> tuple[int, int, list[str]]:
    """(matching leaves, expected leaves, paths that differ) over the non-null leaves."""
    wanted = dict(leaf_values(expected))
    found = dict(leaf_values(got or {}))
    wrong = [path for path, value in wanted.items() if not _same(value, found.get(path))]
    return len(wanted) - len(wrong), len(wanted), wrong


LIVE = os.environ.get("LIVE_LLM") == "1"


@pytest.mark.live_llm
@pytest.mark.skipif(not LIVE, reason="set LIVE_LLM=1 to run against a real model server")
async def test_live_the_examples_through_the_real_pipeline_with_lmstudio(
    migrated_database: Settings,
    tmp_path: Path,
    amqp: AbstractRobustConnection,
    admin_headers: dict[str, str],
) -> None:
    settings = migrated_database.model_copy(
        update={
            "data_dir": tmp_path,
            "llm_provider": "lmstudio",
            "lmstudio_base_url": os.environ.get(
                "LMSTUDIO_BASE_URL", "http://host.docker.internal:1234/v1"
            ),
            "llm_text_model": os.environ.get("LLM_TEXT_MODEL", "google/gemma-4-12b-qat"),
            "llm_vision_model": os.environ.get("LLM_VISION_MODEL", "google/gemma-4-12b-qat"),
            "llm_request_timeout_seconds": 600.0,
        }
    )
    table: list[dict[str, Any]] = []
    async with make_stack(settings, amqp, admin_headers) as current:
        for entry in _invoice_examples():
            started = time.monotonic()
            document_id = await current.accept(Path(entry["path"]).name, _example(entry["path"]))
            document = await current.wait(document_id, lambda d: d.status in TERMINAL, within=1500)
            rows = await current.findings(document_id, Stage.VALIDATE)
            states: dict[str, int] = {}
            for row in rows:
                if row.code == "field_state" and row.field_state is not None:
                    states[row.field_state.value] = states.get(row.field_state.value, 0) + 1
            failed_rules = sorted(
                {r.code for r in rows if not r.passed and r.code != "field_state"}
            )
            hit, total, wrong = accuracy(_expected_data(entry), document.extracted)
            table.append(
                {
                    "path": entry["path"],
                    "form": entry["form"],
                    "status": document.status.value,
                    "error": document.last_error_code,
                    "doc_type": document.doc_type.value if document.doc_type else None,
                    "fields_correct": f"{hit}/{total}",
                    "wrong_fields": wrong,
                    "states": states,
                    "failed_rules": failed_rules,
                    "seconds": round(time.monotonic() - started, 1),
                }
            )
            print(json.dumps(table[-1], ensure_ascii=False))
    report = os.environ.get("S3Q_LIVE_REPORT")
    if report:
        text = json.dumps(table, ensure_ascii=False, indent=1)
        await asyncio.to_thread(Path(report).write_text, text, encoding="utf-8")
    # Reported, not asserted: the model's accuracy. The pipeline itself must not fail.
    assert all(row["status"] != "FAILED" for row in table), table
    assert all(row["doc_type"] == "invoice" for row in table), table
