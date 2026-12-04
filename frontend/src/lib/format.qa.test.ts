// QA: formatting of contract values: amounts exactly (never through a float), dates and
// instants in Polish and English, and the sentences for statuses, errors and findings.
import { describe, expect, it } from 'vitest';

import { DOCUMENT_STATUSES } from '../api/enums';
import { ApiError } from '../api/errors';
import { ERROR_CODES } from '../api/types';
import { enumLabel, errorMessage, findingMessage, formatFindingParams } from './codes';
import { formatAmount, formatBytes, formatCount, formatDate, formatDateTime, formatDecimal, formatDuration, formatRatio, formatTime } from './format';
import i18n, { LANGUAGES, type Language } from './i18n';
import readme from '@contract/README.md?raw';
import { SCHEMA_ENUMS, UNSUPPORTED_VARIANTS } from '../api/enums';

const flat = (text: string) => text.replace(/\s/g, ' ');

describe('amounts are exact', () => {
  it.each([
    ['12345678901234567.89', 'PLN 12,345,678,901,234,567.89', '12 345 678 901 234 567,89 zł'],
    ['9007199254740993.01', 'PLN 9,007,199,254,740,993.01', '9 007 199 254 740 993,01 zł'], // above 2^53
    ['0.10', 'PLN 0.10', '0,10 zł'],
    ['0.01', 'PLN 0.01', '0,01 zł'],
    ['100000000000000000000000000000.99', 'PLN 100,000,000,000,000,000,000,000,000,000.99', '100 000 000 000 000 000 000 000 000 000,99 zł'],
    ['1234.5', 'PLN 1,234.50', '1234,50 zł'],
    ['1000000', 'PLN 1,000,000.00', '1 000 000,00 zł'],
    ['007.50', 'PLN 7.50', '7,50 zł'],
    ['-9007199254740993.99', '-PLN 9,007,199,254,740,993.99', '-9 007 199 254 740 993,99 zł'],
    ['  12.50  ', 'PLN 12.50', '12,50 zł'],
  ])('%s', (value, english, polish) => {
    expect(flat(formatAmount(value, 'en'))).toBe(english);
    expect(flat(formatAmount(value, 'pl'))).toBe(polish);
  });

  it('keeps more than two decimals as given instead of rounding (0.995, 0.005)', () => {
    expect(flat(formatAmount('0.995', 'en'))).toBe('PLN 0.995');
    expect(flat(formatAmount('0.005', 'pl'))).toBe('0,005 zł');
  });

  it('property: the digits of the output are exactly the digits of the input (padded), for random decimals', () => {
    let seed = 20261123;
    const next = () => {
      seed = (seed * 1664525 + 1013904223) % 4294967296;
      return seed;
    };
    for (let i = 0; i < 300; i++) {
      const integerDigits = 1 + (next() % 24);
      let integer = String(1 + (next() % 9));
      for (let d = 1; d < integerDigits; d++) integer += String(next() % 10);
      const fraction = next() % 3 === 0 ? '' : String(next() % 10) + (next() % 2 ? String(next() % 10) : '');
      const value = `${next() % 5 === 0 ? '-' : ''}${integer}${fraction ? `.${fraction}` : ''}`;
      const expectedDigits = integer + (fraction || '').padEnd(2, '0');
      for (const language of LANGUAGES) {
        const out = formatAmount(value, language);
        expect(out.replace(/\D/g, ''), `${value} ${language}`).toBe(expectedDigits);
        expect(out).not.toMatch(/e\+|NaN|Infinity|undefined/i);
      }
    }
  });

  it('negative zero is shown without a sign', () => {
    expect(flat(formatAmount('-0', 'en'))).toBe('PLN 0.00');
    expect(flat(formatAmount('-0.00', 'pl'))).toBe('0,00 zł');
  });

  it('another currency follows its own layout and keeps the digits', () => {
    expect(flat(formatAmount('1234567.89', 'pl', 'EUR'))).toBe('1 234 567,89 €');
    expect(flat(formatAmount('1234567.89', 'en', 'EUR'))).toBe('€1,234,567.89');
  });

  it.each(['', ' ', '1e5', '1,5', '1.2.3', '+5', '.5', '5.', 'abc', '١٢٣', '１２３', 'NaN', '0x10', '1 000'])('%j is returned unchanged', (value) => {
    expect(formatAmount(value, 'pl')).toBe(value);
    expect(formatDecimal(value, 'en')).toBe(value);
  });

  it('decimal quantities and unit prices keep their digits too', () => {
    expect(formatDecimal('0.125', 'pl')).toBe('0,125');
    expect(formatDecimal('12345678901234567.123456', 'en')).toBe('12,345,678,901,234,567.123456');
    expect(formatDecimal('2.5', 'en', { minimumFractionDigits: 2 })).toBe('2.50');
  });
});

describe('counts, ratios, sizes, durations', () => {
  it('counts group like the language', () => {
    expect(flat(formatCount(1234567, 'pl'))).toBe('1 234 567');
    expect(formatCount(1234567, 'en')).toBe('1,234,567');
    expect(formatCount(0, 'pl')).toBe('0');
  });

  it('ratios', () => {
    expect(formatRatio(1, 3, 'pl')).toBe('33,3%');
    expect(formatRatio(1, 3, 'en')).toBe('33.3%');
    expect(formatRatio(5, 5, 'en')).toBe('100%');
    expect(formatRatio(0, 10, 'en')).toBe('0%');
    expect(formatRatio(1, -1, 'en')).toBeNull();
  });

  it('byte sizes at the unit boundaries', () => {
    expect(flat(formatBytes(0, 'en'))).toBe('0 byte');
    expect(flat(formatBytes(999, 'en'))).toBe('999 byte');
    expect(flat(formatBytes(1000, 'en'))).toBe('1 kB');
    expect(flat(formatBytes(10 * 1024 * 1024, 'pl'))).toBe('10,5 MB');
    expect(flat(formatBytes(5_000_000_000, 'en'))).toBe('5 GB');
  });

  it('a size just under 1 MB is not shown as 1000 kB', () => {
    expect(formatBytes(999_999, 'en')).not.toMatch(/1,?\s?000\s?kB/);
  });

  it('durations', () => {
    expect(flat(formatDuration(0, 'en'))).toBe('0 ms');
    expect(flat(formatDuration(999, 'pl'))).toBe('999 ms');
    expect(flat(formatDuration(60_000, 'en'))).toBe('1 min');
    expect(flat(formatDuration(3_600_000, 'en'))).toBe('60 mins');
  });

  it('a duration just under a full minute does not show 60 seconds', () => {
    expect(flat(formatDuration(119_600, 'en'))).not.toMatch(/60 sec/);
  });

  it('59.96 s is not shown as 60 seconds', () => {
    expect(flat(formatDuration(59_960, 'en'))).not.toMatch(/^60 /);
  });
});

describe('dates and instants', () => {
  it.each([
    ['2026-01-05', '5 sty 2026', '5 Jan 2026'],
    ['2026-05-09', '9 maj 2026', '9 May 2026'],
    ['2026-10-31', '31 paź 2026', '31 Oct 2026'],
    ['2028-02-29', '29 lut 2028', '29 Feb 2028'],
    ['2026-12-31', '31 gru 2026', '31 Dec 2026'],
  ])('%s', (value, polish, english) => {
    expect(flat(formatDate(value, 'pl'))).toBe(polish);
    expect(flat(formatDate(value, 'en'))).toBe(english);
  });

  it('does not depend on the time zone of the machine', () => {
    // 1 Jan 00:00 UTC is 31 Dec in the Americas: a calendar date must stay the day it says.
    expect(flat(formatDate('2026-01-01', 'en'))).toBe('1 Jan 2026');
  });

  it('an impossible calendar date is returned unchanged (2026-02-30)', () => {
    expect(formatDate('2026-02-30', 'en')).toBe('2026-02-30');
  });

  it('an impossible month is returned unchanged (2026-13-01)', () => {
    expect(formatDate('2026-13-01', 'pl')).toBe('2026-13-01');
  });

  it.each(['', '2026-1-5', '5.01.2026', '2026-01-05T00:00:00Z', 'soon'])('a date written as %j is returned unchanged', (value) => {
    expect(formatDate(value, 'pl')).toBe(value);
  });

  it('instants are shown in Europe/Warsaw, winter and summer time', () => {
    expect(flat(formatDateTime('2026-01-15T10:30:00.000Z', 'en'))).toBe('15 Jan 2026, 11:30');
    expect(flat(formatDateTime('2026-07-15T10:30:00.000Z', 'en'))).toBe('15 Jul 2026, 12:30');
  });

  it('around the clock changes (29 Mar and 25 Oct 2026)', () => {
    expect(flat(formatDateTime('2026-03-29T00:59:00.000Z', 'en'))).toBe('29 Mar 2026, 01:59');
    expect(flat(formatDateTime('2026-03-29T01:00:00.000Z', 'en'))).toBe('29 Mar 2026, 03:00');
    expect(flat(formatDateTime('2026-10-25T00:59:00.000Z', 'en'))).toBe('25 Oct 2026, 02:59');
    expect(flat(formatDateTime('2026-10-25T01:00:00.000Z', 'en'))).toBe('25 Oct 2026, 02:00');
  });

  it('the day changes at Warsaw midnight, not at UTC midnight', () => {
    expect(flat(formatDateTime('2026-06-15T21:59:00.000Z', 'pl'))).toBe('15 cze 2026, 23:59');
    expect(flat(formatDateTime('2026-06-15T22:00:00.000Z', 'pl'))).toBe('16 cze 2026, 00:00');
  });

  it('accepts the contract format (RFC 3339 with milliseconds) and an offset', () => {
    expect(flat(formatDateTime('2026-11-23T10:41:07.212Z', 'pl'))).toBe('23 lis 2026, 11:41');
    expect(flat(formatDateTime('2026-11-23T11:41:07.212+01:00', 'pl'))).toBe('23 lis 2026, 11:41');
  });

  it('times include seconds and use the 24-hour clock in both languages', () => {
    expect(flat(formatTime('2026-11-23T13:05:09.000Z', 'pl'))).toBe('14:05:09');
    expect(flat(formatTime('2026-11-23T13:05:09.000Z', 'en'))).toBe('14:05:09');
    expect(formatTime('later', 'en')).toBe('later');
  });
});

// ------------------------------------------------------------------ code translations

describe.each(LANGUAGES)('statuses and error sentences (%s)', (language: Language) => {
  const label = (value: (typeof SCHEMA_ENUMS.DocumentStatus)[number]) => {
    const previous = i18n.language;
    void i18n.changeLanguage(language);
    const text = enumLabel('DocumentStatus', value);
    void i18n.changeLanguage(previous);
    return text;
  };

  it('every status has its own readable name, different from the others and from the code', async () => {
    await i18n.changeLanguage(language);
    const labels = DOCUMENT_STATUSES.map((status) => enumLabel('DocumentStatus', status));
    expect(new Set(labels).size).toBe(DOCUMENT_STATUSES.length);
    for (const [index, status] of DOCUMENT_STATUSES.entries()) {
      expect(labels[index], status).not.toBe(status);
      expect(labels[index], status).not.toMatch(/_/);
    }
    expect(label('NEEDS_REVIEW')).toBeTruthy();
  });

  it('every error code has a sentence ending in a full stop, different per code family', async () => {
    await i18n.changeLanguage(language);
    const sentences = new Map<string, string>();
    for (const code of ERROR_CODES) {
      const text = errorMessage(new ApiError({ status: 400, code }));
      expect(text, code).toMatch(/[.!?]$/);
      expect(text, code).not.toContain('errors.codes');
      expect(text, code).not.toContain('{{');
      sentences.set(code, text);
    }
    const duplicates = [...sentences.entries()].filter(([code, text]) => [...sentences.entries()].some(([other, otherText]) => other !== code && otherText === text));
    // Codes that may share a sentence: none is expected to; list them so a change is visible.
    expect(duplicates.map(([code]) => code)).toEqual([]);
  });

  it('a non-ApiError becomes the generic sentence (never its own message)', async () => {
    await i18n.changeLanguage(language);
    expect(errorMessage(new Error('secret stack trace'))).not.toContain('secret');
    expect(errorMessage(undefined)).toBe(errorMessage(new Error('x')));
  });
});

/** Rows of the README findings table: code, kind (or none), params. */
function findingRows(): { code: string; kind: string | null; params: string[] }[] {
  const rows: { code: string; kind: string | null; params: string[] }[] = [];
  for (const line of readme.split('\n')) {
    const cells = line.split('|').map((cell) => cell.trim());
    const code = /^`([a-z_]+)`$/.exec(cells[1] ?? '')?.[1];
    if (!code || !(SCHEMA_ENUMS.FindingCode as readonly string[]).includes(code)) continue;
    const kinds = [...(cells[2] ?? '').matchAll(/`([a-z_0-9]+)`/g)].map((match) => match[1] ?? '');
    const params = [...(cells[4] ?? '').matchAll(/`([a-z_]+)`/g)].map((match) => match[1] ?? '');
    if (code === 'unsupported_variant') for (const kind of UNSUPPORTED_VARIANTS) rows.push({ code, kind, params });
    else if (kinds.length === 0) rows.push({ code, kind: null, params });
    else for (const kind of kinds) rows.push({ code, kind, params });
  }
  return rows;
}

const SAMPLES: Record<string, string> = {
  position: '4',
  positions: '1,3,2',
  value: '12345678901234567.89',
  expected: '1234.50',
  net: '100.00',
  vat: '23.00',
  rate: '23',
  due_date: '2026-06-10',
  issue_date: '2026-10-06',
  payment_date: '2026-11-02',
  reference_date: '2026-11-23',
  nip: '1590582252',
  bank_account: '12345678901234567890123456',
  exemption_basis: 'art. 43 ust. 1',
  number: 'FV/150/09/2026',
  seller_nip: '5260250995',
  document_ids: 'aaa,bbb',
  doc_type: 'trainee_request',
  count: '2',
  problems: 'line one\nline two',
  reason: 'correction',
  element: 'Fa/RodzajFaktury',
};

describe.each(LANGUAGES)('finding sentences for every (code, kind) of the README table (%s)', (language: Language) => {
  const rows = findingRows();

  it('has a complete sentence per row: filled params, no placeholder residue, a full stop', () => {
    const problems: string[] = [];
    for (const { code, kind, params } of rows) {
      const values = Object.fromEntries(params.map((param) => [param, SAMPLES[param] ?? 'x']));
      if (code === 'unsupported_variant') values.reason = kind ?? '';
      const text = findingMessage({ code: code as never, kind: kind as never, params: values }, language);
      const label = `${code}/${String(kind)}`;
      if (/\{\{|\}\}|undefined|\[object|NaN/.test(text)) problems.push(`${label}: residue in "${text}"`);
      if (!/[.!?”"”)]$/.test(text.trim())) problems.push(`${label}: no closing punctuation in "${text}"`);
      if (text.length < 15) problems.push(`${label}: too short "${text}"`);
    }
    expect(problems).toEqual([]);
  });

  it('formats amounts and dates inside the sentence instead of printing the raw string', () => {
    const problems: string[] = [];
    for (const { code, kind, params } of rows) {
      if (!params.some((param) => ['value', 'expected', 'net', 'vat', 'due_date', 'issue_date', 'payment_date', 'reference_date'].includes(param))) continue;
      if (code === 'unsupported_variant') continue;
      const values = Object.fromEntries(params.map((param) => [param, SAMPLES[param] ?? 'x']));
      const text = findingMessage({ code: code as never, kind: kind as never, params: values }, language);
      if (/\d{4}-\d{2}-\d{2}/.test(text)) problems.push(`${code}/${String(kind)}: ISO date in "${text}"`);
      if (text.includes('12345678901234567.89')) problems.push(`${code}/${String(kind)}: raw decimal in "${text}"`);
    }
    expect(problems).toEqual([]);
  });

  it('amount params keep every digit in the sentence', () => {
    const text = findingMessage({ code: 'totals', kind: 'gross_mismatch', params: { value: '12345678901234567.89', expected: '0.10' } }, language);
    const digits = text.replace(/\D/g, '');
    expect(digits).toContain('1234567890123456789');
    expect(digits).toContain('010');
  });

  it('the same row reads differently in the other language (nothing left untranslated)', () => {
    const other: Language = language === 'pl' ? 'en' : 'pl';
    const same: string[] = [];
    for (const { code, kind, params } of rows) {
      if (code === 'unsupported_variant') continue;
      const values = Object.fromEntries(params.map((param) => [param, SAMPLES[param] ?? 'x']));
      const mine = findingMessage({ code: code as never, kind: kind as never, params: values }, language);
      const theirs = findingMessage({ code: code as never, kind: kind as never, params: values }, other);
      if (mine === theirs) same.push(`${code}/${String(kind)}`);
    }
    expect(same).toEqual([]);
  });

  it('every one of the 23 unsupported variants names itself and the file element', () => {
    const sentences = new Set<string>();
    for (const kind of UNSUPPORTED_VARIANTS) {
      const text = findingMessage({ code: 'unsupported_variant', kind, params: { reason: kind, element: 'Fa/X', value: 'V' } }, language);
      expect(text, kind).toContain('Fa/X = V');
      expect(text, kind).not.toMatch(/\{\{|undefined/);
      sentences.add(text);
    }
    expect(sentences.size).toBe(UNSUPPORTED_VARIANTS.length);
  });

  it('an unsupported_variant without an element or value still reads as a sentence', () => {
    const text = findingMessage({ code: 'unsupported_variant', kind: 'correction', params: { reason: 'correction' } }, language);
    expect(text).not.toMatch(/Fa\/|=/);
    expect(text.length).toBeGreaterThan(20);
  });

  it('a kind the panel does not know falls back to a sentence naming the rule, never to an empty or raw key', () => {
    for (const code of ['totals', 'rate_totals', 'bank_account', 'duplicate'] as const) {
      const text = findingMessage({ code, kind: 'brand_new_kind' as never, params: {} }, language);
      expect(text).not.toMatch(/findings\.|\{\{/);
      expect(text.length).toBeGreaterThan(15);
    }
  });
});

describe('finding params', () => {
  it('formats each param family for the language', () => {
    const out = formatFindingParams(
      { code: 'rate_totals', params: { rate: '0 KR', value: '1234.50', expected: '1234.60', net: '10.00', vat: '2.30', position: '3' } },
      'pl',
    );
    expect(out.rate).toBe('0% (kraj)');
    expect(flat(out.value ?? '')).toBe('1234,50 zł');
    expect(flat(out.net ?? '')).toBe('10,00 zł');
    expect(out.position).toBe('3');
  });

  it('does not format value/expected of a code that is not about amounts (e.g. a checksum)', () => {
    expect(formatFindingParams({ code: 'seller_nip', params: { nip: '1234567890', value: '1234.50' } }, 'pl').value).toBe('1234.50');
  });

  it('dates in params follow the language', () => {
    expect(flat(formatFindingParams({ code: 'due_date', params: { due_date: '2026-06-10', issue_date: '2026-10-06' } }, 'en').due_date ?? '')).toBe('10 Jun 2026');
    expect(flat(formatFindingParams({ code: 'due_date', params: { due_date: '2026-06-10', issue_date: '2026-10-06' } }, 'pl').issue_date ?? '')).toBe('6 paź 2026');
  });

  it('a param that is not a date or amount is passed on untouched, even if it looks like one; a NIP is grouped', () => {
    expect(formatFindingParams({ code: 'duplicate', params: { number: '2026-11-23', seller_nip: '5260250995' } }, 'pl')).toEqual({ number: '2026-11-23', seller_nip: '526-025-09-95' });
  });
});
