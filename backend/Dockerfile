# syntax=docker/dockerfile:1
#
# One backend image, several commands (api, migrate, seed and later the workers).
# Targets:
#   runtime  slim production image, non-root, no build tools, Tesseract OCR with `pol`
#            (default for compose.yaml)
#   tools    runtime dependencies + the `synth` group (Faker, Jinja2, WeasyPrint) and the
#            system libraries and fonts WeasyPrint needs; for the document generator and
#            the evaluation (`--profile tools` in compose.yaml)
#   dev      all dependency groups + uv, on top of the same system libraries and fonts as
#            `tools`; used by compose.dev.yaml and compose.test.yaml
#
# The virtual environment lives in /opt/venv, outside the /app source tree, so a bind
# mount of the source (dev overlay) never shadows it and never leaves it on the host.

ARG PYTHON_IMAGE=python:3.13-slim-trixie
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13

FROM ${UV_IMAGE} AS uv

# ---------------------------------------------------------------------------- base
FROM ${PYTHON_IMAGE} AS base
ENV PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/app/src
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /home/app --create-home app \
    && mkdir -p /opt/venv /data /app \
    && chown app:app /opt/venv /data /app
WORKDIR /app

# ------------------------------------------------------------------------ ocr-base
# base + the Tesseract command-line OCR engine with the Polish model (`pol`; Debian adds
# `eng` and `osd`), which the text stage runs on photos and scanned PDFs
# (`extraction/ocr.py`). Every backend image needs it: the api shares the runtime image
# with the workers, and the tests and the OCR evaluation run in `dev` and `tools`.
FROM base AS ocr-base
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        tesseract-ocr \
        tesseract-ocr-pol \
    && rm -rf /var/lib/apt/lists/*

# --------------------------------------------------------------------- render-base
# ocr-base + what WeasyPrint loads at run time (Pango, HarfBuzz subsetting, fontconfig)
# and fonts with full Polish glyph coverage: DejaVu (Sans, Serif, Mono), Liberation
# (metric compatible with Arial, Times New Roman, Courier New) and Carlito (metric
# compatible with Calibri). Only `tools` and `dev` build on it, so the runtime image
# stays lean.
FROM ocr-base AS render-base
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libpango-1.0-0 \
        libpangoft2-1.0-0 \
        libharfbuzz-subset0 \
        fontconfig \
        fonts-dejavu-core \
        fonts-liberation \
        fonts-crosextra-carlito \
    && rm -rf /var/lib/apt/lists/* \
    && fc-cache -f

# ------------------------------------------------------------------------- builder
FROM base AS builder
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python3.13 \
    UV_LINK_MODE=copy \
    UV_CACHE_DIR=/home/app/.cache/uv
USER app

# ------------------------------------------------------------------ deps (runtime)
FROM builder AS deps-runtime
RUN --mount=type=cache,target=/home/app/.cache/uv,uid=10001,gid=10001 \
    --mount=type=bind,source=pyproject.toml,target=/app/pyproject.toml \
    --mount=type=bind,source=uv.lock,target=/app/uv.lock \
    uv sync --frozen --no-default-groups --no-install-project --compile-bytecode

# -------------------------------------------------------------------- deps (tools)
FROM builder AS deps-tools
RUN --mount=type=cache,target=/home/app/.cache/uv,uid=10001,gid=10001 \
    --mount=type=bind,source=pyproject.toml,target=/app/pyproject.toml \
    --mount=type=bind,source=uv.lock,target=/app/uv.lock \
    uv sync --frozen --no-default-groups --group synth --no-install-project --compile-bytecode

# ------------------------------------------------------------------------- runtime
FROM ocr-base AS runtime
COPY --from=deps-runtime /opt/venv /opt/venv
COPY --chown=app:app alembic.ini ./
COPY --chown=app:app alembic ./alembic
COPY --chown=app:app src ./src
RUN python -m compileall -q /app/src
USER app
EXPOSE 8000
CMD ["uvicorn", "digital_mailroom.api.app:create_app", "--factory", \
     "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]

# --------------------------------------------------------------------------- tools
# One-shot generator and evaluation commands, e.g.
#   docker compose --profile tools run --rm tools python -m digital_mailroom.tools.synth
FROM render-base AS tools
COPY --from=deps-tools /opt/venv /opt/venv
COPY --chown=app:app src ./src
RUN python -m compileall -q /app/src
USER app
CMD ["python"]

# ----------------------------------------------------------------------------- dev
# Same uv setup as `builder`, but on render-base so the tests can render PDFs.
FROM render-base AS dev
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python3.13 \
    UV_LINK_MODE=copy \
    UV_CACHE_DIR=/home/app/.cache/uv
USER app
RUN --mount=type=cache,target=/home/app/.cache/uv,uid=10001,gid=10001 \
    --mount=type=bind,source=pyproject.toml,target=/app/pyproject.toml \
    --mount=type=bind,source=uv.lock,target=/app/uv.lock \
    uv sync --frozen --no-install-project
# Keep caches and bytecode out of the source tree (it is bind-mounted in dev mode).
ENV UV_CACHE_DIR=/tmp/uv-cache \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTEST_ADDOPTS="-p no:cacheprovider" \
    RUFF_CACHE_DIR=/tmp/ruff-cache \
    MYPY_CACHE_DIR=/tmp/mypy-cache
COPY --chmod=0755 docker/dev-entrypoint.sh /usr/local/bin/dev-entrypoint
COPY --chown=app:app . /app
EXPOSE 8000
ENTRYPOINT ["dev-entrypoint"]
CMD ["uvicorn", "digital_mailroom.api.app:create_app", "--factory", \
     "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", \
     "--reload", "--reload-dir", "/app/src"]
