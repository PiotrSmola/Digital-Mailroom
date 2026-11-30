import { ChartColumn } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useSearchParams } from 'react-router';

import { apiUrl } from '../../api/http';
import { useCurrentUser } from '../../auth/session';
import { Page } from '../../components/Page';
import { Button } from '../../components/ui/Button';
import { cn } from '../../components/ui/cn';
import { buttonClasses } from '../../components/ui/styles';
import { EmptyState, ErrorState, LoadingState, Skeleton } from '../../components/ui/States';
import { formatDate, formatTime } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';
import { RangePicker } from './RangePicker';
import { rangeLength, readSelection, selectionParams, warsawToday, type DayRange, type Preset } from './range';
import { StageDurations } from './StageDurations';
import { SummaryTiles } from './SummaryTiles';
import { ThroughputSection } from './ThroughputChart';
import { useStats } from './useStats';

/**
 * Statistics, route `/stats`: the period's headline figures, daily throughput and the
 * mean duration of each stage. The period lives in the URL (`?range=7|30|90` or
 * `?from=&to=`); every block below the picker shows that one period.
 *
 * Reads `stats(range)` under `queryKeys.stats.range(range)`; live events refresh it at
 * most every 10 s. Charts have a text twin: the readout and the daily table for the
 * throughput, the table itself for the stage durations.
 */
export function StatsPage() {
  const { t } = useTranslation('stats');
  const user = useCurrentUser();
  const language = currentLanguage();
  const [params, setParams] = useSearchParams();
  const today = warsawToday();
  const selection = readSelection(params, today);
  const query = useStats(selection.range);
  const exportParams = new URLSearchParams({ from: selection.range.from, to: selection.range.to }).toString();
  const canExport = user.role === 'admin' || user.department === 'accounting';
  const stats = query.data?.stats;

  const choosePreset = (preset: Preset) => {
    setParams(selectionParams({ kind: 'preset', preset }));
  };
  const chooseCustom = (range: DayRange) => {
    setParams(selectionParams({ kind: 'custom', range }));
  };

  let content;
  if (query.isPending) {
    content = <StatsSkeleton label={t('loading')} />;
  } else if (!stats) {
    content = <ErrorState error={query.error} retrying={query.isFetching} onRetry={() => void query.refetch()} />;
  } else if (stats.received === 0 && !query.isPlaceholderData) {
    content = (
      <EmptyState
        icon={ChartColumn}
        title={t('empty.title')}
        body={t('empty.body')}
        action={
          selection.kind === 'preset' && selection.preset === 90 ? undefined : (
            <Button
              onClick={() => {
                choosePreset(90);
              }}
            >
              {t('empty.action')}
            </Button>
          )
        }
      />
    );
  } else {
    content = (
      <div
        aria-busy={query.isPlaceholderData || undefined}
        className={cn('flex flex-col gap-6 transition-opacity', query.isPlaceholderData && 'opacity-60')}
      >
        <SummaryTiles stats={stats} headingId="stats-summary-heading" />
        <ThroughputSection stats={stats} headingId="stats-throughput-heading" />
        <StageDurations stats={stats} headingId="stats-stages-heading" />
      </div>
    );
  }

  return (
    <Page headingId="stats-heading" title={t('title')} description={t('description')}>
      <div className="flex flex-col gap-3">
        <RangePicker
          // A new key when the URL changes the selection kind: the custom form opens or
          // closes with it (back/forward).
          key={selection.kind}
          selection={selection}
          today={today}
          onPreset={choosePreset}
          onCustom={chooseCustom}
        />
        <p className="flex flex-wrap gap-x-3 gap-y-1 text-sm text-fg-muted">
          <span className="font-medium text-fg">
            {t('range.shown', { from: formatDate(selection.range.from, language), to: formatDate(selection.range.to, language) })}
            {' · '}
            {t('range.days', { count: rangeLength(selection.range) })}
          </span>
          {query.dataUpdatedAt > 0 && stats ? (
            <span>{t('updated', { time: formatTime(new Date(query.dataUpdatedAt).toISOString(), language) })}</span>
          ) : null}
        </p>
        {canExport && (
          <div className="flex flex-wrap gap-2">
            <a className={buttonClasses({ variant: 'secondary', size: 'sm' })}
              href={apiUrl(`/api/exports/invoices.csv?${exportParams}`)}>
              {t('exportCsv')}
            </a>
            <a className={buttonClasses({ variant: 'secondary', size: 'sm' })}
              href={apiUrl(`/api/exports/invoices.xml?${exportParams}`)}>
              {t('exportXml')}
            </a>
          </div>
        )}
      </div>
      {query.isError && stats ? (
        <ErrorState error={query.error} retrying={query.isFetching} onRetry={() => void query.refetch()} />
      ) : null}
      {content}
    </Page>
  );
}

function StatsSkeleton({ label }: { label: string }) {
  return (
    <LoadingState label={label} className="gap-6">
      <div className="grid grid-cols-1 gap-3 min-[420px]:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5">
        {[0, 1, 2, 3, 4].map((tile) => (
          <div key={tile} className="flex flex-col gap-2 rounded-lg border border-border bg-surface px-4 py-3.5">
            <Skeleton className="h-4 w-2/3" />
            <Skeleton className="h-8 w-1/2" />
            <Skeleton className="h-4 w-3/4" />
          </div>
        ))}
      </div>
      <div className="flex flex-col gap-3 rounded-lg border border-border bg-surface p-5">
        <Skeleton className="h-6 w-48" />
        <Skeleton className="h-4 w-2/3" />
        <Skeleton className="h-56 w-full" />
      </div>
    </LoadingState>
  );
}
