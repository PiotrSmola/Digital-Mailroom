// Daily throughput: received documents as columns (the inflow, in a recessive grey) and
// approved documents as a line (the outflow, in the accent), on one axis. Above the plot a
// readout names both series (the legend) and gives every value of the active day; hover,
// touch and the arrow keys pick the day. The same numbers are in the table below it.
import { ChevronDown, ChevronUp } from 'lucide-react';
import { useId, useLayoutEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react';
import { useTranslation } from 'react-i18next';

import { Button } from '../../components/ui/Button';
import { Table, TableBody, TableCell, TableHead, TableHeaderCell, TableRow, TableScroller } from '../../components/ui/Table';
import { formatCount, formatDate } from '../../lib/format';
import { currentLanguage, type Language } from '../../lib/i18n';
import { formatDayLong, formatDayShort, niceTicks } from './format';
import type { StatsData } from './useStats';

type Day = StatsData['throughput'][number];

const PLOT_HEIGHT = 200;
const TOP = 10;
const AXIS_BAND = 28;
const LEFT = 36;
const RIGHT = 8;
const MAX_COLUMN = 20;
const GAP = 2;
const MIN_LABEL_SPACING = 64;

/** The width of an element, following resizes (a fixed guess where ResizeObserver is missing). */
function useWidth<T extends HTMLElement>(fallback: number) {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(fallback);
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element || typeof ResizeObserver === 'undefined') return;
    // Measured before the first paint: the guess would otherwise widen a narrow page for a
    // frame (the observer reports only after layout).
    const measured = Math.floor(element.clientWidth);
    if (measured > 0) setWidth(measured);
    const observer = new ResizeObserver(([entry]) => {
      if (entry) setWidth(Math.floor(entry.contentRect.width));
    });
    observer.observe(element);
    return () => {
      observer.disconnect();
    };
  }, []);
  return [ref, width] as const;
}

export function ThroughputSection({ stats, headingId }: { stats: StatsData; headingId: string }) {
  const { t } = useTranslation('stats');
  const language = currentLanguage();
  const days = stats.throughput;
  const totals = days.reduce(
    (sum, day) => ({
      received: sum.received + day.received,
      approved: sum.approved + day.approved,
      rejected: sum.rejected + day.rejected,
      failed: sum.failed + day.failed,
    }),
    { received: 0, approved: 0, rejected: 0, failed: 0 },
  );
  const peak = days.reduce<Day | undefined>((best, day) => (best === undefined || day.received > best.received ? day : best), undefined);

  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-4 rounded-lg border border-border bg-surface p-4 sm:p-5">
      <div className="flex flex-col gap-1">
        <h2 id={headingId} className="text-lg font-semibold text-fg">
          {t('throughput.heading')}
        </h2>
        <p className="text-fg-muted">
          {peak
            ? t('throughput.summary', {
                received: formatCount(totals.received, language),
                approved: formatCount(totals.approved, language),
                rejected: formatCount(totals.rejected, language),
                failed: formatCount(totals.failed, language),
                peak: formatCount(peak.received, language),
                peakDay: formatDate(peak.date, language),
              })
            : t('throughput.description')}
        </p>
      </div>
      {/* A new period starts again at its last day. */}
      <ThroughputChart key={`${stats.range.from}/${stats.range.to}`} days={days} language={language} />
      <ThroughputTable stats={stats} totals={totals} language={language} />
    </section>
  );
}

/**
 * A finger, or a pen touching the screen: it has no hover, so the day it lifts on is
 * picked. A mouse, and a pen hovering above the screen, only preview.
 */
const inContact = (event: PointerEvent) =>
  event.pointerType === 'touch' || (event.pointerType === 'pen' && event.buttons !== 0);

function ThroughputChart({ days, language }: { days: readonly Day[]; language: Language }) {
  const { t } = useTranslation('stats');
  const [frameRef, width] = useWidth<HTMLDivElement>(640);
  const [hovered, setHovered] = useState<number | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  // A touch (or pen press) in progress on the plot: it picks its day when it lifts.
  const pressed = useRef(false);

  const count = days.length;
  const last = count - 1;
  const active = Math.min(hovered ?? selected ?? last, last);
  const activeDay = days[active];

  const plotWidth = Math.max(1, width - LEFT - RIGHT);
  const band = plotWidth / Math.max(1, count);
  // At most two thirds of a day's band: the air between columns keeps the chart light.
  const column = Math.max(1, Math.min(MAX_COLUMN, band - GAP, band * 0.66));
  const max = days.reduce((top, day) => Math.max(top, day.received, day.approved), 0);
  const ticks = niceTicks(max);
  const top = ticks[ticks.length - 1] ?? 1;
  const y = (value: number) => TOP + PLOT_HEIGHT - (value / top) * PLOT_HEIGHT;
  const x = (index: number) => LEFT + band * index + band / 2;
  const height = TOP + PLOT_HEIGHT + AXIS_BAND;

  // Every n-th day is labelled, counted back from the last day, so the last is always there.
  const labelEvery = Math.max(1, Math.ceil(MIN_LABEL_SPACING / band));
  const labelled = days
    .map((_, index) => index)
    .filter((index) => (last - index) % labelEvery === 0 && x(index) - LEFT >= MIN_LABEL_SPACING / 2 - band / 2);

  const linePath = days
    .map((day, index) => `${index === 0 ? 'M' : 'L'}${x(index).toFixed(1)},${y(day.approved).toFixed(1)}`)
    .join(' ');

  const dayValues = (day: Day) =>
    t('throughput.dayValues', {
      day: formatDayLong(day.date, language),
      received: formatCount(day.received, language),
      approved: formatCount(day.approved, language),
      rejected: formatCount(day.rejected, language),
      failed: formatCount(day.failed, language),
    });

  const pick = (index: number) => {
    setSelected(Math.max(0, Math.min(last, index)));
  };

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const moves: Record<string, number> = {
      ArrowLeft: active - 1,
      ArrowRight: active + 1,
      Home: 0,
      End: last,
      PageUp: active - 7,
      PageDown: active + 7,
    };
    const target = moves[event.key];
    if (target === undefined) return;
    event.preventDefault();
    setHovered(null);
    pick(target);
  };

  // A mouse previews the day under it and lets go when it leaves. A touch previews while
  // the finger is down and picks the day it lifts on, which then stays like an arrow key
  // move; a touch the browser takes over for scrolling (`pointercancel`) picks nothing.
  const dayAt = (event: PointerEvent<SVGSVGElement>) => {
    const box = event.currentTarget.getBoundingClientRect();
    return Math.max(0, Math.min(last, Math.floor((event.clientX - box.left - LEFT) / band)));
  };
  const onPointerDown = (event: PointerEvent<SVGSVGElement>) => {
    pressed.current = inContact(event);
    setHovered(dayAt(event));
  };
  const onPointerMove = (event: PointerEvent<SVGSVGElement>) => {
    setHovered(dayAt(event));
  };
  const onPointerUp = (event: PointerEvent<SVGSVGElement>) => {
    if (!pressed.current) return;
    pressed.current = false;
    setHovered(null);
    pick(dayAt(event));
  };
  const onPointerCancel = () => {
    pressed.current = false;
    setHovered(null);
  };

  return (
    <div className="flex flex-col gap-3">
      {activeDay ? (
        <div className="flex flex-wrap items-baseline gap-x-5 gap-y-1 text-sm">
          <span className="w-full font-medium text-fg sm:w-auto">{formatDayLong(activeDay.date, language)}</span>
          <ReadoutValue swatch="column" label={t('throughput.received')} value={formatCount(activeDay.received, language)} />
          <ReadoutValue swatch="line" label={t('throughput.approved')} value={formatCount(activeDay.approved, language)} />
          <ReadoutValue label={t('throughput.rejected')} value={formatCount(activeDay.rejected, language)} />
          <ReadoutValue label={t('throughput.failed')} value={formatCount(activeDay.failed, language)} />
        </div>
      ) : null}
      {/* A slider over the days: the arrow keys move the active day, and the slider's
          value text reads that day's numbers (the same as the readout above). */}
      <div
        ref={frameRef}
        role="slider"
        aria-label={t('throughput.chartLabel')}
        aria-valuemin={1}
        aria-valuemax={count}
        aria-valuenow={active + 1}
        aria-valuetext={activeDay ? dayValues(activeDay) : undefined}
        tabIndex={0}
        onKeyDown={onKeyDown}
        className="-mx-1 rounded-md px-1"
      >
        <svg
          aria-hidden="true"
          width={width}
          height={height}
          className="block touch-pan-y overflow-visible select-none"
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerCancel={onPointerCancel}
          onPointerLeave={() => {
            if (!pressed.current) setHovered(null);
          }}
        >
          {/* Horizontal hairlines at clean values; the zero line is the baseline. */}
          {ticks.map((tick) => (
            <g key={tick}>
              <line x1={LEFT} x2={width - RIGHT} y1={y(tick)} y2={y(tick)} stroke="var(--dm-color-border)" strokeWidth={1} shapeRendering="crispEdges" />
              <text x={LEFT - 8} y={y(tick)} dy="0.32em" textAnchor="end" className="fill-fg-muted text-xs tabular-nums">
                {formatCount(tick, language)}
              </text>
            </g>
          ))}
          {/* The active day: a hairline across the plot. */}
          <line
            x1={x(active)}
            x2={x(active)}
            y1={TOP}
            y2={TOP + PLOT_HEIGHT}
            stroke="var(--dm-color-text-muted)"
            strokeWidth={1}
            shapeRendering="crispEdges"
          />
          {days.map((day, index) =>
            day.received > 0 ? (
              <path
                key={day.date}
                d={columnPath(x(index) - column / 2, y(day.received), column, TOP + PLOT_HEIGHT - y(day.received))}
                fill={index === active ? 'var(--dm-color-text-muted)' : 'var(--dm-color-border-strong)'}
              />
            ) : null,
          )}
          {/* The approved line, with a surface-coloured halo where it crosses the columns. */}
          <path d={linePath} fill="none" stroke="var(--dm-color-surface)" strokeWidth={6} strokeLinejoin="round" strokeLinecap="round" />
          <path d={linePath} fill="none" stroke="var(--dm-color-accent)" strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
          {activeDay ? (
            <circle cx={x(active)} cy={y(activeDay.approved)} r={4.5} fill="var(--dm-color-accent)" stroke="var(--dm-color-surface)" strokeWidth={2} />
          ) : null}
          {labelled.map((index) => {
            const day = days[index];
            if (!day) return null;
            const anchor = x(index) + MIN_LABEL_SPACING / 2 > width ? 'end' : 'middle';
            return (
              <text
                key={day.date}
                x={anchor === 'end' ? Math.min(x(index) + band / 2, width - RIGHT) : x(index)}
                y={TOP + PLOT_HEIGHT + 18}
                textAnchor={anchor}
                className="fill-fg-muted text-xs"
              >
                {formatDayShort(day.date, language)}
              </text>
            );
          })}
        </svg>
      </div>
    </div>
  );
}

/** A column with a 4 px rounded data end and a square foot on the baseline. */
function columnPath(left: number, top: number, width: number, height: number): string {
  const radius = Math.min(4, width / 2, height);
  const n = (value: number) => value.toFixed(2);
  const right = left + width;
  const bottom = top + height;
  return [
    `M${n(left)},${n(bottom)}`,
    `V${n(top + radius)}`,
    `Q${n(left)},${n(top)} ${n(left + radius)},${n(top)}`,
    `H${n(right - radius)}`,
    `Q${n(right)},${n(top)} ${n(right)},${n(top + radius)}`,
    `V${n(bottom)}`,
    'Z',
  ].join(' ');
}

function ReadoutValue({ swatch, label, value }: { swatch?: 'column' | 'line'; label: string; value: string }) {
  return (
    <span className="inline-flex items-baseline gap-1.5">
      {swatch === 'column' ? (
        <span aria-hidden="true" className="inline-block size-2.5 self-center rounded-[2px] bg-border-strong" />
      ) : swatch === 'line' ? (
        <span aria-hidden="true" className="inline-block h-0.5 w-3.5 self-center rounded-full bg-accent" />
      ) : null}
      <span className="text-fg-muted">{label}</span>
      <span className="font-semibold text-fg tabular-nums">{value}</span>
    </span>
  );
}

interface Totals {
  received: number;
  approved: number;
  rejected: number;
  failed: number;
}

/** Every day's numbers as a real table, behind a disclosure button (it can be 366 rows). */
function ThroughputTable({ stats, totals, language }: { stats: StatsData; totals: Totals; language: Language }) {
  const { t } = useTranslation('stats');
  const [open, setOpen] = useState(false);
  const tableId = useId();
  const captionId = useId();
  const numeric = 'text-right tabular-nums';
  return (
    <div className="flex flex-col gap-3">
      <div>
        <Button
          variant="ghost"
          icon={open ? ChevronUp : ChevronDown}
          aria-expanded={open}
          aria-controls={tableId}
          onClick={() => {
            setOpen((value) => !value);
          }}
          className="-ml-3"
        >
          {open ? t('throughput.hideTable') : t('throughput.showTable')}
        </Button>
      </div>
      <div id={tableId} hidden={!open}>
        <TableScroller labelledBy={captionId} className="max-h-[28rem] overflow-y-auto">
          <Table>
            <caption id={captionId} className="sr-only">
              {t('throughput.tableCaption', { from: formatDate(stats.range.from, language), to: formatDate(stats.range.to, language) })}
            </caption>
            <TableHead className="sticky top-0">
              <TableRow>
                <TableHeaderCell>{t('throughput.day')}</TableHeaderCell>
                <TableHeaderCell className="text-right">{t('throughput.received')}</TableHeaderCell>
                <TableHeaderCell className="text-right">{t('throughput.approved')}</TableHeaderCell>
                <TableHeaderCell className="text-right">{t('throughput.rejected')}</TableHeaderCell>
                <TableHeaderCell className="text-right">{t('throughput.failed')}</TableHeaderCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {stats.throughput.map((day) => (
                <TableRow key={day.date}>
                  <TableHeaderCell scope="row" className="font-normal text-fg">
                    <time dateTime={day.date}>{formatDayLong(day.date, language)}</time>
                  </TableHeaderCell>
                  <TableCell className={numeric}>{formatCount(day.received, language)}</TableCell>
                  <TableCell className={numeric}>{formatCount(day.approved, language)}</TableCell>
                  <TableCell className={numeric}>{formatCount(day.rejected, language)}</TableCell>
                  <TableCell className={numeric}>{formatCount(day.failed, language)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
            <tfoot className="border-t border-border-strong bg-surface-muted">
              <TableRow>
                <TableHeaderCell scope="row" className="text-fg">
                  {t('throughput.total')}
                </TableHeaderCell>
                <TableCell className={`${numeric} font-semibold`}>{formatCount(totals.received, language)}</TableCell>
                <TableCell className={`${numeric} font-semibold`}>{formatCount(totals.approved, language)}</TableCell>
                <TableCell className={`${numeric} font-semibold`}>{formatCount(totals.rejected, language)}</TableCell>
                <TableCell className={`${numeric} font-semibold`}>{formatCount(totals.failed, language)}</TableCell>
              </TableRow>
            </tfoot>
          </Table>
        </TableScroller>
      </div>
    </div>
  );
}
