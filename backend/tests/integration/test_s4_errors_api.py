"""Every error of the app has the contract's `{code, details?}` body."""

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import APIRouter, FastAPI, Query

from digital_mailroom.api.app import create_app
from digital_mailroom.api.errors import CORRELATION_HEADER, ApiError, ErrorCode
from digital_mailroom.config import Settings

ORIGIN = {"Origin": "http://localhost:8080"}

probe = APIRouter(prefix="/api/test-probe")


@probe.get("/boom")
async def boom() -> None:
    raise RuntimeError("database password is hunter2")  # must not reach the client


@probe.get("/conflict")
async def conflict() -> None:
    raise ApiError(409, ErrorCode.DOCUMENT_VERSION_CONFLICT, status="NEEDS_REVIEW", version=3)


@probe.get("/numbers")
async def numbers(first: int = Query(gt=0, le=100)) -> dict[str, int]:
    return {"first": first}


@pytest.fixture
async def app(settings: Settings) -> AsyncIterator[FastAPI]:
    application = create_app(settings)
    application.include_router(probe)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def http(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    # The app's own handler answers 500; don't re-raise the exception into the test.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


async def test_an_unknown_route_is_not_found(http: httpx.AsyncClient) -> None:
    for path in ("/api/nothing-here", "/nothing", "/api/auth/me/extra"):
        response = await http.get(path)
        assert (response.status_code, response.json()) == (404, {"code": "not_found"})


async def test_a_wrong_method_is_method_not_allowed(http: httpx.AsyncClient) -> None:
    response = await http.get("/api/auth/login")

    assert response.status_code == 405
    assert response.json() == {"code": "method_not_allowed"}
    assert response.headers["allow"] == "POST"


async def test_a_wrong_method_on_a_post_route_is_checked_for_origin_first(
    http: httpx.AsyncClient,
) -> None:
    # PUT is a state-changing method: a cross-site one is refused before routing.
    response = await http.put("/api/auth/me", headers={"Origin": "http://evil.example"})

    assert (response.status_code, response.json()) == (403, {"code": "origin_not_allowed"})


async def test_a_parameter_error_is_invalid_request_with_paths(http: httpx.AsyncClient) -> None:
    too_big = await http.get("/api/test-probe/numbers", params={"first": 101})
    not_int = await http.get("/api/test-probe/numbers", params={"first": "x"})
    missing = await http.get("/api/test-probe/numbers")

    assert too_big.status_code == 422
    assert too_big.json() == {
        "code": "invalid_request",
        "details": {"errors": [{"path": "first", "type": "less_than_equal"}]},
    }
    assert not_int.json()["details"]["errors"] == [{"path": "first", "type": "int_parsing"}]
    assert missing.json()["details"]["errors"] == [{"path": "first", "type": "missing"}]


async def test_an_unexpected_exception_is_internal_error_without_detail(
    http: httpx.AsyncClient,
) -> None:
    response = await http.get("/api/test-probe/boom")

    assert response.status_code == 500
    assert response.json() == {"code": "internal_error"}
    assert "hunter2" not in response.text
    assert len(response.headers[CORRELATION_HEADER]) == 36


async def test_an_api_error_renders_camel_case_details(http: httpx.AsyncClient) -> None:
    response = await http.get("/api/test-probe/conflict")

    assert response.status_code == 409
    assert response.json() == {
        "code": "document_version_conflict",
        "details": {"status": "NEEDS_REVIEW", "version": 3},
    }


async def test_a_protected_route_without_credentials_is_not_authenticated(
    http: httpx.AsyncClient,
) -> None:
    response = await http.get("/api/auth/me")

    assert (response.status_code, response.json()) == (401, {"code": "not_authenticated"})


async def test_the_host_check_still_answers_first(http: httpx.AsyncClient) -> None:
    response = await http.get("/api/auth/me", headers={"Host": "evil.example"})

    assert response.status_code == 400  # plain text, outside the contract
