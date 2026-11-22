#!/bin/sh
# Entrypoint of the backend `dev` image (dev overlay and test runner).
#
# The virtual environment lives in /opt/venv, outside the bind-mounted source, so the
# host never sees it. When pyproject.toml or uv.lock on the host changed since the image
# was built, `uv sync` brings the environment up to date before the command starts; when
# nothing changed it is a quick no-op.
set -eu

if [ -f /app/uv.lock ]; then
    uv sync --frozen --no-install-project --quiet
fi

exec "$@"
