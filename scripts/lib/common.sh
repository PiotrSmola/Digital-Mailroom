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

# Regex (ERE) matching the line that assigns KEY, the way Compose reads .env files:
# optional leading whitespace and `export`, optional spaces around `=`.
env_key_pattern() {
    printf '^[[:space:]]*(export[[:space:]]+)?%s[[:space:]]*=' "$1"
}

# True when .env assigns KEY (even to an empty value).
env_has_key() {
    [ -f .env ] && grep -qE "$(env_key_pattern "$1")" .env
}

# Decode the raw text after `=` like Compose does for the cases that matter here
# (scripts/lib/common.ps1 ConvertFrom-EnvValue implements the same rules):
#   "value" / 'value'   one pair of surrounding quotes is removed; text after the
#                       closing quote (e.g. a comment) is ignored
#   value # comment     unquoted: an inline comment starts at " #" (a space, not a tab)
#   surrounding whitespace and a trailing CR are dropped
decode_env_value() {
    local value=$1 quote
    value=${value%$'\r'}
    value=${value#"${value%%[![:space:]]*}"}
    quote=${value:0:1}
    if [ "$quote" = '"' ] || [ "$quote" = "'" ]; then
        value=${value:1}
        value=${value%%"$quote"*}
    else
        value=$(printf '%s' "$value" | sed -E 's/ +#.*$//')
        value=${value%"${value##*[![:space:]]}"}
    fi
    printf '%s' "$value"
}

# Print the value of KEY from .env (last occurrence wins, as in Compose), or DEFAULT
# when the key is absent or empty.
env_value() {
    local key=$1 default=${2-} line value=""
    if [ -f .env ]; then
        line=$(grep -E "$(env_key_pattern "$key")" .env | tail -n 1 || true)
        if [ -n "$line" ]; then
            value=$(decode_env_value "${line#*=}")
        fi
    fi
    if [ -n "$value" ]; then
        printf '%s' "$value"
    else
        printf '%s' "$default"
    fi
}

# Keys that compose.yaml requires (`${VAR:?}`); `down` fails without them.
REQUIRED_SECRET_KEYS="POSTGRES_PASSWORD RABBITMQ_PASSWORD JWT_SECRET WEBHOOK_HMAC_SECRET DEMO_USER_PASSWORD"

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
