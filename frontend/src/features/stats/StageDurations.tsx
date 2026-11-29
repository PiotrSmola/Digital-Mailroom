// Mean stage duration: a table (stage, mean, runs) whose mean column carries a thin bar on
// one shared scale, so the slow stage stands out at a glance and every value is text.
import { useTranslation } from 'react-i18next';

import { Table, TableBody, TableCell, TableHead, TableHeaderCell, TableRow, TableScroller } from '../../components/ui/Table';
import { enumLabel } from '../../lib/codes';
import { formatCount, formatDuration } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';
import type { StatsData } from './useStats';

/** Tighter cells on phones, so the three columns fit 375 px without scrolling. */
const NARROW = 'max-sm:px-3';

export function StageDurations({ stats, headingId }: { stats: StatsData; headingId: string }) {
  const { t } = useTranslation('stats');
  const language = currentLanguage();
  const slowest = stats.stageDurations.reduce((top, entry) => Math.max(top, entry.meanMs ?? 0), 0);
  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-4">
      <div className="flex flex-col gap-1">
        <h2 id={headingId} className="text-lg font-semibold text-fg">
          {t('stages.heading')}
        </h2>
        <p className="text-fg-muted">{t('stages.description')}</p>
      </div>
      <TableScroller labelledBy={headingId}>
        <Table aria-labelledby={headingId}>
          <TableHead>
            <TableRow>
              <TableHeaderCell className={NARROW}>{t('stages.stage')}</TableHeaderCell>
              <TableHeaderCell className={`${NARROW} sm:w-1/2`}>{t('stages.mean')}</TableHeaderCell>
              <TableHeaderCell className={`${NARROW} text-right`}>{t('stages.runs')}</TableHeaderCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {stats.stageDurations.map((entry) => {
              const mean = entry.meanMs ?? null;
              const share = mean !== null && slowest > 0 ? mean / slowest : 0;
              return (
                <TableRow key={entry.stage}>
                  <TableHeaderCell scope="row" className={`${NARROW} whitespace-normal text-fg`}>
                    {enumLabel('Stage', entry.stage)}
                  </TableHeaderCell>
                  <TableCell className={NARROW}>
                    <div className="flex flex-col gap-1.5 sm:flex-row sm:items-center sm:gap-3">
                      <span className="min-w-16 tabular-nums">
                        {mean === null ? <span className="text-fg-muted">{t('stages.noRuns')}</span> : formatDuration(mean, language)}
                      </span>
                      <span aria-hidden="true" className="relative block h-2 w-full max-w-64 sm:flex-1">
                        {mean !== null ? (
                          <span
                            className="absolute inset-y-0 left-0 rounded-r-[4px] bg-accent forced-colors:bg-[CanvasText]"
                            style={{ width: `${String(Math.max(share * 100, 1))}%`, minWidth: '2px' }}
                          />
                        ) : null}
                      </span>
                    </div>
                  </TableCell>
                  <TableCell className={`${NARROW} text-right tabular-nums`}>{formatCount(entry.runs, language)}</TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </TableScroller>
    </section>
  );
}
