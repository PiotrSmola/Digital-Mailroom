import { screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { findPageHeading, renderApp } from '../test/render';
import i18n, { changeLanguage, DEFAULT_LANGUAGE, LANGUAGES, NAMESPACES, resources } from './i18n';

function flattenKeys(value: unknown, prefix = ''): string[] {
  if (typeof value !== 'object' || value === null) return [prefix];
  return Object.entries(value).flatMap(([key, child]) =>
    flattenKeys(child, prefix ? `${prefix}.${key}` : key),
  );
}

function leaves(value: unknown, prefix = ''): [string, unknown][] {
  if (typeof value !== 'object' || value === null) return [[prefix, value]];
  return Object.entries(value).flatMap(([key, child]) =>
    leaves(child, prefix ? `${prefix}.${key}` : key),
  );
}

afterEach(async () => {
  await changeLanguage('pl');
  window.localStorage.clear();
});

describe('locale files', () => {
  it.each(NAMESPACES)('%s: identical key sets in both languages, recursively', (namespace) => {
    expect(flattenKeys(resources.en[namespace]).sort()).toEqual(flattenKeys(resources.pl[namespace]).sort());
  });

  it.each(NAMESPACES)('%s: only non-empty strings', (namespace) => {
    for (const [key, value] of [...leaves(resources.pl[namespace]), ...leaves(resources.en[namespace])]) {
      expect(typeof value, key).toBe('string');
      expect((value as string).trim().length, key).toBeGreaterThan(0);
    }
  });

  it('actually differ between languages for user-facing text', () => {
    expect(resources.en.inbox.title).not.toBe(resources.pl.inbox.title);
    expect(resources.en.common.app.skipToContent).not.toBe(resources.pl.common.app.skipToContent);
  });

  it('register every namespace with i18next', () => {
    for (const namespace of NAMESPACES) expect(i18n.hasResourceBundle('pl', namespace)).toBe(true);
  });
});

describe('language handling', () => {
  it('supports exactly pl and en, with Polish as the default', () => {
    expect([...LANGUAGES]).toEqual(['pl', 'en']);
    expect(DEFAULT_LANGUAGE).toBe('pl');
    expect(i18n.resolvedLanguage).toBe('pl');
  });

  it('switching to English updates <html lang> and persists the choice', async () => {
    await changeLanguage('en');

    expect(document.documentElement.lang).toBe('en');
    expect(window.localStorage.getItem('dm.language')).toBe('en');
    expect(i18n.t('inbox:title')).toBe('Inbox');
  });

  it('switching back to Polish updates <html lang> and storage', async () => {
    await changeLanguage('en');
    await changeLanguage('pl');

    expect(document.documentElement.lang).toBe('pl');
    expect(window.localStorage.getItem('dm.language')).toBe('pl');
    expect(i18n.t('inbox:title')).toBe('Skrzynka');
  });

  it('does not persist the language unless the user picks one', async () => {
    await i18n.changeLanguage('pl'); // what initialisation and test resets do

    expect(window.localStorage.getItem('dm.language')).toBeNull();
  });

  it('follows a language switch made in another tab', async () => {
    window.dispatchEvent(new StorageEvent('storage', { key: 'dm.language', newValue: 'en' }));
    await vi.waitFor(() => {
      expect(i18n.resolvedLanguage).toBe('en');
    });

    expect(document.documentElement.lang).toBe('en');
    // The other tab already stored it; this tab only follows.
    expect(window.localStorage.getItem('dm.language')).toBeNull();
  });

  it('reports an unknown key as missing', () => {
    expect(i18n.exists('does.not.exist')).toBe(false);
    expect(i18n.exists('inbox:title')).toBe(true);
  });
});

describe('document title', () => {
  it('is "<view> · Digital Mailroom" in Polish and follows the language switch', async () => {
    renderApp('/');
    await findPageHeading('Skrzynka');
    expect(document.title).toBe('Skrzynka · Digital Mailroom');

    await changeLanguage('en');
    await findPageHeading('Inbox');
    expect(document.title).toBe('Inbox · Digital Mailroom');
  });

  it('changes with the route', async () => {
    renderApp('/nope');
    await findPageHeading('Nie znaleziono strony');

    expect(document.title).toBe('Nie znaleziono strony · Digital Mailroom');
  });
});

describe('cross-tab language sync', () => {
  function otherTabSets(newValue: string | null) {
    window.dispatchEvent(new StorageEvent('storage', { key: 'dm.language', newValue }));
  }

  it('falls back to Polish when the other tab stored an unknown value or cleared it', async () => {
    await i18n.changeLanguage('en');

    otherTabSets('de');
    await vi.waitFor(() => {
      expect(i18n.resolvedLanguage).toBe('pl');
    });

    await i18n.changeLanguage('en');
    otherTabSets(null);
    await vi.waitFor(() => {
      expect(i18n.resolvedLanguage).toBe('pl');
    });
    expect(document.documentElement.lang).toBe('pl');
  });

  it('resets to Polish when another tab runs localStorage.clear() (event without a key)', async () => {
    await i18n.changeLanguage('en');
    expect(document.documentElement.lang).toBe('en');

    window.dispatchEvent(new StorageEvent('storage', { key: null, newValue: null }));

    await vi.waitFor(() => {
      expect(i18n.resolvedLanguage).toBe('pl');
    });
    expect(document.documentElement.lang).toBe('pl');
  });

  it('ignores storage events for other keys', async () => {
    window.dispatchEvent(new StorageEvent('storage', { key: 'dm.theme', newValue: 'dark' }));
    window.dispatchEvent(new StorageEvent('storage', { key: 'other', newValue: 'en' }));
    await Promise.resolve();

    expect(i18n.resolvedLanguage).toBe('pl');
  });

  it('re-renders mounted components when another tab switches the language', async () => {
    renderApp('/');
    await findPageHeading('Skrzynka');

    otherTabSets('en');

    expect(await findPageHeading('Inbox')).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /^EN/ })).toBeChecked();
  });
});

describe('initial language', () => {
  // vi.resetModules() re-evaluates ./i18n, but i18next itself is externalised, so the
  // re-imported default export is the SAME shared instance: each import re-initialises it
  // and adds another `languageChanged` handler and window `storage` listener. Track what
  // the import adds and remove it afterwards so later tests see exactly one of each.
  const addedStorageListeners: EventListenerOrEventListenerObject[] = [];
  const addedLanguageHandlers: Parameters<typeof i18n.on>[1][] = [];

  beforeEach(() => {
    const addListener = window.addEventListener.bind(window);
    vi.spyOn(window, 'addEventListener').mockImplementation(
      (type: string, listener: EventListenerOrEventListenerObject, options?: unknown) => {
        if (type === 'storage') addedStorageListeners.push(listener);
        addListener(type, listener, options as AddEventListenerOptions);
      },
    );
    const on = i18n.on.bind(i18n);
    vi.spyOn(i18n, 'on').mockImplementation((event, handler) => {
      addedLanguageHandlers.push(handler);
      return on(event, handler);
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    for (const listener of addedStorageListeners.splice(0)) {
      window.removeEventListener('storage', listener);
    }
    for (const handler of addedLanguageHandlers.splice(0)) {
      i18n.off('languageChanged', handler);
    }
  });

  it('is read from storage when the user chose one earlier', async () => {
    window.localStorage.setItem('dm.language', 'en');
    vi.resetModules();

    const reloaded = (await import('./i18n')).default;

    expect(reloaded.resolvedLanguage).toBe('en');
    expect(document.documentElement.lang).toBe('en');
  });

  it('ignores an invalid stored value', async () => {
    window.localStorage.setItem('dm.language', 'klingon');
    vi.resetModules();

    const reloaded = (await import('./i18n')).default;

    expect(reloaded.resolvedLanguage).toBe('pl');
  });
});
