// Uploading: the dialog with the drop zone, the file picker and the progress of each file,
// the overlay shown while files are dragged over the inbox, and the window-wide drop
// handling behind both.
import { Ban, CircleAlert, CircleCheck, Clock, FileUp, Info, X } from 'lucide-react';
import { useEffect, useRef, useState, type RefObject } from 'react';
import { useTranslation } from 'react-i18next';

import { Button } from '../../../components/ui/Button';
import { cn } from '../../../components/ui/cn';
import { Dialog, DialogActions, DialogClose, DialogContent } from '../../../components/ui/Dialog';
import { TextLink } from '../../../components/ui/TextLink';
import { errorMessage } from '../../../lib/codes';
import { formatBytes } from '../../../lib/format';
import { currentLanguage } from '../../../lib/i18n';
import { documentPath } from '../DocumentList';
import { FileKindIcon } from '../rowParts';
import { ACCEPT_ATTRIBUTE } from './uploadFile';
import { useUploadSnapshot, type UploadItem, type UploadQueue } from './uploadQueue';

function hasFiles(event: DragEvent): boolean {
  return Array.from(event.dataTransfer?.types ?? []).includes('Files');
}

/**
 * Files dragged anywhere over the window while the inbox is open: `dragging` while they
 * are over it, `onFiles` when they are dropped. Other drags (text, links) are left alone.
 */
export function useWindowFileDrop(onFiles: (files: File[]) => void): boolean {
  const [dragging, setDragging] = useState(false);
  const onFilesRef = useRef(onFiles);
  useEffect(() => {
    onFilesRef.current = onFiles;
  });

  useEffect(() => {
    let depth = 0;
    const enter = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      depth += 1;
      setDragging(true);
    };
    const over = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      // Without this the browser would open the file instead of dropping it here.
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
    };
    const leave = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      depth = Math.max(0, depth - 1);
      if (depth === 0) setDragging(false);
    };
    const drop = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      depth = 0;
      setDragging(false);
      const files = Array.from(event.dataTransfer?.files ?? []);
      if (files.length) onFilesRef.current(files);
    };
    window.addEventListener('dragenter', enter);
    window.addEventListener('dragover', over);
    window.addEventListener('dragleave', leave);
    window.addEventListener('drop', drop);
    return () => {
      window.removeEventListener('dragenter', enter);
      window.removeEventListener('dragover', over);
      window.removeEventListener('dragleave', leave);
      window.removeEventListener('drop', drop);
    };
  }, []);

  return dragging;
}

/** Shown over the page while files are dragged over it (the dialog has its own zone). */
export function DropOverlay() {
  const { t } = useTranslation('inbox');
  return (
    <div aria-hidden="true" className="pointer-events-none fixed inset-0 z-40 grid place-items-center bg-backdrop p-6">
      <div className="flex w-full max-w-md flex-col items-center gap-3 rounded-lg border-2 border-dashed border-accent bg-surface px-6 py-10 text-center shadow-overlay">
        <span className="grid size-12 place-items-center rounded-full bg-accent-subtle text-accent">
          <FileUp className="size-6" />
        </span>
        <p className="text-lg font-semibold text-fg">{t('upload.dropOverlay')}</p>
        <p className="text-sm text-fg-muted">{t('upload.dropOverlayHint')}</p>
      </div>
    </div>
  );
}

function ItemStatus({ item, onCancel }: { item: UploadItem; onCancel: () => void }) {
  const { t } = useTranslation('inbox');
  const percent = new Intl.NumberFormat(currentLanguage() === 'pl' ? 'pl-PL' : 'en-GB', { style: 'percent' }).format(item.progress);
  const cancel = (
    <Button
      variant="ghost"
      size="sm"
      className="-my-1 -mr-2 size-11 shrink-0 px-0"
      onClick={onCancel}
      aria-label={t('upload.cancel', { name: item.name })}
    >
      <X aria-hidden="true" className="size-4" />
    </Button>
  );

  switch (item.state) {
    case 'queued':
      return (
        <div className="flex items-center justify-between gap-3">
          <p className="flex items-center gap-1.5 text-sm text-fg-muted">
            <Clock aria-hidden="true" className="size-4 shrink-0" />
            {t('upload.queued')}
          </p>
          {cancel}
        </div>
      );
    case 'uploading':
      return (
        <div className="flex items-center gap-3">
          <div
            role="progressbar"
            aria-label={t('upload.progressLabel', { name: item.name })}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(item.progress * 100)}
            className="h-2 flex-1 overflow-hidden rounded-full bg-border"
          >
            <div className="h-full rounded-full bg-accent transition-[width] duration-200" style={{ width: `${String(item.progress * 100)}%` }} />
          </div>
          <span className="w-24 shrink-0 text-right text-sm text-fg-muted tabular-nums">
            {item.progress > 0 ? t('upload.uploading', { percent }) : t('upload.starting')}
          </span>
          {cancel}
        </div>
      );
    case 'uploaded':
      return (
        <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
          <span className="inline-flex items-center gap-1.5 font-medium text-success">
            <CircleCheck aria-hidden="true" className="size-4 shrink-0" />
            {t('upload.uploaded')}
          </span>
          {item.documentId ? <TextLink to={documentPath(item.documentId)}>{t('upload.open')}</TextLink> : null}
        </p>
      );
    case 'duplicate':
      return (
        <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
          <span className="inline-flex items-center gap-1.5 font-medium text-info">
            <Info aria-hidden="true" className="size-4 shrink-0" />
            {t('upload.duplicate')}
          </span>
          {item.documentId ? <TextLink to={documentPath(item.documentId)}>{t('upload.openExisting')}</TextLink> : null}
        </p>
      );
    case 'failed':
      return (
        <p className="flex items-start gap-1.5 text-sm text-danger">
          <CircleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
          <span>{errorMessage(item.error)}</span>
        </p>
      );
    case 'cancelled':
      return (
        <p className="flex items-center gap-1.5 text-sm text-fg-muted">
          <Ban aria-hidden="true" className="size-4 shrink-0" />
          {t('upload.cancelled')}
        </p>
      );
  }
}

function announcementFor(item: UploadItem | null, t: ReturnType<typeof useTranslation<'inbox'>>['t']): string {
  if (!item) return '';
  switch (item.state) {
    case 'uploaded':
      return t('upload.announceUploaded', { name: item.name });
    case 'duplicate':
      return t('upload.announceDuplicate', { name: item.name });
    case 'failed':
      return t('upload.announceFailed', { name: item.name, reason: errorMessage(item.error) });
    case 'cancelled':
      return t('upload.announceCancelled', { name: item.name });
    default:
      return '';
  }
}

interface UploadDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  queue: UploadQueue;
  /** Files are being dragged over the window (the zone shows it). */
  dragging: boolean;
  /**
   * Where focus returns on close (the kit's `returnFocusTo`). The dialog is opened from
   * several places and by a drop, not by a Radix trigger, and its opener may be gone by
   * the time it closes (the empty state's button once the list has rows).
   */
  returnFocusTo: RefObject<HTMLElement | null>;
}

export function UploadDialog({ open, onOpenChange, queue, dragging, returnFocusTo }: UploadDialogProps) {
  const { t } = useTranslation('inbox');
  const inputRef = useRef<HTMLInputElement>(null);
  const { items, lastFinished } = useUploadSnapshot(queue);
  const language = currentLanguage();

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) queue.clearFinished();
        onOpenChange(next);
      }}
    >
      <DialogContent
        title={t('upload.title')}
        description={t('upload.description')}
        className="sm:max-w-xl"
        returnFocusTo={returnFocusTo}
      >
        <div
          className={cn(
            'mt-5 flex flex-col items-center gap-3 rounded-lg border-2 border-dashed px-4 py-8 text-center',
            dragging ? 'border-accent bg-accent-subtle' : 'border-border-strong bg-surface-muted',
          )}
        >
          <span className="grid size-12 place-items-center rounded-full border border-border bg-surface text-accent">
            <FileUp aria-hidden="true" className="size-6" />
          </span>
          <p className="font-medium text-fg pointer-coarse:hidden">
            {t('upload.dropHere')} <span className="font-normal text-fg-muted">{t('upload.or')}</span>
          </p>
          <Button
            variant="primary"
            onClick={() => {
              inputRef.current?.click();
            }}
          >
            {t('upload.choose')}
          </Button>
          <input
            ref={inputRef}
            type="file"
            multiple
            accept={ACCEPT_ATTRIBUTE}
            className="hidden"
            tabIndex={-1}
            aria-hidden="true"
            data-testid="upload-input"
            onChange={(event) => {
              const files = Array.from(event.target.files ?? []);
              event.target.value = '';
              if (files.length) queue.add(files);
            }}
          />
        </div>

        {items.length ? (
          <ul aria-label={t('upload.listLabel')} className="mt-5 flex flex-col divide-y divide-border rounded-lg border border-border">
            {items.map((item) => (
              <li key={item.key} className="flex items-start gap-3 px-4 py-3">
                <FileKindIcon contentType={item.name} className="mt-0.5" />
                <div className="flex min-w-0 flex-1 flex-col gap-1.5">
                  <p className="flex flex-wrap items-baseline gap-x-2">
                    <span className="font-medium wrap-anywhere">{item.name}</span>
                    <span className="text-sm text-fg-muted">{formatBytes(item.size, language)}</span>
                  </p>
                  <ItemStatus
                    item={item}
                    onCancel={() => {
                      queue.cancel(item.key);
                    }}
                  />
                </div>
              </li>
            ))}
          </ul>
        ) : null}

        <p role="status" className="sr-only">
          {announcementFor(lastFinished, t)}
        </p>

        <DialogActions>
          <DialogClose asChild>
            <Button>{t('upload.close')}</Button>
          </DialogClose>
        </DialogActions>
      </DialogContent>
    </Dialog>
  );
}
