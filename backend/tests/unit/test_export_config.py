"""Webhook settings: WEBHOOK_URL, WEBHOOK_HMAC_SECRET, WEBHOOK_TIMEOUT."""

import pytest
from pydantic import ValidationError

from digital_mailroom.config import DEFAULT_WEBHOOK_URL, EXPORT_TIMEOUT_MARGIN_SECONDS, Settings

SECRET = "s" * 40


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("WEBHOOK_URL", "WEBHOOK_TIMEOUT", "WEBHOOK_SECRET", "STAGE_TIMEOUT_EXPORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("POSTGRES_PASSWORD", "pg")
    monkeypatch.setenv("RABBITMQ_PASSWORD", "mq")
    monkeypatch.setenv("JWT_SECRET", "j" * 32)
    monkeypatch.setenv("WEBHOOK_HMAC_SECRET", SECRET)


def test_defaults_point_at_the_compose_receiver() -> None:
    settings = Settings()
    assert str(settings.webhook_url) == DEFAULT_WEBHOOK_URL
    assert DEFAULT_WEBHOOK_URL == "http://accounting-mock:8080/api/invoices"
    assert settings.webhook_timeout == 10.0
    assert settings.webhook_hmac_secret.get_secret_value() == SECRET


def test_the_secret_never_shows_in_the_repr() -> None:
    assert SECRET not in repr(Settings())


@pytest.mark.parametrize(
    ("url", "accepted"),
    [
        ("http://127.0.0.1:8081/api/invoices", True),
        ("https://accounting.example/hooks/mailroom", True),
        ("ftp://accounting.example/x", False),
        ("not a url", False),
        ("http://user:pass@accounting.example/x", False),
        ("http://accounting.example/x#frag", False),
    ],
)
def test_webhook_url(monkeypatch: pytest.MonkeyPatch, url: str, accepted: bool) -> None:
    monkeypatch.setenv("WEBHOOK_URL", url)
    if accepted:
        assert str(Settings().webhook_url) == url
    else:
        with pytest.raises(ValidationError):
            Settings()


@pytest.mark.parametrize(
    ("value", "accepted"), [("2.5", True), ("60", True), ("0", False), ("61", False)]
)
def test_webhook_timeout(monkeypatch: pytest.MonkeyPatch, value: str, accepted: bool) -> None:
    monkeypatch.setenv("WEBHOOK_TIMEOUT", value)
    if accepted:
        assert Settings().webhook_timeout == float(value)
    else:
        with pytest.raises(ValidationError):
            Settings()


@pytest.mark.parametrize(
    ("webhook", "stage", "accepted"),
    [
        ("10", "120", True),  # the defaults
        ("60", "65", True),  # exactly the margin
        ("60", "64.9", False),
        ("10", "10", False),
        ("30", "20", False),
    ],
)
def test_the_export_stage_outlasts_the_webhook_request(
    monkeypatch: pytest.MonkeyPatch, webhook: str, stage: str, accepted: bool
) -> None:
    assert EXPORT_TIMEOUT_MARGIN_SECONDS == 5.0
    monkeypatch.setenv("WEBHOOK_TIMEOUT", webhook)
    monkeypatch.setenv("STAGE_TIMEOUT_EXPORT", stage)
    if accepted:
        settings = Settings()
        assert settings.stage_timeout_export >= settings.webhook_timeout + 5
        return
    with pytest.raises(ValidationError) as caught:
        Settings()
    message = str(caught.value)
    assert f"STAGE_TIMEOUT_EXPORT ({float(stage):g} s) must be at least" in message
    assert f"WEBHOOK_TIMEOUT ({float(webhook):g} s) + 5 s" in message
