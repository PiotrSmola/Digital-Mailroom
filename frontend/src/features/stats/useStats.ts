import { keepPreviousData, useQuery } from '@tanstack/react-query';

import { gqlRequest } from '../../api/graphql';
import { queryKeys } from '../../api/queryKeys';
import type { DayRange } from './range';
import { StatsDocument, type StatsQuery } from './stats.generated';

export type StatsData = StatsQuery['stats'];

/**
 * `stats(range)`. Live events invalidate `['stats', ...]` at most every 10 s (the shared
 * live layer throttles it). A new range keeps the previous figures on screen, dimmed,
 * until its own arrive.
 */
export function useStats(range: DayRange) {
  return useQuery({
    queryKey: queryKeys.stats.range(range),
    queryFn: ({ signal }) => gqlRequest(StatsDocument, { range }, signal),
    placeholderData: keepPreviousData,
  });
}
