import { useTranslation } from 'react-i18next';

import { Page } from '../../components/Page';
import { ViewPlaceholder } from '../../components/ViewPlaceholder';

/**
 * Statistics, route `/stats` (placeholder; see features/README.md).
 *
 * Reads `stats(range)` under `queryKeys.stats.range(range)`; live events refresh it at
 * most every 10 s. Texts: the `stats` namespace.
 */
export function StatsPage() {
  const { t } = useTranslation('stats');
  return (
    <Page headingId="stats-heading" title={t('title')} description={t('description')}>
      <ViewPlaceholder />
    </Page>
  );
}
