import { Hourglass } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { EmptyState } from './ui/States';

/** Stands in for a view that is not built yet. Remove it with the view's first commit. */
export function ViewPlaceholder() {
  const { t } = useTranslation();
  return <EmptyState icon={Hourglass} title={t('placeholder.body')} />;
}
