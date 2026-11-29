"""Application settings, read from environment variables.

Every value comes from the environment (Compose passes `.env` through); there are no
hidden config files. Secrets are `SecretStr`, so they never end up in logs or reprs.
"""

import contextlib
import ipaddress
import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote

from pydantic import Field, HttpUrl, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy import URL

LlmProvider = Literal["fake", "lmstudio", "ollama"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

MIN_SECRET_LENGTH = 32
DEFAULT_MAX_UPLOAD_BYTES = 10 * 1024 * 1024
# The invoice receiver of the Compose stack (`accounting-mock`, a Laravel app).
DEFAULT_WEBHOOK_URL = "http://accounting-mock:8080/api/invoices"

# Host names the API always accepts: the browser on this machine, and the Compose service
# names used inside the network: `api` (healthcheck, direct calls) and `web` (requests
# forwarded by nginx or Vite, e.g. a containerised Playwright at http://web:8080).
BUILTIN_ALLOWED_HOSTS: tuple[str, ...] = ("127.0.0.1", "localhost", "api", "web")

_LABEL = r"[a-z0-9]([a-z0-9-]*[a-z0-9])?"
_HOST_PATTERN = re.compile(rf"^(\*\.)?{_LABEL}(\.{_LABEL})*$")


def normalise_host(entry: str) -> str:
    """Turn one configured host entry into the form Starlette compares Host headers with.

    Accepts and normalises `http://panel.lan:8080/` -> `panel.lan`, `fd00::5` ->
    `[fd00::5]`; returns "" for an empty entry. Raises ValueError for anything that
    cannot be a host name, including wildcards other than a leading `*.`.
    """
    host = entry.strip().lower()
    if not host:
        return ""
    if "://" in host:
        host = host.split("://", 1)[1]
    host = host.split("/", 1)[0]
    if host == "*":
        raise ValueError("'*' would accept any Host header; list the host names instead")
    if host.startswith("["):
        end = host.find("]")
        if end == -1:
            raise ValueError(f"invalid IPv6 host {entry!r}: missing ']'")
        address = host[1:end]
    elif host.count(":") >= 2:  # a bare IPv6 address (it cannot carry a port)
        address = host
    else:
        address = ""
        name, _, port = host.partition(":")
        if port and not port.isdigit():
            raise ValueError(f"invalid port in host {entry!r}")
        if "*" in name and (not name.startswith("*.") or "*" in name[1:]):
            raise ValueError(
                f"invalid wildcard in host {entry!r}: only a leading '*.' is supported, "
                "e.g. '*.example.com'"
            )
        with contextlib.suppress(ValueError):
            return str(ipaddress.IPv4Address(name))
        if not _HOST_PATTERN.match(name):
            raise ValueError(f"invalid host name {entry!r}")
        return name
    try:
        return f"[{ipaddress.IPv6Address(address)}]"
    except ValueError:
        raise ValueError(f"invalid IPv6 address in host {entry!r}") from None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore", frozen=True)

    log_level: LogLevel = "INFO"
    # Stored documents live under `<data_dir>/documents/` (shared by the API and workers).
    data_dir: Path = Path("/data")
    # The committed example set (`datasets/examples`: manifest.jsonl and its files): the
    # answers of the `fake` model provider and the sample uploads of the seed.
    examples_dir: Path = Path("/datasets/examples")
    # Largest accepted upload in bytes. A KSeF XML invoice is about 1 MB at most (3 MB
    # with attachments); scans and photos are bigger. nginx in front allows 25 MB.
    max_upload_bytes: int = Field(default=DEFAULT_MAX_UPLOAD_BYTES, gt=0)
    allowed_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:8080", "http://127.0.0.1:8080"]
    )
    # Host header values the API accepts IN ADDITION to BUILTIN_ALLOWED_HOSTS (which are
    # always accepted; see `allowed_hosts`). Entries are normalised: a scheme, path or
    # port is dropped and a bare IPv6 address is bracketed.
    extra_allowed_hosts: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # PostgreSQL
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_db: str = "mailroom"
    postgres_user: str = "mailroom"
    postgres_password: SecretStr

    # RabbitMQ
    rabbitmq_host: str = "rabbitmq"
    rabbitmq_port: int = 5672
    rabbitmq_user: str = "mailroom"
    rabbitmq_password: SecretStr
    rabbitmq_vhost: str = "/"

    # Secret for signing the API's session tokens (stage 4).
    jwt_secret: SecretStr

    # Outgoing invoice webhook (stage `export`, contract in docs/webhook.md). The body is
    # signed with HMAC-SHA256 under `WEBHOOK_HMAC_SECRET`, which the receiver shares.
    webhook_url: HttpUrl = HttpUrl(DEFAULT_WEBHOOK_URL)
    webhook_hmac_secret: SecretStr
    # Seconds one webhook request may take in total (connect, send, wait for the answer);
    # an expired request is retried like a connection error. Keep it well below
    # `stage_timeout_export`.
    webhook_timeout: float = Field(default=10.0, gt=0, le=60)

    # Language model. Both base URLs are OpenAI-compatible endpoints including the /v1
    # suffix, so one OpenAI client works for either provider.
    llm_provider: LlmProvider = "fake"
    lmstudio_base_url: str = "http://host.docker.internal:1234/v1"
    ollama_base_url: str = "http://host.docker.internal:11434/v1"
    llm_text_model: str = "google/gemma-4-12b-qat"
    llm_vision_model: str = "google/gemma-4-12b-qat"

    # Longest a stage handler may run, in seconds, before the attempt counts as failed
    # (`stage_timeout`, retried); `STAGE_TIMEOUT_<STAGE>` in the environment. A stopping
    # worker finishes the message it is processing, so Docker's `stop_grace_period` of a
    # worker (compose.yaml) must exceed the longest timeout of its stages: raise both
    # together.
    stage_timeout_text: float = Field(default=120.0, gt=0)
    stage_timeout_classify: float = Field(default=300.0, gt=0)
    stage_timeout_extract: float = Field(default=600.0, gt=0)
    stage_timeout_validate: float = Field(default=60.0, gt=0)
    stage_timeout_export: float = Field(default=120.0, gt=0)

    # Password for the demo accounts created by `tools.seed`. Only the seed needs it.
    demo_user_password: SecretStr | None = None

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip().rstrip("/") for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("extra_allowed_hosts", mode="before")
    @classmethod
    def _split_hosts(cls, value: object) -> object:
        if isinstance(value, str):
            return [host for host in value.split(",") if host.strip()]
        return value

    @field_validator("extra_allowed_hosts")
    @classmethod
    def _normalise_hosts(cls, value: list[str]) -> list[str]:
        hosts: list[str] = []
        for entry in value:
            host = normalise_host(entry)
            if host and host not in hosts:
                hosts.append(host)
        return hosts

    @property
    def allowed_hosts(self) -> list[str]:
        """Every Host the API accepts: the built-in names plus `extra_allowed_hosts`."""
        extras = [host for host in self.extra_allowed_hosts if host not in BUILTIN_ALLOWED_HOSTS]
        return [*BUILTIN_ALLOWED_HOSTS, *extras]

    @field_validator("webhook_url")
    @classmethod
    def _plain_webhook_url(cls, value: HttpUrl) -> HttpUrl:
        # Credentials in the URL would end up in logs and error messages.
        if value.username or value.password:
            raise ValueError("must not contain credentials; the body is signed instead")
        if value.fragment:
            raise ValueError("must not contain a fragment")
        return value

    @field_validator("jwt_secret", "webhook_hmac_secret")
    @classmethod
    def _secret_long_enough(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < MIN_SECRET_LENGTH:
            raise ValueError(f"must be at least {MIN_SECRET_LENGTH} characters long")
        return value

    @property
    def database_url(self) -> URL:
        return URL.create(
            drivername="postgresql+asyncpg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )

    @property
    def rabbitmq_url(self) -> str:
        user = quote(self.rabbitmq_user, safe="")
        password = quote(self.rabbitmq_password.get_secret_value(), safe="")
        vhost = quote(self.rabbitmq_vhost, safe="")
        return f"amqp://{user}:{password}@{self.rabbitmq_host}:{self.rabbitmq_port}/{vhost}"


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings, read once from the environment."""
    # Required fields (the secrets) come from the environment, not from arguments.
    return Settings()
