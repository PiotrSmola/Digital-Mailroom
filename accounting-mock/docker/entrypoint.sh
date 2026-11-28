#!/bin/sh
# Prepares the app before the web server starts; any other command (tests, artisan) runs
# as is.
#   - refuses to start without a webhook secret (Compose passes WEBHOOK_HMAC_SECRET),
#   - dev image: installs Composer packages into the vendor volume when composer.lock
#     changed since they were installed,
#   - creates the SQLite file, caches config/routes/views in production, migrates.
set -eu

if [ "${1-}" = "frankenphp" ]; then
    secret=${WEBHOOK_SECRET-}
    if [ "${#secret}" -lt 32 ]; then
        echo "WEBHOOK_SECRET is not set or shorter than 32 characters; run scripts/setup to create .env." >&2
        exit 1
    fi

    if command -v composer >/dev/null 2>&1 \
        && ! sha256sum --check --status vendor/.composer-lock.sha256 2>/dev/null; then
        echo "composer.lock changed: installing packages"
        composer install --no-interaction --no-progress --prefer-dist
        sha256sum composer.lock > vendor/.composer-lock.sha256
    fi

    database=${DB_DATABASE:-/var/lib/accounting-mock/accounting.sqlite}
    [ -f "$database" ] || touch "$database"

    if [ "${APP_ENV:-production}" = "production" ]; then
        php artisan optimize --no-interaction
    else
        php artisan optimize:clear --no-interaction
    fi
    php artisan migrate --force --no-interaction
fi

exec "$@"
