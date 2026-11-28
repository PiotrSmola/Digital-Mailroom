# syntax=docker/dockerfile:1
#
# Accounting system mock: Laravel 13 on FrankenPHP (PHP 8.4), SQLite. No PHP on the host.
#
#   base      FrankenPHP, PHP settings, the unprivileged user
#   composer  base + Composer (builds only)
#   dev       all dependencies, code copied in; compose.test.yaml runs the checks in it and
#             compose.dev.yaml mounts the code over it
#   build     production dependencies and an optimised autoloader
#   runtime   what compose.yaml runs: code owned by root, only storage/ writable

ARG FRANKENPHP_IMAGE=dunglas/frankenphp:1.13.6-php8.4-trixie

FROM composer:2.11.3 AS composer-binary

# ---------------------------------------------------------------------------- base
FROM ${FRANKENPHP_IMAGE} AS base

# FrankenPHP serves plain HTTP on 8080 (no automatic HTTPS: Compose publishes it on
# 127.0.0.1 only). App settings (APP_ENV, DB_DATABASE, ...) are set per stage below or by
# Compose, never here: the tests in the dev image must not inherit them.
ENV SERVER_NAME=:8080 \
    SERVER_ROOT=/app/public

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app \
    && mkdir -p /app /var/lib/accounting-mock \
    && chown app:app /app /var/lib/accounting-mock \
    && chown -R app:app /data/caddy /config/caddy

COPY docker/php.ini "$PHP_INI_DIR/conf.d/zz-accounting-mock.ini"

WORKDIR /app
EXPOSE 8080
ENTRYPOINT ["sh", "/app/docker/entrypoint.sh"]
CMD ["frankenphp", "run", "--config", "/etc/frankenphp/Caddyfile", "--adapter", "caddyfile"]

# ------------------------------------------------------------------------ composer
FROM base AS composer

RUN apt-get update \
    && apt-get install --yes --no-install-recommends unzip \
    && rm -rf /var/lib/apt/lists/*
COPY --from=composer-binary /usr/bin/composer /usr/local/bin/composer
ENV COMPOSER_HOME=/tmp/composer

# ----------------------------------------------------------------------------- dev
FROM composer AS dev

RUN cp "$PHP_INI_DIR/php.ini-development" "$PHP_INI_DIR/php.ini"

USER app
COPY --chown=app:app composer.json composer.lock ./
RUN composer install --no-interaction --no-progress --prefer-dist --no-scripts --no-autoloader
COPY --chown=app:app . .
# The entrypoint compares this hash to reinstall when composer.lock changes (dev overlay).
RUN composer dump-autoload --no-interaction \
    && sha256sum composer.lock > vendor/.composer-lock.sha256

# --------------------------------------------------------------------------- build
FROM composer AS build

COPY composer.json composer.lock ./
RUN composer install --no-interaction --no-progress --prefer-dist --no-dev --no-scripts --no-autoloader
COPY . .
RUN composer dump-autoload --no-interaction --no-dev --classmap-authoritative \
    && rm -rf tests phpunit.xml

# ------------------------------------------------------------------------- runtime
FROM base AS runtime

# The SQLite file lives in its own volume (compose.yaml).
ENV APP_ENV=production \
    APP_DEBUG=false \
    LOG_CHANNEL=stderr \
    LOG_LEVEL=info \
    DB_CONNECTION=sqlite \
    DB_DATABASE=/var/lib/accounting-mock/accounting.sqlite

RUN cp "$PHP_INI_DIR/php.ini-production" "$PHP_INI_DIR/php.ini" \
    && printf 'opcache.validate_timestamps=0\n' > "$PHP_INI_DIR/conf.d/zz-production.ini"

COPY --from=build /app /app
RUN chown -R app:app /app/storage /app/bootstrap/cache

USER app
