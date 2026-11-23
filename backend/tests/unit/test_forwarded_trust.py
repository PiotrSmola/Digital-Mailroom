"""The FORWARDED_ALLOW_IPS default from compose.yaml, as uvicorn's proxy middleware reads it."""

from typing import Any

import pytest
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

# Keep in sync with compose.yaml / .env.example (`FORWARDED_ALLOW_IPS`).
COMPOSE_DEFAULT = "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fd00::/8"


async def _client_seen_by_app(peer: str, forwarded_for: str) -> tuple[str, int] | None:
    seen: dict[str, Any] = {}

    async def app(scope: Any, receive: Any, send: Any) -> None:
        seen["client"] = scope["client"]

    middleware = ProxyHeadersMiddleware(app, trusted_hosts=COMPOSE_DEFAULT)
    scope = {
        "type": "http",
        "client": (peer, 5000),
        "headers": [(b"x-forwarded-for", forwarded_for.encode())],
    }
    await middleware(scope, None, None)  # type: ignore[arg-type]
    client: tuple[str, int] | None = seen["client"]
    return client


@pytest.mark.parametrize(
    "peer", ["10.1.2.3", "172.18.0.5", "192.168.65.1", "fd00::5", "fd12:3456:789a::2"]
)
async def test_private_docker_peers_are_trusted(peer: str) -> None:
    client = await _client_seen_by_app(peer, "203.0.113.9")

    assert client is not None
    assert client[0] == "203.0.113.9"


@pytest.mark.parametrize("peer", ["203.0.113.50", "2001:db8::1", "fe80::1", "172.32.0.1"])
async def test_public_peers_cannot_spoof_the_client_address(peer: str) -> None:
    client = await _client_seen_by_app(peer, "6.6.6.6")

    assert client is not None
    assert client[0] == peer
