import { useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';

import { getMe, logout } from '../api/auth';
import { clearRemovedDocuments } from '../api/liveUpdates';
import { queryKeys } from '../api/queryKeys';
import { onSessionExpired } from '../api/session';
import type { User } from '../api/types';
import { SessionContext, type Session } from './session';

/** Forget everything that belonged to the session: cached data, removed-document marks. */
function forgetSessionData(queryClient: QueryClient): void {
  void queryClient.cancelQueries();
  queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== queryKeys.me[0] });
  queryClient.setQueryData(queryKeys.me, null);
  clearRemovedDocuments();
}

/**
 * The session: asks `GET /api/auth/me` on start (200 = signed in, 401 = sign-in screen)
 * and ends the session on any `401 not_authenticated` or WebSocket 4401 (api/session.ts).
 */
export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [reason, setReason] = useState<Session['reason']>(null);
  const me = useQuery({
    queryKey: queryKeys.me,
    queryFn: ({ signal }) => getMe(signal),
    // Only the server's answer changes the session: never refetched behind the user's back.
    staleTime: Infinity,
    gcTime: Infinity,
    refetchOnWindowFocus: false,
  });

  useEffect(
    () =>
      onSessionExpired(() => {
        // Already signed out (or never signed in): nothing to end.
        if (!queryClient.getQueryData<User | null>(queryKeys.me)) return;
        forgetSessionData(queryClient);
        setReason('expired');
      }),
    [queryClient],
  );

  const signIn = useCallback(
    (user: User) => {
      // A previous user's data must not leak into this session.
      queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== queryKeys.me[0] });
      queryClient.setQueryData(queryKeys.me, user);
      setReason(null);
    },
    [queryClient],
  );

  const signOut = useCallback(async () => {
    try {
      await logout();
    } catch {
      // The cookie is cleared server-side on every answer; offline, it expires on its own.
    }
    forgetSessionData(queryClient);
    setReason('signedOut');
  }, [queryClient]);

  const { refetch } = me;
  const retry = useCallback(() => {
    void refetch();
  }, [refetch]);

  const session = useMemo<Session>(() => {
    const user = me.data ?? null;
    const status = me.isPending ? 'loading' : user ? 'authenticated' : me.isError ? 'error' : 'anonymous';
    return { status, user, reason, error: me.error, retry, signIn, signOut };
  }, [me.data, me.isPending, me.isError, me.error, reason, retry, signIn, signOut]);

  return <SessionContext value={session}>{children}</SessionContext>;
}
