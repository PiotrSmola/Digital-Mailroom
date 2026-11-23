// localStorage can throw (privacy mode, blocked site data, sandboxed iframes) or be
// missing entirely. Preferences are a convenience, so failures fall back silently.

export function readStorage(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

export function writeStorage(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // Not persisted; the choice still applies until the page is reloaded.
  }
}
