// The mock bootstrap when VITE_API_MOCKS is not 1 (production builds and the normal dev
// server): nothing to start. Same exports as start.ts (checked by mocks.test.ts).
export const mocksActive = false;

export const mockAccountHint: { admin: string; reviewer: string; password: string } | null = null;

export function startMocks(): Promise<void> {
  // The real API answers.
  return Promise.resolve();
}
