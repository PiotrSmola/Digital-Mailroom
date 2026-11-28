// Formatting used only by the Statistics view (the shared helpers are in lib/format.ts).
import { formatDuration, localeOf } from '../../lib/format';
import type { Language } from '../../lib/i18n';

const HOUR_MS = 60 * 60 * 1000;
const DAY_MS = 24 * HOUR_MS;

/**
 * A duration that may run into hours or days (the time to a decision waits for people):
 * `2 godz. 41 min`, `3 dni 4 godz.`; under an hour as `formatDuration` (`12 min 5 s`).
 * Rounded to the minute (hours) or the hour (days), so it reads at a glance.
 */
export function formatLongDuration(ms: number, language: Language): string {
  if (ms < HOUR_MS) return formatDuration(ms, language);
  const unit = (value: number, name: 'minute' | 'hour' | 'day') =>
    new Intl.NumberFormat(localeOf(language), { style: 'unit', unit: name, unitDisplay: 'short' }).format(value);
  if (ms < DAY_MS) {
    const totalMinutes = Math.round(ms / 60_000);
    const hours = Math.floor(totalMinutes / 60);
    const minutes = totalMinutes % 60;
    // 23 h 59.6 min rounds to a whole day.
    if (hours >= 24) return unit(1, 'day');
    return minutes ? `${unit(hours, 'hour')} ${unit(minutes, 'minute')}` : unit(hours, 'hour');
  }
  const totalHours = Math.round(ms / HOUR_MS);
  const days = Math.floor(totalHours / 24);
  const hours = totalHours % 24;
  return hours ? `${unit(days, 'day')} ${unit(hours, 'hour')}` : unit(days, 'day');
}

function utcDay(day: string): Date {
  return new Date(`${day}T00:00:00Z`);
}

/** A day without the year, for axis labels: `23 lis`, `23 Nov`. */
export function formatDayShort(day: string, language: Language): string {
  return new Intl.DateTimeFormat(localeOf(language), { timeZone: 'UTC', day: 'numeric', month: 'short' }).format(utcDay(day));
}

/** A day with its weekday, for the chart readout: `pon., 23 lis 2026`. */
export function formatDayLong(day: string, language: Language): string {
  return new Intl.DateTimeFormat(localeOf(language), {
    timeZone: 'UTC',
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  }).format(utcDay(day));
}

/** A number with at most one decimal (`11,6`). */
export function formatOneDecimal(value: number, language: Language): string {
  return new Intl.NumberFormat(localeOf(language), { maximumFractionDigits: 1 }).format(value);
}

/** Clean axis ticks from 0 to at least `max`: steps of 1, 2, 5 x 10^n, at most `count` steps. */
export function niceTicks(max: number, count = 4): number[] {
  if (max <= 0) return [0, 1];
  const rough = max / count;
  const magnitude = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 5, 10].map((factor) => factor * magnitude).find((candidate) => candidate >= rough) ?? 10 * magnitude;
  const wholeStep = Math.max(1, step);
  const top = Math.ceil(max / wholeStep) * wholeStep;
  const ticks: number[] = [];
  for (let value = 0; value <= top; value += wholeStep) ticks.push(value);
  return ticks;
}
