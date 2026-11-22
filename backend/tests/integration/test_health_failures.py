import httpx
from fastapi import FastAPI

from digital_mailroom import __version__
from digital_mailroom.api.app import create_app
from digital_mailroom.config import Settings

# Nothing listens on port 1 of the loopback interface: connections are refused at once.
UNREACHABLE_DATABASE = {"postgres_host": "127.0.0.1", "postgres_port": 1}
UNREACHABLE_BROKER = {"rabbitmq_host": "127.0.0.1", "rabbitmq_port": 1}


async def _get_health(settings: Settings) -> httpx.Response:
    app: FastAPI = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
            return await http.get("/health")


async def test_health_is_503_and_names_database_when_database_is_unreachable(
    settings: Settings,
) -> None:
    response = await _get_health(settings.model_copy(update=UNREACHABLE_DATABASE))

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "error"
    assert body["checks"]["database"]["status"] == "error"
    assert body["checks"]["database"]["error"]
    assert body["checks"]["broker"] == {"status": "ok", "error": None}


async def test_health_is_503_and_names_broker_when_broker_is_unreachable(
    settings: Settings,
) -> None:
    response = await _get_health(settings.model_copy(update=UNREACHABLE_BROKER))

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "error"
    assert body["checks"]["broker"]["status"] == "error"
    assert body["checks"]["broker"]["error"]
    assert body["checks"]["database"] == {"status": "ok", "error": None}


async def test_health_is_503_when_both_dependencies_are_unreachable(settings: Settings) -> None:
    response = await _get_health(
        settings.model_copy(update={**UNREACHABLE_DATABASE, **UNREACHABLE_BROKER})
    )

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "error"
    assert {name: check["status"] for name, check in body["checks"].items()} == {
        "database": "error",
        "broker": "error",
    }


async def test_health_error_body_does_not_leak_secrets(settings: Settings) -> None:
    response = await _get_health(
        settings.model_copy(update={**UNREACHABLE_DATABASE, **UNREACHABLE_BROKER})
    )

    assert settings.postgres_password.get_secret_value() not in response.text
    assert settings.rabbitmq_password.get_secret_value() not in response.text
    assert "127.0.0.1" not in response.text


async def test_health_reports_version(client: httpx.AsyncClient) -> None:
    response = await client.get("/health")

    assert response.json()["version"] == __version__
