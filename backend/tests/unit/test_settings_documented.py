"""Every setting reaches the containers (compose.yaml) and is documented (.env.example),
with the defaults of `config.Settings`, except a short list of internal ones."""

import re
from pathlib import Path

import pytest
from pydantic import SecretStr

from digital_mailroom.config import Settings

# compose.test.yaml mounts both at /repo; a local run finds them in the checkout.
_CANDIDATES = (Path("/repo"), Path(__file__).resolve().parents[3])
REPO = next((path for path in _CANDIDATES if (path / "compose.yaml").is_file()), None)
needs_repo = pytest.mark.skipif(REPO is None, reason="compose.yaml is not mounted")

# Fixed by the stack itself: the volumes, the service names, the broker's vhost; the
# upload limit sits under nginx's own (25 MB) and the seed's example path is a mount.
NOT_IN_COMPOSE = frozenset({"examples_dir", "max_upload_bytes", "rabbitmq_vhost"})
# Wired in compose.yaml with fixed values, nothing to choose in .env.
NOT_IN_ENV_EXAMPLE = NOT_IN_COMPOSE | {
    "data_dir",
    "postgres_host",
    "postgres_port",
    "rabbitmq_host",
    "rabbitmq_port",
}
SECRETS = {
    "POSTGRES_PASSWORD": "x",
    "RABBITMQ_PASSWORD": "x",
    "JWT_SECRET": "j" * 32,
    "WEBHOOK_HMAC_SECRET": "w" * 32,
}


def _compose_text() -> str:
    assert REPO is not None
    return (REPO / "compose.yaml").read_text(encoding="utf-8")


def _compose_variables() -> dict[str, str]:
    """Environment entries (`NAME: value`) anywhere in compose.yaml: the backend's are in
    its `x-...-environment` blocks, which every backend service merges."""
    pattern = re.compile(r"^\s+([A-Z][A-Z0-9_]+):\s*(.*?)\s*$", re.MULTILINE)
    return dict(pattern.findall(_compose_text()))


def _env_example() -> dict[str, str]:
    assert REPO is not None
    text = (REPO / ".env.example").read_text(encoding="utf-8")
    # Optional settings can be documented as commented assignments. An active default
    # takes precedence over a commented example when both are present.
    optional = dict(re.findall(r"^# +([A-Z][A-Z0-9_]+)=(.*)$", text, re.MULTILINE))
    active = dict(re.findall(r"^([A-Z][A-Z0-9_]+)=(.*)$", text, re.MULTILINE))
    return optional | active


def _value(value: object) -> object:
    return value.get_secret_value() if isinstance(value, SecretStr) else value


@needs_repo
def test_every_setting_is_passed_to_the_containers_and_documented() -> None:
    compose, example = _compose_variables(), _env_example()
    fields = set(Settings.model_fields)
    missing_compose = sorted(
        name for name in fields - NOT_IN_COMPOSE if name.upper() not in compose
    )
    missing_example = sorted(
        name for name in fields - NOT_IN_ENV_EXAMPLE if name.upper() not in example
    )
    assert (missing_compose, missing_example) == ([], [])
    # The allow-lists stay true: nothing listed there is wired after all.
    assert not {name.upper() for name in NOT_IN_COMPOSE} & set(compose)


_DEFAULT = re.compile(r"^\$\{([A-Z0-9_]+):?-(.*)\}$")


@needs_repo
def test_compose_and_env_example_defaults_are_the_settings_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A value Compose falls back to, and the value .env.example suggests, give the same
    setting as no value at all (secrets and the deployment's own choices aside)."""
    defaults = Settings(**{name.lower(): value for name, value in SECRETS.items()})  # type: ignore[arg-type]
    checked = 0
    compose = _compose_variables()
    example = _env_example()
    for name in Settings.model_fields:
        variable = name.upper()
        if not variable.startswith(("LLM_", "OLLAMA_", "LMSTUDIO_", "OCR_", "STAGE_TIMEOUT_")):
            continue
        match = _DEFAULT.match(compose[variable])
        assert match is not None, compose[variable]
        for source, value in (("compose", match.group(2)), (".env.example", example[variable])):
            for key, secret in SECRETS.items():
                monkeypatch.setenv(key, secret)
            monkeypatch.setenv(variable, value)
            parsed = getattr(Settings(), name)
            assert _value(parsed) == _value(getattr(defaults, name)), (source, variable, value)
            monkeypatch.delenv(variable)
            checked += 1
    assert checked >= 40


@needs_repo
def test_an_empty_ollama_num_ctx_means_the_same_in_the_backend_and_in_docker() -> None:
    """Both read `OLLAMA_NUM_CTX` with `-` (not `:-`): unset is 32768 for both; empty is
    "Ollama decides" for both (the backend then knows no length)."""
    assert _compose_variables()["OLLAMA_CONTEXT_LENGTH"] == "${OLLAMA_NUM_CTX-32768}"
    assert _compose_variables()["OLLAMA_NUM_CTX"] == "${OLLAMA_NUM_CTX-32768}"


def test_the_api_key_is_never_shown() -> None:
    settings = Settings(
        **{name.lower(): value for name, value in SECRETS.items()},  # type: ignore[arg-type]
        llm_api_key="sk-secret-value",  # type: ignore[arg-type]
    )
    assert "sk-secret-value" not in repr(settings)
    assert "sk-secret-value" not in str(settings.model_dump())
