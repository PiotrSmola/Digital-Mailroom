import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useSyncExternalStore } from 'react';
import { useTranslation } from 'react-i18next';

import { createLiveInvalidator } from '../../api/liveUpdates';
import { queryKeys } from '../../api/queryKeys';
import { notifySessionExpired } from '../../api/session';
import { warsawDay } from '../../lib/format';
import { LiveSocket, liveSocketUrl, type LiveSocketState } from '../../lib/ws';
import { Notice } from '../ui/Notice';

// The socket state as a tiny store, so the notice can sit anywhere in the shell.
let liveState: LiveSocketState = 'closed';
const listeners = new Set<() => void>();

function setLiveState(state: LiveSocketState): void {
  liveState = state;
  for (const listener of listeners) listener();
}

export function useLiveState(): LiveSocketState {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => liveState,
  );
}

/**
 * Keeps the live-updates WebSocket open while mounted (the signed-in shell) and turns
 * its events into query invalidations. Unmounting (sign-out) closes it with 1000.
 */
export function LiveUpdates() {
  const queryClient = useQueryClient();

  useEffect(() => {
    const invalidator = createLiveInvalidator(queryClient);
    const socket = new LiveSocket({
      url: liveSocketUrl(),
      onEvent: invalidator.handleEvent,
      onHello: invalidator.handleHello,
      onUnauthorized: notifySessionExpired,
      onStateChange: setLiveState,
      log: (message, detail) => {
        console.warn(message, detail);
      },
    });
    let reviewDay = warsawDay(new Date().toISOString());
    const dateCheck = window.setInterval(() => {
      const currentDay = warsawDay(new Date().toISOString());
      if (currentDay === reviewDay) return;
      reviewDay = currentDay;
      void queryClient.invalidateQueries({ queryKey: queryKeys.documents.lists });
      void queryClient.invalidateQueries({ queryKey: queryKeys.documents.details });
    }, 60_000);
    socket.start();
    return () => {
      window.clearInterval(dateCheck);
      socket.stop();
      invalidator.dispose();
    };
  }, [queryClient]);

  return null;
}

/** A quiet notice while live updates do not work (the data is still right, just not live). */
export function LiveStatusNotice() {
  const { t } = useTranslation();
  const state = useLiveState();
  if (state !== 'unavailable' && state !== 'offline') return null;
  return (
    <Notice tone="warning" role="status" className="mb-6">
      {state === 'offline' ? t('live.offline') : t('live.unavailable')}
    </Notice>
  );
}
