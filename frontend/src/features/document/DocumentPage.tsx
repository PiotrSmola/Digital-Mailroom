import { useTranslation } from 'react-i18next';
import { useParams } from 'react-router';

import { Page } from '../../components/Page';
import { ViewPlaceholder } from '../../components/ViewPlaceholder';

/** URL parameters of the document route (`/documents/:id`). */
export type DocumentRouteParams = 'id';

/**
 * Document details, route `/documents/:id` (placeholder; see features/README.md).
 *
 * Reads `document(id)` under `queryKeys.documents.detail(id)` (data = the GraphQL result
 * `{ document }`, so live events can compare versions); acts through `useDocumentAction`
 * with the version it shows; `useDocumentRemoved(id)` tells "no longer available" from
 * "not found". Texts: the `document` namespace.
 */
export function DocumentPage() {
  const { t } = useTranslation('document');
  const { id = '' } = useParams<DocumentRouteParams>();
  return (
    <Page headingId="document-heading" title={t('title')} description={t('description')}>
      <p className="font-mono text-sm break-all text-fg-muted">{id}</p>
      <ViewPlaceholder />
    </Page>
  );
}
