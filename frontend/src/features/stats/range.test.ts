import { describe, expect, it } from 'vitest';

import { niceTicks } from './format';
import { addDays, isDay, presetRange, rangeLength, rangeProblem, readSelection, selectionParams, warsawToday } from './range';

describe('stats range', () => {
  it('takes "today" in Europe/Warsaw, not UTC', () => {
    // 23:30 UTC on 22 Nov is already 23 Nov in Warsaw (UTC+1).
    expect(warsawToday(new Date('2026-11-22T23:30:00Z'))).toBe('2026-11-23');
    expect(warsawToday(new Date('2026-11-22T22:30:00Z'))).toBe('2026-11-22');
    // Summer time (UTC+2).
    expect(warsawToday(new Date('2026-06-30T22:30:00Z'))).toBe('2026-07-01');
  });

  it('counts days inclusively and across month ends', () => {
    expect(presetRange(30, '2026-11-23')).toEqual({ from: '2026-10-25', to: '2026-11-23' });
    expect(presetRange(7, '2026-03-02')).toEqual({ from: '2026-02-24', to: '2026-03-02' });
    expect(rangeLength({ from: '2026-11-23', to: '2026-11-23' })).toBe(1);
    expect(rangeLength({ from: '2026-10-25', to: '2026-11-23' })).toBe(30);
    expect(addDays('2026-12-31', 1)).toBe('2027-01-01');
  });

  it('accepts only real calendar days', () => {
    expect(isDay('2026-02-28')).toBe(true);
    expect(isDay('2026-02-30')).toBe(false);
    expect(isDay('2026-2-1')).toBe(false);
    expect(isDay('')).toBe(false);
  });

  it('checks a custom range the way the contract does (from <= to, at most 366 days)', () => {
    expect(rangeProblem('', '2026-11-23')).toBe('fromRequired');
    expect(rangeProblem('2026-11-01', '')).toBe('toRequired');
    expect(rangeProblem('2026-11-23', '2026-11-01')).toBe('fromAfterTo');
    expect(rangeProblem('2025-11-22', '2026-11-23')).toBe('tooLong');
    expect(rangeProblem('2025-11-23', '2026-11-23')).toBeNull(); // 366 days
  });

  it('reads the selection from the URL and falls back to the last 30 days', () => {
    const today = '2026-11-23';
    expect(readSelection(new URLSearchParams(), today)).toEqual({
      kind: 'preset',
      preset: 30,
      range: { from: '2026-10-25', to: today },
    });
    expect(readSelection(new URLSearchParams('range=7'), today)).toMatchObject({ kind: 'preset', preset: 7 });
    expect(readSelection(new URLSearchParams('range=12'), today)).toMatchObject({ kind: 'preset', preset: 30 });
    expect(readSelection(new URLSearchParams('from=2026-11-01&to=2026-11-10'), today)).toEqual({
      kind: 'custom',
      range: { from: '2026-11-01', to: '2026-11-10' },
    });
    expect(readSelection(new URLSearchParams('from=2026-11-10&to=2026-11-01'), today)).toMatchObject({ kind: 'preset', preset: 30 });
  });

  it('writes the selection back to the URL (the default needs no parameter)', () => {
    expect(selectionParams({ kind: 'preset', preset: 30 }).toString()).toBe('');
    expect(selectionParams({ kind: 'preset', preset: 90 }).toString()).toBe('range=90');
    expect(selectionParams({ kind: 'custom', range: { from: '2026-11-01', to: '2026-11-10' } }).toString()).toBe(
      'from=2026-11-01&to=2026-11-10',
    );
  });
});

describe('niceTicks', () => {
  it('gives clean steps from zero up to at least the maximum', () => {
    expect(niceTicks(24)).toEqual([0, 10, 20, 30]);
    expect(niceTicks(17)).toEqual([0, 5, 10, 15, 20]);
    expect(niceTicks(3)).toEqual([0, 1, 2, 3]);
    expect(niceTicks(0)).toEqual([0, 1]);
    expect(niceTicks(348)).toEqual([0, 100, 200, 300, 400]);
  });
});
