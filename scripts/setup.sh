#!/usr/bin/env bash
# First-time setup and (re)start of the production-like stack.
#
#   scripts/setup.sh
#
# 1. checks that Docker and Docker Compose are available and the daemon runs,
# 2. creates .env from .env.example with random secrets (or appends missing keys only),
# 3. looks for LM Studio / Ollama on this machine and suggests an LLM_PROVIDER,
# 4. builds the images, starts the stack and waits until every service is healthy,
# 5. prints the URLs and the demo logins.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

SECRET_KEYS=$REQUIRED_SECRET_KEYS
# Set by suggest_llm_provider: 1 when the server answers on this machine.
host_lmstudio=0
host_ollama=0

secret_length() {
    case $1 in
        JWT_SECRET | WEBHOOK_HMAC_SECRET) echo 64 ;;
        DEMO_USER_PASSWORD) echo 16 ;;
        *) echo 32 ;;
    esac
}

# Random alphanumeric string from the kernel CSPRNG; needs no Python or OpenSSL.
random_secret() {
    local length=$1 secret=""
    while [ "${#secret}" -lt "$length" ]; do
        secret+=$(head -c 256 /dev/urandom | LC_ALL=C tr -dc 'A-Za-z0-9')
    done
    printf '%s' "${secret:0:length}"
}

is_secret() {
    case " $SECRET_KEYS " in
        *" $1 "*) return 0 ;;
        *) return 1 ;;
    esac
}

# Print LINE from .env.example, with a generated value when it is an empty secret.
render_line() {
    local line=$1 key value
    key=${line%%=*}
    value=${line#*=}
    if is_secret "$key" && [ -z "$value" ]; then
        value=$(random_secret "$(secret_length "$key")")
    fi
    printf '%s=%s\n' "$key" "$value"
}

ensure_env_file() {
    local line key added=0
    if [ ! -f .env ]; then
        info "Creating .env from .env.example with random secrets"
        {
            while IFS= read -r line || [ -n "$line" ]; do
                line=${line%$'\r'}
                if [[ $line =~ ^[A-Z0-9_]+= ]]; then
                    render_line "$line"
                else
                    printf '%s\n' "$line"
                fi
            done <.env.example
        } >.env.tmp
        mv .env.tmp .env
        return
    fi

    info "Keeping the existing .env (values are never overwritten)"
    # Make sure appended keys start on a new line.
    if [ -s .env ] && [ "$(tail -c 1 .env | od -An -c | tr -d ' ')" != '\n' ]; then
        printf '\n' >>.env
    fi
    while IFS= read -r line || [ -n "$line" ]; do
        line=${line%$'\r'}
        [[ $line =~ ^[A-Z0-9_]+= ]] || continue
        key=${line%%=*}
        if ! env_has_key "$key"; then
            if [ "$added" -eq 0 ]; then
                printf '\n# Added by scripts/setup on %s\n' "$(date -u +%Y-%m-%d)" >>.env
            fi
            render_line "$line" >>.env
            info "  added missing key $key"
            added=$((added + 1))
        fi
    done <.env.example
    for key in $SECRET_KEYS; do
        if [ -z "$(env_value "$key")" ]; then
            warn "$key is empty in .env; Compose will refuse to start. Set a value or delete the line and re-run setup."
        fi
    done
}

suggest_llm_provider() {
    local current
    current=$(env_value LLM_PROVIDER fake)
    info ""
    info "Looking for a local language model on this machine"
    if ! command -v curl >/dev/null 2>&1; then
        warn "curl is not available; skipping the check. Run scripts/doctor.sh later."
        return
    fi
    if http_ok "http://127.0.0.1:1234/v1/models"; then
        host_lmstudio=1
        info "  LM Studio: found at http://127.0.0.1:1234"
    else
        info "  LM Studio: not running (no answer on http://127.0.0.1:1234)"
    fi
    if http_ok "http://127.0.0.1:11434/v1/models"; then
        host_ollama=1
        info "  Ollama:    found at http://127.0.0.1:11434"
    else
        info "  Ollama:    not running (no answer on http://127.0.0.1:11434)"
    fi

    local suggestion=fake
    if [ "$host_lmstudio" -eq 1 ]; then
        suggestion=lmstudio
    elif [ "$host_ollama" -eq 1 ]; then
        suggestion=ollama
    fi
    info "  LLM_PROVIDER in .env is '$current'."
    if [ "$suggestion" != "$current" ]; then
        info "  Suggestion: set LLM_PROVIDER=$suggestion in .env (setup does not change it)."
    fi
}

start_stack() {
    info ""
    info "Building images (the first run downloads base images and takes a few minutes)"
    docker compose build
    info ""
    info "Starting the stack and waiting until every service is healthy"
    if ! docker compose up --detach --wait --wait-timeout 300; then
        fail "The stack did not become healthy. Current state:"
        docker compose ps --all
        fail "Inspect the logs with: docker compose logs <service>"
        exit 1
    fi
}

# A model server that answers on this machine may still be unreachable from containers
# (LM Studio without "Serve on Local Network", Ollama bound to 127.0.0.1). Check from
# inside the api container and print the hint when that is the case.
check_container_reach() {
    local args=() output
    [ "$host_lmstudio" -eq 1 ] && args+=(--only lmstudio)
    [ "$host_ollama" -eq 1 ] && args+=(--only ollama)
    [ "${#args[@]}" -gt 0 ] || return 0

    info ""
    info "Checking that the containers can reach the model server(s) found on this machine"
    output=$(docker compose exec -T api python -m digital_mailroom.tools.llm_probe "${args[@]}" 2>&1 || true)
    printf '%s\n' "$output" | sed '/^LLM_PROVIDER=/d'
    if printf '%s\n' "$output" | grep -qE '^(WARN|FAIL)'; then
        warn "A model server runs on this machine but the containers cannot reach it; see the hint above."
    fi
}

print_summary() {
    local web_port rabbit_port accounting_port rabbit_user demo_password
    web_port=$(env_value WEB_PORT 8080)
    rabbit_port=$(env_value RABBITMQ_MANAGEMENT_PORT 15672)
    accounting_port=$(env_value ACCOUNTING_PORT 8081)
    rabbit_user=$(env_value RABBITMQ_USER mailroom)
    demo_password=$(env_value DEMO_USER_PASSWORD)

    info ""
    docker compose ps --all --format 'table {{.Service}}\t{{.Status}}\t{{.Ports}}'
    info ""
    info "Digital Mailroom is running."
    info "  Panel:        http://127.0.0.1:${web_port}/"
    info "  API docs:     http://127.0.0.1:${web_port}/docs"
    info "  Health:       http://127.0.0.1:${web_port}/health"
    info "  RabbitMQ UI:  http://127.0.0.1:${rabbit_port}/  (user '${rabbit_user}', password: RABBITMQ_PASSWORD in .env)"
    info "  Accounting:   http://127.0.0.1:${accounting_port}/  (invoices received over the webhook)"
    info ""
    info "Demo logins (password for all: ${demo_password}; the sign-in screen arrives in a later stage):"
    docker compose exec -T api python -m digital_mailroom.tools.seed --list
    info ""
    info "Stop with 'docker compose down'; remove all data with scripts/reset.sh."
}

require_docker
ensure_env_file
suggest_llm_provider
start_stack
check_container_reach
print_summary
