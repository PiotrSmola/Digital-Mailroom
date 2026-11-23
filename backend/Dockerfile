# syntax=docker/dockerfile:1
#
# One backend image, several commands (api, migrate, seed and later the workers).
# Targets:
#   runtime  slim production image, non-root, no build tools (default for compose.yaml)
#   dev      all dependency groups + uv; used by compose.dev.yaml and compose.test.yaml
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
    uv sync --frozen --no-dev --no-install-project --compile-bytecode

# ------------------------------------------------------------------------- runtime
FROM base AS runtime
COPY --from=deps-runtime /opt/venv /opt/venv
COPY --chown=app:app alembic.ini ./
COPY --chown=app:app alembic ./alembic
COPY --chown=app:app src ./src
RUN python -m compileall -q /app/src
USER app
EXPOSE 8000
CMD ["uvicorn", "digital_mailroom.api.app:create_app", "--factory", \
     "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]

# ----------------------------------------------------------------------------- dev
FROM builder AS dev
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
