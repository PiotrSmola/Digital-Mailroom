/// <reference types="vitest/config" />
import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import { defineConfig, type ProxyOptions } from 'vite';

// In Docker the dev server proxies to the `api` service; outside Docker to localhost.
const apiTarget = process.env.VITE_API_PROXY_TARGET ?? 'http://localhost:8000';

// Same paths nginx forwards in production (see nginx.conf). Keys starting with `^` are
// regular expressions; they are anchored so that e.g. `/healthz` stays with Vite.
const proxiedPaths = [
  '^/api(?:[/?]|$)',
  '^/health(?:[?]|$)',
  '^/docs(?:[/?]|$)',
  '^/openapi\\.json(?:[?]|$)',
  '^/graphql(?:[/?]|$)',
];

const proxy: Record<string, ProxyOptions> = Object.fromEntries(
  proxiedPaths.map((path) => [path, { target: apiTarget }]),
);
proxy['^/ws(?:[/?]|$)'] = { target: apiTarget, ws: true };

const hmrClientPort = Number(process.env.VITE_HMR_CLIENT_PORT) || undefined;

export default defineConfig({
  plugins: [react(), tailwindcss()],
  // Docker keeps node_modules outside the bind-mounted source; keep Vite's cache there too.
  cacheDir: process.env.VITE_CACHE_DIR ?? 'node_modules/.vite',
  server: {
    // Bind mounts from a Windows host do not deliver file-change events: poll instead.
    watch: { usePolling: process.env.VITE_USE_POLLING === 'true', interval: 300 },
    hmr: hmrClientPort ? { clientPort: hmrClientPort } : undefined,
    proxy,
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    restoreMocks: true,
    unstubGlobals: true,
  },
});
