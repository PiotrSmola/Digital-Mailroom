"""Check, from inside a container, whether the local language-model servers are reachable.

Used by `scripts/doctor` and `scripts/setup`. It reads the same environment variables as
the application, so it tests exactly the URLs the pipeline will use. It does not need
database or broker credentials.

With `--speed` (used by `scripts/doctor`), for the selected provider when it is reachable
it also checks that LLM_TEXT_MODEL and LLM_VISION_MODEL are in the server's model list
and sends a short test request: one warm-up (it may load the model), then a measured
generation. Below LLM_MIN_TOKENS_PER_SECOND it warns that the model probably runs (partly)
on the CPU.

Exit code: 1 when the provider selected by LLM_PROVIDER is unreachable or its test
request fails, otherwise 0. Unreachable servers that are not selected, models missing
from the list and slow generation are only reported as warnings.
"""

import argparse
import contextlib
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from http import HTTPStatus

from digital_mailroom.config import Settings

TIMEOUT_SECONDS = 3.0
# The warm-up request may have to load the model into memory first (LM Studio JIT
# loading, Ollama on first use); the measured request then only generates.
WARMUP_TIMEOUT_SECONDS = 300.0
SPEED_TIMEOUT_SECONDS = 120.0
SPEED_MAX_TOKENS = 128
SPEED_PROMPT = "Count from 1 to 100, separated by commas. Answer with the numbers only."


@dataclass(frozen=True, slots=True)
class ProbeResult:
    reachable: bool
    detail: str
    # True when a server answered but not with a model list (e.g. a wrong base URL);
    # the "start the server" hint does not apply then.
    server_answered: bool = False
    # The ids in the server's model list.
    models: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SpeedResult:
    tokens: int
    seconds: float

    @property
    def tokens_per_second(self) -> float:
        return self.tokens / self.seconds if self.seconds > 0 else 0.0


def _setting(name: str) -> str:
    default = Settings.model_fields[name].default
    return os.environ.get(name.upper(), str(default)).rstrip("/")


def _get_json(url: str) -> object:
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"not an HTTP URL: {url}")
    request = urllib.request.Request(url, headers={"Accept": "application/json"})  # noqa: S310
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
        payload: object = json.load(response)
        return payload


def _tcp_error(url: str) -> str | None:
    """Return a readable reason when nothing accepts TCP connections at the URL's host.

    host.docker.internal resolves to an IPv4 and an IPv6 address; urllib would report only
    the last failure (often a misleading "network unreachable" for IPv6), so try them all
    and prefer the most telling error.
    """
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        socket.create_connection((host, port), timeout=TIMEOUT_SECONDS, all_errors=True).close()
    except socket.gaierror as exc:
        return f"cannot resolve {host} ({exc.strerror})"
    except ExceptionGroup as group:
        errors = [error for error in group.exceptions if isinstance(error, OSError)]
        if any(isinstance(error, ConnectionRefusedError) for error in errors):
            return f"connection refused on {host}:{port}"
        if any(isinstance(error, TimeoutError) for error in errors):
            return f"timed out connecting to {host}:{port}"
        return str(errors[0]) if errors else "connection failed"
    except OSError as exc:
        return str(exc)
    return None


def probe(url: str, list_key: str) -> ProbeResult:
    tcp_error = _tcp_error(url)
    if tcp_error is not None:
        return ProbeResult(False, f"not reachable ({tcp_error})")
    try:
        payload = _get_json(url)
    except urllib.error.HTTPError as exc:
        if exc.code == HTTPStatus.NOT_FOUND:
            base_url = url.removesuffix("/models")
            if not base_url.endswith("/v1"):
                # Typically an .env from before the /v1 convention (OLLAMA_BASE_URL).
                advice = "the base URL must be the OpenAI-compatible endpoint ending in /v1"
            else:
                advice = "is this the right service and port for the model server?"
            return ProbeResult(
                False,
                f"the server answers, but {url} returned 404; {advice}",
                server_answered=True,
            )
        return ProbeResult(
            False, f"the server answers, but {url} returned HTTP {exc.code}", server_answered=True
        )
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        return ProbeResult(False, f"not reachable ({reason})")
    models = payload.get(list_key) if isinstance(payload, dict) else None
    entries = models if isinstance(models, list) else []
    ids = tuple(str(entry["id"]) for entry in entries if isinstance(entry, dict) and "id" in entry)
    return ProbeResult(True, f"reachable, {len(entries)} model(s) available", models=ids)


def _post_json(url: str, body: dict[str, object], timeout: float) -> object:
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"not an HTTP URL: {url}")
    api_key = os.environ.get("LLM_API_KEY", "not-needed")
    request = urllib.request.Request(  # noqa: S310
        url,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        payload: object = json.load(response)
        return payload


def _completion(base_url: str, provider: str, model: str, max_tokens: int, timeout: float) -> int:
    """Send one chat completion; return the generated token count (0 if not reported)."""
    body: dict[str, object] = {
        "model": model,
        "messages": [{"role": "user", "content": SPEED_PROMPT}],
        "temperature": 0,
        "max_tokens": max_tokens,
    }
    if provider == "lmstudio":
        body["reasoning_effort"] = "none"  # measure generation, not a thinking phase
    payload = _post_json(f"{base_url}/chat/completions", body, timeout)
    usage = payload.get("usage") if isinstance(payload, dict) else None
    tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
    return tokens if isinstance(tokens, int) else 0


def measure_speed(base_url: str, provider: str, model: str) -> SpeedResult:
    """A warm-up request, then a measured one; raises on HTTP or connection errors."""
    _completion(base_url, provider, model, 1, WARMUP_TIMEOUT_SECONDS)
    started = time.perf_counter()
    tokens = _completion(base_url, provider, model, SPEED_MAX_TOKENS, SPEED_TIMEOUT_SECONDS)
    return SpeedResult(tokens, time.perf_counter() - started)


def _error_text(error: Exception) -> str:
    if isinstance(error, urllib.error.HTTPError):
        detail = ""
        with contextlib.suppress(OSError):
            detail = " ".join(error.read().decode("utf-8", errors="replace").split())[:200]
        return f"HTTP {error.code}" + (f": {detail}" if detail else "")
    reason = getattr(error, "reason", error)
    return f"{type(error).__name__}: {reason}"


def _threshold() -> float:
    try:
        return float(_setting("llm_min_tokens_per_second"))
    except ValueError:
        return float(Settings.model_fields["llm_min_tokens_per_second"].default)


def check_models_and_speed(provider: str, base_url: str, listed: tuple[str, ...]) -> bool:
    """Print the model and speed checks of the selected provider; False on a failure."""
    label = LABELS[provider]
    text_model = _setting("llm_text_model")
    vision_model = _setting("llm_vision_model")
    for model in dict.fromkeys((text_model, vision_model)):
        if model in listed:
            print(f"OK    {label} lists the model {model}")
        else:
            print(f"WARN  {label} does not list the model {model}")
            print(f"      hint: {MODEL_HINTS[provider].format(model=model)}")
    try:
        result = measure_speed(base_url, provider, text_model)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        print(f"FAIL  test request to {text_model} failed ({_error_text(error)})")
        print(f"      hint: {MODEL_HINTS[provider].format(model=text_model)}")
        return False
    if result.tokens == 0:
        print(f"WARN  {label} did not report token usage; generation speed unknown")
        return True
    threshold = _threshold()
    line = (
        f"{result.tokens_per_second:.1f} tokens/s with {text_model} "
        f"({result.tokens} tokens in {result.seconds:.1f} s)"
    )
    if result.tokens_per_second < threshold:
        print(f"WARN  slow generation: {line}, below {threshold:g}")
        print(f"      hint: {SLOW_HINT}")
    else:
        print(f"OK    generation speed: {line}")
    return True


PROVIDERS = ("lmstudio", "ollama")
LABELS = {"lmstudio": "LM Studio", "ollama": "Ollama"}
HINTS = {
    "lmstudio": (
        "start the server in LM Studio (Developer tab) and enable "
        "'Serve on Local Network' so containers can reach it"
    ),
    "ollama": (
        "on the host, start Ollama listening on all interfaces (OLLAMA_HOST=0.0.0.0) so "
        "containers can reach it; or run it in Docker with "
        "'docker compose --profile ollama up -d ollama' and set "
        "OLLAMA_BASE_URL=http://ollama:11434/v1"
    ),
}
MODEL_HINTS = {
    "lmstudio": (
        "download '{model}' in LM Studio (JIT loading loads it on first use), or set "
        "LLM_TEXT_MODEL / LLM_VISION_MODEL in .env to a model id that LM Studio lists"
    ),
    "ollama": (
        "run 'ollama pull {model}', or set LLM_TEXT_MODEL / LLM_VISION_MODEL in .env to a "
        "model Ollama lists"
    ),
}
SLOW_HINT = (
    "the model probably runs (partly) on the CPU: in LM Studio set GPU offload to the "
    "maximum (or pick a smaller model or context length); for Ollama check 'ollama ps' "
    "(PROCESSOR should be 100% GPU); compare the VRAM use in the GPU section"
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check LM Studio / Ollama reachability.")
    parser.add_argument(
        "--only",
        choices=PROVIDERS,
        action="append",
        help="check only this provider (repeatable); default: all",
    )
    parser.add_argument(
        "--speed",
        action="store_true",
        help="for the selected provider: check its models and measure tokens per second",
    )
    args = parser.parse_args(argv)
    selected_providers: tuple[str, ...] = tuple(args.only) if args.only else PROVIDERS

    provider = os.environ.get("LLM_PROVIDER", "fake").strip().lower()
    # Both base URLs are OpenAI-compatible (they end in /v1), so /models lists the models.
    urls = {key: f"{_setting(f'{key}_base_url')}/models" for key in selected_providers}

    failed = False
    print(f"LLM_PROVIDER={provider}")
    for key in selected_providers:
        label, url = LABELS[key], urls[key]
        result = probe(url, "data")
        selected = key == provider
        if result.reachable:
            level = "OK"
        elif selected:
            level = "FAIL"
            failed = True
        else:
            level = "WARN"
        print(f"{level:<4}  {label} at {url}: {result.detail}")
        if not result.reachable and not result.server_answered:
            print(f"      hint: {HINTS[key]}")
        if (
            args.speed
            and selected
            and result.reachable
            and not check_models_and_speed(key, _setting(f"{key}_base_url"), result.models)
        ):
            failed = True
    if provider == "fake" and not args.only:
        print("      note: LLM_PROVIDER=fake needs no model server; warnings are informational")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
