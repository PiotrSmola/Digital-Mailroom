import httpx


async def test_health_reports_ok_when_database_and_broker_are_up(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["checks"] == {
        "database": {"status": "ok", "error": None},
        "broker": {"status": "ok", "error": None},
    }
