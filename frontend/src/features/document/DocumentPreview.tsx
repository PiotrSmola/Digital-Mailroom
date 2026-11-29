// The document side of the review: page images of PDFs and scans (page switch, zoom), a
// readable view of a KSeF invoice with its raw XML, or a way to the file when there is
// nothing to show inline (e-mails, files not read yet).
import { useQuery } from '@tanstack/react-query';
import { ChevronLeft, ChevronRight, Download, ExternalLink, FileCode2, ZoomIn, ZoomOut } from 'lucide-react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import { fetchDocumentText } from '../../api/documents';
import { queryKeys } from '../../api/queryKeys';
import { Button } from '../../components/ui/Button';
import { cn } from '../../components/ui/cn';
import { Notice } from '../../components/ui/Notice';
import { LoadingState, Skeleton } from '../../components/ui/States';
import { buttonClasses } from '../../components/ui/styles';
import { errorMessage } from '../../lib/codes';
import { formatBytes } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';
import type { DetailDocument } from './fieldStates';
import { invoiceData } from './invoiceModel';
import { KsefInvoiceView } from './KsefInvoiceView';

const ZOOM_STEPS = [100, 150, 200, 300] as const;
/** Icon-only toolbar buttons: compact on wide screens, 44 px touch targets below 1024 px. */
const ICON_BUTTON = 'min-w-9 px-0 max-lg:min-h-11 max-lg:min-w-11';

function PageViewer({ document }: { document: DetailDocument }) {
  const { t } = useTranslation('document');
  const [pageIndex, setPageIndex] = useState(0);
  const [zoomIndex, setZoomIndex] = useState(0);
  const [loaded, setLoaded] = useState<Record<string, 'ok' | 'error'>>({});
  const pages = document.pages;
  const page = pages[Math.min(pageIndex, pages.length - 1)];
  if (!page) return null;
  const zoom = ZOOM_STEPS[zoomIndex] ?? 100;
  const state = loaded[page.url];
  const count = pages.length;

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        {count > 1 ? (
          <div className="flex items-center gap-1">
            <Button
              variant="ghost"
              size="sm"
              className={ICON_BUTTON}
              icon={ChevronLeft}
              disabled={pageIndex === 0}
              onClick={() => {
                setPageIndex((index) => index - 1);
              }}
            >
              <span className="sr-only">{t('preview.previousPage')}</span>
            </Button>
            <p className="min-w-24 text-center text-sm text-fg tabular-nums" aria-live="polite">
              {t('preview.pageOf', { page: page.number, count })}
            </p>
            <Button
              variant="ghost"
              size="sm"
              className={ICON_BUTTON}
              icon={ChevronRight}
              disabled={pageIndex >= count - 1}
              onClick={() => {
                setPageIndex((index) => index + 1);
              }}
            >
              <span className="sr-only">{t('preview.nextPage')}</span>
            </Button>
          </div>
        ) : (
          <p className="text-sm text-fg-muted">{t('preview.singlePage')}</p>
        )}
        <div className="flex items-center gap-1">
          <Button
            variant="ghost"
            size="sm"
            className={ICON_BUTTON}
            icon={ZoomOut}
            disabled={zoomIndex === 0}
            onClick={() => {
              setZoomIndex((index) => index - 1);
            }}
          >
            <span className="sr-only">{t('preview.zoomOut')}</span>
          </Button>
          <p className="min-w-12 text-center text-sm text-fg tabular-nums" aria-live="polite">
            <span className="sr-only">{t('preview.zoom')} </span>
            {zoom}%
          </p>
          <Button
            variant="ghost"
            size="sm"
            className={ICON_BUTTON}
            icon={ZoomIn}
            disabled={zoomIndex >= ZOOM_STEPS.length - 1}
            onClick={() => {
              setZoomIndex((index) => index + 1);
            }}
          >
            <span className="sr-only">{t('preview.zoomIn')}</span>
          </Button>
        </div>
      </div>

      <div
        role="region"
        aria-label={t('preview.pageRegion', { page: page.number, count })}
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- the zoomed page scrolls; keyboard users scroll it too
        tabIndex={0}
        className="relative max-h-[75dvh] overflow-auto rounded-md border border-border bg-surface-muted p-3 lg:max-h-[calc(100dvh-var(--dm-header-height)-13rem)]"
      >
        {state === 'error' ? (
          <Notice tone="warning" className="bg-surface">
            {t('preview.pageFailed')}
          </Notice>
        ) : (
          <>
            {state === 'ok' ? null : <Skeleton className="aspect-[1/1.414] w-full" />}
            <img
              key={page.url}
              src={page.url}
              alt={t('preview.pageAlt', { page: page.number, count, name: document.file.filename })}
              style={{ width: `${String(zoom)}%` }}
              className={cn('mx-auto block h-auto max-w-none border border-border bg-white', state === 'ok' ? '' : 'absolute opacity-0')}
              onLoad={() => {
                setLoaded((current) => ({ ...current, [page.url]: 'ok' }));
              }}
              onError={() => {
                setLoaded((current) => ({ ...current, [page.url]: 'error' }));
              }}
            />
          </>
        )}
      </div>
    </div>
  );
}

function RawXml({ document, open: initiallyOpen }: { document: DetailDocument; open: boolean }) {
  const { t } = useTranslation('document');
  const [open, setOpen] = useState(initiallyOpen);
  const query = useQuery({
    queryKey: queryKeys.documents.file(document.id),
    queryFn: ({ signal }) => {
      return fetchDocumentText(document.file.url, signal);
    },
    enabled: open,
    staleTime: Number.POSITIVE_INFINITY,
  });
  return (
    <details
      open={open}
      onToggle={(event) => {
        setOpen(event.currentTarget.open);
      }}
      className="group rounded-md border border-border"
    >
      <summary className="flex min-h-11 cursor-pointer list-none items-center gap-2 rounded-md px-3 font-medium text-fg hover:bg-surface-muted [&::-webkit-details-marker]:hidden">
        <ChevronRight aria-hidden="true" className="size-4 shrink-0 transition-transform group-open:rotate-90" />
        <FileCode2 aria-hidden="true" className="size-4 shrink-0 text-fg-muted" />
        {t('preview.rawXml')}
      </summary>
      <div className="border-t border-border p-3">
        {query.isPending ? (
          <LoadingState label={t('preview.rawXmlLoading')} />
        ) : query.isError ? (
          <Notice tone="danger">{errorMessage(query.error)}</Notice>
        ) : (
          <pre
            // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- long lines scroll; keyboard users scroll them too
            tabIndex={0}
            aria-label={t('preview.rawXml')}
            className="max-h-[28rem] overflow-auto rounded-sm bg-surface-muted p-3 font-mono text-[0.8125rem] leading-relaxed whitespace-pre text-fg"
          >
            {query.data}
          </pre>
        )}
      </div>
    </details>
  );
}

/** The left column (or "Document" tab): what the file shows. */
export function DocumentPreview({ document }: { document: DetailDocument }) {
  const { t } = useTranslation('document');
  const { file } = document;
  const isXml = file.contentType === 'application/xml';
  const isEmail = file.contentType === 'message/rfc822';
  const sourceData = invoiceData(document.extracted ?? document.final);

  let body;
  if (document.pages.length > 0) {
    body = <PageViewer document={document} />;
  } else if (isXml) {
    body = (
      <div className="flex flex-col gap-4">
        {sourceData ? (
          <KsefInvoiceView invoice={sourceData} />
        ) : (
          <Notice tone="info">{t('preview.xmlNoData')}</Notice>
        )}
        <RawXml document={document} open={!sourceData} />
      </div>
    );
  } else if (isEmail) {
    body = <Notice tone="info">{t('preview.email')}</Notice>;
  } else {
    body = <Notice tone="info">{t('preview.notYet')}</Notice>;
  }

  return (
    <div className="flex flex-col gap-3">
      {body}
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        {/* XML and e-mails are always served as attachments: only a download makes sense. */}
        {isEmail || isXml ? null : (
          <a href={file.url} target="_blank" rel="noopener" className={buttonClasses({ variant: 'ghost', size: 'sm' })}>
            <ExternalLink aria-hidden="true" className="size-4" />
            {t('preview.openOriginal')}
            <span className="sr-only"> {t('preview.newTab')}</span>
          </a>
        )}
        <a href={file.downloadUrl} download={file.filename} className={buttonClasses({ variant: 'ghost', size: 'sm' })}>
          <Download aria-hidden="true" className="size-4" />
          {t('preview.download', { size: formatBytes(file.sizeBytes, currentLanguage()) })}
        </a>
      </div>
    </div>
  );
}
