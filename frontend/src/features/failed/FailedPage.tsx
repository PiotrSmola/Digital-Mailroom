import { useTranslation } from 'react-i18next';

import { Page } from '../../components/Page';
import { ViewPlaceholder } from '../../components/ViewPlaceholder';

/**
 * Errors, route `/failed` (placeholder; see features/README.md).
 *
 * Reads `failedDocuments(page)` under `queryKeys.failed.list(variables)` (`failure.stage`,
 * `failure.errorCode`); acts with `retry` and `reject` through `useDocumentAction`.
 * Texts: the `failed` namespace.
 */
export function FailedPage() {
  const { t } = useTranslation('failed');
  return (
    <Page headingId="failed-heading" title={t('title')} description={t('description')}>
      <ViewPlaceholder />
    </Page>
  );
}
