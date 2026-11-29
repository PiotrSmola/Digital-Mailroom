// The notification queue behind <Toaster />. Any code can call `toast(...)`, also outside
// React (e.g. a mutation's onError). Kept apart from the component for Fast Refresh.
import { useSyncExternalStore } from 'react';

import type { Tone } from './tones';

export type ToastTone = Extract<Tone, 'info' | 'success' | 'warning' | 'danger'>;

export interface ToastItem {
  id: number;
  tone: ToastTone;
  title: string;
  description?: string;
  /** Milliseconds on screen; errors stay longer by default. */
  duration: number;
}

export type ToastInput = Omit<ToastItem, 'id' | 'duration'> & { duration?: number };

let items: readonly ToastItem[] = [];
let nextId = 1;
const listeners = new Set<() => void>();

function emit(): void {
  for (const listener of listeners) listener();
}

/** Shows a notification. Errors are announced at once, everything else politely. */
export function toast(input: ToastInput): number {
  const id = nextId++;
  const duration = input.duration ?? (input.tone === 'danger' || input.tone === 'warning' ? 10_000 : 5_000);
  items = [...items, { ...input, id, duration }];
  emit();
  return id;
}

export function dismissToast(id: number): void {
  items = items.filter((item) => item.id !== id);
  emit();
}

export function clearToasts(): void {
  items = [];
  emit();
}

export function useToasts(): readonly ToastItem[] {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => items,
  );
}
