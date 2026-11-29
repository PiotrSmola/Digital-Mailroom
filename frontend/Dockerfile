# syntax=docker/dockerfile:1
#
# Targets:
#   runtime  nginx (unprivileged) serving the built panel and proxying the API (default)
#   dev      Vite dev server; used by compose.dev.yaml, compose.mock.yaml, compose.test.yaml
#   e2e      Playwright with its browsers; runs the end-to-end tests against the panel on
#            mocks, started inside the same container (compose.test.yaml, profile e2e)
#
# Layout inside the image:
#   /workspace/node_modules   dependencies (a named volume in dev mode)
#   /workspace/app            the source (bind-mounted from the host in dev mode)
# Node resolves packages by walking up from /workspace/app, so the dependencies never sit
# inside the bind mount and nothing is written into the host's source tree.

ARG NODE_IMAGE=node:26.13-alpine
ARG NGINX_IMAGE=nginxinc/nginx-unprivileged:1.30-alpine
# Must match the exact @playwright/test version in package.json (tooling.test.ts checks).
ARG PLAYWRIGHT_IMAGE=mcr.microsoft.com/playwright:v1.65.1-noble

# ---------------------------------------------------------------------------- deps
FROM ${NODE_IMAGE} AS deps
ENV NPM_CONFIG_UPDATE_NOTIFIER=false \
    NPM_CONFIG_FUND=false \
    NPM_CONFIG_AUDIT=false
RUN mkdir -p /workspace/app /workspace/node_modules && chown -R node:node /workspace
USER node
WORKDIR /workspace
COPY --chown=node:node package.json package-lock.json ./
RUN --mount=type=cache,target=/home/node/.npm,uid=1000,gid=1000 \
    npm ci \
    && sha256sum package-lock.json | cut -d' ' -f1 > node_modules/.package-lock.sha256

# ----------------------------------------------------------------------------- dev
FROM deps AS dev
# Tells vite.config.ts where the dependencies (and Vite's cache) live.
ENV VITE_DEPS_DIR=/workspace/node_modules
COPY --chmod=0755 docker/dev-entrypoint.sh /usr/local/bin/dev-entrypoint
WORKDIR /workspace/app
COPY --chown=node:node . .
EXPOSE 8080
ENTRYPOINT ["dev-entrypoint"]
CMD ["npm", "run", "dev", "--", "--host", "0.0.0.0", "--port", "8080", "--strictPort"]

# ----------------------------------------------------------------------------- e2e
# The browsers and their system libraries come from the image; the npm packages (the
# same lockfile as everywhere) are installed for its own user. Source is copied in, the
# API contract is mounted at /workspace/docs/api (the mocks read the fixtures).
FROM ${PLAYWRIGHT_IMAGE} AS e2e
# Real UI fonts for the screenshots (see docker/e2e-fonts.conf).
USER root
RUN apt-get update     && apt-get install -y --no-install-recommends fonts-noto-core     && rm -rf /var/lib/apt/lists/*
COPY docker/e2e-fonts.conf /etc/fonts/local.conf
RUN fc-cache -f
ENV NPM_CONFIG_UPDATE_NOTIFIER=false     NPM_CONFIG_FUND=false     NPM_CONFIG_AUDIT=false     VITE_DEPS_DIR=/workspace/node_modules     CI=1
RUN mkdir -p /workspace/app /workspace/node_modules /workspace/out     && chown -R pwuser:pwuser /workspace
USER pwuser
WORKDIR /workspace
COPY --chown=pwuser:pwuser package.json package-lock.json ./
RUN --mount=type=cache,target=/home/pwuser/.npm,uid=1001,gid=1001     npm ci
WORKDIR /workspace/app
COPY --chown=pwuser:pwuser . .
CMD ["npx", "playwright", "test"]

# --------------------------------------------------------------------------- build
# Only what the bundle is made of, so editing nginx.conf, tests tooling or the Docker
# scripts does not invalidate the build layer.
FROM deps AS build
ENV VITE_DEPS_DIR=/workspace/node_modules
WORKDIR /workspace/app
COPY --chown=node:node package.json package-lock.json index.html vite.config.ts tsconfig*.json ./
COPY --chown=node:node public ./public
COPY --chown=node:node src ./src
RUN npm run build

# ------------------------------------------------------------------------- runtime
FROM ${NGINX_IMAGE} AS runtime
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /workspace/app/dist /usr/share/nginx/html
EXPOSE 8080
