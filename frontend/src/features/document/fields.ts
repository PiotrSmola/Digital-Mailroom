// The invoice's fields in display order, shared by the editable form and the read-only
// view, and how each kind of value is formatted for reading.
import { formatAmount, formatDate, formatDecimal } from '../../lib/format';
import type { Language } from '../../lib/i18n';
import { paymentFormLabel, vatRateLabel } from '../../lib/codes';

export type FieldKind =
  | 'text'
  | 'date'
  | 'amount'
  | 'decimal'
  | 'nip'
  | 'bankAccount'
  | 'country'
  | 'position'
  | 'vatRate'
  | 'paymentForm'
  | 'paid';

/** Every field label (keys under `fields.` in the document namespace). */
export type FieldKey =
  | 'number'
  | 'issueDate'
  | 'saleDate'
  | 'placeOfIssue'
  | 'currency'
  | 'name'
  | 'nip'
  | 'addressLine1'
  | 'addressLine2'
  | 'countryCode'
  | 'position'
  | 'unit'
  | 'quantity'
  | 'unitNetPrice'
  | 'netValue'
  | 'vatRate'
  | 'rate'
  | 'net'
  | 'vat'
  | 'totalNet'
  | 'totalVat'
  | 'totalGross'
  | 'dueDate'
  | 'form'
  | 'bankAccount'
  | 'paid'
  | 'paymentDate'
  | 'exemptionBasis';

export interface FieldSpec {
  key: FieldKey;
  kind: FieldKind;
  required?: boolean;
  /** Takes the whole row of the grid. */
  wide?: boolean;
}

export const INVOICE_FIELDS: FieldSpec[] = [
  { key: 'number', kind: 'text', required: true },
  { key: 'placeOfIssue', kind: 'text' },
  { key: 'issueDate', kind: 'date', required: true },
  { key: 'saleDate', kind: 'date', required: true },
];

export const PARTY_FIELDS: FieldSpec[] = [
  { key: 'name', kind: 'text', required: true, wide: true },
  { key: 'nip', kind: 'nip', required: true },
  { key: 'countryCode', kind: 'country' },
  { key: 'addressLine1', kind: 'text', required: true, wide: true },
  { key: 'addressLine2', kind: 'text', wide: true },
];

export const LINE_FIELDS: FieldSpec[] = [
  { key: 'name', kind: 'text', required: true, wide: true },
  { key: 'quantity', kind: 'decimal' },
  { key: 'unit', kind: 'text' },
  { key: 'unitNetPrice', kind: 'decimal' },
  { key: 'netValue', kind: 'amount', required: true },
  { key: 'vatRate', kind: 'vatRate', required: true },
  { key: 'position', kind: 'position', required: true },
];

export const RATE_FIELDS: FieldSpec[] = [
  { key: 'rate', kind: 'vatRate', required: true },
  { key: 'net', kind: 'amount', required: true },
  { key: 'vat', kind: 'amount', required: true },
];

export const TOTAL_FIELDS: FieldSpec[] = [
  { key: 'totalNet', kind: 'amount', required: true },
  { key: 'totalVat', kind: 'amount', required: true },
  { key: 'totalGross', kind: 'amount', required: true },
];

export const PAYMENT_FIELDS: FieldSpec[] = [
  { key: 'dueDate', kind: 'date' },
  { key: 'form', kind: 'paymentForm' },
  { key: 'bankAccount', kind: 'bankAccount', wide: true },
  { key: 'paid', kind: 'paid' },
  { key: 'paymentDate', kind: 'date' },
];

/** Groups the NRB in fours (`62 2489 8071 ...`), as it is printed on invoices. */
export function formatBankAccount(value: string): string {
  if (!/^\d{26}$/.test(value)) return value;
  return `${value.slice(0, 2)} ${value.slice(2).replace(/(\d{4})(?=\d)/g, '$1 ')}`;
}

/** `1234563218` -> `123-456-32-18`, the usual written form of a NIP. */
export function formatNip(value: string): string {
  return /^\d{10}$/.test(value) ? `${value.slice(0, 3)}-${value.slice(3, 6)}-${value.slice(6, 8)}-${value.slice(8)}` : value;
}

/**
 * A value read from the document, formatted for reading; null when it is absent. Text
 * read from the document is shown as it is (not translated).
 */
export function formatFieldValue(
  kind: FieldKind,
  value: unknown,
  language: Language,
  labels: { paid: string; unpaid: string },
): string | null {
  if (value === null || value === undefined || value === '') return null;
  if (kind === 'paid') return value === true ? labels.paid : labels.unpaid;
  const text = typeof value === 'string' ? value : typeof value === 'number' ? String(value) : JSON.stringify(value);
  switch (kind) {
    case 'amount':
      return formatAmount(text, language);
    case 'decimal':
      return formatDecimal(text, language);
    case 'date':
      return formatDate(text, language);
    case 'vatRate':
      return vatRateLabel(text, language);
    case 'paymentForm':
      return paymentFormLabel(text);
    case 'nip':
      return formatNip(text);
    case 'bankAccount':
      return formatBankAccount(text);
    default:
      return text;
  }
}

/** The kind of the leaf at a contract path (`lines[0].netValue` -> amount). */
export function kindOfPath(path: string): FieldKind {
  const leaf = path.split('.').pop()?.replace(/\[\d+\]$/, '') ?? path;
  const all = [...INVOICE_FIELDS, ...PARTY_FIELDS, ...LINE_FIELDS, ...RATE_FIELDS, ...TOTAL_FIELDS, ...PAYMENT_FIELDS];
  return all.find((spec) => spec.key === leaf)?.kind ?? 'text';
}
