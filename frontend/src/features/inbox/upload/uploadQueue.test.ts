import { describe, expect, it, vi } from 'vitest';

import { ApiError } from '../../../api/errors';
import { MAX_UPLOAD_BYTES, precheckFile } from './uploadFile';
import { UploadQueue, type UploadFn } from './uploadQueue';

function file(name: string, content = 'content', type = ''): File {
  return new File([content], name, { type });
}

/** An upload function whose calls the test settles by hand. */
function controlledUpload() {
  const calls: {
    file: File;
    progress: (fraction: number) => void;
    resolve: (id: string) => void;
    reject: (error: unknown) => void;
    signal: AbortSignal | undefined;
  }[] = [];
  const upload: UploadFn = (target, options) =>
    new Promise((resolve, reject) => {
      const { onProgress, signal } = options ?? {};
      signal?.addEventListener('abort', () => {
        reject(new DOMException('aborted', 'AbortError'));
      });
      calls.push({
        file: target,
        progress: (fraction) => onProgress?.(fraction),
        resolve: (id) => {
          resolve({ id, status: 'RECEIVED' });
        },
        reject,
        signal,
      });
    });
  return { upload, calls };
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

describe('precheckFile', () => {
  it('refuses what the server would refuse, with the server codes', () => {
    expect(precheckFile(file('a.pdf'))).toBeNull();
    expect(precheckFile(file('SKAN.JPEG'))).toBeNull();
    expect(precheckFile(file('mail', 'x', 'message/rfc822'))).toBeNull();
    expect(precheckFile(file('a.pdf', ''))?.code).toBe('empty_file');
    expect(precheckFile(file('notes.txt', 'x', 'text/plain'))?.code).toBe('unsupported_file_type');
    const big = new File([new Uint8Array(MAX_UPLOAD_BYTES + 1)], 'big.pdf');
    expect(precheckFile(big)?.code).toBe('file_too_large');
    expect(precheckFile(new File([new Uint8Array(MAX_UPLOAD_BYTES)], 'limit.pdf'))).toBeNull();
  });
});

describe('UploadQueue', () => {
  it('sends files one after another and reports progress and results', async () => {
    const { upload, calls } = controlledUpload();
    const onUploaded = vi.fn();
    const queue = new UploadQueue(onUploaded, upload);

    queue.add([file('a.pdf'), file('b.txt', 'x', 'text/plain'), file('c.pdf')]);
    await flush();
    expect(queue.getSnapshot().items.map((item) => item.state)).toEqual(['uploading', 'failed', 'queued']);
    // The refused file is announced at once.
    expect(queue.getSnapshot().lastFinished?.name).toBe('b.txt');
    expect(calls).toHaveLength(1);

    calls[0]?.progress(0.5);
    expect(queue.getSnapshot().items[0]?.progress).toBe(0.5);
    calls[0]?.resolve('doc-a');
    await flush();
    expect(queue.getSnapshot().items[0]).toMatchObject({ state: 'uploaded', documentId: 'doc-a', progress: 1 });
    expect(onUploaded).toHaveBeenCalledWith({ id: 'doc-a', status: 'RECEIVED' });
    expect(calls).toHaveLength(2);

    calls[1]?.reject(new ApiError({ status: 409, code: 'duplicate_document', documentId: 'doc-old' }));
    await flush();
    expect(queue.getSnapshot().items[2]).toMatchObject({ state: 'duplicate', documentId: 'doc-old' });
    expect(queue.getSnapshot().lastFinished?.name).toBe('c.pdf');
    expect(onUploaded).toHaveBeenCalledTimes(1);
  });

  it('cancels a running or a waiting upload, and clears finished ones', async () => {
    const { upload, calls } = controlledUpload();
    const queue = new UploadQueue(vi.fn(), upload);
    queue.add([file('a.pdf'), file('b.pdf'), file('c.pdf')]);
    await flush();
    const [a, b, c] = queue.getSnapshot().items;

    queue.cancel(b?.key ?? '');
    expect(queue.getSnapshot().items[1]?.state).toBe('cancelled');
    queue.cancel(a?.key ?? '');
    await flush();
    expect(calls[0]?.signal?.aborted).toBe(true);
    expect(queue.getSnapshot().items[0]?.state).toBe('cancelled');
    // The next one starts; b was skipped.
    expect(calls.map((call) => call.file.name)).toEqual(['a.pdf', 'c.pdf']);

    queue.clearFinished();
    expect(queue.getSnapshot().items.map((item) => item.key)).toEqual([c?.key]);
    calls[1]?.reject(new ApiError({ status: 500, code: 'internal_error' }));
    await flush();
    expect(queue.getSnapshot().items[0]?.state).toBe('failed');
  });
});
