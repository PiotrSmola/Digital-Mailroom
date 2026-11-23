import { ArrowLeft } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { Page } from '../../components/Page';
import { TextLink } from '../../components/ui/TextLink';

export function NotFoundPage() {
  const { t } = useTranslation();

  return (
    <Page
      headingId="not-found-heading"
      title={t('notFound.title')}
      description={t('notFound.body')}
      before={<p className="font-mono text-sm text-fg-muted">404</p>}
    >
      <p>
        <TextLink to="/" standalone>
          <ArrowLeft aria-hidden="true" className="size-4" />
          {t('notFound.backToInbox')}
        </TextLink>
      </p>
    </Page>
  );
}
