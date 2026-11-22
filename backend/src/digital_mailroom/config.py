"""Application settings, read from environment variables.

Every value comes from the environment (Compose passes `.env` through); there are no
hidden config files. Secrets are `SecretStr`, so they never end up in logs or reprs.
"""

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


class Settings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore", frozen=True)

    log_level: LogLevel = "INFO"
    data_dir: Path = Path("/data")
    allowed_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:8080", "http://127.0.0.1:8080"]
    )
    # Host header values the API accepts (port ignored). The defaults cover the browser
    # on this machine and the Compose service names used inside the network: `api`
    # (healthcheck, direct calls) and `web` (requests forwarded by nginx or Vite, e.g. a
    # containerised Playwright at http://web:8080). Add a LAN name or IP to use the panel
    # from another machine.
    allowed_hosts: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["127.0.0.1", "localhost", "api", "web"]
    )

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

    @field_validator("allowed_hosts", mode="before")
    @classmethod
    def _split_hosts(cls, value: object) -> object:
        if isinstance(value, str):
            return [host.strip().lower() for host in value.split(",") if host.strip()]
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
