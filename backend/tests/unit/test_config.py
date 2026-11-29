import pytest
from pydantic import ValidationError

from digital_mailroom.config import BUILTIN_ALLOWED_HOSTS, Settings, normalise_host
from digital_mailroom.domain.status import Stage
from digital_mailroom.pipeline.runner import configured_stage_timeouts

LONG_SECRET = "x" * 32

REQUIRED_ENV = {
    "POSTGRES_PASSWORD": "pg-pass",
    "RABBITMQ_PASSWORD": "mq-pass",
    "JWT_SECRET": LONG_SECRET,
    "WEBHOOK_HMAC_SECRET": LONG_SECRET,
}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start every test from an environment that holds only the required secrets."""
    for name in (
        "LOG_LEVEL",
        "DATA_DIR",
        "ALLOWED_ORIGINS",
        "EXTRA_ALLOWED_HOSTS",
        "POSTGRES_HOST",
        "POSTGRES_PORT",
        "POSTGRES_DB",
        "POSTGRES_USER",
        "RABBITMQ_HOST",
        "RABBITMQ_PORT",
        "RABBITMQ_USER",
        "RABBITMQ_VHOST",
        "LLM_PROVIDER",
        "LMSTUDIO_BASE_URL",
        "OLLAMA_BASE_URL",
        "LLM_TEXT_MODEL",
        "LLM_VISION_MODEL",
        "DEMO_USER_PASSWORD",
        "OLLAMA_NUM_CTX",
        "OCR_CONCURRENCY",
        *(f"STAGE_TIMEOUT_{stage.name}" for stage in Stage),
    ):
        monkeypatch.delenv(name, raising=False)
    for name, value in REQUIRED_ENV.items():
        monkeypatch.setenv(name, value)


def test_defaults_when_only_required_secrets_are_set() -> None:
    settings = Settings()

    assert settings.llm_provider == "fake"
    assert settings.log_level == "INFO"
    assert settings.postgres_host == "postgres"
    assert settings.postgres_port == 5432
    assert settings.rabbitmq_host == "rabbitmq"
    assert settings.rabbitmq_port == 5672
    assert settings.rabbitmq_vhost == "/"
    assert settings.demo_user_password is None
    assert settings.allowed_origins == ["http://localhost:8080", "http://127.0.0.1:8080"]


def test_stage_timeouts_default_and_come_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert configured_stage_timeouts(Settings()) == {
        Stage.TEXT: 120.0,
        Stage.CLASSIFY: 300.0,
        Stage.EXTRACT: 600.0,
        Stage.VALIDATE: 60.0,
        Stage.EXPORT: 120.0,
    }
    monkeypatch.setenv("STAGE_TIMEOUT_EXTRACT", "900")
    monkeypatch.setenv("STAGE_TIMEOUT_TEXT", "2.5")
    timeouts = configured_stage_timeouts(Settings())
    assert (timeouts[Stage.EXTRACT], timeouts[Stage.TEXT]) == (900.0, 2.5)


@pytest.mark.parametrize("value", ["0", "-1", "soon"])
def test_a_stage_timeout_must_be_a_positive_number(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("STAGE_TIMEOUT_CLASSIFY", value)
    with pytest.raises(ValidationError, match="stage_timeout_classify"):
        Settings()


@pytest.mark.parametrize("provider", ["fake", "lmstudio", "ollama"])
def test_valid_llm_providers_are_accepted(monkeypatch: pytest.MonkeyPatch, provider: str) -> None:
    monkeypatch.setenv("LLM_PROVIDER", provider)

    assert Settings().llm_provider == provider


@pytest.mark.parametrize("provider", ["openai", "", "FAKE", "invalid-provider"])
def test_invalid_llm_provider_is_rejected(monkeypatch: pytest.MonkeyPatch, provider: str) -> None:
    monkeypatch.setenv("LLM_PROVIDER", provider)

    with pytest.raises(ValidationError) as excinfo:
        Settings()

    assert "llm_provider" in str(excinfo.value)


@pytest.mark.parametrize(
    "missing", ["POSTGRES_PASSWORD", "RABBITMQ_PASSWORD", "JWT_SECRET", "WEBHOOK_HMAC_SECRET"]
)
def test_missing_required_secret_fails_naming_the_field(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    monkeypatch.delenv(missing)

    with pytest.raises(ValidationError) as excinfo:
        Settings()

    errors = excinfo.value.errors()
    assert [error["loc"] for error in errors] == [(missing.lower(),)]
    assert errors[0]["type"] == "missing"


@pytest.mark.parametrize("name", ["JWT_SECRET", "WEBHOOK_HMAC_SECRET"])
def test_short_signing_secret_is_rejected(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv(name, "x" * 31)

    with pytest.raises(ValidationError) as excinfo:
        Settings()

    assert "at least 32 characters" in str(excinfo.value)


def test_signing_secret_of_exactly_32_characters_is_accepted() -> None:
    assert Settings().jwt_secret.get_secret_value() == LONG_SECRET


def test_secrets_are_not_leaked_by_repr() -> None:
    text = repr(Settings())

    assert LONG_SECRET not in text
    assert "pg-pass" not in text
    assert "mq-pass" not in text


def test_log_level_is_case_insensitive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "debug")

    assert Settings().log_level == "DEBUG"


def test_invalid_log_level_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "verbose")

    with pytest.raises(ValidationError):
        Settings()


def test_allowed_origins_are_split_trimmed_and_stripped_of_trailing_slash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ALLOWED_ORIGINS", " http://a.example/ , http://b.example:8080 ,,")

    assert Settings().allowed_origins == ["http://a.example", "http://b.example:8080"]


def test_database_url_keeps_special_characters_in_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "p@ss:w/rd#?")

    url = Settings().database_url

    assert url.drivername == "postgresql+asyncpg"
    assert url.password == "p@ss:w/rd#?"  # noqa: S105
    assert url.host == "postgres"
    assert url.database == "mailroom"
    # The rendered form must percent-encode the special characters.
    assert "p@ss:w/rd#?" not in url.render_as_string(hide_password=False)


def test_rabbitmq_url_escapes_credentials_and_vhost(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RABBITMQ_PASSWORD", "p@ss/word")
    monkeypatch.setenv("RABBITMQ_VHOST", "/")

    assert Settings().rabbitmq_url == "amqp://mailroom:p%40ss%2Fword@rabbitmq:5672/%2F"


def test_settings_are_frozen() -> None:
    settings = Settings()

    with pytest.raises(ValidationError):
        settings.llm_provider = "ollama"  # type: ignore[misc]


def test_both_llm_base_urls_default_to_openai_compatible_v1_endpoints() -> None:
    settings = Settings()

    assert settings.lmstudio_base_url.endswith("/v1")
    assert settings.ollama_base_url.endswith("/v1")
    assert settings.ollama_base_url == "http://host.docker.internal:11434/v1"


def test_allowed_hosts_default_to_local_names_and_compose_services() -> None:
    assert Settings().allowed_hosts == ["127.0.0.1", "localhost", "api", "web"]


def test_extra_allowed_hosts_are_split_trimmed_and_lowercased(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EXTRA_ALLOWED_HOSTS", " Panel.LAN ,192.168.1.20,, localhost ")

    assert Settings().allowed_hosts == [
        "127.0.0.1",
        "localhost",
        "api",
        "web",
        "panel.lan",
        "192.168.1.20",
    ]


def test_extra_allowed_hosts_extend_the_built_in_names(monkeypatch: pytest.MonkeyPatch) -> None:
    # Replacing them would lock out the api healthcheck (Host 127.0.0.1:8000).
    monkeypatch.setenv("EXTRA_ALLOWED_HOSTS", "only.example")

    assert Settings().allowed_hosts == ["127.0.0.1", "localhost", "api", "web", "only.example"]


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ("Panel.LAN", "panel.lan"),
        ("http://panel.lan:8080/", "panel.lan"),
        ("https://Panel.LAN/some/path", "panel.lan"),
        ("panel.lan:8080", "panel.lan"),
        ("192.168.1.20:8080", "192.168.1.20"),
        ("fd00::5", "[fd00::5]"),
        ("FD00::5", "[fd00::5]"),
        ("[fd00::5]:8080", "[fd00::5]"),
        ("http://[fd00::5]:8080/", "[fd00::5]"),
        ("*.example.com", "*.example.com"),
        ("*.Example.com:8080", "*.example.com"),
        ("  localhost  ", "localhost"),
        ("", ""),
        ("   ", ""),
    ],
)
def test_normalise_host(entry: str, expected: str) -> None:
    assert normalise_host(entry) == expected


@pytest.mark.parametrize(
    "entry",
    [
        "*",
        "a*.example.com",
        "*.*.example.com",
        "exam*ple.com",
        "bad host",
        "host:abc",
        "-bad.example.com",
        "bad_host",
        "[fd00::5",
        "[nonsense]",
        "fd00::zz",
    ],
)
def test_normalise_host_rejects_what_cannot_be_a_host(entry: str) -> None:
    with pytest.raises(ValueError):
        normalise_host(entry)


@pytest.mark.parametrize("entry", ["*", "a*.example.com", "bad host", "host:abc"])
def test_a_bad_extra_allowed_host_fails_settings_naming_the_variable(
    monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    monkeypatch.setenv("EXTRA_ALLOWED_HOSTS", f"good.example,{entry}")

    with pytest.raises(ValidationError) as caught:
        Settings()

    assert "extra_allowed_hosts" in str(caught.value).lower()
    assert entry.split(":")[0] in str(caught.value) or entry in str(caught.value)


def test_extra_allowed_hosts_are_normalised_and_deduplicated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "EXTRA_ALLOWED_HOSTS",
        "http://Panel.lan:8080, panel.lan, fd00::5, *.example.com, WEB, 127.0.0.1",
    )

    settings = Settings()

    assert settings.extra_allowed_hosts == [
        "panel.lan",
        "[fd00::5]",
        "*.example.com",
        "web",
        "127.0.0.1",
    ]
    # Built-ins come first, are never repeated, and extras keep their order.
    assert settings.allowed_hosts == [
        "127.0.0.1",
        "localhost",
        "api",
        "web",
        "panel.lan",
        "[fd00::5]",
        "*.example.com",
    ]


def test_an_empty_extra_allowed_hosts_keeps_only_the_built_in_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EXTRA_ALLOWED_HOSTS", " , ,")

    assert Settings().allowed_hosts == list(BUILTIN_ALLOWED_HOSTS)


def test_ollama_num_ctx_defaults_to_32k_and_empty_means_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert Settings().ollama_num_ctx == 32768
    monkeypatch.setenv("OLLAMA_NUM_CTX", "16384")
    assert Settings().ollama_num_ctx == 16384
    monkeypatch.setenv("OLLAMA_NUM_CTX", "")  # Compose passes `OLLAMA_NUM_CTX=` like this
    assert Settings().ollama_num_ctx is None
    monkeypatch.setenv("OLLAMA_NUM_CTX", "512")
    with pytest.raises(ValidationError):
        Settings()


def test_ocr_concurrency_defaults_to_the_cpus_of_the_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("os.process_cpu_count", lambda: 6)
    monkeypatch.setenv("OCR_CONCURRENCY", "")
    assert (Settings().ocr_concurrency, Settings().ocr_slots) == (None, 6)
    monkeypatch.setattr("os.process_cpu_count", lambda: None)
    assert Settings().ocr_slots == 1
    monkeypatch.setenv("OCR_CONCURRENCY", "2")
    assert Settings().ocr_slots == 2
    monkeypatch.setenv("OCR_CONCURRENCY", "0")
    with pytest.raises(ValidationError):
        Settings()
