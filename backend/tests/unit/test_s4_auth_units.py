"""Tokens, origins, the in-memory scope rule and the rate-limit arithmetic (no services)."""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from pydantic import ValidationError

from digital_mailroom.api.auth import (
    JWT_ALGORITHM,
    JWT_AUDIENCE,
    JWT_ISSUER,
    TOKEN_LIFETIME,
    CurrentUser,
    decode_token,
    issue_token,
)
from digital_mailroom.api.origin import origin_allowed
from digital_mailroom.api.ratelimit import _wait
from digital_mailroom.api.scope import can_see_values
from digital_mailroom.config import BUILTIN_ALLOWED_HOSTS, Settings, normalise_origin
from digital_mailroom.db.models import UserRole

# ------------------------------------------------------------------------- tokens


def _claims(**overrides: object) -> dict[str, object]:
    now = datetime.now(UTC)
    claims: dict[str, object] = {
        "sub": str(uuid.uuid4()),
        "iat": now,
        "exp": now + timedelta(hours=1),
        "aud": JWT_AUDIENCE,
        "iss": JWT_ISSUER,
    }
    claims.update(overrides)
    return {key: value for key, value in claims.items() if value is not None}


def _sign(settings: Settings, claims: dict[str, object], key: str | None = None) -> str:
    return jwt.encode(
        claims, key or settings.jwt_secret.get_secret_value(), algorithm=JWT_ALGORITHM
    )


def test_an_issued_token_decodes_to_its_user_and_lifetime(settings: Settings) -> None:
    user_id = uuid.uuid4()
    now = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)

    claims = decode_token(issue_token(user_id, settings, now=datetime.now(UTC)), settings)
    assert claims is not None
    assert claims.user_id == user_id
    assert claims.expires_at - claims.issued_at == TOKEN_LIFETIME

    token = issue_token(user_id, settings, now=now)
    payload = jwt.decode(token, options={"verify_signature": False})
    assert set(payload) == {"sub", "iat", "exp", "aud", "iss"}  # the id only, no role
    assert payload["exp"] - payload["iat"] == 8 * 3600


def test_an_expired_token_is_refused(settings: Settings) -> None:
    issued = datetime.now(UTC) - TOKEN_LIFETIME - timedelta(seconds=1)

    assert decode_token(issue_token(uuid.uuid4(), settings, now=issued), settings) is None


@pytest.mark.parametrize(
    "token_kind",
    [
        "wrong_secret",
        "wrong_audience",
        "wrong_issuer",
        "no_expiry",
        "no_subject",
        "subject_not_a_uuid",
        "alg_none",
        "garbage",
        "empty",
    ],
)
def test_a_bad_token_is_refused(settings: Settings, token_kind: str) -> None:
    tokens: dict[str, Callable[[], str]] = {
        "wrong_secret": lambda: _sign(settings, _claims(), key="x" * 40),
        "wrong_audience": lambda: _sign(settings, _claims(aud="another-service")),
        "wrong_issuer": lambda: _sign(settings, _claims(iss="someone-else")),
        "no_expiry": lambda: _sign(settings, _claims(exp=None)),
        "no_subject": lambda: _sign(settings, _claims(sub=None)),
        "subject_not_a_uuid": lambda: _sign(settings, _claims(sub="admin")),
        "alg_none": lambda: jwt.encode(_claims(), key=None, algorithm="none"),
        "garbage": lambda: "not.a.jwt",
        "empty": lambda: "",
    }

    assert decode_token(tokens[token_kind](), settings) is None


# ------------------------------------------------------------------------ origins


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ("http://localhost:8080", "http://localhost:8080"),
        ("http://localhost:8080/", "http://localhost:8080"),
        ("HTTP://Panel.LAN:80", "http://panel.lan"),
        ("https://panel.lan:443", "https://panel.lan"),
        ("https://panel.lan:8443", "https://panel.lan:8443"),
        ("http://192.168.1.20:8080", "http://192.168.1.20:8080"),
        ("http://[FD00::5]:8080", "http://[fd00::5]:8080"),
    ],
)
def test_origins_are_normalised(entry: str, expected: str) -> None:
    assert normalise_origin(entry) == expected


@pytest.mark.parametrize(
    "entry",
    [
        "localhost:8080",
        "ftp://panel.lan",
        "http://",
        "http://panel.lan/app",
        "http://panel.lan?x=1",
        "http://user@panel.lan",
        "http://*.panel.lan",
        "http://panel.lan:99999",
        "http://panel.lan:port",
        "http://fd00::5",
        "null",
    ],
)
def test_malformed_origins_are_refused(entry: str) -> None:
    with pytest.raises(ValueError, match="origin"):
        normalise_origin(entry)


def test_allowed_origins_are_normalised_in_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "ALLOWED_ORIGINS", "HTTP://Panel.lan:80/, http://panel.lan ,https://x.example"
    )

    assert Settings().allowed_origins == ["http://panel.lan", "https://x.example"]


def test_a_malformed_allowed_origin_stops_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_ORIGINS", "panel.lan:8080")

    with pytest.raises(ValidationError, match="allowed_origins"):
        Settings()


def test_the_hosts_of_allowed_origins_are_allowed_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "ALLOWED_ORIGINS", "http://localhost:8080,http://panel.lan:8080,https://[fd00::5]"
    )
    monkeypatch.setenv("EXTRA_ALLOWED_HOSTS", "other.lan,panel.lan")

    assert Settings().allowed_hosts == [
        *BUILTIN_ALLOWED_HOSTS,
        "panel.lan",
        "[fd00::5]",
        "other.lan",
    ]


@pytest.mark.parametrize(
    ("origin", "allowed"),
    [
        ("http://localhost:8080", True),
        ("http://LOCALHOST:8080/", True),
        ("http://127.0.0.1:8080", True),
        ("http://localhost:8081", False),
        ("https://localhost:8080", False),
        ("http://evil.example", False),
        ("http://localhost:8080.evil.example", False),
        ("null", False),
        ("", False),
        (None, False),
        ("not an origin", False),
    ],
)
def test_origin_allowed(settings: Settings, origin: str | None, allowed: bool) -> None:
    configured = settings.model_copy(
        update={"allowed_origins": ["http://localhost:8080", "http://127.0.0.1:8080"]}
    )

    assert origin_allowed(origin, configured) is allowed


# -------------------------------------------------------------------------- scope

ME = uuid.uuid4()
SOMEONE = uuid.uuid4()


def _user(role: UserRole, department: str | None) -> CurrentUser:
    return CurrentUser(
        id=ME, email="me@example.test", display_name="Me", role=role, department=department
    )


@pytest.mark.parametrize(
    ("department", "uploaded_by", "admin", "reviewer"),
    [
        ("accounting", None, True, True),
        ("accounting", SOMEONE, True, True),
        ("customer_service", ME, True, False),  # own upload, routed elsewhere
        ("trainee_office", None, True, False),
        (None, ME, True, True),  # own upload before classification
        (None, SOMEONE, True, False),
        (None, None, True, False),  # seed / integrations: admins only
    ],
)
def test_can_see_values(
    department: str | None, uploaded_by: uuid.UUID | None, admin: bool, reviewer: bool
) -> None:
    assert can_see_values(department, uploaded_by, _user(UserRole.ADMIN, None)) is admin
    assert can_see_values(department, uploaded_by, _user(UserRole.REVIEWER, "accounting")) is (
        reviewer
    )


def test_a_reviewer_without_a_department_sees_nothing() -> None:
    user = _user(UserRole.REVIEWER, None)

    assert not can_see_values("accounting", ME, user)
    assert not can_see_values(None, ME, user)


# --------------------------------------------------------------------- rate limit

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
WINDOW = timedelta(minutes=15)


def test_below_the_limit_there_is_no_wait() -> None:
    times = [NOW - timedelta(minutes=minutes) for minutes in (4, 3, 2, 1)]

    assert _wait(times, 5, NOW, WINDOW) == 0


def test_at_the_limit_the_wait_ends_when_the_oldest_counted_failure_leaves() -> None:
    times = [NOW - timedelta(minutes=minutes) for minutes in (10, 4, 3, 2, 1)]

    assert _wait(times, 5, NOW, WINDOW) == 5 * 60


def test_over_the_limit_only_enough_failures_must_leave() -> None:
    # 7 failures, limit 5: the count drops below 5 once the 3rd oldest has left.
    times = [NOW - timedelta(minutes=minutes) for minutes in (14, 12, 11, 4, 3, 2, 1)]

    assert _wait(times, 5, NOW, WINDOW) == 4 * 60


def test_the_wait_is_at_least_one_second() -> None:
    times = [NOW - WINDOW + timedelta(milliseconds=10)] * 5

    assert _wait(times, 5, NOW, WINDOW) == 1
