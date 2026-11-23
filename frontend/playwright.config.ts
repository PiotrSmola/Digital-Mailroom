// End-to-end tests in a browser (Playwright), run in the `e2e` container by scripts/e2e.
// The panel runs on the mock API (VITE_API_MOCKS=1) inside the same container, on
// localhost: service workers (Mock Service Worker) need a secure context, which a
// Compose service name would not be.
import { defineConfig, devices } from '@playwright/test';

const port = 4173;
/** Where results, traces and screenshots go (mounted from the host by scripts/e2e). */
const outputDir = process.env.E2E_OUTPUT_DIR ?? 'test-results';

export default defineConfig({
  testDir: './e2e',
  outputDir: `${outputDir}/artifacts`,
  fullyParallel: false,
  workers: 1,
  forbidOnly: true,
  retries: 0,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  reporter: [['list']],
  use: {
    baseURL: `http://localhost:${String(port)}`,
    trace: 'retain-on-failure',
    serviceWorkers: 'allow',
    locale: 'pl-PL',
    timezoneId: 'Europe/Warsaw',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: {
    command: `npx vite --host 127.0.0.1 --port ${String(port)} --strictPort`,
    url: `http://localhost:${String(port)}/`,
    env: { VITE_API_MOCKS: '1' },
    reuseExistingServer: false,
    timeout: 120_000,
    stdout: 'ignore',
    stderr: 'pipe',
  },
});
