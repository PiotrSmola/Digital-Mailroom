// The range of days the Statistics view shows, kept in the URL so reload and back/forward
// keep it: `?range=7|30|90` (the last N days up to today) or `?from=YYYY-MM-DD&to=YYYY-MM-DD`.
// Days are Europe/Warsaw days, like every business date of the contract.

export const PRESETS = [7, 30, 90] as const;
export type Preset = (typeof PRESETS)[number];
export const DEFAULT_PRESET: Preset = 30;
/** The contract refuses longer ranges (`invalid_date_range`). */
export const MAX_RANGE_DAYS = 366;

const DAY_MS = 86_400_000;
const DATE = /^\d{4}-\d{2}-\d{2}$/;

export interface DayRange {
  from: string;
  to: string;
}

export type RangeSelection = { kind: 'preset'; preset: Preset; range: DayRange } | { kind: 'custom'; range: DayRange };

/** Today in Europe/Warsaw as `YYYY-MM-DD`. */
export function warsawToday(now: Date = new Date()): string {
  // en-CA formats dates as YYYY-MM-DD.
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Europe/Warsaw',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(now);
}

function toUtc(day: string): number {
  return Date.parse(`${day}T00:00:00Z`);
}

/** A real calendar day as `YYYY-MM-DD` (rejects 2026-02-30). */
export function isDay(value: string | null | undefined): value is string {
  if (!value || !DATE.test(value)) return false;
  const time = toUtc(value);
  return !Number.isNaN(time) && new Date(time).toISOString().slice(0, 10) === value;
}

export function addDays(day: string, days: number): string {
  return new Date(toUtc(day) + days * DAY_MS).toISOString().slice(0, 10);
}

/** Days in an inclusive range (one day: 1). */
export function rangeLength({ from, to }: DayRange): number {
  return Math.round((toUtc(to) - toUtc(from)) / DAY_MS) + 1;
}

export function presetRange(preset: Preset, today: string): DayRange {
  return { from: addDays(today, -(preset - 1)), to: today };
}

export type RangeProblem = 'fromRequired' | 'toRequired' | 'fromAfterTo' | 'tooLong';

/** Why a custom range cannot be asked for, or null when it can. */
export function rangeProblem(from: string, to: string): RangeProblem | null {
  if (!isDay(from)) return 'fromRequired';
  if (!isDay(to)) return 'toRequired';
  if (from > to) return 'fromAfterTo';
  if (rangeLength({ from, to }) > MAX_RANGE_DAYS) return 'tooLong';
  return null;
}

function isPreset(value: number): value is Preset {
  return (PRESETS as readonly number[]).includes(value);
}

/** The selection a URL asks for; anything invalid falls back to the default preset. */
export function readSelection(params: URLSearchParams, today: string): RangeSelection {
  const from = params.get('from');
  const to = params.get('to');
  if (from !== null && to !== null && rangeProblem(from, to) === null) {
    return { kind: 'custom', range: { from, to } };
  }
  const preset = Number(params.get('range'));
  const chosen = isPreset(preset) ? preset : DEFAULT_PRESET;
  return { kind: 'preset', preset: chosen, range: presetRange(chosen, today) };
}

/** URL parameters of a selection (the default preset has none). */
export function selectionParams(selection: { kind: 'preset'; preset: Preset } | { kind: 'custom'; range: DayRange }): URLSearchParams {
  if (selection.kind === 'custom') return new URLSearchParams({ from: selection.range.from, to: selection.range.to });
  if (selection.preset === DEFAULT_PRESET) return new URLSearchParams();
  return new URLSearchParams({ range: String(selection.preset) });
}
