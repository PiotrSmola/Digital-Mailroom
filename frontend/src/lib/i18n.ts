import i18n from 'i18next';
import { initReactI18next } from 'react-i18next';

import enCommon from '../locales/en/common.json';
import enContract from '../locales/en/contract.json';
import enDocument from '../locales/en/document.json';
import enFailed from '../locales/en/failed.json';
import enInbox from '../locales/en/inbox.json';
import enStats from '../locales/en/stats.json';
import plCommon from '../locales/pl/common.json';
import plContract from '../locales/pl/contract.json';
import plDocument from '../locales/pl/document.json';
import plFailed from '../locales/pl/failed.json';
import plInbox from '../locales/pl/inbox.json';
import plStats from '../locales/pl/stats.json';
import { readStorage, writeStorage } from './storage';

// Keep the key and values in sync with the inline script in index.html.
export const LANGUAGE_STORAGE_KEY = 'dm.language';
export const LANGUAGES = ['pl', 'en'] as const;
export const DEFAULT_LANGUAGE = 'pl';
export const DEFAULT_NAMESPACE = 'common';

/**
 * Namespaces, one JSON file per language each:
 * - `common`: the shell, sign-in, shared components;
 * - `contract`: every code of the API contract (enums, findings, error codes);
 * - one per view (`inbox`, `document`, `failed`, `stats`), owned by that view.
 */
export const NAMESPACES = ['common', 'contract', 'inbox', 'document', 'failed', 'stats'] as const;

export type Language = (typeof LANGUAGES)[number];
export type Namespace = (typeof NAMESPACES)[number];

// Polish is the source of truth for the key types. `satisfies` makes tsc fail when the
// English file lacks a key that Polish has; it does not catch keys that exist only in
// English. The parity test in i18n.test.tsx checks both directions.
export const resources = {
  pl: {
    common: plCommon,
    contract: plContract,
    inbox: plInbox,
    document: plDocument,
    failed: plFailed,
    stats: plStats,
  },
  en: {
    common: enCommon satisfies typeof plCommon,
    contract: enContract satisfies typeof plContract,
    inbox: enInbox satisfies typeof plInbox,
    document: enDocument satisfies typeof plDocument,
    failed: enFailed satisfies typeof plFailed,
    stats: enStats satisfies typeof plStats,
  },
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
  ns: [...NAMESPACES],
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
