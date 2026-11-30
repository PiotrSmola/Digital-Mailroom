import { describe, expect, it } from 'vitest';

import {
  dateRangeInvalid,
  EMPTY_FILTERS,
  groupCount,
  hasActiveFilters,
  parseFilters,
  toDocumentFilter,
  validDate,
  writeFilters,
} from './filters';

describe('inbox filters', () => {
  it('reads the URL and ignores values outside the contract', () => {
    expect(parseFilters(new URLSearchParams('status=failed&type=invoice&department=accounting&q=Kosiec&from=2026-11-01&to=2026-11-23&sort=received_at_asc'))).toEqual({
      status: 'failed',
      docType: 'invoice',
      department: 'accounting',
      search: 'Kosiec',
      from: '2026-11-01',
      to: '2026-11-23',
      order: 'received_at_asc',
      assignedToMe: false,
      reviewOverdue: false,
    });
    expect(parseFilters(new URLSearchParams('status=FAILED&type=letter&department=it&from=2026-02-30&to=yesterday&sort=random'))).toEqual(
      EMPTY_FILTERS,
    );
    expect(parseFilters(new URLSearchParams(`q=${'x'.repeat(250)}`)).search).toHaveLength(200);
  });

  it('writes only what differs from the defaults and keeps other parameters', () => {
    const params = writeFilters(new URLSearchParams('other=1&q=old'), { ...EMPTY_FILTERS, status: 'needs_review', search: '  ' });
    expect(params.toString()).toBe('other=1&status=needs_review');
    expect(writeFilters(new URLSearchParams(), { ...EMPTY_FILTERS, order: 'updated_at_desc', from: '2026-11-01' }).toString()).toBe(
      'from=2026-11-01&sort=updated_at_desc',
    );
  });

  it('round-trips the two review queue filters together', () => {
    const filters = parseFilters(new URLSearchParams('mine=1&overdue=1'));
    expect(hasActiveFilters(filters)).toBe(true);
    expect(toDocumentFilter(filters)).toEqual({ assignedToMe: true, reviewOverdue: true });
    expect(writeFilters(new URLSearchParams(), filters).toString()).toBe('mine=1&overdue=1');
  });

  it('builds the GraphQL filter: status groups, trimmed search, a backwards range left out', () => {
    expect(toDocumentFilter(EMPTY_FILTERS)).toEqual({});
    expect(
      toDocumentFilter({ ...EMPTY_FILTERS, status: 'processing', docType: 'unknown', department: 'trainee_office', search: ' 159-697-04-73 ', from: '2026-11-01', to: '2026-11-02' }),
    ).toEqual({
      status: ['RECEIVED', 'TEXT_READY', 'CLASSIFIED', 'EXTRACTED'],
      docType: ['unknown'],
      department: ['trainee_office'],
      search: '159-697-04-73',
      receivedFrom: '2026-11-01',
      receivedTo: '2026-11-02',
    });
    const backwards = { ...EMPTY_FILTERS, from: '2026-11-20', to: '2026-11-01' };
    expect(dateRangeInvalid(backwards)).toBe(true);
    expect(toDocumentFilter(backwards)).toEqual({});
  });

  it('counts a status tab from statusCounts', () => {
    const counts = [
      { status: 'RECEIVED' as const, count: 1 },
      { status: 'TEXT_READY' as const, count: 2 },
      { status: 'NEEDS_REVIEW' as const, count: 4 },
      { status: 'FAILED' as const, count: 0 },
    ];
    expect(groupCount(counts, null)).toBe(7);
    expect(groupCount(counts, 'processing')).toBe(3);
    expect(groupCount(counts, 'needs_review')).toBe(4);
    expect(groupCount(counts, 'failed')).toBe(0);
  });

  it('tells whether anything narrows the list', () => {
    expect(hasActiveFilters(EMPTY_FILTERS)).toBe(false);
    expect(hasActiveFilters({ ...EMPTY_FILTERS, order: 'received_at_asc' })).toBe(false);
    expect(hasActiveFilters({ ...EMPTY_FILTERS, search: '   ' })).toBe(false);
    expect(hasActiveFilters({ ...EMPTY_FILTERS, to: '2026-11-01' })).toBe(true);
  });

  it('accepts only real calendar days', () => {
    expect(validDate('2026-11-23')).toBe('2026-11-23');
    expect(validDate('2026-02-29')).toBe('');
    expect(validDate('2028-02-29')).toBe('2028-02-29');
    expect(validDate('23.11.2026')).toBe('');
    expect(validDate(null)).toBe('');
  });
});
