#!/usr/bin/env bash
# End-to-end tests in containers (compose.test.yaml, profile `e2e`): Playwright with the
# pinned browsers against the panel on the mock API. The stack is removed afterwards.
#
#   scripts/e2e.sh                   run the tests
#   scripts/e2e.sh --screenshots     also save review screenshots (login, shell, UI kit at
#                                    375 and 1280 px, light and dark) to
#                                    frontend/test-results/screenshots/
#   scripts/e2e.sh -- <args>         extra arguments for `playwright test` (e.g. a file)
#
# Exit code: 0 when every test passed, 1 otherwise.
set -uo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

require_docker

screenshots=0
playwright_args=()
while [ "$#" -gt 0 ]; do
    case "$1" in
        --screenshots) screenshots=1 ;;
        --) shift; playwright_args=("$@"); break ;;
        *) die "Unknown option: $1 (use --screenshots, or -- <playwright arguments>)" ;;
    esac
    shift
done

e2e_project="$(project_name)-e2e"
compose_e2e=(docker compose -p "$e2e_project" -f compose.test.yaml --profile e2e)

cleanup() {
    "${compose_e2e[@]}" down --volumes --remove-orphans --timeout 5 >/dev/null 2>&1 || true
}
trap cleanup EXIT

mkdir -p frontend/test-results

info "Building the e2e image ($e2e_project)"
if ! "${compose_e2e[@]}" build e2e; then
    fail "Building the e2e image failed"
    exit 1
fi

info ""
info "End-to-end tests"
if ! E2E_SCREENSHOTS="$screenshots" "${compose_e2e[@]}" run --rm e2e npx playwright test "${playwright_args[@]}"; then
    fail "End-to-end tests FAILED (traces in frontend/test-results/artifacts)"
    exit 1
fi
if [ "$screenshots" = 1 ]; then
    info "Screenshots: frontend/test-results/screenshots/"
fi
info "End-to-end tests passed."
