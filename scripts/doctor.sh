#!/usr/bin/env bash
# Diagnose the local environment:
#   - Docker and Compose versions, daemon running
#   - configured host ports free (or used by this project)
#   - LM Studio / Ollama reachable from inside a container (host.docker.internal)
#   - GPU name and VRAM usage, when nvidia-smi is available
# Exit code: 0 when no problems were found (warnings are fine), 1 otherwise.
set -uo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

problems=0
warnings=0

ok() { printf 'OK    %s\n' "$*"; }
problem() {
    printf 'FAIL  %s\n' "$*"
    problems=$((problems + 1))
}
warning() {
    printf 'WARN  %s\n' "$*"
    warnings=$((warnings + 1))
}
hint() { printf '      hint: %s\n' "$*"; }
section() { printf '\n== %s\n' "$*"; }

section "Docker"
if ! command -v docker >/dev/null 2>&1; then
    problem "Docker is not installed"
    hint "install Docker Desktop: https://docs.docker.com/get-docker/"
    printf '\n1 problem found.\n'
    exit 1
fi
ok "$(docker --version)"
if docker compose version >/dev/null 2>&1; then
    ok "$(docker compose version)"
else
    problem "Docker Compose v2 ('docker compose') is not available"
    hint "update Docker Desktop"
fi
if docker info >/dev/null 2>&1; then
    ok "Docker daemon is running (server $(docker version --format '{{.Server.Version}}' 2>/dev/null))"
    daemon_up=1
else
    problem "Docker daemon is not running"
    hint "start Docker Desktop"
    daemon_up=0
fi

section "Configuration"
project=$(project_name)
ok "Compose project: $project"
if [ -f .env ]; then
    ok ".env exists"
    have_env=1
else
    problem ".env is missing"
    hint "run scripts/setup.sh"
    have_env=0
fi

section "Host ports"
port_in_use() {
    if command -v timeout >/dev/null 2>&1; then
        timeout 2 bash -c "exec 3<>/dev/tcp/127.0.0.1/$1" 2>/dev/null
    else
        bash -c "exec 3<>/dev/tcp/127.0.0.1/$1" 2>/dev/null
    fi
}
project_ports=""
if [ "$daemon_up" -eq 1 ]; then
    project_ports=$(docker ps --filter "label=com.docker.compose.project=$project" --format '{{.Ports}}' 2>/dev/null || true)
fi
for spec in WEB_PORT:8080 RABBITMQ_MANAGEMENT_PORT:15672; do
    key=${spec%%:*}
    port=$(env_value "$key" "${spec#*:}")
    if ! port_in_use "$port"; then
        ok "$key=$port is free"
    elif [[ $project_ports == *":$port->"* ]]; then
        ok "$key=$port is used by this project ($project)"
    else
        problem "$key=$port is used by another program"
        hint "stop that program or choose another $key in .env"
    fi
done

section "Language model (checked from inside a container)"
info "LLM_PROVIDER=$(env_value LLM_PROVIDER fake) in .env"
if [ "$have_env" -eq 1 ] && [ "$daemon_up" -eq 1 ]; then
    probe_output=$(docker compose --progress quiet run --rm --no-deps -T api \
        python -m digital_mailroom.tools.llm_probe)
    probe_status=$?
    if [ -z "$probe_output" ] && [ "$probe_status" -ne 0 ]; then
        problem "could not run the probe container (exit code $probe_status)"
        hint "run scripts/setup.sh first so the backend image exists"
    else
        printf '%s\n' "$probe_output" | sed '/^LLM_PROVIDER=/d'
        warnings=$((warnings + $(printf '%s\n' "$probe_output" | grep -c '^WARN' || true)))
        if [ "$probe_status" -ne 0 ]; then
            problems=$((problems + 1))
        fi
    fi
else
    warning "skipped (needs .env and a running Docker daemon)"
fi

section "GPU"
if command -v nvidia-smi >/dev/null 2>&1; then
    if gpu=$(nvidia-smi --query-gpu=name,memory.used,memory.total --format=csv,noheader 2>/dev/null); then
        while IFS=, read -r name used total; do
            ok "$name: VRAM in use$used of$total"
        done <<<"$gpu"
    else
        warning "nvidia-smi is installed but did not answer"
    fi
else
    info "nvidia-smi not found; GPU check skipped (not needed with LLM_PROVIDER=fake)"
fi

printf '\n%d problem(s), %d warning(s).\n' "$problems" "$warnings"
[ "$problems" -eq 0 ]
