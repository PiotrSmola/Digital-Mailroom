import { Inbox } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { PageHeading } from '../../components/PageHeading';
import { useDocumentTitle } from '../../lib/useDocumentTitle';

export function InboxPage() {
  const { t } = useTranslation();
  useDocumentTitle(t('inbox.title'));

  return (
    <section aria-labelledby="inbox-heading" className="flex flex-col gap-6">
      <header className="flex flex-col gap-2">
        <PageHeading id="inbox-heading">{t('inbox.title')}</PageHeading>
        <p className="text-fg-muted">{t('inbox.description')}</p>
      </header>

      <div className="rounded-lg border border-border bg-surface px-6 py-12 text-center sm:py-16">
        <div className="mx-auto mb-4 grid size-12 place-items-center rounded-full border border-border bg-surface-muted text-fg-muted">
          <Inbox aria-hidden="true" className="size-6" />
        </div>
        <h2 className="text-lg font-semibold text-fg">{t('inbox.empty.title')}</h2>
        <p className="mx-auto mt-1 max-w-prose text-fg-muted">{t('inbox.empty.body')}</p>
      </div>
    </section>
  );
}
