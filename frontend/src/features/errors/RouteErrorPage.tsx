import { RotateCw, TriangleAlert } from 'lucide-react';
import { useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { useRouteError } from 'react-router';

import { MAIN_CONTENT_ID } from '../../components/layout';
import { PageHeading } from '../../components/PageHeading';
import { useDocumentTitle } from '../../lib/useDocumentTitle';

interface RouteErrorPageProps {
  /**
   * True when the app shell itself failed: the page then renders its own <main>.
   * Otherwise it is shown inside the shell, which keeps the header and switchers.
   */
  standalone?: boolean;
}

/** Replaces React Router's default error screen with a translated, styled one. */
export function RouteErrorPage({ standalone = false }: RouteErrorPageProps) {
  const { t } = useTranslation();
  const error = useRouteError();
  useDocumentTitle(t('error.title'));

  useEffect(() => {
    // Keep the details for developers; users only see the generic message.
    console.error(error);
  }, [error]);

  const content = (
    <section
      aria-labelledby="route-error-heading"
      className="flex max-w-prose flex-col gap-3"
    >
      <TriangleAlert aria-hidden="true" className="size-8 text-danger" />
      <PageHeading id="route-error-heading">{t('error.title')}</PageHeading>
      <p className="text-fg-muted">{t('error.body')}</p>
      <div className="flex flex-wrap items-center gap-3">
        {/* The transparent border shows as the button outline in forced-colours mode,
            where the accent fill is removed. */}
        <button
          type="button"
          onClick={() => {
            window.location.reload();
          }}
          className="inline-flex min-h-11 items-center gap-2 rounded-md border border-transparent bg-accent px-4 font-medium text-on-accent hover:bg-accent-hover"
        >
          <RotateCw aria-hidden="true" className="size-4" />
          {t('error.reload')}
        </button>
        {/* A full page load, so a broken client-side state is discarded. */}
        <a href="/" className="inline-flex min-h-11 items-center font-medium underline">
          {t('error.home')}
        </a>
      </div>
    </section>
  );

  if (!standalone) return content;
  return (
    <main id={MAIN_CONTENT_ID} className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-6 sm:py-8">
      {content}
    </main>
  );
}
