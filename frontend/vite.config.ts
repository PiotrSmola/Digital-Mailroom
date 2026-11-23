/// <reference types="vitest/config" />
import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import { defineConfig, searchForWorkspaceRoot, type ProxyOptions } from 'vite';

// In Docker the dev server proxies to the `api` service; outside Docker to localhost.
const apiTarget = process.env.VITE_API_PROXY_TARGET ?? 'http://localhost:8000';

// In Docker, node_modules lives outside the project root (see the Dockerfile), at the
// path in VITE_DEPS_DIR. Outside Docker it is the usual ./node_modules.
const depsDir = process.env.VITE_DEPS_DIR;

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

export default defineConfig({
  plugins: [react(), tailwindcss()],
  // Keep Vite's cache next to the dependencies, outside the bind-mounted source.
  cacheDir: depsDir ? `${depsDir}/.vite` : 'node_modules/.vite',
  server: {
    // Bind mounts from a Windows host do not deliver file-change events: poll instead.
    watch: { usePolling: process.env.VITE_USE_POLLING === 'true', interval: 300 },
    // No fixed HMR client port: the browser connects to the port the page came from,
    // which works both via the published host port and inside the Compose network.
    // `web` is the service name inside the Compose network (e.g. Playwright in a
    // container); localhost and IP addresses are always allowed.
    allowedHosts: ['web'],
    fs: {
      // The default allow list plus the dependency directory outside the root.
      allow: [searchForWorkspaceRoot(process.cwd()), ...(depsDir ? [depsDir] : [])],
    },
    proxy,
  },
  test: {
    // Vitest's module cache does not follow `cacheDir`; keep it out of the source too.
    ...(depsDir ? { fsModuleCachePath: `${depsDir}/.vitest-cache` } : {}),
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    restoreMocks: true,
    unstubGlobals: true,
  },
});
