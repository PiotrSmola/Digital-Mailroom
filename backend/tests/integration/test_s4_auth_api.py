"""`/api/auth/*`, the session cookie, bearer tokens, the rate limit and the Origin check."""

import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, func, select

from digital_mailroom.api.app import create_app
from digital_mailroom.api.auth import AUTH_COOKIE_NAME, TOKEN_LIFETIME, CurrentUser, issue_token
from digital_mailroom.api.ratelimit import MAX_FAILURES_PER_ADDRESS, MAX_FAILURES_PER_EMAIL
from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department, Document, LoginFailure, User, UserRole
from digital_mailroom.db.session import create_engine, create_session_factory

# `make_user` (tests/conftest.py) gives every user this password by default, and
# TEST_ORIGIN is in the default ALLOWED_ORIGINS.
TEST_PASSWORD = "correct horse battery staple"  # noqa: S105
TEST_ORIGIN = "http://localhost:8080"
MakeUser = Callable[..., Awaitable[CurrentUser]]

LOGIN = "/api/auth/login"
TOKEN_URL = "/api/auth/token"  # noqa: S105 (a path)
LOGOUT = "/api/auth/logout"
ME = "/api/auth/me"
ORIGIN = {"Origin": TEST_ORIGIN}


async def _app(settings: Settings) -> AsyncGenerator[FastAPI]:
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def app_settings(migrated_database: Settings) -> Settings:
    return migrated_database


@pytest.fixture
async def http(app_settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    async for application in _app(app_settings):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client


async def _login(
    http: httpx.AsyncClient, email: str, password: str = TEST_PASSWORD
) -> httpx.Response:
    return await http.post(LOGIN, json={"email": email, "password": password}, headers=ORIGIN)


def _set_cookie(response: httpx.Response) -> str:
    [header] = response.headers.get_list("set-cookie")
    return header


async def _failures(settings: Settings) -> list[LoginFailure]:
    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session:
            return list(await session.scalars(select(LoginFailure)))
    finally:
        await engine.dispose()


# -------------------------------------------------------------------------- login


async def test_login_sets_a_strict_http_only_session_cookie_and_returns_the_user(
    http: httpx.AsyncClient, make_user: MakeUser
) -> None:
    user = await make_user(
        role=UserRole.REVIEWER,
        department=Department.ACCOUNTING,
        email="anna@example.test",
        display_name="Anna Nowak",
    )

    response = await _login(http, "anna@example.test")

    assert response.status_code == 200
    assert response.json() == {
        "id": str(user.id),
        "email": "anna@example.test",
        "displayName": "Anna Nowak",
        "role": "reviewer",
        "department": "accounting",
    }
    cookie = _set_cookie(response)
    attributes = [part.strip() for part in cookie.split(";")]
    assert attributes[0].startswith(f"{AUTH_COOKIE_NAME}=")
    lowered = {attribute.lower() for attribute in attributes[1:]}
    assert {"httponly", "samesite=strict", "path=/", "max-age=28800"} <= lowered
    assert "secure" not in lowered  # COOKIE_SECURE defaults to false (plain http)
    assert response.cookies[AUTH_COOKIE_NAME]


async def test_an_admin_has_no_department(http: httpx.AsyncClient, make_user: MakeUser) -> None:
    await make_user(role=UserRole.ADMIN, email="boss@example.test")

    response = await _login(http, "boss@example.test")

    assert response.status_code == 200
    assert response.json()["role"] == "admin"
    assert response.json()["department"] is None


async def test_cookie_secure_adds_the_secure_flag(
    migrated_database: Settings, make_user: MakeUser
) -> None:
    await make_user(email="secure@example.test")
    settings = migrated_database.model_copy(update={"cookie_secure": True})
    async for application in _app(settings):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
            response = await _login(http, "secure@example.test")
            logout = await http.post(LOGOUT, headers=ORIGIN)

    assert response.status_code == 200
    assert "secure" in {part.strip().lower() for part in _set_cookie(response).split(";")}
    assert "secure" in {part.strip().lower() for part in _set_cookie(logout).split(";")}


async def test_the_email_is_matched_case_insensitively(
    http: httpx.AsyncClient, make_user: MakeUser
) -> None:
    await make_user(email="case@example.test")

    assert (await _login(http, "  Case@Example.TEST ")).status_code == 200


@pytest.mark.parametrize("email", ["known@example.test", "unknown@example.test"])
async def test_a_wrong_email_or_password_is_the_same_invalid_credentials(
    http: httpx.AsyncClient, make_user: MakeUser, email: str
) -> None:
    await make_user(email="known@example.test")

    response = await _login(http, email, password="wrong password")  # noqa: S106

    assert response.status_code == 401
    assert response.json() == {"code": "invalid_credentials"}
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize(
    ("body", "errors"),
    [
        ({"email": "a@example.test"}, [{"path": "password", "type": "missing"}]),
        (
            {"email": "a@example.test", "password": ""},
            [{"path": "password", "type": "string_too_short"}],
        ),
        (
            {"email": "a@example.test", "password": "x", "remember": True},
            [{"path": "remember", "type": "extra_forbidden"}],
        ),
        (
            {"email": "a" * 321, "password": "x"},
            [{"path": "email", "type": "string_too_long"}],
        ),
    ],
)
async def test_a_malformed_login_body_is_invalid_request(
    http: httpx.AsyncClient, body: dict[str, object], errors: list[dict[str, str]]
) -> None:
    response = await http.post(LOGIN, json=body, headers=ORIGIN)

    assert response.status_code == 422
    assert response.json() == {"code": "invalid_request", "details": {"errors": errors}}


async def test_a_login_body_that_is_not_json_is_invalid_request(
    http: httpx.AsyncClient,
) -> None:
    response = await http.post(
        LOGIN, content=b"{not json", headers={**ORIGIN, "content-type": "application/json"}
    )

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_request"


# ----------------------------------------------------------------------- me, logout


async def test_me_with_the_session_cookie(http: httpx.AsyncClient, make_user: MakeUser) -> None:
    user = await make_user(email="me@example.test")
    await _login(http, "me@example.test")  # the client keeps the cookie

    response = await http.get(ME)

    assert response.status_code == 200
    assert response.json()["id"] == str(user.id)


async def test_me_with_a_bearer_token(
    http: httpx.AsyncClient, make_user: MakeUser, app_settings: Settings
) -> None:
    user = await make_user()
    token = issue_token(user.id, app_settings)

    response = await http.get(ME, headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json()["email"] == user.email


async def test_the_bearer_token_wins_over_the_cookie(
    http: httpx.AsyncClient, make_user: MakeUser, app_settings: Settings
) -> None:
    await make_user(email="cookie@example.test")
    other = await make_user(email="bearer@example.test")
    await _login(http, "cookie@example.test")

    response = await http.get(
        ME, headers={"Authorization": f"Bearer {issue_token(other.id, app_settings)}"}
    )

    assert response.json()["email"] == "bearer@example.test"


async def test_me_reflects_a_role_change_at_once(
    http: httpx.AsyncClient, make_user: MakeUser, app_settings: Settings
) -> None:
    user = await make_user(role=UserRole.ADMIN)
    headers = {"Authorization": f"Bearer {issue_token(user.id, app_settings)}"}
    engine = create_engine(app_settings)
    try:
        async with create_session_factory(engine)() as session, session.begin():
            row = await session.get(User, user.id)
            assert row is not None
            row.role = UserRole.REVIEWER
            row.department = Department.TRAINEE_OFFICE
    finally:
        await engine.dispose()

    response = await http.get(ME, headers=headers)

    assert (response.json()["role"], response.json()["department"]) == (
        "reviewer",
        "trainee_office",
    )


def _expired(settings: Settings, user_id: uuid.UUID) -> str:
    issued = datetime.now(UTC) - TOKEN_LIFETIME - timedelta(seconds=5)
    return issue_token(user_id, settings, now=issued)


@pytest.mark.parametrize(
    "credentials",
    ["none", "garbage_cookie", "garbage_bearer", "expired_cookie", "expired_bearer", "deleted"],
)
async def test_me_without_a_valid_session_is_not_authenticated(
    http: httpx.AsyncClient, make_user: MakeUser, app_settings: Settings, credentials: str
) -> None:
    user = await make_user()
    headers: dict[str, str] = {}
    cookies: dict[str, str] = {}
    match credentials:
        case "garbage_cookie":
            cookies[AUTH_COOKIE_NAME] = "not-a-jwt"
        case "garbage_bearer":
            headers["Authorization"] = "Bearer not-a-jwt"
        case "expired_cookie":
            cookies[AUTH_COOKIE_NAME] = _expired(app_settings, user.id)
        case "expired_bearer":
            headers["Authorization"] = f"Bearer {_expired(app_settings, user.id)}"
        case "deleted":
            headers["Authorization"] = f"Bearer {issue_token(user.id, app_settings)}"
            engine = create_engine(app_settings)
            try:
                async with create_session_factory(engine)() as session, session.begin():
                    await session.execute(delete(User).where(User.id == user.id))
            finally:
                await engine.dispose()
    http.cookies.clear()
    for name, value in cookies.items():
        http.cookies.set(name, value)

    response = await http.get(ME, headers=headers)

    assert response.status_code == 401
    assert response.json() == {"code": "not_authenticated"}


async def test_logout_clears_the_cookie_and_is_always_204(
    http: httpx.AsyncClient, make_user: MakeUser
) -> None:
    await make_user(email="bye@example.test")
    await _login(http, "bye@example.test")

    response = await http.post(LOGOUT, headers=ORIGIN)

    assert response.status_code == 204
    assert response.content == b""
    cookie = _set_cookie(response).lower()
    assert cookie.startswith(f"{AUTH_COOKIE_NAME}=")
    assert "max-age=0" in cookie
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie
    assert (await http.get(ME)).status_code == 401
    # Without any session it is still 204.
    assert (await http.post(LOGOUT, headers=ORIGIN)).status_code == 204


# -------------------------------------------------------------------------- token


async def test_the_token_endpoint_issues_a_bearer_jwt_without_a_cookie(
    http: httpx.AsyncClient, make_user: MakeUser
) -> None:
    user = await make_user(email="robot@example.test")

    response = await http.post(
        TOKEN_URL,
        data={
            "grant_type": "password",
            "username": "robot@example.test",
            "password": TEST_PASSWORD,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"access_token", "token_type", "expires_in"}  # snake_case by RFC 6749
    assert (body["token_type"], body["expires_in"]) == ("bearer", 28800)
    assert "set-cookie" not in response.headers
    me = await http.get(ME, headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.json()["id"] == str(user.id)


async def test_the_token_endpoint_refuses_wrong_credentials_and_other_grants(
    http: httpx.AsyncClient, make_user: MakeUser
) -> None:
    await make_user(email="robot@example.test")

    wrong = await http.post(TOKEN_URL, data={"username": "robot@example.test", "password": "nope"})
    grant = await http.post(
        TOKEN_URL,
        data={"grant_type": "client_credentials", "username": "x", "password": "y"},
    )
    missing = await http.post(TOKEN_URL, data={"username": "robot@example.test"})

    assert (wrong.status_code, wrong.json()) == (401, {"code": "invalid_credentials"})
    assert grant.status_code == 422
    assert grant.json()["details"]["errors"][0]["path"] == "grant_type"
    assert missing.json() == {
        "code": "invalid_request",
        "details": {"errors": [{"path": "password", "type": "missing"}]},
    }


# --------------------------------------------------------------------- rate limit


async def test_the_sixth_failure_for_one_email_is_429_with_retry_after(
    http: httpx.AsyncClient, make_user: MakeUser
) -> None:
    await make_user(email="target@example.test")
    for _ in range(MAX_FAILURES_PER_EMAIL):
        assert (await _login(http, "target@example.test", "guess")).status_code == 401

    limited = await _login(http, "target@example.test")  # even the right password

    assert limited.status_code == 429
    body = limited.json()
    assert body["code"] == "too_many_requests"
    retry_after = body["details"]["retryAfter"]
    assert 14 * 60 < retry_after <= 15 * 60
    assert limited.headers["retry-after"] == str(retry_after)
    # The token endpoint shares the counter.
    token = await http.post(
        TOKEN_URL, data={"username": "target@example.test", "password": TEST_PASSWORD}
    )
    assert token.status_code == 429
    # Another e-mail from the same address is not limited yet.
    await make_user(email="other@example.test")
    assert (await _login(http, "other@example.test")).status_code == 200


async def test_refused_attempts_are_not_counted(
    http: httpx.AsyncClient, make_user: MakeUser, app_settings: Settings
) -> None:
    await make_user(email="target@example.test")
    for _ in range(MAX_FAILURES_PER_EMAIL + 3):
        await _login(http, "target@example.test", "guess")

    assert len(await _failures(app_settings)) == MAX_FAILURES_PER_EMAIL


async def test_a_success_clears_the_count_of_that_email(
    http: httpx.AsyncClient, make_user: MakeUser, app_settings: Settings
) -> None:
    await make_user(email="forgetful@example.test")
    for _ in range(MAX_FAILURES_PER_EMAIL - 1):
        await _login(http, "forgetful@example.test", "guess")

    assert (await _login(http, "forgetful@example.test")).status_code == 200
    assert await _failures(app_settings) == []
    for _ in range(MAX_FAILURES_PER_EMAIL - 1):
        assert (await _login(http, "forgetful@example.test", "guess")).status_code == 401
    assert (await _login(http, "forgetful@example.test")).status_code == 200


async def test_twenty_failures_from_one_address_block_every_email(
    http: httpx.AsyncClient, make_user: MakeUser
) -> None:
    await make_user(email="real@example.test")
    for index in range(MAX_FAILURES_PER_ADDRESS):
        response = await _login(http, f"spray-{index}@example.test", "guess")
        assert response.status_code == 401

    limited = await _login(http, "real@example.test")

    assert limited.status_code == 429
    assert limited.json()["details"]["retryAfter"] >= 1


async def test_failures_older_than_the_window_do_not_count(
    http: httpx.AsyncClient, make_user: MakeUser, app_settings: Settings
) -> None:
    await make_user(email="patient@example.test")
    old = datetime.now(UTC) - timedelta(minutes=16)
    engine = create_engine(app_settings)
    try:
        async with create_session_factory(engine)() as session, session.begin():
            session.add_all(
                LoginFailure(email="patient@example.test", address="127.0.0.1", attempted_at=old)
                for _ in range(MAX_FAILURES_PER_EMAIL)
            )
    finally:
        await engine.dispose()

    assert (await _login(http, "patient@example.test", "guess")).status_code == 401
    # The new failure also swept the expired rows away.
    rows = await _failures(app_settings)
    assert [row.attempted_at > old for row in rows] == [True]


async def test_the_limit_is_shared_by_app_instances(
    app_settings: Settings, make_user: MakeUser
) -> None:
    await make_user(email="target@example.test")
    clients: list[httpx.AsyncClient] = []
    generators = [_app(app_settings), _app(app_settings)]
    applications = [await anext(generator) for generator in generators]
    try:
        for application in applications:
            transport = httpx.ASGITransport(app=application)
            clients.append(httpx.AsyncClient(transport=transport, base_url="http://testserver"))
        for index in range(MAX_FAILURES_PER_EMAIL):
            client = clients[index % 2]
            assert (await _login(client, "target@example.test", "x")).status_code == 401
        assert (await _login(clients[0], "target@example.test")).status_code == 429
        assert (await _login(clients[1], "target@example.test")).status_code == 429
    finally:
        for client in clients:
            await client.aclose()
        for generator in generators:
            await generator.aclose()


# ------------------------------------------------------------------- Origin check


async def test_a_post_from_a_foreign_origin_is_refused(
    http: httpx.AsyncClient, make_user: MakeUser, app_settings: Settings
) -> None:
    await make_user(email="victim@example.test")

    response = await http.post(
        LOGIN,
        json={"email": "victim@example.test", "password": TEST_PASSWORD},
        headers={"Origin": "http://evil.example"},
    )

    assert response.status_code == 403
    assert response.json() == {"code": "origin_not_allowed"}
    assert await _failures(app_settings) == []  # refused before the route ran


async def test_a_cookie_post_without_origin_is_refused(
    http: httpx.AsyncClient, make_user: MakeUser
) -> None:
    await make_user(email="victim@example.test")
    await _login(http, "victim@example.test")

    response = await http.post(LOGOUT)

    assert response.status_code == 403
    assert response.json() == {"code": "origin_not_allowed"}


async def test_a_post_without_origin_or_cookie_passes_the_check(
    http: httpx.AsyncClient, make_user: MakeUser
) -> None:
    # e.g. a script signing in, or an integration fetching its token
    await make_user(email="script@example.test")

    response = await http.post(
        LOGIN, json={"email": "script@example.test", "password": TEST_PASSWORD}
    )

    assert response.status_code == 200


async def test_a_bearer_post_without_origin_passes_even_with_a_cookie(
    http: httpx.AsyncClient, make_user: MakeUser, app_settings: Settings
) -> None:
    user = await make_user(email="both@example.test")
    await _login(http, "both@example.test")  # the client now holds a cookie

    response = await http.post(
        LOGOUT, headers={"Authorization": f"Bearer {issue_token(user.id, app_settings)}"}
    )

    assert response.status_code == 204


async def test_a_non_bearer_authorization_header_does_not_bypass_the_check(
    http: httpx.AsyncClient, make_user: MakeUser
) -> None:
    await make_user(email="victim@example.test")
    await _login(http, "victim@example.test")

    response = await http.post(LOGOUT, headers={"Authorization": "Basic eDp5"})

    assert response.status_code == 403


async def test_get_requests_need_no_origin(http: httpx.AsyncClient, make_user: MakeUser) -> None:
    await make_user(email="reader@example.test")
    await _login(http, "reader@example.test")

    response = await http.get(ME, headers={"Origin": "http://evil.example"})

    assert response.status_code == 200


async def test_the_upload_needs_a_session_and_the_origin(
    http: httpx.AsyncClient, make_user: MakeUser, app_settings: Settings
) -> None:
    files = {"file": ("a.pdf", b"%PDF-1.4 " + uuid.uuid4().hex.encode(), "application/pdf")}

    anonymous = await http.post("/api/documents", files=files, headers=ORIGIN)
    await make_user(email="uploader@example.test")
    await _login(http, "uploader@example.test")
    foreign = await http.post("/api/documents", files=files, headers={"Origin": "http://x.test"})

    assert (anonymous.status_code, anonymous.json()) == (401, {"code": "not_authenticated"})
    assert (foreign.status_code, foreign.json()) == (403, {"code": "origin_not_allowed"})
    engine = create_engine(app_settings)
    try:
        async with create_session_factory(engine)() as session:
            assert await session.scalar(select(func.count()).select_from(Document)) == 0
    finally:
        await engine.dispose()
