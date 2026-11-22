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

### Everyday commands

| Command | What it does |
|---|---|
| `scripts/dev` | Starts the stack with live reload: backend (uvicorn `--reload`) and panel (Vite HMR). Extra arguments go to `docker compose up`, e.g. `-d`. |
| `scripts/check` | Runs the quality gate in throwaway containers: ruff, mypy, migrations, pytest, ESLint, `tsc`, Vitest. Removes the test stack afterwards. |
| `scripts/doctor` | Diagnoses the setup: Docker versions, port conflicts, whether LM Studio/Ollama are reachable from a container, GPU memory. |
| `scripts/reset` | Stops the stack and deletes its volumes (database, broker, documents) after a confirmation (`-y` / `-Force` skips it). |
| `docker compose down` | Stops the stack and keeps the data. |

Run them as `bash scripts/<name>.sh` or `powershell -ExecutionPolicy Bypass -File scripts\<name>.ps1`.

### Using a local model (optional)

`LLM_PROVIDER` in `.env` selects the model backend: `fake` (default), `lmstudio` or `ollama`.
Restart the stack after changing it. (The setting is already read; the processing that uses the model
is upcoming.)

- **Ollama in Docker:** `docker compose --profile ollama up -d ollama`, then set
  `LLM_PROVIDER=ollama` and `OLLAMA_BASE_URL=http://ollama:11434`. The container uses an NVIDIA GPU
  when Docker Desktop has GPU support.
- **Ollama or LM Studio on the host:** containers reach the host as `host.docker.internal`.
  `scripts/doctor` tells you whether that works.

### What cannot be automated

- Installing Docker Desktop (and, on Windows, enabling WSL 2 when the installer asks for it).
- Installing LM Studio or Ollama, downloading a model and starting its server. In LM Studio, start the
  server in the Developer tab and enable "Serve on Local Network", otherwise containers cannot reach it.
- GPU support in Docker for the Ollama container: an NVIDIA driver on the host and GPU support enabled
  in Docker Desktop.

## License

[MIT](LICENSE)
