"""Stage 2 foundation, QA: message bodies, topology helpers, contracts, check scripts."""

import dataclasses
import json
import re
import subprocess
import sys
import uuid
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department, Document
from digital_mailroom.domain.document import ContentKind, DocType
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.messaging.messages import (
    DocumentEvent,
    DocumentEventType,
    StageMessage,
    parse_document_event,
    parse_stage_message,
)
from digital_mailroom.messaging.topology import (
    ALL_EXCHANGES,
    DEAD_LETTER_TTL_MS,
    MAX_ATTEMPTS,
    MAX_RETRIES,
    RETRY_DELAYS_SECONDS,
    RETRY_EXCHANGES,
    retry_exchange,
    retry_exchange_for,
    retry_queue,
    stage_queue,
    stage_routing_key,
)
from digital_mailroom.pipeline.contracts import (
    BUSINESS_TIME_ZONE,
    DocumentSnapshot,
    intake_reference_date,
    resolve_stored_path,
    stored_path_for,
)

BACKEND_DIR = Path(__file__).resolve().parents[2]
SHA = "ab" + "0123456789abcdef" * 3 + "0" * 14  # 64 lower-case hex digits
assert len(SHA) == 64


# ------------------------------------------------------------------------- messages


def _stage_message(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "document_id": str(uuid.uuid4()),
        "stage": "text",
        "attempt": 1,
        "correlation_id": str(uuid.uuid4()),
        "version": 1,
    }
    values.update(overrides)
    return values


@pytest.mark.parametrize("stage", list(Stage), ids=lambda s: s.value)
@pytest.mark.parametrize("attempt", [1, 2, 4, 100])
def test_stage_message_json_round_trip_for_every_stage(stage: Stage, attempt: int) -> None:
    message = StageMessage(
        version=1,
        document_id=uuid.uuid4(),
        stage=stage,
        attempt=attempt,
        correlation_id=uuid.uuid4(),
    )
    body = message.to_json_bytes()
    assert isinstance(body, bytes)
    assert json.loads(body) == {
        "document_id": str(message.document_id),
        "stage": stage.value,
        "attempt": attempt,
        "correlation_id": str(message.correlation_id),
        "version": 1,
    }
    assert parse_stage_message(body) == message
    assert parse_stage_message(body.decode()) == message


def test_stage_message_attempt_defaults_to_one() -> None:
    values = _stage_message()
    del values["attempt"]
    assert parse_stage_message(json.dumps(values)).attempt == 1


def test_retried_increments_the_attempt_and_keeps_everything_else() -> None:
    first = StageMessage(
        version=1, document_id=uuid.uuid4(), stage=Stage.EXTRACT, correlation_id=uuid.uuid4()
    )
    second = first.retried()
    third = second.retried()
    assert (first.attempt, second.attempt, third.attempt) == (1, 2, 3)
    for later in (second, third):
        assert later.correlation_id == first.correlation_id
        assert later.document_id == first.document_id
        assert later.stage is first.stage
    assert first.attempt == 1  # frozen: the original is untouched
    assert parse_stage_message(third.to_json_bytes()) == third


def test_version_is_required_and_round_trips() -> None:
    values = _stage_message()
    del values["version"]
    with pytest.raises(ValidationError, match="version"):
        parse_stage_message(json.dumps(values))
    for version in (1, 2, 57):
        message = parse_stage_message(json.dumps(_stage_message(version=version)))
        assert message.version == version
        assert parse_stage_message(message.to_json_bytes()) == message


def test_retried_can_carry_the_bumped_document_version() -> None:
    first = StageMessage(
        version=1, document_id=uuid.uuid4(), stage=Stage.TEXT, correlation_id=uuid.uuid4()
    )
    assert first.retried().version == 1  # unchanged without an argument
    bumped = first.retried(version=4)
    assert (bumped.attempt, bumped.version) == (2, 4)
    assert bumped.correlation_id == first.correlation_id
    assert first.version == 1
    assert parse_stage_message(bumped.to_json_bytes()) == bumped
    for bad in (0, -1):
        with pytest.raises(ValueError, match="version"):
            first.retried(version=bad)


def test_stage_messages_are_frozen() -> None:
    message = StageMessage(
        version=1, document_id=uuid.uuid4(), stage=Stage.TEXT, correlation_id=uuid.uuid4()
    )
    with pytest.raises(ValidationError):
        message.attempt = 2  # type: ignore[misc]


@pytest.mark.parametrize(
    "override",
    [
        {"attempt": 0},
        {"attempt": -1},
        {"attempt": 101},
        {"version": 0},
        {"version": -3},
        {"version": 1.5},
        {"version": "x"},
        {"version": None},
        {"attempt": 1.5},
        {"attempt": "two"},
        {"attempt": None},
        {"stage": "unknown"},
        {"stage": "TEXT"},
        {"stage": ""},
        {"stage": None},
        {"document_id": "not-a-uuid"},
        {"document_id": ""},
        {"document_id": 12},
        {"correlation_id": "xyz"},
        {"correlation_id": None},
        {"extra": "field"},
    ],
    ids=repr,
)
def test_invalid_stage_message_bodies_are_rejected(override: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        parse_stage_message(json.dumps(_stage_message(**override)))


@pytest.mark.parametrize("missing", ["document_id", "stage", "correlation_id"])
def test_stage_message_requires_its_identifiers(missing: str) -> None:
    values = _stage_message()
    del values[missing]
    with pytest.raises(ValidationError):
        parse_stage_message(json.dumps(values))


@pytest.mark.parametrize("body", [b"", b"not json", b"[]", b"null", b'"x"', b"\xff\xfe"])
def test_garbage_bodies_are_rejected_not_crashed_on(body: bytes) -> None:
    with pytest.raises(ValidationError):
        parse_stage_message(body)
    with pytest.raises(ValidationError):
        parse_document_event(body)


def test_constructing_an_invalid_message_directly_is_rejected_too() -> None:
    with pytest.raises(ValidationError):
        StageMessage(
            version=1,
            document_id=uuid.uuid4(),
            stage=Stage.TEXT,
            attempt=0,
            correlation_id=uuid.uuid4(),
        )
    with pytest.raises(ValidationError):
        StageMessage(
            version=1,
            document_id="nope",  # type: ignore[arg-type]
            stage=Stage.TEXT,
            correlation_id=uuid.uuid4(),
        )


def test_every_retry_the_pipeline_can_make_stays_a_valid_message() -> None:
    message = StageMessage(
        version=1, document_id=uuid.uuid4(), stage=Stage.TEXT, correlation_id=uuid.uuid4()
    )
    for _ in range(MAX_ATTEMPTS):
        assert parse_stage_message(message.to_json_bytes()) == message
        message = message.retried()


def _event(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "type": "document.created",
        "document_id": str(uuid.uuid4()),
        "status": "RECEIVED",
        "department": None,
        "at": "2026-11-23T10:00:00+00:00",
    }
    values.update(overrides)
    return values


@pytest.mark.parametrize("event_type", list(DocumentEventType), ids=lambda t: t.value)
@pytest.mark.parametrize("department", [None, *Department], ids=str)
def test_document_event_round_trip_and_routing_key(
    event_type: DocumentEventType, department: Department | None
) -> None:
    event = DocumentEvent(
        type=event_type,
        document_id=uuid.uuid4(),
        status=DocumentStatus.NEEDS_REVIEW,
        department=department,
        at=datetime(2026, 11, 23, 10, 0, tzinfo=UTC),
    )
    assert parse_document_event(event.to_json_bytes()) == event
    assert event.routing_key == event_type.value
    assert event_type.value in {"document.created", "document.status_changed"}


@pytest.mark.parametrize(
    "override",
    [
        {"type": "document.deleted"},
        {"status": "DONE"},
        {"status": "received"},
        {"department": "sales"},
        {"at": "2026-11-23T10:00:00"},  # naive
        {"at": "yesterday"},
        {"document_id": "1234"},
        {"extra": 1},
    ],
    ids=repr,
)
def test_invalid_document_events_are_rejected(override: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        parse_document_event(json.dumps(_event(**override)))


# ---------------------------------------------------------------- topology helpers


def test_retry_exchange_for_each_attempt() -> None:
    assert [retry_exchange_for(n) for n in (1, 2, 3, 4, 5, 100)] == [
        "retry.5s",
        "retry.30s",
        "retry.120s",
        None,
        None,
        None,
    ]


@pytest.mark.parametrize("attempt", [0, -1, -100])
def test_retry_exchange_for_refuses_attempts_below_one(attempt: int) -> None:
    with pytest.raises(ValueError, match="start at 1"):
        retry_exchange_for(attempt)


def test_walking_the_retry_ladder_ends_after_max_attempts() -> None:
    message = StageMessage(
        version=1, document_id=uuid.uuid4(), stage=Stage.TEXT, correlation_id=uuid.uuid4()
    )
    exchanges = []
    while (exchange := retry_exchange_for(message.attempt)) is not None:
        exchanges.append(exchange)
        message = message.retried()
    assert exchanges == list(RETRY_EXCHANGES)
    assert message.attempt == MAX_ATTEMPTS == MAX_RETRIES + 1 == 4


def test_topology_names_match_the_documentation() -> None:
    assert RETRY_DELAYS_SECONDS == (5, 30, 120)
    assert DEAD_LETTER_TTL_MS == 604_800_000
    assert [retry_exchange(d) for d in RETRY_DELAYS_SECONDS] == [
        "retry.5s",
        "retry.30s",
        "retry.120s",
    ]
    assert [retry_queue(d) for d in RETRY_DELAYS_SECONDS] == [
        "q.retry.5s",
        "q.retry.30s",
        "q.retry.120s",
    ]
    assert {"pipeline", "dead", "events", "retry.5s", "retry.30s", "retry.120s"} == ALL_EXCHANGES
    for stage in Stage:
        assert stage_queue(stage) == f"q.{stage.value}"
        assert stage_routing_key(stage) == f"stage.{stage.value}"


# ----------------------------------------------------------------------- contracts


@pytest.mark.parametrize("extension", ["", ".pdf", ".xml", ".jpg", ".eml", ".PDF"])
def test_stored_path_layout(extension: str) -> None:
    path = stored_path_for(SHA, extension)
    assert path == f"documents/{SHA[:2]}/{SHA}{extension.lower()}"
    assert "\\" not in path
    assert resolve_stored_path(Path("/data"), path) == Path("/data") / path


@pytest.mark.parametrize(
    "sha",
    [
        "",
        "ab",
        SHA[:63],
        SHA + "0",
        SHA.upper(),
        "g" * 64,
        " " + SHA[:63],
        SHA[:63] + "\n",
        "../" * 21 + "a",
    ],
    ids=repr,
)
def test_stored_path_for_refuses_malformed_digests(sha: str) -> None:
    with pytest.raises(ValueError, match="sha256"):
        stored_path_for(sha, ".pdf")


@pytest.mark.parametrize(
    "extension",
    [
        "pdf",
        ".",
        "..",
        ".tar.gz",
        "./x",
        ".p/f",
        "..pdf",
        ". pdf",
        ".pdf\n",
        "/etc/passwd",
        ".p\\f",
    ],
    ids=repr,
)
def test_stored_path_for_refuses_malformed_extensions(extension: str) -> None:
    with pytest.raises(ValueError, match="extension"):
        stored_path_for(SHA, extension)


@pytest.mark.parametrize(
    "stored",
    [
        "..",
        "../x",
        "documents/../../x",
        "documents/ab/../../../etc/passwd",
        "a/b/..",
        "/etc/passwd",
        "/",
        "//host/share",
        "",
        ".",
        "./",
    ],
    ids=repr,
)
def test_resolve_stored_path_refuses_traversal_absolute_and_empty(stored: str) -> None:
    with pytest.raises(ValueError, match="invalid stored path"):
        resolve_stored_path(Path("/data"), stored)


@pytest.mark.parametrize(
    "stored",
    ["a", "./a", "documents//ab/x.pdf", "documents/ab/./x.pdf", "documents/..x/y", "a..b/c"],
)
def test_resolve_stored_path_stays_inside_data_dir(stored: str, tmp_path: Path) -> None:
    resolved = resolve_stored_path(tmp_path, stored)
    assert resolved.resolve().is_relative_to(tmp_path.resolve())
    assert resolved != tmp_path


def test_resolve_stored_path_with_backslashes_does_not_escape_on_posix(tmp_path: Path) -> None:
    resolved = resolve_stored_path(tmp_path, "..\\..\\etc\\passwd")
    assert resolved.resolve().is_relative_to(tmp_path.resolve())


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_resolve_stored_path_does_not_follow_symlinks_out_of_data_dir(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    outside = tmp_path / "outside"
    (data_dir / "documents").mkdir(parents=True)
    outside.mkdir()
    (outside / "secret.txt").write_text("secret")
    (data_dir / "documents" / "ab").symlink_to(outside, target_is_directory=True)

    try:
        resolved = resolve_stored_path(data_dir, "documents/ab/secret.txt")
    except ValueError:
        return  # refusing is a correct outcome
    assert resolved.resolve().is_relative_to(data_dir.resolve())


# --------------------------------------------------------------- intake_reference_date

UTC_CASES = [
    # winter time (CET, UTC+1)
    (datetime(2026, 11, 23, 22, 59, 59, tzinfo=UTC), date(2026, 11, 23)),
    (datetime(2026, 11, 23, 23, 0, 0, tzinfo=UTC), date(2026, 11, 24)),
    (datetime(2026, 12, 31, 23, 30, tzinfo=UTC), date(2027, 1, 1)),  # year boundary
    # summer time (CEST, UTC+2)
    (datetime(2026, 6, 30, 21, 59, 59, tzinfo=UTC), date(2026, 6, 30)),
    (datetime(2026, 6, 30, 22, 0, 0, tzinfo=UTC), date(2026, 7, 1)),
    # DST starts 2026-03-29 01:00 UTC (02:00 -> 03:00)
    (datetime(2026, 3, 28, 22, 59, 59, tzinfo=UTC), date(2026, 3, 28)),
    (datetime(2026, 3, 28, 23, 0, 0, tzinfo=UTC), date(2026, 3, 29)),
    (datetime(2026, 3, 29, 0, 59, 59, tzinfo=UTC), date(2026, 3, 29)),
    (datetime(2026, 3, 29, 1, 0, 0, tzinfo=UTC), date(2026, 3, 29)),
    (datetime(2026, 3, 29, 21, 59, 59, tzinfo=UTC), date(2026, 3, 29)),  # still CEST
    (datetime(2026, 3, 29, 22, 0, 0, tzinfo=UTC), date(2026, 3, 30)),
    # DST ends 2026-10-25 01:00 UTC (03:00 -> 02:00)
    (datetime(2026, 10, 24, 21, 59, 59, tzinfo=UTC), date(2026, 10, 24)),
    (datetime(2026, 10, 24, 22, 0, 0, tzinfo=UTC), date(2026, 10, 25)),
    (datetime(2026, 10, 25, 0, 59, 59, tzinfo=UTC), date(2026, 10, 25)),
    (datetime(2026, 10, 25, 1, 0, 0, tzinfo=UTC), date(2026, 10, 25)),
    (datetime(2026, 10, 25, 22, 59, 59, tzinfo=UTC), date(2026, 10, 25)),  # CET again
    (datetime(2026, 10, 25, 23, 0, 0, tzinfo=UTC), date(2026, 10, 26)),
]


@pytest.mark.parametrize(("now", "expected"), UTC_CASES, ids=lambda v: str(v))
def test_intake_reference_date_in_warsaw(now: datetime, expected: date) -> None:
    assert intake_reference_date(now) == expected


def test_intake_reference_date_ignores_the_offset_the_instant_is_expressed_in() -> None:
    instant = datetime(2026, 11, 23, 23, 30, tzinfo=UTC)
    for offset_hours in (-12, -5, 0, 1, 2, 9, 14):
        local = instant.astimezone(timezone(timedelta(hours=offset_hours)))
        assert intake_reference_date(local) == date(2026, 11, 24)
    assert intake_reference_date(instant.astimezone(BUSINESS_TIME_ZONE)) == date(2026, 11, 24)


def test_intake_reference_date_refuses_naive_datetimes() -> None:
    with pytest.raises(ValueError, match="aware"):
        intake_reference_date(datetime(2026, 11, 23, 12, 0))


# ----------------------------------------------------------------- DocumentSnapshot


def _full_document() -> Document:
    return Document(
        id=uuid.uuid4(),
        sha256=SHA,
        original_filename="faktura.xml",
        stored_path=stored_path_for(SHA, ".xml"),
        content_type="application/xml",
        size_bytes=1234,
        content_kind=ContentKind.XML,
        doc_type=DocType.INVOICE,
        department=Department.ACCOUNTING,
        status=DocumentStatus.EXTRACTED,
        source_text="text",
        extracted={"number": "FV 1", "lines": [{"net": "1.00"}]},
        final={"number": "FV 1"},
        reference_date=date(2026, 11, 23),
        version=3,
        created_at=datetime(2026, 11, 23, 9, 0, tzinfo=UTC),
    )


def test_snapshot_copies_every_field_of_the_model() -> None:
    document = _full_document()
    snapshot = DocumentSnapshot.from_model(document)
    names = [f.name for f in dataclasses.fields(DocumentSnapshot)]
    assert names
    for name in names:
        assert getattr(snapshot, name) == getattr(document, name), name
    assert snapshot.file_path(Path("/data")) == Path("/data") / document.stored_path


def test_snapshot_handles_empty_optional_fields() -> None:
    document = Document(
        id=uuid.uuid4(),
        sha256=SHA,
        original_filename="x.pdf",
        stored_path=stored_path_for(SHA, ".pdf"),
        content_type="application/pdf",
        size_bytes=0,
        status=DocumentStatus.RECEIVED,
        reference_date=date(2026, 11, 23),
        version=1,
        created_at=datetime(2026, 11, 23, 9, 0, tzinfo=UTC),
    )
    snapshot = DocumentSnapshot.from_model(document)
    assert snapshot.content_kind is None
    assert snapshot.doc_type is None
    assert snapshot.department is None
    assert snapshot.source_text is None
    assert snapshot.extracted is None
    assert snapshot.final is None


def test_snapshot_is_frozen() -> None:
    snapshot = DocumentSnapshot.from_model(_full_document())
    with pytest.raises(dataclasses.FrozenInstanceError):
        snapshot.status = DocumentStatus.FAILED  # type: ignore[misc]


def test_snapshot_refuses_a_stored_path_that_leaves_data_dir() -> None:
    document = _full_document()
    document.stored_path = "../../etc/passwd"
    with pytest.raises(ValueError, match="invalid stored path"):
        DocumentSnapshot.from_model(document).file_path(Path("/data"))


def test_examples_dir_default_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EXAMPLES_DIR", raising=False)
    assert Settings.model_fields["examples_dir"].default == Path("/datasets/examples")
    monkeypatch.setenv("EXAMPLES_DIR", "/somewhere/else")
    assert Settings().examples_dir == Path("/somewhere/else")


# --------------------------------------------------------------------- scripts/check


def _collect(*marker_args: str) -> set[str]:
    result = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "--continue-on-collection-errors",  # other work in progress may not import yet
            "-p",
            "no:cacheprovider",
            *marker_args,
        ],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode in (0, 2, 5), result.stdout + result.stderr
    # parameter ids may hold object addresses or binary data: compare test functions only
    return {line.split("[")[0] for line in result.stdout.splitlines() if "::" in line}


def test_the_fast_selection_excludes_exactly_the_slow_tests() -> None:
    everything = _collect()
    fast = _collect("-m", "not slow")
    slow = _collect("-m", "slow")
    assert slow, "no test is marked slow"
    assert fast | slow == everything
    assert not fast & slow
    assert len(fast) < len(everything)
    assert any("test_a_retried_message_returns_to_its_stage_after_the_delay" in n for n in slow)


def test_docker_check_script_runs_the_fast_suite_by_default_and_everything_with_all() -> None:
    script = (BACKEND_DIR / "docker" / "check.sh").read_text()
    assert re.search(r'^\s*step ".*" pytest -m "not slow"$', script, re.M)
    assert re.search(r'if \[ "\$run_all" = true \]; then\n\s*step "[^"]*" pytest\n', script)
    assert "run_all=false" in script


def test_docker_check_script_rejects_unknown_arguments_before_running_anything() -> None:
    result = subprocess.run(
        ["sh", "docker/check.sh", "--bogus"],  # noqa: S607
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 2
    assert "usage" in result.stderr
    assert "==> backend" not in result.stdout


def test_root_scripts_forward_all_to_the_backend_check() -> None:
    root = BACKEND_DIR.parent / "scripts"
    sh, ps1 = root / "check.sh", root / "check.ps1"
    if not (sh.exists() and ps1.exists()):
        pytest.skip("scripts/ is not mounted in this environment")
    sh_text, ps1_text = sh.read_text(), ps1.read_text()
    assert "--all" in sh_text
    assert "backend_args" in sh_text
    assert "[switch]$All" in ps1_text
    assert "'--all'" in ps1_text
