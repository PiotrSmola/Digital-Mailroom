import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from digital_mailroom.tools.llm_probe import main, probe

REQUESTED_PATHS: list[str] = []


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        REQUESTED_PATHS.append(self.path)
        if self.path == "/v1/models":
            body = json.dumps({"data": [{"id": "a"}, {"id": "b"}]}).encode()
            self.send_response(200)
        elif self.path == "/broken/models":
            body = b"{}"
            self.send_response(500)
        else:
            body = b"{}"
            self.send_response(404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def model_server() -> Iterator[str]:
    """A fake OpenAI-compatible server; yields its base URL (with /v1)."""
    REQUESTED_PATHS.clear()
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def unreachable_url() -> str:
    return "http://127.0.0.1:1/v1"


def test_probe_counts_models_from_the_openai_models_list(model_server: str) -> None:
    result = probe(f"{model_server}/models", "data")

    assert result.reachable
    assert "2 model(s)" in result.detail


def test_both_providers_are_probed_at_slash_v1_models(
    monkeypatch: pytest.MonkeyPatch, model_server: str, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "lmstudio")
    monkeypatch.setenv("LMSTUDIO_BASE_URL", model_server)
    monkeypatch.setenv("OLLAMA_BASE_URL", model_server)

    assert main([]) == 0

    assert REQUESTED_PATHS == ["/v1/models", "/v1/models"]
    out = capsys.readouterr().out
    assert f"LM Studio at {model_server}/models" in out
    assert f"Ollama at {model_server}/models" in out
    assert "api/tags" not in out


def test_only_limits_the_probe_to_the_chosen_provider(
    monkeypatch: pytest.MonkeyPatch,
    model_server: str,
    unreachable_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("LMSTUDIO_BASE_URL", unreachable_url)
    monkeypatch.setenv("OLLAMA_BASE_URL", model_server)

    assert main(["--only", "ollama"]) == 0

    out = capsys.readouterr().out
    assert "Ollama" in out
    assert "LM Studio" not in out
    assert REQUESTED_PATHS == ["/v1/models"]
    assert "needs no model server" not in out


def test_only_is_repeatable(
    monkeypatch: pytest.MonkeyPatch, model_server: str, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LMSTUDIO_BASE_URL", model_server)
    monkeypatch.setenv("OLLAMA_BASE_URL", model_server)

    assert main(["--only", "ollama", "--only", "lmstudio"]) == 0

    out = capsys.readouterr().out
    assert "Ollama" in out
    assert "LM Studio" in out


def test_only_rejects_unknown_provider() -> None:
    with pytest.raises(SystemExit) as raised:
        main(["--only", "openai"])

    assert raised.value.code == 2


def test_selected_provider_unreachable_fails_but_unselected_only_warns(
    monkeypatch: pytest.MonkeyPatch,
    model_server: str,
    unreachable_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LMSTUDIO_BASE_URL", model_server)
    monkeypatch.setenv("OLLAMA_BASE_URL", unreachable_url)

    monkeypatch.setenv("LLM_PROVIDER", "lmstudio")
    assert main([]) == 0
    assert "WARN" in capsys.readouterr().out

    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    assert main([]) == 1
    assert "FAIL" in capsys.readouterr().out


def test_ollama_hint_mentions_v1_base_url(
    monkeypatch: pytest.MonkeyPatch, unreachable_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", unreachable_url)

    main(["--only", "ollama"])

    assert "http://ollama:11434/v1" in capsys.readouterr().out


def test_404_on_models_says_the_base_url_must_end_in_v1(model_server: str) -> None:
    base_without_v1 = model_server.removesuffix("/v1")

    result = probe(f"{base_without_v1}/models", "data")

    assert not result.reachable
    assert result.server_answered
    assert "404" in result.detail
    assert "must be the OpenAI-compatible endpoint ending in /v1" in result.detail
    assert "not reachable" not in result.detail


def test_wrong_base_url_gives_no_start_the_server_hint(
    monkeypatch: pytest.MonkeyPatch, model_server: str, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_BASE_URL", model_server.removesuffix("/v1"))

    assert main(["--only", "ollama"]) == 1

    out = capsys.readouterr().out
    assert "FAIL" in out
    assert "ending in /v1" in out
    assert "hint:" not in out


def test_other_http_errors_name_the_status_and_give_no_hint(
    monkeypatch: pytest.MonkeyPatch, model_server: str, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_BASE_URL", model_server.removesuffix("/v1") + "/broken")

    assert main(["--only", "ollama"]) == 1

    out = capsys.readouterr().out
    assert "HTTP 500" in out
    assert "ending in /v1" not in out
    assert "hint:" not in out


def test_an_unreachable_server_still_gets_the_hint(
    monkeypatch: pytest.MonkeyPatch, unreachable_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_BASE_URL", unreachable_url)

    assert main(["--only", "ollama"]) == 1

    out = capsys.readouterr().out
    assert "not reachable" in out
    assert "hint:" in out
    assert "answers" not in out


def test_wrong_base_url_on_an_unselected_provider_is_a_warning_without_hint(
    monkeypatch: pytest.MonkeyPatch, model_server: str, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "lmstudio")
    monkeypatch.setenv("LMSTUDIO_BASE_URL", model_server)
    monkeypatch.setenv("OLLAMA_BASE_URL", model_server.removesuffix("/v1"))

    assert main([]) == 0

    out = capsys.readouterr().out
    assert "WARN" in out
    assert "ending in /v1" in out
    assert "hint:" not in out


def test_404_with_v1_already_present_does_not_advise_adding_v1(model_server: str) -> None:
    base_with_v1 = f"{model_server}/wrong-prefix/v1"  # /v1/wrong-prefix/v1/models -> 404

    result = probe(f"{base_with_v1}/models", "data")

    assert not result.reachable
    assert result.server_answered
    assert "404" in result.detail
    assert "right service and port" in result.detail
    assert "ending in /v1" not in result.detail


def test_main_reports_a_404_with_v1_as_wrong_service_not_missing_v1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A server that answers 404 at <base>/v1/models: the URL has /v1, so no /v1 advice.
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("LLM_PROVIDER", "ollama")
        monkeypatch.setenv("OLLAMA_BASE_URL", f"http://127.0.0.1:{server.server_port}/other/v1")

        assert main(["--only", "ollama"]) == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    out = capsys.readouterr().out
    assert "FAIL" in out
    assert "right service and port" in out
    assert "ending in /v1" not in out
    assert "hint:" not in out
