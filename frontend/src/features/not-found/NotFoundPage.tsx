import { ArrowLeft } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';

import { PageHeading } from '../../components/PageHeading';
import { useDocumentTitle } from '../../lib/useDocumentTitle';

export function NotFoundPage() {
  const { t } = useTranslation();
  useDocumentTitle(t('notFound.title'));

  return (
    <section aria-labelledby="not-found-heading" className="flex max-w-prose flex-col gap-3">
      <p className="font-mono text-sm text-fg-muted">404</p>
      <PageHeading id="not-found-heading">{t('notFound.title')}</PageHeading>
      <p className="text-fg-muted">{t('notFound.body')}</p>
      <p>
        <Link
          to="/"
          className="inline-flex min-h-11 items-center gap-2 rounded-md font-medium underline"
        >
          <ArrowLeft aria-hidden="true" className="size-4" />
          {t('notFound.backToInbox')}
        </Link>
      </p>
    </section>
  );
}
