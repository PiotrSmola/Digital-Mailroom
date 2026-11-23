#!/usr/bin/env bash
# Start the stack with the development overlay (live reload for backend and frontend).
#
#   scripts/dev.sh              build and run in the foreground (Ctrl+C stops)
#   scripts/dev.sh -d           any extra arguments are passed to `docker compose up`
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

require_docker
require_env_file

info "Panel with hot reload: http://127.0.0.1:$(env_value WEB_PORT 8080)/"
exec docker compose -f compose.yaml -f compose.dev.yaml up --build "$@"
