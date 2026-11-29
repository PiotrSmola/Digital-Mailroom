# Digital Mailroom

Automated intake of incoming business documents with a local LLM.

Digital Mailroom receives invoices (KSeF XML, PDF, photos), trainee requests and customer e-mails,
recognises the document type, extracts structured data, checks it with deterministic rules and routes
it to the right department. People only handle the exceptions, in a live-updating review panel.

The demo organisation is a fictional training company, "Centrum Szkoleń Zawodowych Wektra".

> Work in progress. The foundation is in place: the Docker stack, database migrations, demo users,
> the API skeleton with health checks and the panel shell (Polish/English, light/dark theme).
> Document processing, the language-model integration, sign-in and the review screens are upcoming.

## Getting started

### Prerequisites

- [Docker Desktop](https://docs.docker.com/get-docker/) (Docker Engine with Compose v2). Everything
  else (Python, Node.js, PostgreSQL, RabbitMQ) runs in containers; nothing else is installed on the host.
- Optional: [Ollama](https://ollama.com/) or [LM Studio](https://lmstudio.ai/) for a real local model.
  Without one the project runs with `LLM_PROVIDER=fake`, which needs no GPU.

The scripts come in two flavours with the same behaviour: `.sh` for Git Bash, Linux and macOS, and
`.ps1` for Windows PowerShell.

### First start

```bash
bash scripts/setup.sh
```

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```

Setup checks Docker, creates `.env` from `.env.example` with random secrets (an existing `.env` is never
overwritten; only missing keys are added), looks for LM Studio and Ollama and suggests an
`LLM_PROVIDER`, builds the images, starts the stack, waits until every service is healthy and prints:

- the panel at <http://127.0.0.1:8080/> (the API is behind it: `/docs`, `/health`, `/api`),
- the RabbitMQ management UI at <http://127.0.0.1:15672/>,
- the demo logins and their password.

Ports and all other settings live in `.env`; every key is documented in `.env.example`.
Both ports are published on `127.0.0.1` only. To open the panel from another machine, change the
`web` port mapping in `compose.yaml` and add the host name or IP you use to `EXTRA_ALLOWED_HOSTS`
in `.env` (the API rejects unknown `Host` headers).

### Everyday commands

| Command | What it does |
|---|---|
| `scripts/dev` | Starts the stack with live reload: backend (uvicorn `--reload`) and panel (Vite HMR). Extra arguments go to `docker compose up`, e.g. `-d`. |
| `scripts/check` | Runs the quality gate in throwaway containers: ruff, mypy, migrations, pytest; for the panel the API contract fixtures, generated GraphQL types up to date, ESLint, `tsc`, Vitest and a production build without mocks. Removes the test stack afterwards. |
| `scripts/dev-panel` | Runs the panel alone on a mock API, without the backend, at <http://127.0.0.1:8090/> (see below). |
| `scripts/e2e` | Runs the end-to-end tests (Playwright, axe) against the panel on the mock API; `--screenshots` (`-Screenshots` in PowerShell) also saves review screenshots to `frontend/test-results/screenshots/`. |
| `scripts/doctor` | Diagnoses the setup: Docker versions, port conflicts, whether LM Studio/Ollama are reachable from a container, GPU memory. |
| `scripts/reset` | Stops the stack and deletes its volumes (database, broker, documents) after a confirmation (`-y` / `-Force` skips it). |
| `docker compose down` | Stops the stack and keeps the data. |

Run them as `bash scripts/<name>.sh` or `powershell -ExecutionPolicy Bypass -File scripts\<name>.ps1`.

### Panel preview without the backend

```bash
bash scripts/dev-panel.sh          # -d runs it in the background
```

```powershell
powershell -ExecutionPolicy Bypass -File scripts\dev-panel.ps1
```

This starts only the panel (Vite with hot reload) on <http://127.0.0.1:8090/> (`PANEL_MOCK_PORT`
in `.env` changes the port) with `VITE_API_MOCKS=1`: Mock Service Worker answers `/api`, `/graphql`
and `/ws` in the browser from the API contract's fixtures (`docs/api/`), including sign-in, the
reviewer's department scope, review actions with version checks, uploads that move through the
pipeline with live status changes, and statistics. Sign in as `admin@wektra.example` (administrator)
or `accounting@wektra.example` (accounting reviewer), password `demo`. The data resets on every page
reload. It uses its own Compose project (`<project>-mock`), so it runs next to the full stack on port
8080 without touching it; stop a background run with
`docker compose -p digital-mailroom-mock -f compose.mock.yaml down`. Production builds never contain
the mocks.

### Browser smoke test with the real API

The smoke test starts the production panel, PostgreSQL, RabbitMQ and the document workers
with the fake LLM. It checks sign-in, document upload, details, live updates and sign-out.
The test stack uses disposable data and has no published ports. From the repository root:

```sh
docker compose --env-file frontend/e2e/real.env -f compose.yaml -f compose.e2e.real.yaml run --build --rm e2e-real
docker compose --env-file frontend/e2e/real.env -f compose.yaml -f compose.e2e.real.yaml down --volumes
```

If the test fails, inspect logs with the same Compose files before taking it down.

### Using a local model (optional)

`LLM_PROVIDER` in `.env` selects the model backend: `fake` (default), `lmstudio` or `ollama`.
Restart the stack after changing it. (The setting is already read; the processing that uses the model
is upcoming.) `LMSTUDIO_BASE_URL` and `OLLAMA_BASE_URL` are OpenAI-compatible endpoints and end in
`/v1`.

- **Ollama in Docker** (needs an NVIDIA GPU):
  1. `docker compose --profile ollama up -d ollama`. The service reserves an NVIDIA GPU, so on a
     machine without one (or without GPU support in Docker) this command fails. Use Ollama on the
     host instead.
  2. Download a model into the container's volume: `docker compose exec ollama ollama pull <model>`.
  3. In `.env` set `LLM_PROVIDER=ollama`, `OLLAMA_BASE_URL=http://ollama:11434/v1`, and set
     `LLM_TEXT_MODEL` / `LLM_VISION_MODEL` to Ollama model names (as shown by
     `docker compose exec ollama ollama list`), not LM Studio identifiers.
- **Ollama or LM Studio on the host:** containers reach the host as `host.docker.internal`. Both
  must listen on more than `127.0.0.1`: in LM Studio enable "Serve on Local Network"; for Ollama set
  `OLLAMA_HOST=0.0.0.0` before starting it. With Ollama, the model names rule above applies too.
  `scripts/setup` and `scripts/doctor` check this from inside a container and print a hint.

### Generating test documents

The project brings its own test data: a generator creates cost invoices for the demo organisation
and renders each one as a KSeF FA(3) XML file, a PDF and a scan- or phone-like photo, together with a
`manifest.jsonl` that holds the correct extraction result of every file.

```bash
docker compose --profile tools run --rm tools python -m digital_mailroom.tools.synth --count 30 --clean
```

The files land in `datasets/generated/` (not committed; the same seed always gives the same data).
Every XML file is checked against the official FA(3) schema, offline. A few committed examples are in
`datasets/examples/`. On Linux, set `TOOLS_UID` and `TOOLS_GID` in `.env` to your `id -u` / `id -g` so
the container can write to `./datasets`. Options, the output layout and the determinism guarantees
are described in
[`backend/src/digital_mailroom/tools/synth/README.md`](backend/src/digital_mailroom/tools/synth/README.md).
The files are structurally valid but have never been through the real KSeF (no KSeF number, no UPO).

### What cannot be automated

- Installing Docker Desktop (and, on Windows, enabling WSL 2 when the installer asks for it).
- Installing LM Studio or Ollama, downloading a model and starting its server. In LM Studio, start the
  server in the Developer tab and enable "Serve on Local Network", otherwise containers cannot reach it.
- GPU support in Docker for the Ollama container: an NVIDIA GPU, its driver on the host and GPU
  support enabled in Docker Desktop.

## License

[MIT](LICENSE)
