// The invoice form of the review screen, on the panel's shared invoice schema
// (lib/invoiceSchema.ts): every row also remembers which extracted row it started from
// (`origin`), so field states and findings stay at the right row when lines are added or
// removed. Plus what the view needs on top: the list of changed fields and exact sums.
import { z } from 'zod';

import type { InvoiceInput } from '../../api/types';
import {
  emptyLineValues,
  emptyRateTotalValues,
  INVOICE_PATTERNS,
  invoiceFormSchema,
  lineFormSchema,
  normalizeBankAccount,
  normalizeDecimal,
  normalizeNip,
  rateTotalFormSchema,
  toInvoiceFormValues,
  toInvoiceInput as sharedToInvoiceInput,
  type InvoiceFormValues as SharedFormValues,
  type LineFormValues,
  type RateTotalFormValues,
} from '../../lib/invoiceSchema';
import type { DetailDocument } from './fieldStates';
import type { DetailInvoiceFragment } from './documentDetail.generated';
import { kindOfPath } from './fields';

export { normalizeBankAccount, normalizeDecimal, normalizeNip };

export function invoiceData(value: DetailDocument['extracted']): DetailInvoiceFragment | null {
  return value && 'number' in value ? value : null;
}

/** Where a row came from: the index of the extracted row, or null when added by hand. */
interface Origin {
  origin: number | null;
}

export type LineValues = LineFormValues & Origin;
export type RateTotalValues = RateTotalFormValues & Origin;

export interface InvoiceFormValues extends Omit<SharedFormValues, 'lines' | 'rateTotals'> {
  lines: LineValues[];
  rateTotals: RateTotalValues[];
}

const origin = { origin: z.number().nullable() };

export const invoiceSchema = invoiceFormSchema.extend({
  lines: z.array(lineFormSchema.extend(origin)).min(1, 'validation.minLines'),
  rateTotals: z.array(rateTotalFormSchema.extend(origin)).min(1, 'validation.minRates'),
}) satisfies z.ZodType<InvoiceFormValues>;

export function emptyLine(position: number): LineValues {
  return { ...emptyLineValues(position), origin: null };
}

export function emptyRateTotal(): RateTotalValues {
  return { ...emptyRateTotalValues(), origin: null };
}

/** The form's starting values: the invoice shown (`final ?? extracted`), or an empty one to type in. */
export function toFormValues(invoice: DetailInvoiceFragment | null): InvoiceFormValues {
  const values = toInvoiceFormValues(invoice);
  return {
    ...values,
    lines: values.lines.map((line, index) => ({ ...line, origin: invoice ? index : null })),
    rateTotals: values.rateTotals.map((total, index) => ({ ...total, origin: invoice ? index : null })),
  };
}

/** The whole corrected invoice as `POST /approve` and `POST /validate` take it. */
export function toInvoiceInput(values: InvoiceFormValues): InvoiceInput {
  return sharedToInvoiceInput(values);
}

const MONEY = INVOICE_PATTERNS.money;

// ----------------------------------------------------------------------- paths

/** A contract path (`lines[0].netValue`) as a React Hook Form name (`lines.0.netValue`). */
export function toFormPath(path: string): string {
  return path.replace(/\[(\d+)\]/g, '.$1');
}

/** Leaf paths of an invoice-shaped value with their values (`lines[0].netValue` -> "2390.00"). */
export function leafValues(value: unknown, prefix = '', out = new Map<string, unknown>()): Map<string, unknown> {
  if (Array.isArray(value)) {
    value.forEach((item, index) => leafValues(item, `${prefix}[${String(index)}]`, out));
  } else if (value !== null && typeof value === 'object') {
    for (const [key, child] of Object.entries(value)) {
      if (key === '__typename') continue;
      leafValues(child, prefix ? `${prefix}.${key}` : key, out);
    }
  } else {
    out.set(prefix, value);
  }
  return out;
}

/** Comparable value: absent and null are the same, amounts compare as written by the server. */
function comparable(value: unknown): unknown {
  return value === undefined ? null : value;
}

export interface FieldChange {
  path: string;
  before: unknown;
  after: unknown;
}

/**
 * The leaf paths whose value differs between what extraction read and what would be sent,
 * index by index as the server computes `Review.correctedFields`. Amounts compare by value
 * ("2" and "2.00" are the same: the server normalises them).
 */
export function changedFields(extracted: DetailInvoiceFragment | null, input: InvoiceInput): FieldChange[] {
  const before = leafValues(extracted ?? {});
  const after = leafValues({ ...input, currency: input.currency ?? 'PLN' });
  const paths = new Set([...before.keys(), ...after.keys()]);
  const changes: FieldChange[] = [];
  for (const path of paths) {
    const a = comparable(before.get(path));
    const b = comparable(after.get(path));
    if (a === b) continue;
    const kind = kindOfPath(path);
    if ((kind === 'amount' || kind === 'decimal') && sameDecimal(a, b)) continue;
    changes.push({ path, before: a, after: b });
  }
  return changes.sort((x, y) => comparePaths(x.path, y.path));
}

function sameDecimal(a: unknown, b: unknown): boolean {
  if (typeof a !== 'string' || typeof b !== 'string') return false;
  const canonical = (value: string) => normalizeDecimal(value)
    .replace(/(\.\d*?[1-9])0+$|\.0+$/, '$1')
    .replace(/^-0$/, '0');
  return canonical(a) === canonical(b);
}

/** Field order of the invoice, so lists of paths read top to bottom like the form. */
const FIELD_ORDER = [
  'number',
  'issueDate',
  'saleDate',
  'placeOfIssue',
  'currency',
  'seller',
  'buyer',
  'lines',
  'rateTotals',
  'totalNet',
  'totalVat',
  'totalGross',
  'payment',
  'exemptionBasis',
];

export function comparePaths(a: string, b: string): number {
  const rank = (path: string) => {
    const head = /^[a-zA-Z]+/.exec(path)?.[0] ?? '';
    const index = FIELD_ORDER.indexOf(head);
    return index === -1 ? FIELD_ORDER.length : index;
  };
  return rank(a) - rank(b) || a.localeCompare(b, 'en', { numeric: true });
}

// --------------------------------------------------------------------- sums

/** An amount with at most 2 decimals as integer cents, or null when it is not one. */
export function toCents(value: string): bigint | null {
  const normalized = normalizeDecimal(value);
  if (!MONEY.test(normalized)) return null;
  const negative = normalized.startsWith('-');
  const [integer = '0', fraction = ''] = normalized.replace('-', '').split('.');
  const cents = BigInt(integer) * 100n + BigInt(fraction.padEnd(2, '0'));
  return negative ? -cents : cents;
}

/** Integer cents back to a contract amount (`"1234.50"`). */
export function fromCents(cents: bigint): string {
  const negative = cents < 0n;
  const abs = negative ? -cents : cents;
  const integer = abs / 100n;
  const fraction = (abs % 100n).toString().padStart(2, '0');
  return `${negative ? '-' : ''}${integer.toString()}.${fraction}`;
}

/** The exact sum of amounts, or null if any of them is not a valid amount. */
export function sumAmounts(values: readonly string[]): string | null {
  let total = 0n;
  for (const value of values) {
    const cents = toCents(value);
    if (cents === null) return null;
    total += cents;
  }
  return fromCents(total);
}
