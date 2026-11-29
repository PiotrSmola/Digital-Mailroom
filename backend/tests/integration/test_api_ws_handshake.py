"""`/ws` handshake: the Origin check, the session cookie, `hello`, invalid client frames."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr
from test_api_ws_support import (
    ALLOWED_ORIGIN,
    FOREIGN_ORIGIN,
    LiveServer,
    Users,
    assert_open_quietly,
    receive,
    receive_hello,
    running_server,
    wait_closed,
    ws_client,
)
from websockets.exceptions import InvalidStatus

from digital_mailroom.api.auth import TOKEN_LIFETIME
from digital_mailroom.api.ws import WsOptions
from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department


@pytest.fixture
async def users(migrated_database: Settings) -> AsyncIterator[Users]:
    created = Users(migrated_database)
    try:
        yield created
    finally:
        await created.close()


@pytest.fixture
async def server(migrated_database: Settings) -> AsyncIterator[LiveServer]:
    async with running_server(migrated_database) as live:
        yield live


# ------------------------------------------------------------------------------ Origin


@pytest.mark.parametrize(
    "origin",
    [None, FOREIGN_ORIGIN, "null", "http://localhost:8081", "https://localhost:8080"],
    ids=["missing", "foreign", "null", "other-port", "other-scheme"],
)
async def test_an_origin_not_on_the_list_is_refused_before_the_handshake(
    server: LiveServer, users: Users, origin: str | None
) -> None:
    # Even with a valid session: the Origin check comes first and opens no socket.
    token = users.token(await users.admin())
    with pytest.raises(InvalidStatus) as refused:
        async with ws_client(server.url, token=token, origin=origin):
            pass
    assert refused.value.response.status_code == 403


async def test_an_allowed_origin_with_a_session_gets_hello_first(
    server: LiveServer, users: Users
) -> None:
    token = users.token(await users.reviewer(Department.ACCOUNTING))
    before = datetime.now(UTC)
    async with ws_client(server.url, token=token, origin=ALLOWED_ORIGIN) as websocket:
        hello = await receive(websocket)
        assert set(hello) == {"type", "protocol", "heartbeatSeconds", "at"}
        assert hello["type"] == "hello"
        assert hello["protocol"] == 1
        assert hello["heartbeatSeconds"] == 25
        at = datetime.fromisoformat(hello["at"])
        assert hello["at"].endswith("Z") and len(hello["at"]) == len("2026-11-23T11:00:00.000Z")
        assert before - timedelta(seconds=1) <= at <= datetime.now(UTC) + timedelta(seconds=1)
        await assert_open_quietly(websocket, 0.5)


async def test_origins_are_compared_after_normalising_case_and_default_ports(
    migrated_database: Settings, users: Users
) -> None:
    settings = migrated_database.model_copy(update={"allowed_origins": ["http://panel.lan"]})
    async with running_server(settings) as live:
        token = users.token(await users.admin())
        async with ws_client(live.url, token=token, origin="http://Panel.LAN:80") as websocket:
            await receive_hello(websocket)


# ----------------------------------------------------------------------------- session


async def test_no_cookie_is_accepted_and_closed_with_4401(server: LiveServer) -> None:
    async with ws_client(server.url) as websocket:
        closed = await wait_closed(websocket)
    assert (closed.code, closed.reason, closed.messages) == (4401, "not_authenticated", [])


@pytest.mark.parametrize(
    "token",
    ["", "not-a-jwt", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJl"],
    ids=["empty", "garbage", "bad-signature"],
)
async def test_a_bad_cookie_is_closed_with_4401(server: LiveServer, token: str) -> None:
    async with ws_client(server.url, token=token) as websocket:
        closed = await wait_closed(websocket)
    assert (closed.code, closed.reason, closed.messages) == (4401, "not_authenticated", [])


async def test_a_token_signed_with_another_secret_is_closed_with_4401(
    server: LiveServer, users: Users, migrated_database: Settings
) -> None:
    user = await users.admin()
    other = Users(migrated_database.model_copy(update={"jwt_secret": SecretStr("x" * 48)}))
    try:
        token = other.token(user)
    finally:
        await other.close()
    async with ws_client(server.url, token=token) as websocket:
        closed = await wait_closed(websocket)
    assert closed.code == 4401


async def test_an_expired_token_is_closed_with_4401(server: LiveServer, users: Users) -> None:
    user = await users.admin()
    token = users.token(user, now=datetime.now(UTC) - TOKEN_LIFETIME - timedelta(minutes=1))
    async with ws_client(server.url, token=token) as websocket:
        closed = await wait_closed(websocket)
    assert (closed.code, closed.messages) == (4401, [])


async def test_a_token_of_a_deleted_user_is_closed_with_4401(
    server: LiveServer, users: Users
) -> None:
    user = await users.admin()
    token = users.token(user)
    await users.delete(user)
    async with ws_client(server.url, token=token) as websocket:
        closed = await wait_closed(websocket)
    assert (closed.code, closed.messages) == (4401, [])


async def test_a_token_of_an_unknown_user_is_closed_with_4401(
    server: LiveServer, users: Users
) -> None:
    async with ws_client(server.url, token=users.token(uuid.uuid4())) as websocket:
        closed = await wait_closed(websocket)
    assert closed.code == 4401


async def test_a_bearer_header_is_not_accepted_on_the_websocket(
    server: LiveServer, users: Users
) -> None:
    token = users.token(await users.admin())
    async with ws_client(
        server.url, extra_headers={"Authorization": f"Bearer {token}"}
    ) as websocket:
        closed = await wait_closed(websocket)
    assert closed.code == 4401


async def test_the_socket_is_closed_with_4401_when_the_token_expires(
    server: LiveServer, users: Users
) -> None:
    token = users.token_expiring_in(await users.admin(), 2.0)
    async with ws_client(server.url, token=token) as websocket:
        await receive_hello(websocket)
        closed = await wait_closed(websocket, within=6)
    assert (closed.code, closed.reason) == (4401, "not_authenticated")


# ---------------------------------------------------------------------- client frames


@pytest.mark.parametrize(
    "frame",
    [
        "not json",
        json.dumps({"type": "subscribe"}),
        json.dumps({"type": "pong", "extra": 1}),
        json.dumps(["pong"]),
        json.dumps({"type": "pong", "pad": "x" * 5000}),
        b"\x00\x01",
    ],
    ids=["not-json", "unknown-type", "extra-key", "not-an-object", "over-4kib", "binary"],
)
async def test_an_invalid_client_frame_closes_with_4400(
    server: LiveServer, users: Users, frame: str | bytes
) -> None:
    token = users.token(await users.admin())
    async with ws_client(server.url, token=token) as websocket:
        await receive_hello(websocket)
        await websocket.send(frame)
        closed = await wait_closed(websocket)
    assert (closed.code, closed.reason) == (4400, "invalid_request")


async def test_a_pong_keeps_the_socket_open(server: LiveServer, users: Users) -> None:
    token = users.token(await users.admin())
    async with ws_client(server.url, token=token) as websocket:
        await receive_hello(websocket)
        for _ in range(3):
            await websocket.send(json.dumps({"type": "pong"}))
        await assert_open_quietly(websocket, 0.5)


# --------------------------------------------------------------------------- heartbeat


async def test_pings_every_heartbeat_and_4408_after_client_silence(
    migrated_database: Settings, users: Users
) -> None:
    options = WsOptions(heartbeat_seconds=1, client_silence_seconds=2.5)
    async with running_server(migrated_database, options) as live:
        token = users.token(await users.admin())
        async with ws_client(live.url, token=token) as answering:
            hello = await receive_hello(answering)
            assert hello["heartbeatSeconds"] == 1
            loop = asyncio.get_running_loop()
            started = loop.time()
            pings = 0
            # A client that answers every ping stays connected past the silence limit.
            while loop.time() - started < 4:
                message = await receive(answering, within=3)
                assert set(message) == {"type", "at"} and message["type"] == "ping"
                pings += 1
                await answering.send(json.dumps({"type": "pong"}))
            assert pings >= 3

        async with ws_client(live.url, token=token) as silent:
            await receive_hello(silent)
            started = loop.time()
            closed = await wait_closed(silent, within=6)
            elapsed = loop.time() - started
    assert closed.code == 4408
    assert [m["type"] for m in closed.messages] == ["ping"] * len(closed.messages)
    assert 2.0 <= elapsed <= 4.5
