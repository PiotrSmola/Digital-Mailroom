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

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy import URL

LlmProvider = Literal["fake", "lmstudio", "ollama"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

MIN_SECRET_LENGTH = 32
DEFAULT_MAX_UPLOAD_BYTES = 10 * 1024 * 1024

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


_DEFAULT_PORTS = {"http": 80, "https": 443}


def normalise_origin(entry: str) -> str:
    """Turn one origin (`ALLOWED_ORIGINS` entry or `Origin` header) into canonical form.

    `HTTP://Panel.LAN:80/` -> `http://panel.lan`, `https://[FD00::5]:8443` ->
    `https://[fd00::5]:8443`. Raises ValueError for anything that is not an http(s)
    origin (a path, query, user info or wildcard included).
    """
    value = entry.strip()
    if value.endswith("/"):
        value = value[:-1]
    scheme, sep, rest = value.partition("://")
    scheme = scheme.lower()
    if not sep or scheme not in _DEFAULT_PORTS:
        raise ValueError(f"invalid origin {entry!r}: expected http://host[:port] or https://...")
    if not rest or any(char in rest for char in "/?#@*") or rest != rest.strip():
        raise ValueError(f"invalid origin {entry!r}: only scheme, host and port are allowed")
    port: int | None = None
    if rest.startswith("["):
        end = rest.find("]")
        host_part, tail = rest[: end + 1], rest[end + 1 :]
        if end == -1 or (tail and not tail.startswith(":")):
            raise ValueError(f"invalid origin {entry!r}")
        port_text = tail[1:] if tail else ""
    else:
        host_part, _, port_text = rest.partition(":")
        if ":" in port_text:
            raise ValueError(f"invalid origin {entry!r}: bracket an IPv6 address")
    if port_text:
        if not port_text.isdigit() or not 0 < int(port_text) < 65536:
            raise ValueError(f"invalid port in origin {entry!r}")
        port = int(port_text)
    host = normalise_host(host_part)
    if not host:
        raise ValueError(f"invalid origin {entry!r}: no host")
    if port is None or port == _DEFAULT_PORTS[scheme]:
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def origin_host(origin: str) -> str:
    """The host of a normalised origin, as `normalise_host` spells it."""
    rest = origin.partition("://")[2]
    if rest.startswith("["):
        return rest[: rest.index("]") + 1]
    return rest.partition(":")[0]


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
    # Origins (scheme, host, port) the panel is served from: the only ones allowed to
    # send POST requests and to open the WebSocket (`api/origin.py`). Normalised
    # (`normalise_origin`). Their hosts are accepted as Host headers too (`allowed_hosts`),
    # so listing the panel's origin here is enough to reach it under that name.
    allowed_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:8080", "http://127.0.0.1:8080"]
    )
    # Host header values the API accepts IN ADDITION to BUILTIN_ALLOWED_HOSTS and the
    # hosts of `allowed_origins` (see `allowed_hosts`). Entries are normalised: a scheme,
    # path or port is dropped and a bare IPv6 address is bracketed. A panel opened under
    # such a name also needs its origin in ALLOWED_ORIGINS, or every POST is refused.
    extra_allowed_hosts: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # `Secure` on the session cookie: set to true when the panel is served over HTTPS.
    cookie_secure: bool = False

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

    # Secrets used by later stages (authentication and outgoing webhooks).
    jwt_secret: SecretStr
    webhook_hmac_secret: SecretStr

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
            return [origin for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("allowed_origins")
    @classmethod
    def _normalise_origins(cls, value: list[str]) -> list[str]:
        origins: list[str] = []
        for entry in value:
            origin = normalise_origin(entry)
            if origin not in origins:
                origins.append(origin)
        return origins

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
        """Every Host the API accepts: built-in names, origin hosts, `extra_allowed_hosts`."""
        hosts = list(BUILTIN_ALLOWED_HOSTS)
        for host in (*(origin_host(o) for o in self.allowed_origins), *self.extra_allowed_hosts):
            if host not in hosts:
                hosts.append(host)
        return hosts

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
