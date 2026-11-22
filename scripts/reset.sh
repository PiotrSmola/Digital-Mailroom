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

# `down` needs the variables that compose.yaml requires; without a .env (already deleted)
# use placeholders, they are not used for anything when removing containers.
if [ ! -f .env ]; then
    for key in POSTGRES_PASSWORD RABBITMQ_PASSWORD JWT_SECRET WEBHOOK_HMAC_SECRET DEMO_USER_PASSWORD; do
        export "$key=unused-during-reset"
    done
fi

# Include the dev overlay and every profile, so their containers and volumes go too.
docker compose -f compose.yaml -f compose.dev.yaml --profile '*' down --volumes --remove-orphans
info "Reset complete. Run scripts/setup.sh to start again."
