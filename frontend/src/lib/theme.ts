import { useSyncExternalStore } from 'react';

import { readStorage, writeStorage } from './storage';

// Keep the key and values in sync with the inline script in index.html.
export const THEME_STORAGE_KEY = 'dm.theme';
export const THEME_PREFERENCES = ['system', 'light', 'dark'] as const;

export type ThemePreference = (typeof THEME_PREFERENCES)[number];
export type ResolvedTheme = Exclude<ThemePreference, 'system'>;

const DARK_QUERY = '(prefers-color-scheme: dark)';

function isThemePreference(value: unknown): value is ThemePreference {
  return THEME_PREFERENCES.includes(value as ThemePreference);
}

export function readThemePreference(): ThemePreference {
  const stored = readStorage(THEME_STORAGE_KEY);
  return isThemePreference(stored) ? stored : 'system';
}

function systemPrefersDark(): boolean {
  return typeof window.matchMedia === 'function' && window.matchMedia(DARK_QUERY).matches;
}

export function resolveTheme(preference: ThemePreference): ResolvedTheme {
  if (preference === 'system') return systemPrefersDark() ? 'dark' : 'light';
  return preference;
}

export function applyTheme(theme: ResolvedTheme): void {
  const root = document.documentElement;
  root.dataset.theme = theme;
  root.style.colorScheme = theme;
}

// A tiny external store, so every component that reads the preference stays in sync.
let currentPreference: ThemePreference = readThemePreference();
const listeners = new Set<() => void>();

function emit(): void {
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function getThemePreference(): ThemePreference {
  return currentPreference;
}

export function setThemePreference(preference: ThemePreference): void {
  currentPreference = preference;
  writeStorage(THEME_STORAGE_KEY, preference);
  applyTheme(resolveTheme(preference));
  emit();
}

/**
 * Apply the stored preference and follow OS changes while the preference is `system`.
 * Also picks up changes made in another tab. Returns a cleanup function.
 */
export function initTheme(): () => void {
  currentPreference = readThemePreference();
  applyTheme(resolveTheme(currentPreference));

  const onSystemChange = (): void => {
    if (currentPreference === 'system') {
      applyTheme(resolveTheme('system'));
      emit();
    }
  };
  const onStorage = (event: StorageEvent): void => {
    // key === null: localStorage.clear() in another tab, i.e. back to the default.
    if (event.key !== null && event.key !== THEME_STORAGE_KEY) return;
    currentPreference = isThemePreference(event.newValue) ? event.newValue : 'system';
    applyTheme(resolveTheme(currentPreference));
    emit();
  };

  const media = typeof window.matchMedia === 'function' ? window.matchMedia(DARK_QUERY) : null;
  media?.addEventListener('change', onSystemChange);
  window.addEventListener('storage', onStorage);
  return () => {
    media?.removeEventListener('change', onSystemChange);
    window.removeEventListener('storage', onStorage);
  };
}

/**
 * Re-read the preference from storage and notify subscribers, without writing anything.
 * For tests, which share this module-level store between cases.
 */
export function resetThemeStore(): void {
  currentPreference = readThemePreference();
  emit();
}

export function useThemePreference(): [ThemePreference, (preference: ThemePreference) => void] {
  const preference = useSyncExternalStore(subscribe, getThemePreference, getThemePreference);
  return [preference, setThemePreference];
}
