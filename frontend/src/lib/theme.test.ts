import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

type ThemeModule = typeof import('./theme');

interface FakeMedia {
  matches: boolean;
  listeners: Set<() => void>;
}

const originalMatchMedia = window.matchMedia.bind(window);
let media: FakeMedia;

function installMatchMedia(prefersDark: boolean): void {
  media = { matches: prefersDark, listeners: new Set() };
  window.matchMedia = vi.fn((query: string) => ({
    get matches() {
      return media.matches;
    },
    media: query,
    onchange: null,
    addEventListener: (_type: string, listener: () => void) => {
      media.listeners.add(listener);
    },
    removeEventListener: (_type: string, listener: () => void) => {
      media.listeners.delete(listener);
    },
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn(() => false),
  })) as unknown as typeof window.matchMedia;
}

function setOsDark(dark: boolean): void {
  media.matches = dark;
  for (const listener of [...media.listeners]) listener();
}

/** Import a fresh copy of the theme module, because it keeps its preference in module state. */
async function freshTheme(): Promise<ThemeModule> {
  vi.resetModules();
  return import('./theme');
}

beforeEach(() => {
  window.localStorage.clear();
  delete document.documentElement.dataset.theme;
  document.documentElement.style.colorScheme = '';
  installMatchMedia(false);
});

afterEach(() => {
  window.matchMedia = originalMatchMedia;
  window.localStorage.clear();
});

describe('theme preference', () => {
  it('defaults to system and follows prefers-color-scheme: light', async () => {
    const theme = await freshTheme();
    theme.initTheme();

    expect(theme.getThemePreference()).toBe('system');
    expect(document.documentElement.dataset.theme).toBe('light');
    expect(document.documentElement.style.colorScheme).toBe('light');
  });

  it('defaults to system and follows prefers-color-scheme: dark', async () => {
    installMatchMedia(true);
    const theme = await freshTheme();
    theme.initTheme();

    expect(theme.getThemePreference()).toBe('system');
    expect(document.documentElement.dataset.theme).toBe('dark');
    expect(document.documentElement.style.colorScheme).toBe('dark');
  });

  it('reacts to an OS change while the preference is system', async () => {
    const theme = await freshTheme();
    theme.initTheme();

    setOsDark(true);
    expect(document.documentElement.dataset.theme).toBe('dark');
    setOsDark(false);
    expect(document.documentElement.dataset.theme).toBe('light');
  });

  it('ignores OS changes once the user picked an explicit theme', async () => {
    const theme = await freshTheme();
    theme.initTheme();
    theme.setThemePreference('light');

    setOsDark(true);

    expect(document.documentElement.dataset.theme).toBe('light');
  });

  it('stops listening to the OS after cleanup', async () => {
    const theme = await freshTheme();
    const cleanup = theme.initTheme();
    expect(media.listeners.size).toBe(1);

    cleanup();

    expect(media.listeners.size).toBe(0);
  });

  it.each(['light', 'dark'] as const)('persists an explicit %s choice and restores it', async (choice) => {
    const first = await freshTheme();
    first.initTheme();
    first.setThemePreference(choice);

    expect(window.localStorage.getItem('dm.theme')).toBe(choice);
    expect(document.documentElement.dataset.theme).toBe(choice);

    // A new page load: fresh module state, same storage, OS says the opposite.
    installMatchMedia(choice === 'light');
    delete document.documentElement.dataset.theme;
    const second = await freshTheme();
    second.initTheme();

    expect(second.getThemePreference()).toBe(choice);
    expect(document.documentElement.dataset.theme).toBe(choice);
  });

  it('switching back to system stores "system" and follows the OS again', async () => {
    const theme = await freshTheme();
    theme.initTheme();
    theme.setThemePreference('dark');
    installMatchMedia(false);

    theme.setThemePreference('system');

    expect(window.localStorage.getItem('dm.theme')).toBe('system');
    expect(document.documentElement.dataset.theme).toBe('light');
  });

  it('falls back to system when the stored value is garbage', async () => {
    window.localStorage.setItem('dm.theme', 'purple');
    const theme = await freshTheme();

    expect(theme.readThemePreference()).toBe('system');
  });

  it('does not crash when localStorage throws on read and write', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new DOMException('denied', 'SecurityError');
    });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('quota', 'QuotaExceededError');
    });

    const theme = await freshTheme();
    expect(() => theme.initTheme()).not.toThrow();
    expect(theme.getThemePreference()).toBe('system');

    expect(() => {
      theme.setThemePreference('dark');
    }).not.toThrow();
    expect(theme.getThemePreference()).toBe('dark');
    expect(document.documentElement.dataset.theme).toBe('dark');
  });

  it('works when matchMedia is missing', async () => {
    (window as { matchMedia?: unknown }).matchMedia = undefined;
    const theme = await freshTheme();

    expect(() => theme.initTheme()).not.toThrow();
    expect(document.documentElement.dataset.theme).toBe('light');
  });

  it('follows a change made in another tab through the storage event', async () => {
    const theme = await freshTheme();
    theme.initTheme();

    window.dispatchEvent(new StorageEvent('storage', { key: 'dm.theme', newValue: 'dark' }));

    expect(theme.getThemePreference()).toBe('dark');
    expect(document.documentElement.dataset.theme).toBe('dark');
  });
});

describe('cross-tab clear (storage event without a key)', () => {
  it('resets an explicit choice to system when another tab runs localStorage.clear()', async () => {
    const theme = await freshTheme();
    theme.initTheme();
    theme.setThemePreference('dark');
    expect(document.documentElement.dataset.theme).toBe('dark');

    window.localStorage.clear();
    window.dispatchEvent(new StorageEvent('storage', { key: null, newValue: null }));

    expect(theme.getThemePreference()).toBe('system');
    expect(document.documentElement.dataset.theme).toBe('light');
  });

  it('follows the OS again after the clear', async () => {
    const theme = await freshTheme();
    theme.initTheme();
    theme.setThemePreference('light');

    window.dispatchEvent(new StorageEvent('storage', { key: null, newValue: null }));
    setOsDark(true);

    expect(document.documentElement.dataset.theme).toBe('dark');
  });

  it('still ignores events for unrelated keys', async () => {
    const theme = await freshTheme();
    theme.initTheme();
    theme.setThemePreference('dark');

    window.dispatchEvent(new StorageEvent('storage', { key: 'other', newValue: null }));

    expect(theme.getThemePreference()).toBe('dark');
  });
});

describe('inline script in index.html', () => {
  const html = readFileSync(resolve(process.cwd(), 'index.html'), 'utf8');
  const script = /<script>([\s\S]*?)<\/script>/.exec(html)?.[1] ?? '';

  function runInlineScript(): void {
    // eslint-disable-next-line @typescript-eslint/no-implied-eval, @typescript-eslint/no-unsafe-call
    new Function(script)();
  }

  it('is present', () => {
    expect(script).toContain('dm.theme');
  });

  it('uses the same storage key and attribute as lib/theme.ts', async () => {
    const theme = await freshTheme();
    expect(script).toContain(`'${theme.THEME_STORAGE_KEY}'`);
    expect(script).toContain("setAttribute('data-theme'");
    expect(theme.THEME_STORAGE_KEY).toBe('dm.theme');

    // lib/theme.ts writes dataset.theme, which is the data-theme attribute.
    theme.applyTheme('dark');
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');
  });

  it('uses the same language key as lib/i18n.ts', async () => {
    const { LANGUAGE_STORAGE_KEY } = await import('./i18n');
    expect(script).toContain(`'${LANGUAGE_STORAGE_KEY}'`);
  });

  it('applies a stored dark theme and the same value lib/theme.ts would restore', async () => {
    window.localStorage.setItem('dm.theme', 'dark');

    runInlineScript();
    const fromScript = document.documentElement.getAttribute('data-theme');
    delete document.documentElement.dataset.theme;
    const theme = await freshTheme();
    theme.initTheme();

    expect(fromScript).toBe('dark');
    expect(document.documentElement.getAttribute('data-theme')).toBe(fromScript);
  });

  it('resolves system through matchMedia exactly like lib/theme.ts', async () => {
    for (const dark of [false, true]) {
      installMatchMedia(dark);
      window.localStorage.removeItem('dm.theme');
      delete document.documentElement.dataset.theme;
      runInlineScript();
      const fromScript = document.documentElement.getAttribute('data-theme');

      delete document.documentElement.dataset.theme;
      const theme = await freshTheme();
      theme.initTheme();

      expect(fromScript).toBe(dark ? 'dark' : 'light');
      expect(document.documentElement.getAttribute('data-theme')).toBe(fromScript);
    }
  });

  it('applies a stored language and ignores unknown ones', () => {
    window.localStorage.setItem('dm.language', 'en');
    runInlineScript();
    expect(document.documentElement.lang).toBe('en');

    window.localStorage.setItem('dm.language', 'de');
    runInlineScript();
    expect(document.documentElement.lang).toBe('en');
    document.documentElement.lang = 'pl';
  });

  it('does not crash when localStorage throws', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new DOMException('denied', 'SecurityError');
    });

    expect(runInlineScript).not.toThrow();
    expect(document.documentElement.getAttribute('data-theme')).toBe('light');
  });
});
