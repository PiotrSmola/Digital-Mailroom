"""`/ws` without a server: event projection per user, client frames, the event builders,
and the connection's slow-client and close behaviour against a fake socket."""

import asyncio
import itertools
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import WebSocket
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.websockets import WebSocketState

from digital_mailroom.api.auth import CurrentUser
from digital_mailroom.api.scope import can_see_values
from digital_mailroom.api.ws import (
    _HELLO,
    Close,
    LiveConnection,
    WsOptions,
    _valid_client_message,
    hello_message,
    ping_message,
    project_event,
)
from digital_mailroom.db.models import Department, UserRole
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.messaging.events import document_created, status_changed
from digital_mailroom.messaging.messages import (
    DocumentEvent,
    DocumentEventType,
    parse_document_event,
)

AT = datetime(2026, 11, 23, 9, 41, 7, 172_345, tzinfo=UTC)
UPLOADER = uuid.UUID("00000000-0000-4000-8000-000000000001")
DEPARTMENTS: list[Department | None] = [None, *Department]


def _user(role: UserRole, department: Department | None, user_id: uuid.UUID) -> CurrentUser:
    return CurrentUser(
        id=user_id,
        email="u@example.test",
        display_name="U",
        role=role,
        department=department.value if department is not None else None,
    )


USERS = [
    _user(UserRole.ADMIN, None, uuid.uuid4()),
    *(_user(UserRole.REVIEWER, d, uuid.uuid4()) for d in Department),
    *(_user(UserRole.REVIEWER, d, UPLOADER) for d in Department),  # the uploader
]


# ------------------------------------------------------------------------ messages


def test_hello_and_ping_match_the_contract_fixtures_shape() -> None:
    assert hello_message(25, datetime(2026, 11, 23, 11, tzinfo=UTC)) == {
        "type": "hello",
        "protocol": 1,
        "heartbeatSeconds": 25,
        "at": "2026-11-23T11:00:00.000Z",
    }
    assert ping_message(datetime(2026, 11, 23, 11, 0, 25, tzinfo=UTC)) == {
        "type": "ping",
        "at": "2026-11-23T11:00:25.000Z",
    }


def test_the_status_changed_example_of_the_contract() -> None:
    event = status_changed(
        uuid.UUID("b8443dbf-8dfc-5252-ae74-b357d30d5f00"),
        status=DocumentStatus.APPROVED,
        version=5,
        assignment_version=2,
        department="accounting",
        previous_department="accounting",
        uploaded_by=None,
        at=AT,
    )
    admin = USERS[0]
    assert project_event(event, admin) == {
        "type": "document.status_changed",
        "id": "b8443dbf-8dfc-5252-ae74-b357d30d5f00",
        "status": "APPROVED",
        "department": "accounting",
        "at": "2026-11-23T09:41:07.172Z",
        "version": 5,
        "assignmentVersion": 2,
    }


def test_a_non_utc_timestamp_is_sent_in_utc() -> None:
    event = document_created(
        uuid.uuid4(), version=1, uploaded_by=None, at=AT.astimezone(timezone(timedelta(hours=2)))
    )
    message = project_event(event, USERS[0])
    assert message is not None and message["at"] == "2026-11-23T09:41:07.172Z"


@pytest.mark.parametrize(
    ("department", "previous", "uploaded_by"),
    list(itertools.product(DEPARTMENTS, DEPARTMENTS, [None, UPLOADER, uuid.uuid4()])),
)
def test_projection_follows_the_scope_rule_for_every_combination(
    department: Department | None, previous: Department | None, uploaded_by: uuid.UUID | None
) -> None:
    event = status_changed(
        uuid.uuid4(),
        status=DocumentStatus.CLASSIFIED,
        version=4,
        assignment_version=1,
        department=department,
        previous_department=previous,
        uploaded_by=uploaded_by,
        at=AT,
    )
    for user in USERS:
        after = can_see_values(department, uploaded_by, user)
        before = can_see_values(previous, uploaded_by, user)
        message = project_event(event, user)
        if after:
            assert message is not None and message["type"] == "document.status_changed"
        elif before:
            assert message == {
                "type": "document.removed",
                "id": str(event.document_id),
                "at": "2026-11-23T09:41:07.172Z",
                "version": 4,
                "assignmentVersion": 1,
            }
        else:
            assert message is None, (user, department, previous, uploaded_by)


def test_created_never_turns_into_removed() -> None:
    event = document_created(uuid.uuid4(), version=1, uploaded_by=uuid.uuid4(), at=AT)
    reviewer = _user(UserRole.REVIEWER, Department.ACCOUNTING, uuid.uuid4())
    assert project_event(event, reviewer) is None
    own = _user(UserRole.REVIEWER, Department.ACCOUNTING, cast(uuid.UUID, event.uploaded_by))
    message = project_event(event, own)
    assert message is not None and message["type"] == "document.created"


def test_an_event_without_version_is_never_projected() -> None:
    event = DocumentEvent(
        type=DocumentEventType.STATUS_CHANGED,
        document_id=uuid.uuid4(),
        status=DocumentStatus.APPROVED,
        department=Department.ACCOUNTING,
        at=AT,
    )
    assert all(project_event(event, user) is None for user in USERS)


# ------------------------------------------------------------------------ builders


def test_builders_fill_every_field_and_round_trip() -> None:
    created = document_created(uuid.uuid4(), version=1, uploaded_by=UPLOADER, at=AT)
    assert (created.type, created.status, created.department) == (
        DocumentEventType.CREATED,
        DocumentStatus.RECEIVED,
        None,
    )
    assert (created.version, created.previous_department, created.uploaded_by) == (
        1,
        None,
        UPLOADER,
    )
    changed = status_changed(
        uuid.uuid4(),
        status=DocumentStatus.CLASSIFIED,
        version=3,
        assignment_version=1,
        department=Department.TRAINEE_OFFICE,
        previous_department=None,
        uploaded_by=None,
    )
    assert changed.department is Department.TRAINEE_OFFICE
    assert changed.at.tzinfo is not None
    for event in (created, changed):
        assert parse_document_event(event.to_json_bytes()) == event
    body = json.loads(changed.to_json_bytes())
    assert body["previous_department"] is None and body["version"] == 3


def test_previous_department_is_stored_as_its_code() -> None:
    event = status_changed(
        uuid.uuid4(),
        status=DocumentStatus.CLASSIFIED,
        version=2,
        assignment_version=1,
        department="customer_service",
        previous_department=Department.ACCOUNTING,
        uploaded_by=None,
    )
    assert json.loads(event.to_json_bytes())["previous_department"] == "accounting"


def test_old_event_bodies_without_the_new_fields_still_parse() -> None:
    body = json.dumps(
        {
            "type": "document.created",
            "document_id": str(uuid.uuid4()),
            "status": "RECEIVED",
            "department": None,
            "at": "2026-11-23T10:58:41+00:00",
        }
    )
    event = parse_document_event(body)
    assert (event.version, event.previous_department, event.uploaded_by) == (None, None, None)


def test_version_must_be_positive() -> None:
    with pytest.raises(ValueError):
        document_created(uuid.uuid4(), version=0, uploaded_by=None)


# --------------------------------------------------------------------- client frames


@pytest.mark.parametrize(
    ("text", "valid"),
    [
        ('{"type": "pong"}', True),
        ('{"type":"pong"}', True),
        ('{"type": "ping"}', False),
        ('{"type": "pong", "x": 1}', False),
        ('"pong"', False),
        ("", False),
        ("{", False),
        ('{"type": "pong"}' + " " * 4096, False),
        ('{"type": "póng"}', False),
    ],
)
def test_only_a_pong_is_a_valid_client_message(text: str, valid: bool) -> None:
    assert _valid_client_message(text, 4096) is valid


def test_the_size_limit_counts_utf8_bytes() -> None:
    text = json.dumps({"type": "pong"})[:-1] + ', "p": "' + "ą" * 2100 + '"}'
    assert len(text) < 4096 < len(text.encode())
    assert not _valid_client_message(text, 4096)


# -------------------------------------------------------- connection vs a fake socket


class FakeSocket:
    """Enough of Starlette's WebSocket for `LiveConnection`: records what is sent."""

    def __init__(self, *, send_blocks: bool = False) -> None:
        self.sent: list[dict[str, Any]] = []
        self.closed: tuple[int, str | None] | None = None
        self.client_state = WebSocketState.CONNECTED
        self.application_state = WebSocketState.CONNECTED
        self._send_blocks = send_blocks
        self._incoming: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def receive(self) -> dict[str, Any]:
        return await self._incoming.get()

    def client_sends(self, text: str) -> None:
        self._incoming.put_nowait({"type": "websocket.receive", "text": text})

    def client_leaves(self) -> None:
        self._incoming.put_nowait({"type": "websocket.disconnect", "code": 1001})

    async def send_text(self, text: str) -> None:
        if self._send_blocks:
            await asyncio.Event().wait()
        self.sent.append(json.loads(text))

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        self.closed = (code, reason)
        self.application_state = WebSocketState.DISCONNECTED


class _NoSession:
    async def __aenter__(self) -> "_NoSession":
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def get(self, *_: object, **__: object) -> Any:
        raise AssertionError("no database in these tests")


class _UnchangedUserSession(_NoSession):
    """Answers the user re-check with the admin of `USERS[0]`, unchanged."""

    async def get(self, *_: object, **__: object) -> SimpleNamespace:
        user = USERS[0]
        return SimpleNamespace(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            role=user.role,
            department=None,
        )


def _connection(
    fake: FakeSocket, options: WsOptions, *, expires_in: float = 3600
) -> LiveConnection:
    return LiveConnection(
        cast(WebSocket, fake),
        USERS[0],
        datetime.now(UTC) + timedelta(seconds=expires_in),
        session_factory=cast(async_sessionmaker[AsyncSession], _UnchangedUserSession),
        options=options,
    )


@asynccontextmanager
async def serving(connection: LiveConnection) -> AsyncIterator[asyncio.Task[Close | None]]:
    stopping = asyncio.Event()
    task = asyncio.create_task(connection.serve(stopping))
    try:
        yield task
    finally:
        stopping.set()
        await asyncio.wait_for(task, timeout=5)


async def test_a_send_that_does_not_finish_in_time_closes_with_1013() -> None:
    fake = FakeSocket(send_blocks=True)
    connection = _connection(fake, WsOptions(send_timeout_seconds=0.2))
    connection.offer(_HELLO)
    close = await asyncio.wait_for(connection.serve(asyncio.Event()), timeout=5)
    assert close == Close(1013)
    assert fake.closed == (1013, None)


async def test_a_full_queue_closes_with_1013_and_further_offers_are_ignored() -> None:
    fake = FakeSocket(send_blocks=True)
    connection = _connection(fake, WsOptions(queue_size=2, send_timeout_seconds=30))
    event = document_created(uuid.uuid4(), version=1, uploaded_by=None)
    for _ in range(10):
        connection.offer(event)
    close = await asyncio.wait_for(connection.serve(asyncio.Event()), timeout=5)
    assert close == Close(1013)
    connection.offer(event)  # after the close: dropped, no error


async def test_stopping_closes_with_1001() -> None:
    fake = FakeSocket()
    connection = _connection(fake, WsOptions())
    stopping = asyncio.Event()
    task = asyncio.create_task(connection.serve(stopping))
    await asyncio.sleep(0.05)
    stopping.set()
    assert await asyncio.wait_for(task, timeout=5) == Close(1001)
    assert fake.closed == (1001, None)


async def test_a_client_that_leaves_gets_no_close_frame() -> None:
    fake = FakeSocket()
    connection = _connection(fake, WsOptions())
    fake.client_leaves()
    assert await asyncio.wait_for(connection.serve(asyncio.Event()), timeout=5) is None
    assert fake.closed is None


async def test_the_token_expiry_closes_with_4401() -> None:
    fake = FakeSocket()
    connection = _connection(fake, WsOptions(), expires_in=0.2)
    close = await asyncio.wait_for(connection.serve(asyncio.Event()), timeout=5)
    assert close == Close(4401, "not_authenticated")


async def test_silence_closes_with_4408_and_a_pong_resets_it() -> None:
    fake = FakeSocket()
    connection = _connection(fake, WsOptions(heartbeat_seconds=100, client_silence_seconds=0.4))
    task = asyncio.create_task(connection.serve(asyncio.Event()))
    for _ in range(4):
        await asyncio.sleep(0.2)
        fake.client_sends('{"type": "pong"}')
    assert not task.done()
    assert await asyncio.wait_for(task, timeout=5) == Close(4408)


async def test_an_event_nobody_may_see_needs_no_user_lookup() -> None:
    # _NoSession fails any query: an event the reviewer would not get is skipped quietly.
    fake = FakeSocket()
    reviewer = _user(UserRole.REVIEWER, Department.ACCOUNTING, uuid.uuid4())
    connection = LiveConnection(
        cast(WebSocket, fake),
        reviewer,
        datetime.now(UTC) + timedelta(hours=1),
        session_factory=cast(async_sessionmaker[AsyncSession], _NoSession),
        options=WsOptions(),
    )
    async with serving(connection):
        connection.offer(
            status_changed(
                uuid.uuid4(),
                status=DocumentStatus.APPROVED,
                version=2,
                assignment_version=1,
                department="customer_service",
                previous_department="customer_service",
                uploaded_by=None,
            )
        )
        await asyncio.sleep(0.1)
    assert fake.sent == []
    assert fake.closed == (1001, None)
