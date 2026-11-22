#!/usr/bin/env bash
# Stop the stack and delete all its data (database, broker, documents, dev caches).
#
#   scripts/reset.sh        asks for confirmation
#   scripts/reset.sh -y     no question (also --yes)
#
# .env is kept; run scripts/setup.sh to start again with an empty database.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

assume_yes=0
for arg in "$@"; do
    case $arg in
        -y | --yes) assume_yes=1 ;;
        -h | --help)
            sed -n '2,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *) die "Unknown argument: $arg (use -y to skip the confirmation)" ;;
    esac
done

require_docker

project=$(project_name)
if [ "$assume_yes" -ne 1 ]; then
    printf "This stops '%s' and permanently deletes its volumes (database, broker, documents).\n" "$project"
    read -r -p "Type 'yes' to continue: " answer
    if [ "$answer" != "yes" ]; then
        info "Aborted; nothing was changed."
        exit 1
    fi
fi

# `down` still interpolates compose.yaml, so every `${VAR:?}` must have a value. For each
# required key that is missing or empty (no .env, a deleted line, `KEY=`), export a
# placeholder; `down` never uses these values for anything.
for key in $REQUIRED_SECRET_KEYS; do
    if [ -z "${!key-}" ] && [ -z "$(env_value "$key")" ]; then
        export "$key=unused-during-reset"
    fi
done

# Include the dev overlay and every profile, so their containers and volumes go too.
docker compose -f compose.yaml -f compose.dev.yaml --profile '*' down --volumes --remove-orphans
info "Reset complete. Run scripts/setup.sh to start again."
