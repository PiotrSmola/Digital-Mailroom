"""`/ws` under load and at shutdown: the slow-client policy, closing cleanly, no leaks."""

import asyncio
import contextlib
import socket
from collections.abc import AsyncIterator

import pytest
from test_api_ws_support import (
    EventPublisher,
    LiveServer,
    Users,
    build_app,
    changed,
    receive,
    receive_hello,
    receive_until,
    running_server,
    start_server,
    wait_closed,
    wait_for,
    ws_client,
    ws_task_names,
)

from digital_mailroom.api.ws import WsOptions
from digital_mailroom.config import Settings
from digital_mailroom.domain.status import DocumentStatus


@pytest.fixture
async def users(migrated_database: Settings) -> AsyncIterator[Users]:
    created = Users(migrated_database)
    try:
        yield created
    finally:
        await created.close()


@pytest.fixture
async def publisher(migrated_database: Settings) -> AsyncIterator[EventPublisher]:
    async with EventPublisher(migrated_database) as events:
        yield events


# ----------------------------------------------------------------------- slow clients


async def test_a_burst_beyond_the_queue_closes_the_connection_with_1013(
    migrated_database: Settings, users: Users
) -> None:
    options = WsOptions(queue_size=8)
    async with running_server(migrated_database, options) as live:
        async with ws_client(live.url, token=users.token(await users.admin())) as websocket:
            await receive_hello(websocket)
            # 50 events offered in one go (no await in between): more than the queue holds.
            for _ in range(50):
                live.hub.dispatch(changed(department=None, previous=None))
            closed = await wait_closed(websocket)
        assert closed.code == 1013
        assert len(closed.messages) <= 8
        assert await wait_for(lambda: live.hub.connection_count == 0, 2)


async def test_a_client_that_stops_reading_is_dropped_and_the_others_get_everything(
    migrated_database: Settings,
    users: Users,
    publisher: EventPublisher,
    capsys: pytest.CaptureFixture[str],
) -> None:
    options = WsOptions(send_timeout_seconds=1.0, close_timeout_seconds=1.0)
    total = 3000
    token = users.token(await users.admin())
    async with running_server(migrated_database, options) as live:
        # A client that stops reading at once, with small socket buffers on both ends
        # (the kernel would otherwise absorb megabytes on loopback): the server's writes
        # back up after a few hundred messages.
        raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        raw.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        raw.setblocking(False)
        await asyncio.get_running_loop().sock_connect(raw, ("127.0.0.1", live.port))
        async with (
            ws_client(live.url, token=token, sock=raw, max_queue=1) as slow,
            ws_client(live.url, token=token) as fast,
        ):
            await receive_hello(fast)
            assert await wait_for(lambda: live.hub.connection_count == 2, 2)
            assert _shrink_server_send_buffer(live, raw.getsockname())
            events = [
                changed(department=None, previous=None, status=DocumentStatus.TEXT_READY)
                for _ in range(total)
            ]
            last = str(events[-1].document_id)
            reader = asyncio.create_task(
                receive_until(fast, lambda m: m.get("id") == last, within=60)
            )
            # Chunks well below the queue size: the fast reader keeps up with each one.
            await publisher.publish_many(events, chunk=50)
            got = await reader
            assert [m["id"] for m in got] == [str(e.document_id) for e in events]

            # The slow one was dropped meanwhile (and only it).
            assert await wait_for(lambda: live.hub.connection_count == 1, 10)
            assert capsys.readouterr().out.count('"event": "ws_client_too_slow"') == 1
            # Reading now, it finds what the socket buffers held. The 1013 close frame
            # was sent after that data, but the server does not wait for a client that
            # does not read: it gives up on the close after `close_timeout_seconds` and
            # drops the link, so the client may see no close frame at all (1006 in a
            # browser). The panel reconnects either way and refetches after `hello`.
            closed = await wait_closed(slow, within=20)
        assert closed.code in {1013, None}
        assert closed.messages[0]["type"] == "hello"
        assert 1 < len(closed.messages) < total


def _shrink_server_send_buffer(live: LiveServer, client_address: tuple[str, int]) -> bool:
    """Give the server side of the client's connection a minimal kernel send buffer."""
    for protocol in live.server.server_state.connections:
        transport = getattr(protocol, "transport", None)
        if transport is None or transport.get_extra_info("peername") != client_address:
            continue
        server_socket = transport.get_extra_info("socket")
        server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        return True
    return False


# ------------------------------------------------------------------------- shutdown


async def test_server_shutdown_closes_sockets_and_leaves_no_task_or_queue(
    migrated_database: Settings, users: Users, publisher: EventPublisher
) -> None:
    live = await start_server(build_app(migrated_database))
    queue_name = live.hub.queue_name
    stopped = False
    try:
        token = users.token(await users.admin())
        async with ws_client(live.url, token=token) as one, ws_client(live.url, token=token) as two:
            await receive_hello(one)
            await receive_hello(two)
            assert {"ws-receive", "ws-send", "ws-tick"} <= ws_task_names()
            await live.stop()
            stopped = True
            # uvicorn closes open sockets itself (1012, service restart) before the
            # application's shutdown; the panel reconnects on it like on 1001.
            for websocket in (one, two):
                closed = await wait_closed(websocket)
                assert closed.code in {1001, 1012}
    finally:
        if not stopped:
            await live.stop()
    assert live.hub.stopping.is_set()
    assert live.hub.connection_count == 0
    assert not any(name.startswith("ws-") for name in ws_task_names())
    assert not await publisher.queue_exists(queue_name)


async def test_application_shutdown_closes_open_sockets_with_1001(
    migrated_database: Settings, users: Users, publisher: EventPublisher
) -> None:
    # The application's lifespan run by hand (uvicorn's off), so it stops while sockets
    # are still open, as under a server that leaves them to the application.
    app = build_app(migrated_database)
    lifespan = app.router.lifespan_context(app)
    await lifespan.__aenter__()
    exited = False
    live = await start_server(app, lifespan="off")
    try:
        token = users.token(await users.admin())
        async with ws_client(live.url, token=token) as websocket:
            await receive_hello(websocket)
            closing = asyncio.create_task(wait_closed(websocket))
            await lifespan.__aexit__(None, None, None)
            exited = True
            closed = await closing
        assert (closed.code, closed.messages) == (1001, [])
        assert live.hub.connection_count == 0
        assert not any(name.startswith("ws-") for name in ws_task_names())
        assert not await publisher.queue_exists(live.hub.queue_name)
        # A socket opened after the shutdown started is turned away with 1001.
        async with ws_client(live.url, token=token) as late:
            refused = await wait_closed(late)
        assert refused.code == 1001
    finally:
        if not exited:
            with contextlib.suppress(Exception):
                await lifespan.__aexit__(None, None, None)
        await live.stop()


async def test_a_shutdown_while_waiting_for_the_broker_does_not_hang(
    migrated_database: Settings,
) -> None:
    # Nothing listens on this port: the hub never subscribes; stopping must still be quick.
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    settings = migrated_database.model_copy(
        update={"rabbitmq_host": "127.0.0.1", "rabbitmq_port": port}
    )
    live = await start_server(build_app(settings), wait_subscribed=False)
    assert not live.hub.subscribed
    loop = asyncio.get_running_loop()
    started = loop.time()
    await live.stop()
    assert loop.time() - started < 10
    assert not any(name.startswith("ws-") for name in ws_task_names())


async def test_pings_and_events_share_one_writer(
    migrated_database: Settings, users: Users, publisher: EventPublisher
) -> None:
    # Pings interleave with a stream of events without corrupting either.
    options = WsOptions(heartbeat_seconds=1)
    token = users.token(await users.admin())
    async with (
        running_server(migrated_database, options) as live,
        ws_client(live.url, token=token) as websocket,
    ):
        await receive_hello(websocket)
        seen_ping = False
        for _ in range(15):
            await publisher.publish(changed(department=None, previous=None))
            await asyncio.sleep(0.1)
        deadline = loop_time() + 5
        events = 0
        while events < 15 and loop_time() < deadline:
            message = await receive(websocket)
            if message["type"] == "ping":
                seen_ping = True
                await websocket.send('{"type": "pong"}')
            else:
                events += 1
        assert events == 15
        assert seen_ping


def loop_time() -> float:
    return asyncio.get_running_loop().time()
