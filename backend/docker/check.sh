#!/bin/sh
# Backend quality gate, run by the `tests` service in compose.test.yaml.
# Every step runs even if an earlier one failed; the exit code is non-zero if any failed.
#
#   sh docker/check.sh          fast run: pytest skips tests marked `slow`
#   sh docker/check.sh --all    everything (the gate before merging a stage)
set -u

run_all=false
case "${1-}" in
    "") ;;
    --all) run_all=true ;;
    *)
        echo "usage: sh docker/check.sh [--all]" >&2
        exit 2
        ;;
esac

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
if [ "$run_all" = true ]; then
    step "pytest (all tests, slow included)" pytest
else
    step "pytest (fast: not slow; --all runs everything)" pytest -m "not slow"
fi

echo ""
if [ -n "$failed" ]; then
    echo "backend: FAILED steps:$failed"
    exit 1
fi
echo "backend: all checks passed"
