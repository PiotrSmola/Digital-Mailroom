import { useTranslation } from 'react-i18next';

import { Page } from '../../components/Page';
import { ViewPlaceholder } from '../../components/ViewPlaceholder';

/**
 * Inbox, route `/` (placeholder; see features/README.md).
 *
 * Reads `documents(filter, page, order)` with `totalCount` and `statusCounts` under
 * `queryKeys.documents.list(variables)`; uploads with `uploadDocument` (button and drag
 * and drop); `document.*` events refresh the list. Texts: the `inbox` namespace.
 */
export function InboxPage() {
  const { t } = useTranslation('inbox');
  return (
    <Page headingId="inbox-heading" title={t('title')} description={t('description')}>
      <ViewPlaceholder />
    </Page>
  );
}
