import i18n from 'i18next';
import { initReactI18next } from 'react-i18next';

import en from '../locales/en/common.json';
import pl from '../locales/pl/common.json';
import { readStorage, writeStorage } from './storage';

// Keep the key and values in sync with the inline script in index.html.
export const LANGUAGE_STORAGE_KEY = 'dm.language';
export const LANGUAGES = ['pl', 'en'] as const;
export const DEFAULT_LANGUAGE = 'pl';
export const DEFAULT_NAMESPACE = 'common';

export type Language = (typeof LANGUAGES)[number];

// Polish is the source of truth for the key types. `satisfies` makes tsc fail when the
// English file lacks a key that Polish has; it does not catch keys that exist only in
// English. The parity test in i18n.test.tsx checks both directions.
export const resources = {
  pl: { common: pl },
  en: { common: en satisfies typeof pl },
} as const;

export function isLanguage(value: unknown): value is Language {
  return LANGUAGES.includes(value as Language);
}

function initialLanguage(): Language {
  const stored = readStorage(LANGUAGE_STORAGE_KEY);
  return isLanguage(stored) ? stored : DEFAULT_LANGUAGE;
}

i18n.on('languageChanged', (language) => {
  document.documentElement.lang = language;
});

void i18n.use(initReactI18next).init({
  resources,
  lng: initialLanguage(),
  fallbackLng: DEFAULT_LANGUAGE,
  supportedLngs: LANGUAGES,
  defaultNS: DEFAULT_NAMESPACE,
  ns: [DEFAULT_NAMESPACE],
  interpolation: { escapeValue: false }, // React escapes output already
  initAsync: false,
});

// Follow a language switch made in another tab (the storage event only fires there).
window.addEventListener('storage', (event) => {
  // key === null: localStorage.clear() in another tab, i.e. back to the default.
  if (event.key !== null && event.key !== LANGUAGE_STORAGE_KEY) return;
  const language = isLanguage(event.newValue) ? event.newValue : DEFAULT_LANGUAGE;
  if (language !== i18n.resolvedLanguage) void i18n.changeLanguage(language);
});

export function currentLanguage(): Language {
  return isLanguage(i18n.resolvedLanguage) ? i18n.resolvedLanguage : DEFAULT_LANGUAGE;
}

/** Switch the language as an explicit user choice: applied and remembered. */
export function changeLanguage(language: Language): Promise<unknown> {
  writeStorage(LANGUAGE_STORAGE_KEY, language);
  return i18n.changeLanguage(language);
}

export default i18n;
