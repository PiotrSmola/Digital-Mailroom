"""`/ws` fan-out: who gets which event, `document.removed`, the per-event user re-check.

Events are published on the real `events` exchange (as the outbox relay does) and read
from real sockets. Each user's stream ends with a marker event that user is sure to
get, so "received exactly this list" also proves that nothing else arrived.
"""

import uuid
from collections.abc import AsyncIterator
from datetime import date
from typing import Any

import pytest
from test_api_ws_support import (
    EventPublisher,
    LiveServer,
    Users,
    WsUser,
    assert_open_quietly,
    changed,
    created,
    expected_message,
    receive_hello,
    receive_until,
    running_server,
    wait_closed,
    wait_for,
    ws_client,
)

from digital_mailroom.api.auth import CurrentUser
from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department, Document, User, UserRole
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.messaging.connection import BrokerConnection
from digital_mailroom.messaging.events import status_changed
from digital_mailroom.messaging.messages import DocumentEvent, DocumentEventType
from digital_mailroom.messaging.outbox import enqueue_event
from digital_mailroom.messaging.relay import OutboxRelay
from digital_mailroom.review.actions import assign_review

ACC = Department.ACCOUNTING
TRA = Department.TRAINEE_OFFICE
CUS = Department.CUSTOMER_SERVICE


@pytest.fixture
async def users(migrated_database: Settings) -> AsyncIterator[Users]:
    created_users = Users(migrated_database)
    try:
        yield created_users
    finally:
        await created_users.close()


@pytest.fixture
async def server(migrated_database: Settings) -> AsyncIterator[LiveServer]:
    async with running_server(migrated_database) as live:
        yield live


@pytest.fixture
async def publisher(migrated_database: Settings) -> AsyncIterator[EventPublisher]:
    async with EventPublisher(migrated_database) as events:
        yield events


def _is(event: DocumentEvent) -> Any:
    return lambda message: message.get("id") == str(event.document_id)


async def test_each_user_gets_exactly_the_events_of_their_scope(
    server: LiveServer, users: Users, publisher: EventPublisher
) -> None:
    admin = await users.admin()
    accounting = await users.reviewer(ACC)
    trainee = await users.reviewer(TRA)

    # Uploaded by the trainee-office reviewer, no department yet: theirs (and the admin's).
    upload = created(trainee.id)
    # Classified into accounting: the uploader loses it, accounting gains it.
    classified = changed(
        department=ACC,
        previous=None,
        uploaded_by=trainee.id,
        document_id=upload.document_id,
        version=3,
    )
    # Reclassified out of accounting: accounting gets `removed`.
    reclassified = changed(department=CUS, previous=ACC, version=6)
    # A seed document without a department: admins only.
    seed = changed(department=None, previous=None, status=DocumentStatus.TEXT_READY)
    # Someone else's upload without a department: admins only.
    foreign_upload = created(uuid.uuid4())
    # A change inside trainee office that kept the department.
    trainee_doc = changed(department=TRA, previous=TRA, status=DocumentStatus.APPROVED)
    # Markers: one event each user is sure to get, published last.
    admin_marker = changed(department=CUS, previous=CUS)
    accounting_marker = changed(department=ACC, previous=ACC)
    trainee_marker = changed(department=TRA, previous=TRA)

    async with (
        ws_client(server.url, token=users.token(admin)) as admin_socket,
        ws_client(server.url, token=users.token(accounting)) as accounting_socket,
        ws_client(server.url, token=users.token(trainee)) as trainee_socket,
    ):
        for websocket in (admin_socket, accounting_socket, trainee_socket):
            await receive_hello(websocket)
        for event in (
            upload,
            classified,
            reclassified,
            seed,
            foreign_upload,
            trainee_doc,
            accounting_marker,
            trainee_marker,
            admin_marker,
        ):
            await publisher.publish(event)

        got_admin = await receive_until(admin_socket, _is(admin_marker))
        got_accounting = await receive_until(accounting_socket, _is(accounting_marker))
        got_trainee = await receive_until(trainee_socket, _is(trainee_marker))

    assert got_admin == [
        expected_message(e)
        for e in (
            upload,
            classified,
            reclassified,
            seed,
            foreign_upload,
            trainee_doc,
            accounting_marker,
            trainee_marker,
            admin_marker,
        )
    ]
    assert got_accounting == [
        expected_message(classified),
        expected_message(reclassified, removed=True),
        expected_message(accounting_marker),
    ]
    assert got_trainee == [
        expected_message(upload),
        expected_message(classified, removed=True),
        expected_message(trainee_doc),
        expected_message(trainee_marker),
    ]


async def test_messages_have_exactly_the_contract_fields(
    server: LiveServer, users: Users, publisher: EventPublisher
) -> None:
    reviewer = await users.reviewer(ACC)
    upload = created(reviewer.id)
    moved = changed(department=CUS, previous=ACC, version=7)
    stays = changed(department=ACC, previous=None, uploaded_by=None, version=2)
    async with ws_client(server.url, token=users.token(reviewer)) as websocket:
        await receive_hello(websocket)
        for event in (upload, moved, stays):
            await publisher.publish(event)
        got = await receive_until(websocket, _is(stays))
    assert [set(message) for message in got] == [
        {"type", "id", "status", "department", "at", "version", "assignmentVersion"},
        {"type", "id", "at", "version", "assignmentVersion"},
        {"type", "id", "status", "department", "at", "version", "assignmentVersion"},
    ]
    assert got[0]["type"] == "document.created"
    assert (got[0]["status"], got[0]["department"], got[0]["version"]) == ("RECEIVED", None, 1)
    assert (got[1]["type"], got[1]["version"]) == ("document.removed", 7)
    assert (got[2]["type"], got[2]["department"]) == ("document.status_changed", "accounting")


async def test_events_without_a_version_or_with_a_bad_body_are_dropped(
    server: LiveServer, users: Users, publisher: EventPublisher
) -> None:
    admin = await users.admin()
    legacy = DocumentEvent(  # an outbox row written before `version` existed
        type=DocumentEventType.STATUS_CHANGED,
        document_id=uuid.uuid4(),
        status=DocumentStatus.APPROVED,
        department=ACC,
        at=changed(department=ACC, previous=ACC).at,
    )
    # An outbox row written before `assignment_version` existed.
    without_assignment = changed(department=ACC, previous=ACC).model_copy(
        update={"assignment_version": None}
    )
    marker = changed(department=ACC, previous=ACC)
    async with ws_client(server.url, token=users.token(admin)) as websocket:
        await receive_hello(websocket)
        await publisher.publish(legacy)
        await publisher.publish(without_assignment)
        await publisher.publish_raw(b"{not json", "document.status_changed")
        await publisher.publish_raw(b'{"type": "document.exploded"}', "document.exploded")
        await publisher.publish(marker)
        got = await receive_until(websocket, _is(marker))
        assert got == [expected_message(marker)]
        await assert_open_quietly(websocket, 0.3)


# ------------------------------------------------------------------- user re-check


async def _visible_event_closes(
    server: LiveServer, users: Users, publisher: EventPublisher, user: WsUser, change: Any
) -> tuple[int | None, str, list[dict[str, Any]]]:
    async with ws_client(server.url, token=users.token(user)) as websocket:
        await receive_hello(websocket)
        await change()
        # Visible to the user as they were when the socket opened.
        await publisher.publish(changed(department=ACC, previous=ACC))
        closed = await wait_closed(websocket)
    return closed.code, closed.reason, closed.messages


async def test_a_changed_department_closes_with_user_changed_before_the_event(
    server: LiveServer, users: Users, publisher: EventPublisher
) -> None:
    user = await users.reviewer(ACC)
    result = await _visible_event_closes(
        server, users, publisher, user, lambda: users.update(user, department=TRA)
    )
    assert result == (1000, "user_changed", [])


async def test_a_changed_role_closes_with_user_changed_before_the_event(
    server: LiveServer, users: Users, publisher: EventPublisher
) -> None:
    user = await users.reviewer(ACC)
    result = await _visible_event_closes(
        server, users, publisher, user, lambda: users.update(user, role=UserRole.ADMIN)
    )
    assert result == (1000, "user_changed", [])


async def test_a_deleted_user_is_closed_with_4401_before_the_event(
    server: LiveServer, users: Users, publisher: EventPublisher
) -> None:
    user = await users.admin()
    result = await _visible_event_closes(server, users, publisher, user, lambda: users.delete(user))
    assert result == (4401, "not_authenticated", [])


async def test_a_changed_display_name_changes_nothing(
    server: LiveServer, users: Users, publisher: EventPublisher
) -> None:
    user = await users.reviewer(ACC)
    event = changed(department=ACC, previous=ACC)
    async with ws_client(server.url, token=users.token(user)) as websocket:
        await receive_hello(websocket)
        await users.update(user, display_name="Renamed")
        await publisher.publish(event)
        assert await receive_until(websocket, _is(event)) == [expected_message(event)]


async def test_the_ping_tick_notices_a_changed_user_without_any_event(
    migrated_database: Settings, users: Users
) -> None:
    from digital_mailroom.api.ws import WsOptions

    user = await users.reviewer(ACC)
    async with (
        running_server(migrated_database, WsOptions(heartbeat_seconds=1)) as live,
        ws_client(live.url, token=users.token(user)) as websocket,
    ):
        await receive_hello(websocket)
        await users.update(user, department=CUS)
        closed = await wait_closed(websocket, within=4)
    assert (closed.code, closed.reason) == (1000, "user_changed")
    assert all(message["type"] == "ping" for message in closed.messages)


# --------------------------------------------------------- end to end via the outbox


async def test_an_event_written_to_the_outbox_reaches_the_socket_through_the_relay(
    server: LiveServer, users: Users, migrated_database: Settings
) -> None:
    reviewer = await users.reviewer(ACC)
    event = status_changed(
        uuid.uuid4(),
        status=DocumentStatus.NEEDS_REVIEW,
        version=5,
        assignment_version=1,
        department=ACC,
        previous_department=None,
        uploaded_by=None,
    )
    engine = create_engine(migrated_database)
    factory = create_session_factory(engine)
    broker = BrokerConnection(migrated_database.rabbitmq_url)
    broker.start()
    try:
        async with ws_client(server.url, token=users.token(reviewer)) as websocket:
            await receive_hello(websocket)
            async with factory() as session, session.begin():
                await enqueue_event(session, event)
            assert await broker.wait_connected(10)
            relay = OutboxRelay(factory, broker)
            assert await relay.run_once() == (1, 1)
            assert await receive_until(websocket, _is(event)) == [expected_message(event)]
    finally:
        await broker.close()
        await engine.dispose()
    assert await wait_for(lambda: server.hub.events_received >= 1, 1)


async def test_an_assignment_reaches_every_socket_in_scope_with_the_status_unchanged(
    server: LiveServer, users: Users, migrated_database: Settings
) -> None:
    """`POST /assignment` (`review.actions.assign_review`) -> outbox -> relay -> sockets:
    a `document.status_changed` with the unchanged status and `version` and the new
    `assignmentVersion`, for the admin and the department's reviewers only."""
    admin = await users.admin()
    assignee = await users.reviewer(ACC)
    colleague = await users.reviewer(ACC)
    outsider = await users.reviewer(TRA)
    engine = create_engine(migrated_database)
    factory = create_session_factory(engine)
    broker = BrokerConnection(migrated_database.rabbitmq_url)
    broker.start()
    try:
        async with factory() as session, session.begin():
            document = Document(
                sha256=uuid.uuid4().hex * 2,
                original_filename="invoice.xml",
                stored_path="documents/ws/invoice.xml",
                content_type="application/xml",
                size_bytes=1,
                reference_date=_today(),
                department=ACC,
                status=DocumentStatus.NEEDS_REVIEW,
                version=4,
            )
            session.add(document)
            await session.flush()
            document_id = document.id
        marker = changed(department=TRA, previous=TRA)
        async with (
            ws_client(server.url, token=users.token(admin)) as admin_socket,
            ws_client(server.url, token=users.token(assignee)) as assignee_socket,
            ws_client(server.url, token=users.token(colleague)) as colleague_socket,
            ws_client(server.url, token=users.token(outsider)) as outsider_socket,
        ):
            sockets = (admin_socket, assignee_socket, colleague_socket, outsider_socket)
            for websocket in sockets:
                await receive_hello(websocket)
            async with factory() as session, session.begin():
                actor = await session.get_one(User, admin.id)
                outcome = await assign_review(
                    session,
                    CurrentUser.from_row(actor),
                    document_id,
                    expected_assignment_version=1,
                    assignee_id=assignee.id,
                    due_on=None,
                )
                await enqueue_event(session, marker)
            assert (outcome.version, outcome.assignment_version) == (4, 2)
            assert await broker.wait_connected(10)
            assert await OutboxRelay(factory, broker).run_once() == (2, 2)

            def is_assignment(message: dict[str, Any]) -> bool:
                return message.get("id") == str(document_id)

            for websocket in (admin_socket, assignee_socket, colleague_socket):
                [message] = await receive_until(websocket, is_assignment)
                assert {key: message[key] for key in message if key != "at"} == {
                    "type": "document.status_changed",
                    "id": str(document_id),
                    "status": "NEEDS_REVIEW",
                    "department": "accounting",
                    "version": 4,
                    "assignmentVersion": 2,
                }
            # The other department's reviewer gets only the marker.
            assert await receive_until(outsider_socket, _is(marker)) == [expected_message(marker)]
    finally:
        await broker.close()
        await engine.dispose()


def _today() -> date:
    return date(2026, 11, 25)
