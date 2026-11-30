// Mock tests run local Vite so their service worker has a secure context. The
// optional real-stack smoke test talks to the production build through nginx.
import { defineConfig, devices } from '@playwright/test';

const port = 4173;
const realBaseURL = process.env.E2E_BASE_URL;
/** Where results, traces and screenshots go (mounted from the host by scripts/e2e). */
const outputDir = process.env.E2E_OUTPUT_DIR ?? 'test-results';

export default defineConfig({
  testDir: './e2e',
  ...(realBaseURL ? { testMatch: '**/real.spec.ts' } : { testIgnore: '**/real.spec.ts' }),
  outputDir: `${outputDir}/artifacts`,
  fullyParallel: false,
  workers: 1,
  forbidOnly: true,
  retries: 0,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  reporter: [['list']],
  use: {
    baseURL: realBaseURL ?? `http://localhost:${String(port)}`,
    trace: 'retain-on-failure',
    serviceWorkers: realBaseURL ? 'block' : 'allow',
    locale: 'pl-PL',
    timezoneId: 'Europe/Warsaw',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  ...(realBaseURL ? {} : {
    webServer: {
      command: `npx vite --host 127.0.0.1 --port ${String(port)} --strictPort`,
      url: `http://localhost:${String(port)}/`,
      env: { VITE_API_MOCKS: '1' },
      reuseExistingServer: false,
      timeout: 120_000,
      stdout: 'ignore',
      stderr: 'pipe',
    },
  }),
});
