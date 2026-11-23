import { createContext, useContext } from 'react';

import type { User } from '../api/types';

export type SessionStatus = 'loading' | 'authenticated' | 'anonymous' | 'error';

export interface Session {
  status: SessionStatus;
  /** The signed-in user (null unless `authenticated`). */
  user: User | null;
  /** Why the user is on the sign-in screen: the session ended, or they signed out. */
  reason: 'expired' | 'signedOut' | null;
  /** The failure of the session probe (`error` status). */
  error: unknown;
  /** Asks the server again after a failed probe. */
  retry: () => void;
  /** Keeps the user returned by a successful sign-in. */
  signIn: (user: User) => void;
  /** Signs out on the server, stops live updates and forgets every cached datum. */
  signOut: () => Promise<void>;
}

export const SessionContext = createContext<Session | null>(null);

/** The session; only inside <AuthProvider>. */
export function useSession(): Session {
  const session = useContext(SessionContext);
  if (!session) throw new Error('useSession() must be used inside <AuthProvider>');
  return session;
}

/** The signed-in user; only inside routes behind <RequireAuth>. */
export function useCurrentUser(): User {
  const { user } = useSession();
  if (!user) throw new Error('useCurrentUser() must be used behind <RequireAuth>');
  return user;
}

/**
 * Where to go after signing in: the `next` parameter if it is a path of this panel,
 * otherwise the inbox. Anything that could leave the origin (`//host`, `https:`,
 * backslashes) is refused.
 */
export function safeReturnPath(next: string | null): string {
  if (!next?.startsWith('/') || next.startsWith('//') || next.includes('\\')) return '/';
  if (next.startsWith('/login')) return '/';
  return next;
}

/** The sign-in URL that returns to `path` afterwards. */
export function loginPath(path: string): string {
  return path === '/' || path === '' ? '/login' : `/login?next=${encodeURIComponent(path)}`;
}
