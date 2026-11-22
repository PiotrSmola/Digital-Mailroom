# shellcheck shell=bash
# Helpers shared by the scripts/*.sh wrappers. Source it, do not run it.
# Every script works from the repository root, wherever it is started from.

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT" || exit 1

DEFAULT_PROJECT_NAME="digital-mailroom"

info() { printf '%s\n' "$*"; }
warn() { printf 'WARN  %s\n' "$*"; }
fail() { printf 'ERROR %s\n' "$*" >&2; }
die() {
    fail "$*"
    exit 1
}

# Print the value of KEY from .env (last occurrence wins), or DEFAULT when absent/empty.
env_value() {
    local key=$1 default=${2-} line value=""
    if [ -f .env ]; then
        line=$(grep -E "^[[:space:]]*${key}=" .env | tail -n 1 || true)
        if [ -n "$line" ]; then
            value=${line#*=}
            value=${value%$'\r'}
            value=${value#\"}
            value=${value%\"}
            value=${value#\'}
            value=${value%\'}
        fi
    fi
    if [ -n "$value" ]; then
        printf '%s' "$value"
    else
        printf '%s' "$default"
    fi
}

# The Compose project name, resolved the way Compose does: environment, then .env, then
# the `name:` in compose.yaml.
project_name() {
    if [ -n "${COMPOSE_PROJECT_NAME-}" ]; then
        printf '%s' "$COMPOSE_PROJECT_NAME"
    else
        env_value COMPOSE_PROJECT_NAME "$DEFAULT_PROJECT_NAME"
    fi
}

# Exit unless the Docker CLI, the Compose plugin and a running daemon are available.
require_docker() {
    if ! command -v docker >/dev/null 2>&1; then
        die "Docker is not installed. Install Docker Desktop: https://docs.docker.com/get-docker/"
    fi
    if ! docker compose version >/dev/null 2>&1; then
        die "Docker Compose v2 is not available ('docker compose'). Update Docker Desktop."
    fi
    if ! docker info >/dev/null 2>&1; then
        die "The Docker daemon is not running. Start Docker Desktop and try again."
    fi
}

require_env_file() {
    if [ ! -f .env ]; then
        die "No .env file. Run scripts/setup.sh first."
    fi
}

# Return 0 when an HTTP GET to URL succeeds within two seconds.
http_ok() {
    command -v curl >/dev/null 2>&1 || return 1
    curl --silent --fail --output /dev/null --max-time 2 "$1"
}
