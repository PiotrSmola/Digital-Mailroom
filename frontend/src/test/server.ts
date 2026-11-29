// The mock API for Vitest: the same handlers as the dev server, over a MockDb whose
// pipeline steps wait for `mockDb.runPendingSteps()` / `mockDb.settle()` (no timers).
// setup.ts starts it before the tests and resets both after each test.
import { setupServer } from 'msw/node';

import { MockDb } from '../mocks/db';
import { createHandlers } from '../mocks/handlers';

export const mockDb = new MockDb({ stepDelay: 'manual' });

export const server = setupServer(...createHandlers(mockDb));
