#!/usr/bin/env bash
# Run the panel alone on the mock API (compose.mock.yaml): no backend, database or broker.
# Hot reload as in scripts/dev; the data comes from docs/api/fixtures and is reset on
# every page reload. Sign in as admin@wektra.example or accounting@wektra.example,
# password `demo`.
#
#   scripts/dev-panel.sh             build and run in the foreground (Ctrl+C stops)
#   scripts/dev-panel.sh -d          any extra arguments are passed to `docker compose up`
#   docker compose -p <project>-mock -f compose.mock.yaml down    stop a background run
#
# The port is PANEL_MOCK_PORT from .env (default 8090); .env is optional here.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

require_docker

mock_project="$(project_name)-mock"
info "Panel on the mock API: http://127.0.0.1:$(env_value PANEL_MOCK_PORT 8090)/  (project $mock_project)"
exec docker compose -p "$mock_project" -f compose.mock.yaml up --build "$@"
