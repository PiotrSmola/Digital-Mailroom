#!/bin/sh
# Frontend quality gate, run by the `web-tests` service in compose.test.yaml.
# Every step runs even if an earlier one failed; the exit code is non-zero if any failed.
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

step "eslint" npm run --silent lint
step "tsc (app: browser code, no Node types)" npm run --silent typecheck:app
step "tsc (tests)" npm run --silent typecheck:test
step "tsc (node: vite.config.ts)" npm run --silent typecheck:node
step "vitest run" npm run --silent test

echo ""
if [ -n "$failed" ]; then
    echo "frontend: FAILED steps:$failed"
    exit 1
fi
echo "frontend: all checks passed"
