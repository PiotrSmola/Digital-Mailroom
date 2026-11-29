"""`/ws` and the broker: one queue per API instance, outages, `hello` after recovery."""

from collections.abc import AsyncIterator

import pytest
from test_api_ws_support import (
    BrokerProxy,
    EventPublisher,
    Users,
    changed,
    expected_message,
    receive,
    receive_hello,
    receive_until,
    running_server,
    wait_closed,
    wait_for,
    ws_client,
)

from digital_mailroom.api.ws import WsOptions
from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department

ACC = Department.ACCOUNTING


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


@pytest.fixture
async def proxy(settings: Settings) -> AsyncIterator[BrokerProxy]:
    forwarder = BrokerProxy(settings.rabbitmq_host, settings.rabbitmq_port)
    await forwarder.start()
    try:
        yield forwarder
    finally:
        await forwarder.stop()


async def test_two_api_instances_each_deliver_every_event_to_their_own_sockets(
    migrated_database: Settings, users: Users, publisher: EventPublisher
) -> None:
    admin = await users.admin()
    reviewer = await users.reviewer(ACC)
    event = changed(department=ACC, previous=None)
    async with (
        running_server(migrated_database) as first,
        running_server(migrated_database) as second,
    ):
        assert first.hub.queue_name != second.hub.queue_name
        assert await publisher.queue_exists(first.hub.queue_name)
        assert await publisher.queue_exists(second.hub.queue_name)
        async with (
            ws_client(first.url, token=users.token(admin)) as admin_first,
            ws_client(second.url, token=users.token(admin)) as admin_second,
            ws_client(first.url, token=users.token(reviewer)) as reviewer_first,
            ws_client(second.url, token=users.token(reviewer)) as reviewer_second,
        ):
            sockets = (admin_first, admin_second, reviewer_first, reviewer_second)
            for websocket in sockets:
                await receive_hello(websocket)
            await publisher.publish(event)
            for websocket in sockets:
                assert await receive(websocket) == expected_message(event)
        # Each instance consumed the event once, from its own queue.
        assert (first.hub.events_received, second.hub.events_received) == (1, 1)


async def test_hello_is_sent_again_once_the_broker_is_back(
    migrated_database: Settings, users: Users, publisher: EventPublisher, proxy: BrokerProxy
) -> None:
    admin = await users.admin()
    options = WsOptions(subscribe_wait_seconds=0.5)
    async with running_server(proxy.via(migrated_database), options) as live:
        queue_name = live.hub.queue_name
        async with ws_client(live.url, token=users.token(admin)) as websocket:
            await receive_hello(websocket)

            await proxy.stop()  # the API instance loses the broker
            assert await wait_for(lambda: not live.hub.subscribed, 10)
            # Its queue went with the connection: what is published now is lost for it.
            await publisher.publish(changed(department=ACC, previous=ACC))

            # A new socket during the outage cannot be subscribed: 1013, no hello.
            async with ws_client(live.url, token=users.token(admin)) as during_outage:
                refused = await wait_closed(during_outage, within=5)
            assert (refused.code, refused.messages) == (1013, [])

            await proxy.start()  # the broker is back (same address)
            # The open socket survived the outage and gets a second hello once the queue,
            # its binding and the consumer are restored: the panel refetches everything.
            # (An event published during the outage may or may not have made it.)
            messages = await receive_until(
                websocket, lambda message: message["type"] == "hello", within=30
            )
            assert all(m["type"] != "hello" for m in messages[:-1])
            assert live.hub.subscribed
            assert live.hub.queue_name == queue_name
            assert await publisher.queue_exists(queue_name)

            after = changed(department=ACC, previous=ACC)
            await publisher.publish(after)
            assert await receive_until(
                websocket, lambda message: message.get("id") == str(after.document_id)
            ) == [expected_message(after)]

        # New sockets are served again.
        async with ws_client(live.url, token=users.token(admin)) as fresh:
            await receive_hello(fresh)


async def test_an_instance_started_without_the_broker_refuses_with_1013_then_serves(
    migrated_database: Settings, users: Users, publisher: EventPublisher, proxy: BrokerProxy
) -> None:
    admin = await users.admin()
    await proxy.stop()  # nothing listens on the proxy's port yet
    options = WsOptions(subscribe_wait_seconds=0.5)
    async with running_server(proxy.via(migrated_database), options, wait_subscribed=False) as live:
        assert not live.hub.subscribed
        async with ws_client(live.url, token=users.token(admin)) as early:
            refused = await wait_closed(early)
        assert (refused.code, refused.messages) == (1013, [])

        await proxy.start()
        assert await wait_for(lambda: live.hub.subscribed, 30)
        event = changed(department=None, previous=None)
        async with ws_client(live.url, token=users.token(admin)) as websocket:
            await receive_hello(websocket)
            await publisher.publish(event)
            assert await receive(websocket) == expected_message(event)
