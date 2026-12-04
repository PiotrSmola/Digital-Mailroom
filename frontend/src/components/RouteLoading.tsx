// What a lazily loaded view shows while its code arrives: the outline of a page (heading,
// a line of description, a block of content), faded in only after a moment so a fast
// load shows nothing at all instead of a flash.
import { useTranslation } from 'react-i18next';

import { LoadingState, Skeleton } from './ui/States';

export function RouteLoading() {
  const { t } = useTranslation();
  return (
    <LoadingState
      label={t('states.loadingView')}
      className="gap-4 opacity-0 animate-[dm-appear_200ms_ease-out_300ms_forwards]"
    >
      <Skeleton className="h-8 w-48" />
      <Skeleton className="h-5 w-80 max-w-full" />
      <Skeleton className="mt-4 h-48 w-full rounded-lg" />
    </LoadingState>
  );
}
