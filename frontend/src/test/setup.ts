import '@testing-library/jest-dom/vitest';

import { Blob as NodeBlob, File as NodeFile } from 'node:buffer';

import { cleanup, configure } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, vi } from 'vitest';

import { clearRemovedDocuments } from '../api/liveUpdates';
import { clearToasts } from '../components/ui/toast-store';
import i18n from '../lib/i18n';
import { resetThemeStore } from '../lib/theme';
import { mockDb, server } from './server';

// findBy*/waitFor wait up to 3 s (default 1 s): flows that sign in and navigate through the
// mock API take longer in a busy gate container than on a quiet machine.
configure({ asyncUtilTimeout: 3000 });

// jsdom has no matchMedia; the theme code needs it to read the OS colour scheme.
if (typeof window.matchMedia !== 'function') {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: vi.fn((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(() => false),
    })),
  });
}

// jsdom has no pointer capture and no scrollIntoView; Radix (toast swipe, select, menus)
// calls them on pointer and keyboard events and would throw an uncaught TypeError after a
// click, failing the run at random. One shim here, so no test file needs its own.
const domShims: Record<string, () => boolean | undefined> = {
  hasPointerCapture: () => false,
  setPointerCapture: () => undefined,
  releasePointerCapture: () => undefined,
  scrollIntoView: () => undefined,
};
for (const [name, value] of Object.entries(domShims)) {
  if (!(name in Element.prototype)) {
    Object.defineProperty(Element.prototype, name, { value, writable: true, configurable: true });
  }
}

// jsdom replaces FormData, File and Blob with its own classes, which Node's fetch cannot
// send (multipart uploads to the mock API would fail). Use Node's, as a browser would use
// its own: FormData from a Response, File and Blob from node:buffer.
const NodeFormData = (await new Response(new URLSearchParams()).formData()).constructor;
for (const [name, value] of Object.entries({ FormData: NodeFormData, File: NodeFile, Blob: NodeBlob })) {
  Object.defineProperty(globalThis, name, { value, writable: true, configurable: true });
}

// jsdom does not implement scrolling; ScrollRestoration calls window.scrollTo.
Object.defineProperty(window, 'scrollTo', { writable: true, value: vi.fn() });

// The mock API answers every /api, /graphql and /ws request; anything else is a bug.
beforeAll(() => {
  server.listen({ onUnhandledFrame: 'error' });
});

afterAll(() => {
  server.close();
});

// Tests share module-level state (i18n instance, theme store, storage, mock data): start
// each test from the defaults. i18n.changeLanguage (not the app's changeLanguage) does
// not persist.
afterEach(async () => {
  cleanup();
  server.resetHandlers();
  mockDb.reset();
  clearToasts();
  clearRemovedDocuments();
  window.localStorage.clear();
  window.sessionStorage.clear();
  document.title = '';
  document.documentElement.removeAttribute('data-theme');
  document.documentElement.style.colorScheme = '';
  await i18n.changeLanguage('pl');
  resetThemeStore();
});
