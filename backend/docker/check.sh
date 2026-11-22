#!/bin/sh
# Backend quality gate, run by the `tests` service in compose.test.yaml.
# Every step runs even if an earlier one failed; the exit code is non-zero if any failed.
set -u

failed=""

step() {
    name=$1
    shift
    echo ""
    echo "==> backend: $name"
    if "$@"; then
        echo "--> backend: $name passed"
    else
        echo "--> backend: $name FAILED"
        failed="$failed
  - $name"
    fi
}

step "ruff check" ruff check .
step "ruff format --check" ruff format --check .
step "mypy (src, tests, alembic)" mypy
step "alembic upgrade head" alembic upgrade head
step "alembic check (models match migrations)" alembic check
step "pytest" pytest

echo ""
if [ -n "$failed" ]; then
    echo "backend: FAILED steps:$failed"
    exit 1
fi
echo "backend: all checks passed"
