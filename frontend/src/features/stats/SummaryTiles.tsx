import { useTranslation } from 'react-i18next';

import type { Stage } from '../../api/enums';
import { formatCount, formatDuration, formatRatio } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';
import { formatOneDecimal } from './format';
import { rangeLength } from './range';
import type { StatsData } from './useStats';

/** The stages a document passes before a decision (export runs after approval). */
const STAGES_BEFORE_DECISION: readonly Stage[] = ['text', 'classify', 'extract', 'validate'];

interface Tile {
  key: string;
  label: string;
  value: string;
  detail: string;
  /** 0..1 for a thin meter under the value (ratios only). */
  share?: number | null;
}

/**
 * The headline figures of the period as stat tiles (a description list): received
 * documents, the automatic and manual shares, the failure rate and the mean processing
 * time. Each ratio shows the count out of the total next to the percentage.
 */
export function SummaryTiles({ stats, headingId }: { stats: StatsData; headingId: string }) {
  const { t } = useTranslation('stats');
  const language = currentLanguage();
  const days = rangeLength(stats.range);
  const manual = stats.manualReviewRate;
  const automatic = { count: manual.total - manual.count, total: manual.total };

  const ratioTile = (key: string, label: string, ratio: { count: number; total: number }, detailKey: 'summary.ofFinished' | 'summary.ofReceived'): Tile => {
    const percent = formatRatio(ratio.count, ratio.total, language);
    return {
      key,
      label,
      value: percent ?? '–',
      detail:
        percent === null
          ? t('summary.noData')
          : t(detailKey, { count: formatCount(ratio.count, language), total: formatCount(ratio.total, language) }),
      share: ratio.total > 0 ? ratio.count / ratio.total : null,
    };
  };

  const stageMeans = stats.stageDurations.filter((entry) => STAGES_BEFORE_DECISION.includes(entry.stage));
  const allMeasured = stageMeans.length > 0 && stageMeans.every((entry) => entry.meanMs !== null);
  const processingMs = stageMeans.reduce((sum, entry) => sum + (entry.meanMs ?? 0), 0);

  const tiles: Tile[] = [
    {
      key: 'received',
      label: t('summary.received'),
      value: formatCount(stats.received, language),
      detail: t('summary.receivedDetail', { average: formatOneDecimal(stats.received / days, language) }),
    },
    ratioTile('auto', t('summary.autoApproved'), automatic, 'summary.ofFinished'),
    ratioTile('manual', t('summary.manualReview'), manual, 'summary.ofFinished'),
    ratioTile('failure', t('summary.failureRate'), stats.failureRate, 'summary.ofReceived'),
    {
      key: 'time',
      label: t('summary.processingTime'),
      value: allMeasured ? formatDuration(processingMs, language) : '–',
      detail: allMeasured ? t('summary.processingTimeDetail') : t('summary.notAvailable'),
    },
  ];

  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-3">
      <h2 id={headingId} className="sr-only">
        {t('summary.heading')}
      </h2>
      <dl className="grid grid-cols-1 gap-3 min-[420px]:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5">
        {tiles.map((tile) => (
          <div
            key={tile.key}
            className="flex flex-col gap-1 rounded-lg border border-border bg-surface px-4 py-3.5 first:min-[420px]:max-lg:col-span-2"
          >
            {/* Two label lines in the five-column row, so the values line up. */}
            <dt className="text-sm font-medium text-fg-muted xl:min-h-10">{tile.label}</dt>
            <dd className="flex flex-col gap-1.5">
              <span className="text-[1.75rem] leading-9 font-semibold tracking-tight text-fg">{tile.value}</span>
              {tile.share !== undefined ? <Meter share={tile.share} /> : null}
              <span className="text-sm text-fg-muted">{tile.detail}</span>
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

/** A thin share bar: the accent on a lighter track of the same hue. Decorative (the text says it). */
function Meter({ share }: { share: number | null }) {
  const width = share === null ? 0 : Math.max(share > 0 ? 1.5 : 0, Math.min(100, share * 100));
  return (
    <span aria-hidden="true" className="relative block h-1.5 w-full overflow-hidden rounded-full bg-accent-subtle forced-colors:border forced-colors:border-[CanvasText]">
      <span className="absolute inset-y-0 left-0 rounded-full bg-accent forced-colors:bg-[CanvasText]" style={{ width: `${String(width)}%` }} />
    </span>
  );
}
