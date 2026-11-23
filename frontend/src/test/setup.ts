import '@testing-library/jest-dom/vitest';

import { cleanup } from '@testing-library/react';
import { afterEach, vi } from 'vitest';

import i18n from '../lib/i18n';
import { resetThemeStore } from '../lib/theme';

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

// jsdom does not implement scrolling; ScrollRestoration calls window.scrollTo.
Object.defineProperty(window, 'scrollTo', { writable: true, value: vi.fn() });

// Tests share module-level state (i18n instance, theme store, storage): start each test
// from the defaults. i18n.changeLanguage (not the app's changeLanguage) does not persist.
afterEach(async () => {
  cleanup();
  window.localStorage.clear();
  window.sessionStorage.clear();
  document.title = '';
  document.documentElement.removeAttribute('data-theme');
  document.documentElement.style.colorScheme = '';
  await i18n.changeLanguage('pl');
  resetThemeStore();
});
