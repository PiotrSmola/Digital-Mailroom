import { describe, expect, it } from 'vitest';

import { fixtureDocuments } from '../../mocks/fixtures';
import type { DetailInvoiceFragment } from './documentDetail.generated';
import { pathSegments } from './fieldStates';
import {
  changedFields,
  fromCents,
  invoiceSchema,
  sumAmounts,
  toCents,
  toFormPath,
  toFormValues,
  toInvoiceInput,
} from './invoiceModel';
import { valueAt } from './valueAt';

const RULE_FAILED_ID = '0b8c4aff-1755-571b-afbf-a413d22621a7';

function extractedOf(id: string): DetailInvoiceFragment {
  const document = fixtureDocuments().find((candidate) => candidate.id === id);
  if (!document?.extracted) throw new Error(`no extracted data in ${id}`);
  return document.extracted as DetailInvoiceFragment;
}

describe('exact sums', () => {
  it('turns amounts into cents and back without floats', () => {
    expect(toCents('1234.5')).toBe(123450n);
    expect(toCents('1 234,50')).toBe(123450n);
    expect(toCents('-0.01')).toBe(-1n);
    expect(toCents('1.005')).toBeNull();
    expect(fromCents(123450n)).toBe('1234.50');
    expect(fromCents(-5n)).toBe('-0.05');
  });

  it('adds amounts exactly, or gives up on an invalid one', () => {
    expect(sumAmounts(['0.10', '0.20'])).toBe('0.30');
    expect(sumAmounts(['9999999999999999.99', '0.01'])).toBe('10000000000000000.00');
    expect(sumAmounts(['2618.90', 'abc'])).toBeNull();
  });
});

describe('form values', () => {
  it('round-trips an extracted invoice and remembers where each row came from', () => {
    const extracted = extractedOf(RULE_FAILED_ID);
    const values = toFormValues(extracted);
    expect(values.lines.map((line) => line.origin)).toEqual([0, 1]);
    expect(invoiceSchema.safeParse(values).success).toBe(true);
    expect(changedFields(extracted, toInvoiceInput(values))).toEqual([]);
  });

  it('starts an empty invoice to type in when nothing was extracted', () => {
    const values = toFormValues(null);
    expect(values.lines).toHaveLength(1);
    expect(values.lines[0]?.origin).toBeNull();
    const result = invoiceSchema.safeParse(values);
    expect(result.success).toBe(false);
  });

  it('lists the changed leaves with old and new values, amounts compared by value', () => {
    const extracted = extractedOf(RULE_FAILED_ID);
    const values = toFormValues(extracted);
    values.totalGross = '3221,25';
    values.totalNet = '2618.9';
    values.payment.dueDate = '2026-10-07';
    expect(changedFields(extracted, toInvoiceInput(values))).toEqual([
      { path: 'totalGross', before: '3212.25', after: '3221.25' },
      { path: 'payment.dueDate', before: '2026-10-06', after: '2026-10-07' },
    ]);
  });

  it('reports removed and added lines by index, as the server does', () => {
    const extracted = extractedOf(RULE_FAILED_ID);
    const values = toFormValues(extracted);
    values.lines.splice(0, 1);
    const paths = changedFields(extracted, toInvoiceInput(values)).map((change) => change.path);
    expect(paths).toContain('lines[0].name');
    expect(paths).toContain('lines[1].netValue');
  });

  it('reports edits to numeric-looking invoice numbers as text changes', () => {
    const extracted = { ...extractedOf(RULE_FAILED_ID), number: '1.00' };
    const values = toFormValues(extracted);
    values.number = '1';
    expect(changedFields(extracted, toInvoiceInput(values))).toEqual([
      { path: 'number', before: '1.00', after: '1' },
    ]);
  });

  it('compares decimal fields at their full precision', () => {
    const invoice = extractedOf(RULE_FAILED_ID);
    const extracted = {
      ...invoice,
      lines: invoice.lines.map((line) => ({ ...line, quantity: '2.5', unitNetPrice: '1.005' })),
    };
    const values = toFormValues(extracted);
    const [line] = values.lines;
    if (!line) throw new Error('Expected the invoice fixture to contain a line');
    line.quantity = '2.500';
    line.unitNetPrice = '1.0050';
    expect(changedFields(extracted, toInvoiceInput(values))).toEqual([]);

    line.unitNetPrice = '1.0051';
    expect(changedFields(extracted, toInvoiceInput(values))).toEqual([
      { path: 'lines[0].unitNetPrice', before: '1.005', after: '1.0051' },
    ]);
  });
});

describe('paths', () => {
  it('maps contract paths to form names and segments', () => {
    expect(toFormPath('lines[2].netValue')).toBe('lines.2.netValue');
    expect(pathSegments('rateTotals[1].vat')).toEqual(['rateTotals', 1, 'vat']);
    expect(valueAt({ lines: [{ netValue: '1.00' }] }, 'lines[0].netValue')).toBe('1.00');
    expect(valueAt({ lines: [] }, 'lines[3].netValue')).toBeUndefined();
  });
});
