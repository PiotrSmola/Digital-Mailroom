"""Check, from inside a container, whether the local language-model servers are reachable.

Used by `scripts/doctor`. It reads the same environment variables as the application, so
it tests exactly the URLs the pipeline will use. It does not need database or broker
credentials.

Exit code: 1 when the provider selected by LLM_PROVIDER is unreachable, otherwise 0.
Unreachable servers that are not selected are only reported as warnings.
"""

import json
import os
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from digital_mailroom.config import Settings

TIMEOUT_SECONDS = 3.0


@dataclass(frozen=True, slots=True)
class ProbeResult:
    reachable: bool
    detail: str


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
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        return ProbeResult(False, f"not reachable ({reason})")
    models = payload.get(list_key) if isinstance(payload, dict) else None
    count = len(models) if isinstance(models, list) else 0
    return ProbeResult(True, f"reachable, {count} model(s) available")


def main() -> int:
    provider = os.environ.get("LLM_PROVIDER", "fake").strip().lower()
    lmstudio_url = _setting("lmstudio_base_url")
    ollama_url = _setting("ollama_base_url")

    checks = {
        "lmstudio": ("LM Studio", f"{lmstudio_url}/models", "data"),
        "ollama": ("Ollama", f"{ollama_url}/api/tags", "models"),
    }
    hints = {
        "lmstudio": (
            "start the server in LM Studio (Developer tab) and enable "
            "'Serve on Local Network' so containers can reach it"
        ),
        "ollama": (
            "start Ollama on the host, or run it in Docker with "
            "'docker compose --profile ollama up -d' and set OLLAMA_BASE_URL=http://ollama:11434"
        ),
    }

    failed = False
    print(f"LLM_PROVIDER={provider}")
    for key, (label, url, list_key) in checks.items():
        result = probe(url, list_key)
        selected = key == provider
        if result.reachable:
            level = "OK"
        elif selected:
            level = "FAIL"
            failed = True
        else:
            level = "WARN"
        print(f"{level:<4}  {label} at {url}: {result.detail}")
        if not result.reachable:
            print(f"      hint: {hints[key]}")
    if provider == "fake":
        print("      note: LLM_PROVIDER=fake needs no model server; warnings are informational")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
