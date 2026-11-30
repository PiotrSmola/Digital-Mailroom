// The files the user chose or dropped, sent one after another (the contract takes one
// file per request). A small external store, so the dialog can be closed while uploads
// go on and opened again to see them. Leaving the inbox does not stop them: the files
// are on their way, and the lists refresh when they arrive.
import { useSyncExternalStore } from 'react';

import { isApiError } from '../../../api/errors';
import type { DocumentAccepted } from '../../../api/types';
import { precheckFile, uploadFile } from './uploadFile';

export type UploadState = 'queued' | 'uploading' | 'uploaded' | 'duplicate' | 'failed' | 'cancelled';

export interface UploadItem {
  key: string;
  name: string;
  size: number;
  state: UploadState;
  /** 0..1 while uploading. */
  progress: number;
  /** The new document (`uploaded`) or the one with the same bytes (`duplicate`). */
  documentId?: string;
  /** Why it failed (`failed`): an ApiError, translated by its code. */
  error?: unknown;
}

export interface UploadSnapshot {
  items: readonly UploadItem[];
  /** The last finished upload, for the polite announcement. */
  lastFinished: UploadItem | null;
}

export type UploadFn = typeof uploadFile;

const FINISHED: readonly UploadState[] = ['uploaded', 'duplicate', 'failed', 'cancelled'];

export function isFinished(item: UploadItem): boolean {
  return FINISHED.includes(item.state);
}

export class UploadQueue {
  private snapshot: UploadSnapshot = { items: [], lastFinished: null };
  private readonly files = new Map<string, File>();
  private readonly controllers = new Map<string, AbortController>();
  private readonly listeners = new Set<() => void>();
  private running = false;
  private nextKey = 0;
  private readonly onUploaded: (result: DocumentAccepted) => void;
  private readonly upload: UploadFn;

  constructor(onUploaded: (result: DocumentAccepted) => void, upload: UploadFn = uploadFile) {
    this.onUploaded = onUploaded;
    this.upload = upload;
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getSnapshot = (): UploadSnapshot => this.snapshot;

  /** Queues files; the ones the server would refuse anyway fail at once. */
  add(files: Iterable<File>): void {
    const added: UploadItem[] = [];
    for (const file of files) {
      this.nextKey += 1;
      const key = `upload-${String(this.nextKey)}`;
      const problem = precheckFile(file);
      if (problem) {
        added.push({ key, name: file.name, size: file.size, state: 'failed', progress: 0, error: problem });
      } else {
        this.files.set(key, file);
        added.push({ key, name: file.name, size: file.size, state: 'queued', progress: 0 });
      }
    }
    if (!added.length) return;
    const lastRefused = [...added].reverse().find((item) => item.state === 'failed') ?? null;
    this.set({ items: [...this.snapshot.items, ...added], lastFinished: lastRefused ?? this.snapshot.lastFinished });
    void this.pump();
  }

  /** Stops a queued or running upload. */
  cancel(key: string): void {
    const controller = this.controllers.get(key);
    if (controller) {
      controller.abort();
      return;
    }
    const item = this.snapshot.items.find((candidate) => candidate.key === key);
    if (item?.state === 'queued') {
      this.files.delete(key);
      this.finish(key, { state: 'cancelled' });
    }
  }

  /** Forgets finished uploads (when the dialog closes); running ones stay. */
  clearFinished(): void {
    const items = this.snapshot.items.filter((item) => !isFinished(item));
    if (items.length !== this.snapshot.items.length) this.set({ items, lastFinished: null });
  }

  private set(snapshot: UploadSnapshot): void {
    this.snapshot = snapshot;
    for (const listener of [...this.listeners]) listener();
  }

  private patch(key: string, patch: Partial<UploadItem>): UploadItem | undefined {
    let updated: UploadItem | undefined;
    const items = this.snapshot.items.map((item) => {
      if (item.key !== key) return item;
      updated = { ...item, ...patch };
      return updated;
    });
    this.set({ ...this.snapshot, items });
    return updated;
  }

  private finish(key: string, patch: Partial<UploadItem>): void {
    const updated = this.patch(key, patch);
    if (updated) this.set({ ...this.snapshot, lastFinished: updated });
  }

  private async pump(): Promise<void> {
    if (this.running) return;
    this.running = true;
    try {
      for (;;) {
        const next = this.snapshot.items.find((item) => item.state === 'queued');
        if (!next) return;
        await this.send(next.key);
      }
    } finally {
      this.running = false;
    }
  }

  private async send(key: string): Promise<void> {
    const file = this.files.get(key);
    if (!file) return;
    const controller = new AbortController();
    this.controllers.set(key, controller);
    this.patch(key, { state: 'uploading', progress: 0 });
    try {
      const result = await this.upload(file, {
        signal: controller.signal,
        onProgress: (progress) => {
          this.patch(key, { progress });
        },
      });
      this.finish(key, { state: 'uploaded', progress: 1, documentId: result.id });
      this.onUploaded(result);
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') {
        this.finish(key, { state: 'cancelled' });
      } else if (isApiError(error, 'duplicate_document')) {
        this.finish(key, { state: 'duplicate', documentId: error.documentId });
      } else {
        this.finish(key, { state: 'failed', error });
      }
    } finally {
      this.controllers.delete(key);
      this.files.delete(key);
    }
  }
}

export function useUploadSnapshot(queue: UploadQueue): UploadSnapshot {
  return useSyncExternalStore(queue.subscribe, queue.getSnapshot);
}
