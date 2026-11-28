import { describe, expect, it } from 'vitest';

import {
  formatAmount,
  formatBytes,
  formatDate,
  formatDateTime,
  formatDecimal,
  formatDuration,
  formatRatio,
  warsawDay,
} from './format';

// Intl separates groups with a no-break space (U+00A0) or a narrow one (U+202F) in Polish.
const normalise = (text: string) => text.replace(/\s/g, ' ');

describe('formatAmount (decimal strings, never floats)', () => {
  it('formats PLN in Polish and English', () => {
    expect(normalise(formatAmount('3221.25', 'pl'))).toBe('3221,25 zł');
    expect(normalise(formatAmount('12840.00', 'pl'))).toBe('12 840,00 zł');
    expect(normalise(formatAmount('12840.00', 'en'))).toBe('PLN 12,840.00');
  });

  it('keeps every digit of amounts beyond float precision', () => {
    expect(normalise(formatAmount('12345678901234567.89', 'en'))).toBe('PLN 12,345,678,901,234,567.89');
    expect(normalise(formatAmount('0.10', 'pl'))).toBe('0,10 zł');
  });

  it('pads to two decimals and keeps the sign', () => {
    expect(normalise(formatAmount('5', 'pl'))).toBe('5,00 zł');
    expect(normalise(formatAmount('-12.5', 'en'))).toBe('-PLN 12.50');
    expect(normalise(formatAmount('-0.00', 'pl'))).toBe('0,00 zł');
  });

  it('returns anything that is not a decimal string unchanged', () => {
    expect(formatAmount('1e5', 'pl')).toBe('1e5');
    expect(formatAmount('', 'en')).toBe('');
  });
});

describe('formatDecimal', () => {
  it('keeps the given fraction digits (quantities, unit prices)', () => {
    expect(formatDecimal('2.5', 'pl')).toBe('2,5');
    expect(formatDecimal('0.125', 'en')).toBe('0.125');
    expect(formatDecimal('100', 'en')).toBe('100');
  });
});

describe('dates and times', () => {
  it('shows a calendar date as that day, whatever the time zone', () => {
    expect(normalise(formatDate('2026-11-23', 'pl'))).toBe('23 lis 2026');
    expect(normalise(formatDate('2026-01-01', 'en'))).toBe('1 Jan 2026');
  });

  it('shows instants in Europe/Warsaw', () => {
    // 23:30 UTC on 30 Nov is already 1 Dec in Warsaw (UTC+1).
    expect(normalise(formatDateTime('2026-11-30T23:30:00.000Z', 'pl'))).toBe('1 gru 2026, 00:30');
  });

  it('gives the Warsaw calendar day of an instant', () => {
    expect(warsawDay('2026-11-30T23:30:00.000Z')).toBe('2026-12-01');
    expect(warsawDay('2026-11-30T22:59:59.000Z')).toBe('2026-11-30');
    // Summer time (UTC+2).
    expect(warsawDay('2026-06-30T22:30:00.000Z')).toBe('2026-07-01');
  });

  it('returns invalid input unchanged', () => {
    expect(formatDate('23.11.2026', 'pl')).toBe('23.11.2026');
    expect(formatDateTime('soon', 'en')).toBe('soon');
  });
});

describe('sizes, durations, ratios', () => {
  it('formats file sizes in decimal units', () => {
    expect(normalise(formatBytes(512, 'en'))).toBe('512 byte');
    expect(normalise(formatBytes(36519, 'pl'))).toBe('36,5 kB');
    expect(normalise(formatBytes(378691, 'en'))).toBe('378.7 kB');
  });

  it('formats durations', () => {
    expect(normalise(formatDuration(176, 'en'))).toBe('176 ms');
    expect(normalise(formatDuration(3004, 'en'))).toBe('3 secs');
    expect(normalise(formatDuration(2900, 'pl'))).toBe('2,9 sek.');
    expect(normalise(formatDuration(125_000, 'en'))).toBe('2 mins 5 secs');
  });

  it('formats a ratio as a percentage, or null without a total', () => {
    expect(formatRatio(41, 45, 'en')).toBe('91.1%');
    expect(formatRatio(0, 0, 'pl')).toBeNull();
  });
});
