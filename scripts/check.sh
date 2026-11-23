#!/usr/bin/env bash
# Run the whole quality gate in containers (compose.test.yaml):
#   backend:  ruff check, ruff format --check, mypy (src, tests, alembic), alembic upgrade + check, pytest
#   frontend: contract fixtures, codegen up to date, eslint, tsc (app, tests, node, e2e), vitest run,
#             production build without mocks
# The throwaway test stack is always removed afterwards (`down -v`), pass or fail.
# Exit code: 0 when everything passed, 1 otherwise.
set -uo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

require_docker

test_project="$(project_name)-test"
compose_test=(docker compose -p "$test_project" -f compose.test.yaml)

cleanup() {
    info ""
    info "Removing the test stack ($test_project)"
    "${compose_test[@]}" down --volumes --remove-orphans --timeout 5 >/dev/null 2>&1 || true
}
trap cleanup EXIT

failures=()

info "Building test images"
if ! "${compose_test[@]}" build; then
    fail "Building the test images failed"
    exit 1
fi

info ""
info "Backend checks"
if ! "${compose_test[@]}" run --rm tests; then
    failures+=("backend")
fi

info ""
info "Frontend checks"
if ! "${compose_test[@]}" run --rm web-tests; then
    failures+=("frontend")
fi

info ""
if [ "${#failures[@]}" -gt 0 ]; then
    fail "Quality gate FAILED: ${failures[*]}"
    exit 1
fi
info "Quality gate passed."
