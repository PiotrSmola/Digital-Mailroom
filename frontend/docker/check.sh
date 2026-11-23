#!/bin/sh
# Frontend quality gate, run by the `web-tests` service in compose.test.yaml.
# Every step runs even if an earlier one failed; the exit code is non-zero if any failed.
# The API contract is mounted at ../docs/api (/workspace/docs/api).
set -u

failed=""

step() {
    name=$1
    shift
    echo ""
    echo "==> frontend: $name"
    if "$@"; then
        echo "--> frontend: $name passed"
    else
        echo "--> frontend: $name FAILED"
        failed="$failed
  - $name"
    fi
}

# A production build must not contain the mock API (MSW, its worker or the fixtures).
production_build() {
    out=$(mktemp -d)
    VITE_API_MOCKS= npx vite build --logLevel warn --outDir "$out" --emptyOutDir || return 1
    if grep -rlE "mockServiceWorker|setupWorker|msw/browser|wektra\.example" "$out"; then
        echo "the production bundle contains mock code or fixture data (files above)"
        rm -rf "$out"
        return 1
    fi
    rm -rf "$out"
}

step "API contract fixtures (docs/api/fixtures/check.mjs)" npm run --silent contract:check
step "graphql-codegen output up to date" npm run --silent codegen:check
step "eslint" npm run --silent lint
step "tsc (app: browser code, no Node types)" npm run --silent typecheck:app
step "tsc (tests)" npm run --silent typecheck:test
step "tsc (node: vite.config.ts)" npm run --silent typecheck:node
step "tsc (e2e: Playwright tests)" npm run --silent typecheck:e2e
step "vitest run" npm run --silent test
step "production build without mocks" production_build

echo ""
if [ -n "$failed" ]; then
    echo "frontend: FAILED steps:$failed"
    exit 1
fi
echo "frontend: all checks passed"
