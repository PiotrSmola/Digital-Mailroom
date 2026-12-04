#!/usr/bin/env bash
# Run the whole quality gate in containers (compose.test.yaml):
#   backend:  ruff check, ruff format --check, mypy (src, tests, alembic), alembic upgrade + check, pytest
#   frontend: contract fixtures, codegen up to date, eslint, tsc (app, tests, node, e2e), vitest run,
#             production build without mocks
#   accounting mock: composer validate, pint --test, phpunit
#   with --all also: the end-to-end suite on the mock API (scripts/e2e.sh)
# The throwaway test stack is always removed afterwards (`down -v`), pass or fail.
# Exit code: 0 when everything passed, 1 otherwise.
#
#   scripts/check.sh          fast: skips backend tests marked `slow` (heavy rendering, seed loops), no e2e
#   scripts/check.sh --all    everything, e2e included; required before merging a stage
set -uo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

backend_args=()
run_e2e=0
case "${1-}" in
    "") ;;
    --all)
        backend_args=(--all)
        run_e2e=1
        ;;
    -h | --help)
        info "usage: scripts/check.sh [--all]"
        exit 0
        ;;
    *) die "unknown option '$1' (usage: scripts/check.sh [--all])" ;;
esac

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
if ! "${compose_test[@]}" run --rm tests sh docker/check.sh ${backend_args[@]+"${backend_args[@]}"}; then
    failures+=("backend")
fi

info ""
info "Frontend checks"
if ! "${compose_test[@]}" run --rm web-tests; then
    failures+=("frontend")
fi

info ""
info "Accounting mock checks"
if ! "${compose_test[@]}" run --rm php-tests; then
    failures+=("accounting-mock")
fi

if [ "$run_e2e" = 1 ]; then
    # A red e2e suite must not hide behind a green gate (own project, removed afterwards).
    info ""
    info "End-to-end tests (mock API)"
    if ! bash "$REPO_ROOT/scripts/e2e.sh"; then
        failures+=("e2e")
    fi
fi

info ""
if [ "${#failures[@]}" -gt 0 ]; then
    fail "Quality gate FAILED: ${failures[*]}"
    exit 1
fi
info "Quality gate passed."
