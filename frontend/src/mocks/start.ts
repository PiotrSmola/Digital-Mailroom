// Starts the mock API in the browser (dev server with VITE_API_MOCKS=1). vite.config.ts
// maps `@mocks/start` to this module only then; otherwise to start.disabled.ts.
import { setupWorker } from 'msw/browser';

import { MockDb } from './db';
import { ACCOUNTING_REVIEWER, ADMIN, MOCK_PASSWORD } from './fixtures';
import { createHandlers } from './handlers';

// `boolean`, not `true`: code checking it must also make sense with start.disabled.ts.
export const mocksActive = true as boolean;

/** Shown on the sign-in screen: the demo accounts of the mock. */
export const mockAccountHint: { admin: string; reviewer: string; password: string } | null = {
  admin: ADMIN.email,
  reviewer: ACCOUNTING_REVIEWER.email,
  password: MOCK_PASSWORD,
};

export async function startMocks(): Promise<void> {
  const db = new MockDb({ stepDelay: 2500, latency: 250, persistSession: true });
  const worker = setupWorker(...createHandlers(db));
  // For poking at the mock from the console: __dmMock.reset(), __dmMock.all(), ...
  (window as unknown as { __dmMock: MockDb }).__dmMock = db;
  await worker.start({
    quiet: true,
    // Vite's own requests (modules, HMR, assets) are not the API's business.
    onUnhandledFrame: 'bypass',
  });
}
