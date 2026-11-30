/// <reference types="vitest/config" />
import { resolve } from 'node:path';

import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import { msw } from 'msw/vite';
import { defineConfig, searchForWorkspaceRoot, type Plugin, type ProxyOptions } from 'vite';

// In Docker the dev server proxies to the `api` service; outside Docker to localhost.
const apiTarget = process.env.VITE_API_PROXY_TARGET ?? 'http://localhost:8000';

// In Docker, node_modules lives outside the project root (see the Dockerfile), at the
// path in VITE_DEPS_DIR. Outside Docker it is the usual ./node_modules.
const depsDir = process.env.VITE_DEPS_DIR;

// The API contract (schema, fixtures) one level up: docs/api in the repository, mounted at
// /workspace/docs/api in the containers. Only the mocks and the tests read it.
const contractDir = resolve(import.meta.dirname, '../docs/api');

// VITE_API_MOCKS=1: the dev server answers /api, /graphql and /ws with Mock Service Worker
// handlers backed by the contract fixtures (src/mocks), so the panel runs without a
// backend. Never in a production build (see `refuseMocksInBuild`).
const mocksEnabled = process.env.VITE_API_MOCKS === '1';

// Same paths nginx forwards in production (see nginx.conf). Keys starting with `^` are
// regular expressions; they are anchored so that e.g. `/healthz` stays with Vite.
const proxiedPaths = [
  '^/api(?:[/?]|$)',
  '^/health(?:[?]|$)',
  '^/docs(?:[/?]|$)',
  '^/openapi\\.json(?:[?]|$)',
  '^/graphql(?:[/?]|$)',
];

// The dev server is the edge in dev mode, like nginx in production: replace any
// client-supplied X-Forwarded-For with the real peer address before it reaches the API.
const overwriteForwardedFor: ProxyOptions['configure'] = (proxy) => {
  proxy.on('proxyReq', (proxyReq, req) => {
    proxyReq.setHeader('x-forwarded-for', req.socket.remoteAddress ?? '');
  });
};

const proxy: Record<string, ProxyOptions> = Object.fromEntries(
  proxiedPaths.map((path) => [path, { target: apiTarget, configure: overwriteForwardedFor }]),
);
proxy['^/ws(?:[/?]|$)'] = { target: apiTarget, ws: true, configure: overwriteForwardedFor };

/** A production bundle must never contain the mocks: refuse to build with them enabled. */
const refuseMocksInBuild: Plugin = {
  name: 'dm:refuse-mocks-in-build',
  apply: 'build',
  configResolved() {
    if (mocksEnabled) {
      throw new Error('VITE_API_MOCKS=1 is for the dev server and tests only; unset it to build.');
    }
  },
};

export default defineConfig({
  plugins: [
    react(),
    tailwindcss(),
    refuseMocksInBuild,
    // Serves /mockServiceWorker.js from the msw package in dev mode; nothing is copied into
    // public/, so a production build cannot ship it.
    ...(mocksEnabled ? [{ ...msw({ mode: 'worker-only' }), apply: 'serve' as const }] : []),
  ],
  resolve: {
    alias: [
      { find: /^@contract\//, replacement: `${contractDir}/` },
      // The mock bootstrap is chosen here, not by a runtime `if`: with mocks off the app
      // imports a no-op module, so neither MSW nor the fixtures are ever resolved.
      {
        find: /^@mocks\/start$/,
        replacement: resolve(
          import.meta.dirname,
          mocksEnabled ? 'src/mocks/start.ts' : 'src/mocks/start.disabled.ts',
        ),
      },
    ],
  },
  // Keep Vite's cache next to the dependencies, outside the bind-mounted source.
  cacheDir: depsDir ? `${depsDir}/.vite` : 'node_modules/.vite',
  server: {
    // Bind mounts from a Windows host do not deliver file-change events: poll instead.
    watch: { usePolling: process.env.VITE_USE_POLLING === 'true', interval: 300 },
    // No fixed HMR client port: the browser connects to the port the page came from,
    // which works both via the published host port and inside the Compose network.
    // `web` and `web-mock` are service names inside the Compose networks (e.g. Playwright
    // in a container); localhost and IP addresses are always allowed.
    allowedHosts: ['web', 'web-mock'],
    fs: {
      // The default allow list, the dependency directory outside the root and the contract.
      allow: [searchForWorkspaceRoot(process.cwd()), contractDir, ...(depsDir ? [depsDir] : [])],
    },
    proxy,
  },
  test: {
    // Vitest's module cache does not follow `cacheDir`; keep it out of the source too.
    ...(depsDir ? { fsModuleCachePath: `${depsDir}/.vitest-cache` } : {}),
    include: ['src/**/*.test.{ts,tsx}'],
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    restoreMocks: true,
    unstubGlobals: true,
  },
});
