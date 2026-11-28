// Every run of every stage, oldest first: what ran, which attempt, how it ended, how long
// it took and why it did not succeed. A table from 640 px, a list below.
import { CircleCheck, CircleMinus, CircleX, RotateCw, type LucideIcon } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import type { StageOutcome } from '../../api/enums';
import { cn } from '../../components/ui/cn';
import { Table, TableBody, TableCell, TableHead, TableHeaderCell, TableRow, TableScroller } from '../../components/ui/Table';
import { TONE_TEXT, type Tone } from '../../components/ui/tones';
import { useEnumLabel } from '../../lib/codes';
import { formatDateTime, formatDuration, formatTime, warsawDay } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';
import type { DetailDocument } from './fieldStates';
import { SectionHeading } from './SectionHeading';

const OUTCOME_STYLE: Record<StageOutcome, { tone: Tone; icon: LucideIcon }> = {
  ok: { tone: 'success', icon: CircleCheck },
  retry: { tone: 'warning', icon: RotateCw },
  failed: { tone: 'danger', icon: CircleX },
  skipped: { tone: 'neutral', icon: CircleMinus },
};

function Outcome({ outcome }: { outcome: StageOutcome }) {
  const label = useEnumLabel();
  const { tone, icon: Icon } = OUTCOME_STYLE[outcome];
  return (
    <span className={cn('inline-flex items-center gap-1.5 font-medium whitespace-nowrap', TONE_TEXT[tone])}>
      <Icon aria-hidden="true" className="size-4 shrink-0" />
      {label('StageOutcome', outcome)}
    </span>
  );
}

type Run = DetailDocument['stageRuns'][number];

function ErrorCell({ run }: { run: Run }) {
  const label = useEnumLabel();
  if (!run.errorCode) return <span className="text-fg-muted">—</span>;
  return (
    <span className="flex flex-col gap-0.5">
      <span className="text-fg">{label('StageErrorCode', run.errorCode)}</span>
      {/* Admins only: the English technical message, for diagnosis. */}
      {run.errorMessage ? (
        <span lang="en" className="font-mono text-[0.8125rem] [overflow-wrap:anywhere] text-fg-muted">
          {run.errorMessage}
        </span>
      ) : null}
    </span>
  );
}

export function StageHistory({ document }: { document: DetailDocument }) {
  const { t } = useTranslation('document');
  const label = useEnumLabel();
  const language = currentLanguage();
  const runs = document.stageRuns;
  const headingId = 'stage-history-heading';
  // Compared in Europe/Warsaw, the zone the times are shown in: near midnight the UTC date differs.
  const receivedDay = warsawDay(document.receivedAt);
  const sameDay = (run: Run) => warsawDay(run.startedAt) === receivedDay;
  const when = (run: Run) => (sameDay(run) ? formatTime(run.startedAt, language) : formatDateTime(run.startedAt, language));

  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-3">
      <div className="flex flex-col gap-1">
        <SectionHeading id={headingId} level={2}>
          {t('history.title')}
        </SectionHeading>
        <p className="text-sm text-fg-muted">{t('history.description')}</p>
      </div>
      {runs.length === 0 ? (
        <p className="rounded-lg border border-border bg-surface px-4 py-6 text-fg-muted">{t('history.empty')}</p>
      ) : (
        <>
          <TableScroller labelledBy={headingId} className="max-sm:hidden">
            <Table className="min-w-[44rem]">
              <TableHead>
                <TableRow>
                  <TableHeaderCell>{t('history.stage')}</TableHeaderCell>
                  <TableHeaderCell className="text-right">{t('history.attempt')}</TableHeaderCell>
                  <TableHeaderCell>{t('history.outcome')}</TableHeaderCell>
                  <TableHeaderCell>{t('history.started')}</TableHeaderCell>
                  <TableHeaderCell className="text-right">{t('history.duration')}</TableHeaderCell>
                  <TableHeaderCell>{t('history.error')}</TableHeaderCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {runs.map((run) => (
                  <TableRow key={run.id} className="align-top">
                    <TableCell className="whitespace-nowrap">
                      <span className="flex flex-col">
                        <span>{label('Stage', run.stage)}</span>
                        {run.model ? <span className="text-sm text-fg-muted">{t('history.model', { model: run.model })}</span> : null}
                      </span>
                    </TableCell>
                    <TableCell className="text-right tabular-nums">{run.attempt}</TableCell>
                    <TableCell>
                      <Outcome outcome={run.outcome} />
                    </TableCell>
                    <TableCell className="whitespace-nowrap tabular-nums">
                      <time dateTime={run.startedAt}>{when(run)}</time>
                    </TableCell>
                    <TableCell className="text-right whitespace-nowrap tabular-nums">{formatDuration(run.durationMs, language)}</TableCell>
                    <TableCell className="min-w-56">
                      <ErrorCell run={run} />
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableScroller>

          <ol aria-labelledby={headingId} className="flex flex-col divide-y divide-border rounded-lg border border-border bg-surface sm:hidden">
            {runs.map((run) => (
              <li key={run.id} className="flex flex-col gap-1.5 px-4 py-3">
                <div className="flex flex-wrap items-baseline justify-between gap-x-3">
                  <span className="font-medium text-fg">
                    {label('Stage', run.stage)}
                    <span className="font-normal text-fg-muted"> {t('history.attemptShort', { attempt: run.attempt })}</span>
                  </span>
                  <Outcome outcome={run.outcome} />
                </div>
                <p className="text-sm text-fg-muted tabular-nums">
                  {t('history.startedAndTook', { time: when(run), duration: formatDuration(run.durationMs, language) })}
                </p>
                {run.model ? <p className="text-sm text-fg-muted">{t('history.model', { model: run.model })}</p> : null}
                {run.errorCode ? (
                  <div className="text-sm">
                    <ErrorCell run={run} />
                  </div>
                ) : null}
              </li>
            ))}
          </ol>
        </>
      )}
    </section>
  );
}
