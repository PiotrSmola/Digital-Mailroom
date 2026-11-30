# Digital Mailroom

Automated intake of incoming business documents with a local LLM.

Digital Mailroom receives invoices (KSeF XML, PDF, photos), trainee requests and customer e-mails,
recognises the document type, extracts structured data, checks it with deterministic rules and routes
it to the right department. People only handle the exceptions, in a live-updating review panel.

The demo organisation is a fictional training company, "Centrum Szkoleń Zawodowych Wektra".

The local stack includes PostgreSQL, RabbitMQ, the FastAPI and GraphQL API, a bilingual
review panel with role-based sign-in, and a Laravel receiver for approved invoice webhooks.
The sample dataset runs with the built-in fake provider. A configured model handles additional
PDFs, scans and messages.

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
- the accounting receiver at <http://127.0.0.1:8081/>,
- the demo logins and their password.

Ports and all other settings live in `.env`; every key is documented in `.env.example`.
The ports are published on `127.0.0.1` only. To open the panel from another machine, change the
`web` port mapping in `compose.yaml` and add the address you open it under to `ALLOWED_ORIGINS`
in `.env`, e.g. `http://192.168.1.20:8080` (the API rejects unknown `Host` headers, and POST
requests and the WebSocket from any other origin).

### Everyday commands

| Command | What it does |
|---|---|
| `scripts/dev` | Starts the stack with live reload: backend (uvicorn `--reload`) and panel (Vite HMR). Extra arguments go to `docker compose up`, e.g. `-d`. |
| `scripts/check` | Runs the quality gate in throwaway containers: ruff, mypy, migrations, pytest; for the panel the API contract fixtures, generated GraphQL types up to date, ESLint, `tsc`, Vitest and a production build without mocks. Removes the test stack afterwards. |
| `scripts/dev-panel` | Runs the panel alone on a mock API, without the backend, at <http://127.0.0.1:8090/> (see below). |
| `scripts/e2e` | Runs the end-to-end tests (Playwright, axe) against the panel on the mock API; `--screenshots` (`-Screenshots` in PowerShell) also saves review screenshots to `frontend/test-results/screenshots/`. |
| `scripts/doctor` | Diagnoses the setup: Docker versions, port conflicts, whether LM Studio/Ollama are reachable from a container, whether the configured models are there and how fast they generate, GPU memory. |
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

`LLM_PROVIDER` in `.env` selects the model backend: `fake` (default: answers come from the sample
dataset, no GPU needed), `lmstudio` or `ollama`. Apply a change with `docker compose up -d` (it
recreates the containers whose settings changed). KSeF XML never needs a model; PDFs, scans and photos
do. `LMSTUDIO_BASE_URL` and `OLLAMA_BASE_URL` are OpenAI-compatible endpoints and end in `/v1`.

The recommended setup is **LM Studio with Gemma 4 12B** (`google/gemma-4-12b-qat`, the default
`LLM_TEXT_MODEL` and `LLM_VISION_MODEL`). It is a vision model: it gets a PDF's text layer with its
page images, and for scans and photos the page images with the Tesseract OCR text. Then:

1. Load the model with a **context length of 32k** (32768) tokens. The prompt, the JSON schema, up to
   three page images and the document text (`LLM_MAX_TEXT_CHARS`, 40000 characters) fit in it; with a
   16k context lower `LLM_MAX_TEXT_CHARS` to about 15000.
2. Keep **reasoning off**: `LLM_REASONING_EFFORT=none` is the default. With thinking on, Gemma 4 spends
   its token budget (and minutes) reasoning before it answers; extraction does not need it.
3. Set `LLM_PROVIDER=lmstudio` in `.env` and run `docker compose up -d`.
4. Run `scripts/doctor`. From inside a container it checks that the server answers, that both models
   are in its model list, and measures the generation speed: below `LLM_MIN_TOKENS_PER_SECOND` (15
   tokens/s) it warns that the model probably runs partly on the CPU. Fully on a GPU, a 12B model
   reads a PDF invoice in about 15 s and a photo in about 20 s (OCR included).

Every model and OCR setting (token limits, timeouts, pages and image size sent to the model, the OCR
language and how many OCR jobs run at once) is listed with its default in `.env.example`. A PDF whose
text layer the pages do not show (the invisible layer of a searchable scan, text under or over a
full-page image) is read by OCR like a scan, so text nobody sees cannot confirm a value. To go back to the sample answers, set
`LLM_PROVIDER=fake` and run `docker compose up -d` again.

- **Ollama in Docker** (needs an NVIDIA GPU):
  1. `docker compose --profile ollama up -d ollama`. The service reserves an NVIDIA GPU, so on a
     machine without one (or without GPU support in Docker) this command fails. Use Ollama on the
     host instead.
  2. Download a model into the container's volume: `docker compose exec ollama ollama pull <model>`.
  3. In `.env` set `LLM_PROVIDER=ollama`, `OLLAMA_BASE_URL=http://ollama:11434/v1`, and set
     `LLM_TEXT_MODEL` / `LLM_VISION_MODEL` to Ollama model names (as shown by
     `docker compose exec ollama ollama list`), not LM Studio identifiers.
  The container runs its models with a context of `OLLAMA_NUM_CTX` tokens (32768 by default;
  Ollama's API cannot change it per request).
- **Ollama or LM Studio on the host:** containers reach the host as `host.docker.internal`. Both
  must listen on more than `127.0.0.1`: in LM Studio enable "Serve on Local Network"; for Ollama set
  `OLLAMA_HOST=0.0.0.0` before starting it. With Ollama, the model names rule above applies too,
  and start it with `OLLAMA_CONTEXT_LENGTH=32768` (the value of `OLLAMA_NUM_CTX`): otherwise it picks
  a context by GPU memory and silently cuts documents that do not fit.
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

## Review panel

The panel shows document status and opens the source, extracted fields and processing history for
review.

![Review workflow from the inbox to an invoice](docs/screenshots/review.gif)

[Inbox screenshot](docs/screenshots/inbox.png) · [Invoice detail screenshot](docs/screenshots/invoice.png)

## Evaluation

Generate a separate corpus with five invoice layouts, intentionally defective invoices and
held-out layouts in the test split.

```bash
docker compose --profile tools run --build --rm tools python -m digital_mailroom.tools.synth \
  --count 36 --trainee-requests 24 --emails 18 --vary-invoice-layouts --invoice-defects
```

Use a fresh Compose project for each document form. The evaluation reports field accuracy,
accuracy of automatic approvals, documents withheld for review and stage timings.
[Evaluation instructions](backend/src/digital_mailroom/tools/eval/README.md)

[Cloud evaluation results](docs/EVALUATION.md)

[Architecture](docs/ARCHITECTURE.md)
