// THE invoice schema of the panel: the `InvoiceInput` of docs/api/openapi.yaml as Zod, for
// the request body (`invoiceInputSchema`) and for forms (`invoiceFormSchema`, every value
// a string as typed), with the conversions between the GraphQL `Invoice`, the form values
// and the body of `POST /approve` and `POST /validate`. Amounts never pass through a
// float: they stay decimal strings end to end.
//
// Like the backend model it checks types and formats only. Whether the invoice adds up
// (sums, NIP checksums, paid vs payment date, ...) is for the rules: ask the server with
// `validateDocumentData` (`POST /validate`). invoiceSchema.test.ts checks the patterns
// against openapi.yaml and the verdicts against the mock's OpenAPI validator.
import { z } from 'zod';

import { PAYMENT_FORMS, VAT_RATES, type InvoiceInput, type PaymentForm, type VatRate } from '../api/types';

// ---------------------------------------------------------------------- patterns

/** The patterns of openapi.yaml (`Money`, `UnitPrice`, `Quantity`, `PartyInput.nip`, ...). */
export const INVOICE_PATTERNS = {
  money: /^-?(0|[1-9][0-9]{0,15})(\.[0-9]{1,2})?$/,
  unitPrice: /^(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?$/,
  quantity:
    /^([1-9][0-9]{0,15}(\.[0-9]{1,6})?|0\.([1-9][0-9]{0,5}|0[1-9][0-9]{0,4}|00[1-9][0-9]{0,3}|000[1-9][0-9]{0,2}|0000[1-9][0-9]?|00000[1-9]))$/,
  nip: /^[1-9]((\d[1-9])|([1-9]\d))\d{7}$/,
  bankAccount: /^[0-9]{26}$/,
  countryCode: /^[A-Z]{2}$/,
  /** `Text256` / `Text512`: no leading or trailing whitespace. */
  text: /^\S(.*\S)?$/,
} as const;

/** `maxLength` of `Text256` and `Text512`. */
export const TEXT_MAX = { short: 256, long: 512 } as const;

const DATE = /^(\d{4})-(\d{2})-(\d{2})$/;

/** A real calendar day as `YYYY-MM-DD` (`format: date`): 2026-02-30 is not one. */
export function isIsoDate(value: string): boolean {
  const match = DATE.exec(value);
  if (!match) return false;
  const [, y, m, d] = match.map(Number) as [number, number, number, number];
  const date = new Date(Date.UTC(y, m - 1, d));
  return date.getUTCFullYear() === y && date.getUTCMonth() === m - 1 && date.getUTCDate() === d;
}

// -------------------------------------------------------------------- normalising

// Separators people type between digit groups: whitespace (incl. no-break spaces), the
// hyphen, the Unicode dashes U+2010..U+2015 (and dots in a NIP), as the backend's
// `normalize_nip` / `normalize_nrb` strip them.
const DIGIT_SEPARATORS = /[\s‐-―-]/g;

/** An amount as typed (spaces as thousands separators, a decimal comma) to the contract's form. */
export function normalizeDecimal(value: string): string {
  return value.replace(/\s/g, '').replace(',', '.');
}

/** A NIP as typed (`PL 583-274-10-92`) to its 10 digits. */
export function normalizeNip(value: string): string {
  return value.replace(DIGIT_SEPARATORS, '').replace(/\./g, '').replace(/^PL/i, '');
}

/** A bank account as typed (`PL61 1090 1014 ...`) to the 26 digits of the contract. */
export function normalizeBankAccount(value: string): string {
  return value.replace(DIGIT_SEPARATORS, '').replace(/^PL/i, '');
}

/** Text as the server stores it: whitespace runs collapsed to one space, trimmed. */
export function collapseText(value: string): string {
  return value.replace(/\s+/g, ' ').trim();
}

// ---------------------------------------------------------- the request body (strict)

const text = (max: number) => z.string().min(1).max(max).regex(INVOICE_PATTERNS.text);
const isoDate = z.string().refine(isIsoDate);
const nullable = <T extends z.ZodType>(schema: T) => schema.nullable().optional();

const partyInputSchema = z.strictObject({
  name: text(TEXT_MAX.long),
  nip: z.string().regex(INVOICE_PATTERNS.nip),
  addressLine1: text(TEXT_MAX.long),
  addressLine2: nullable(text(TEXT_MAX.long)),
  countryCode: z.string().regex(INVOICE_PATTERNS.countryCode).optional(),
});

/**
 * `InvoiceInput` exactly as openapi.yaml defines it: what `POST /approve` (`data`) and
 * `POST /validate` accept. Use it to check a body before sending, not for forms.
 */
export const invoiceInputSchema = z.strictObject({
  number: text(TEXT_MAX.short),
  issueDate: isoDate,
  saleDate: isoDate,
  placeOfIssue: nullable(text(TEXT_MAX.short)),
  currency: z.literal('PLN').optional(),
  seller: partyInputSchema,
  buyer: partyInputSchema,
  lines: z
    .array(
      z.strictObject({
        position: z.number().int().min(1),
        name: text(TEXT_MAX.long),
        unit: nullable(text(TEXT_MAX.short)),
        quantity: nullable(z.string().regex(INVOICE_PATTERNS.quantity)),
        unitNetPrice: nullable(z.string().regex(INVOICE_PATTERNS.unitPrice)),
        netValue: z.string().regex(INVOICE_PATTERNS.money),
        vatRate: z.enum(VAT_RATES),
      }),
    )
    .min(1),
  rateTotals: z
    .array(
      z.strictObject({
        rate: z.enum(VAT_RATES),
        net: z.string().regex(INVOICE_PATTERNS.money),
        vat: z.string().regex(INVOICE_PATTERNS.money),
      }),
    )
    .min(1),
  totalNet: z.string().regex(INVOICE_PATTERNS.money),
  totalVat: z.string().regex(INVOICE_PATTERNS.money),
  totalGross: z.string().regex(INVOICE_PATTERNS.money),
  payment: z.strictObject({
    dueDate: nullable(isoDate),
    form: nullable(z.enum(PAYMENT_FORMS)),
    bankAccount: nullable(z.string().regex(INVOICE_PATTERNS.bankAccount)),
    paid: z.boolean().optional(),
    paymentDate: nullable(isoDate),
  }),
  exemptionBasis: nullable(text(TEXT_MAX.short)),
}) satisfies z.ZodType<InvoiceInput>;

// ------------------------------------------------------------------ form values

export interface PartyFormValues {
  name: string;
  nip: string;
  addressLine1: string;
  addressLine2: string;
  countryCode: string;
}

export interface LineFormValues {
  position: string;
  name: string;
  unit: string;
  quantity: string;
  unitNetPrice: string;
  netValue: string;
  vatRate: VatRate | '';
}

export interface RateTotalFormValues {
  rate: VatRate | '';
  net: string;
  vat: string;
}

export interface PaymentFormValues {
  dueDate: string;
  form: PaymentForm | '';
  bankAccount: string;
  paid: boolean;
  paymentDate: string;
}

/** The invoice as a form holds it: every value a string as typed ('' = empty), `paid` a checkbox. */
export interface InvoiceFormValues {
  number: string;
  issueDate: string;
  saleDate: string;
  placeOfIssue: string;
  seller: PartyFormValues;
  buyer: PartyFormValues;
  lines: LineFormValues[];
  rateTotals: RateTotalFormValues[];
  totalNet: string;
  totalVat: string;
  totalGross: string;
  payment: PaymentFormValues;
  exemptionBasis: string;
}

/**
 * Messages of the form schema: keys of the `contract` namespace, translated when shown
 * (`validationMessage(error.message)` from lib/codes.ts).
 */
export type InvoiceValidationKey =
  | 'validation.required'
  | 'validation.tooLong'
  | 'validation.amount'
  | 'validation.unitPrice'
  | 'validation.quantity'
  | 'validation.date'
  | 'validation.nip'
  | 'validation.bankAccount'
  | 'validation.countryCode'
  | 'validation.position'
  | 'validation.vatRate'
  | 'validation.paymentForm'
  | 'validation.minLines'
  | 'validation.minRates';

const message = (key: InvoiceValidationKey) => key;

const requiredText = (max: number) =>
  z
    .string()
    .refine((value) => collapseText(value).length > 0, message('validation.required'))
    .refine((value) => collapseText(value).length <= max, message('validation.tooLong'));

const optionalText = (max: number) =>
  z.string().refine((value) => collapseText(value).length <= max, message('validation.tooLong'));

/** A required value, normalised with `normalize`, that must match `pattern`. */
const requiredPattern = (pattern: RegExp, key: InvoiceValidationKey, normalize: (value: string) => string) =>
  z
    .string()
    .refine((value) => normalize(value).length > 0, message('validation.required'))
    .refine((value) => normalize(value) === '' || pattern.test(normalize(value)), message(key));

/** An optional value ('' = absent), normalised with `normalize`, that must match `pattern`. */
const optionalPattern = (pattern: RegExp, key: InvoiceValidationKey, normalize: (value: string) => string) =>
  z.string().refine((value) => normalize(value) === '' || pattern.test(normalize(value)), message(key));

const amount = requiredPattern(INVOICE_PATTERNS.money, 'validation.amount', normalizeDecimal);

const requiredDate = z
  .string()
  .refine((value) => value.trim().length > 0, message('validation.required'))
  .refine((value) => value.trim() === '' || isIsoDate(value.trim()), message('validation.date'));

const optionalDate = z.string().refine((value) => value.trim() === '' || isIsoDate(value.trim()), message('validation.date'));

const vatRate = z
  .union([z.enum(VAT_RATES), z.literal('')])
  .refine((value) => value !== '', message('validation.vatRate'));

export const partyFormSchema = z.object({
  name: requiredText(TEXT_MAX.long),
  nip: requiredPattern(INVOICE_PATTERNS.nip, 'validation.nip', normalizeNip),
  addressLine1: requiredText(TEXT_MAX.long),
  addressLine2: optionalText(TEXT_MAX.long),
  countryCode: optionalPattern(INVOICE_PATTERNS.countryCode, 'validation.countryCode', (value) =>
    value.trim().toUpperCase(),
  ),
}) satisfies z.ZodType<PartyFormValues>;

export const lineFormSchema = z.object({
  position: requiredPattern(/^[1-9]\d{0,8}$/, 'validation.position', (value) => value.trim()),
  name: requiredText(TEXT_MAX.long),
  unit: optionalText(TEXT_MAX.short),
  quantity: optionalPattern(INVOICE_PATTERNS.quantity, 'validation.quantity', normalizeDecimal),
  unitNetPrice: optionalPattern(INVOICE_PATTERNS.unitPrice, 'validation.unitPrice', normalizeDecimal),
  netValue: amount,
  vatRate,
}) satisfies z.ZodType<LineFormValues>;

export const rateTotalFormSchema = z.object({
  rate: vatRate,
  net: amount,
  vat: amount,
}) satisfies z.ZodType<RateTotalFormValues>;

export const paymentFormSchema = z.object({
  dueDate: optionalDate,
  form: z.union([z.enum(PAYMENT_FORMS), z.literal('')], { error: message('validation.paymentForm') }),
  bankAccount: optionalPattern(INVOICE_PATTERNS.bankAccount, 'validation.bankAccount', normalizeBankAccount),
  // Whether `paid` and the payment date go together is a rule (`payment`), not a format.
  paid: z.boolean(),
  paymentDate: optionalDate,
}) satisfies z.ZodType<PaymentFormValues>;

/**
 * The form schema (React Hook Form + `zodResolver(invoiceFormSchema)`): accepts what a
 * person types (amounts with a decimal comma and spaces, NIP and account with separators
 * and a `PL` prefix) and guarantees that `toInvoiceInput(values)` is a valid
 * `InvoiceInput`. A view that keeps extra keys in a row (e.g. where the row came from)
 * extends the row schema, since Zod objects drop unknown keys:
 *
 *   invoiceFormSchema.extend({
 *     lines: z.array(lineFormSchema.extend({ origin: z.number().nullable() })).min(1, 'validation.minLines'),
 *   })
 */
export const invoiceFormSchema = z.object({
  number: requiredText(TEXT_MAX.short),
  issueDate: requiredDate,
  saleDate: requiredDate,
  placeOfIssue: optionalText(TEXT_MAX.short),
  seller: partyFormSchema,
  buyer: partyFormSchema,
  lines: z.array(lineFormSchema).min(1, message('validation.minLines')),
  rateTotals: z.array(rateTotalFormSchema).min(1, message('validation.minRates')),
  totalNet: amount,
  totalVat: amount,
  totalGross: amount,
  payment: paymentFormSchema,
  exemptionBasis: optionalText(TEXT_MAX.short),
}) satisfies z.ZodType<InvoiceFormValues>;

// ------------------------------------------------------------------- conversions

/** The invoice fields the conversions read: a GraphQL `Invoice` (any selection of all its fields) or an `InvoiceInput`. */
export interface InvoiceLike {
  number: string;
  issueDate: string;
  saleDate: string;
  placeOfIssue?: string | null;
  seller: PartyLike;
  buyer: PartyLike;
  lines: readonly {
    position: number;
    name: string;
    unit?: string | null;
    quantity?: string | null;
    unitNetPrice?: string | null;
    netValue: string;
    vatRate: VatRate;
  }[];
  rateTotals: readonly { rate: VatRate; net: string; vat: string }[];
  totalNet: string;
  totalVat: string;
  totalGross: string;
  payment: {
    dueDate?: string | null;
    form?: PaymentForm | null;
    bankAccount?: string | null;
    paid?: boolean;
    paymentDate?: string | null;
  };
  exemptionBasis?: string | null;
}

interface PartyLike {
  name: string;
  nip: string;
  addressLine1: string;
  addressLine2?: string | null;
  countryCode?: string;
}

const textOf = (value: string | null | undefined): string => value ?? '';

function partyValues(party: PartyLike | null): PartyFormValues {
  return {
    name: textOf(party?.name),
    nip: textOf(party?.nip),
    addressLine1: textOf(party?.addressLine1),
    addressLine2: textOf(party?.addressLine2),
    countryCode: party?.countryCode ?? 'PL',
  };
}

/** An empty line for "add a line" (`position` is the next number). */
export function emptyLineValues(position: number): LineFormValues {
  return { position: String(position), name: '', unit: '', quantity: '', unitNetPrice: '', netValue: '', vatRate: '' };
}

export function emptyRateTotalValues(): RateTotalFormValues {
  return { rate: '', net: '', vat: '' };
}

/**
 * The form's starting values: the invoice shown (`final ?? extracted`), or, without data
 * (an unsupported KSeF variant, a refused extraction), an empty invoice to type in.
 */
export function toInvoiceFormValues(invoice: InvoiceLike | null): InvoiceFormValues {
  if (!invoice) {
    return {
      number: '',
      issueDate: '',
      saleDate: '',
      placeOfIssue: '',
      seller: partyValues(null),
      buyer: partyValues(null),
      lines: [emptyLineValues(1)],
      rateTotals: [emptyRateTotalValues()],
      totalNet: '',
      totalVat: '',
      totalGross: '',
      payment: { dueDate: '', form: '', bankAccount: '', paid: false, paymentDate: '' },
      exemptionBasis: '',
    };
  }
  return {
    number: invoice.number,
    issueDate: invoice.issueDate,
    saleDate: invoice.saleDate,
    placeOfIssue: textOf(invoice.placeOfIssue),
    seller: partyValues(invoice.seller),
    buyer: partyValues(invoice.buyer),
    lines: invoice.lines.map((line) => ({
      position: String(line.position),
      name: line.name,
      unit: textOf(line.unit),
      quantity: textOf(line.quantity),
      unitNetPrice: textOf(line.unitNetPrice),
      netValue: line.netValue,
      vatRate: line.vatRate,
    })),
    rateTotals: invoice.rateTotals.map((total) => ({ rate: total.rate, net: total.net, vat: total.vat })),
    totalNet: invoice.totalNet,
    totalVat: invoice.totalVat,
    totalGross: invoice.totalGross,
    payment: {
      dueDate: textOf(invoice.payment.dueDate),
      form: invoice.payment.form ?? '',
      bankAccount: textOf(invoice.payment.bankAccount),
      paid: invoice.payment.paid ?? false,
      paymentDate: textOf(invoice.payment.paymentDate),
    },
    exemptionBasis: textOf(invoice.exemptionBasis),
  };
}

/** Collapsed text, or null when blank (optional fields). */
function optionalCollapsed(value: string): string | null {
  const collapsed = collapseText(value);
  return collapsed ? collapsed : null;
}

function optionalDecimal(value: string): string | null {
  const normalized = normalizeDecimal(value);
  return normalized ? normalized : null;
}

/**
 * The whole invoice as `POST /approve` (`data`) and `POST /validate` take it, from form
 * values that passed `invoiceFormSchema`. Every optional value is sent (null when empty),
 * so the server never keeps an old value by accident.
 */
export function toInvoiceInput(values: InvoiceFormValues): InvoiceInput {
  const party = (p: PartyFormValues) => ({
    name: collapseText(p.name),
    nip: normalizeNip(p.nip),
    addressLine1: collapseText(p.addressLine1),
    addressLine2: optionalCollapsed(p.addressLine2),
    countryCode: p.countryCode.trim().toUpperCase() || 'PL',
  });
  return {
    number: collapseText(values.number),
    issueDate: values.issueDate.trim(),
    saleDate: values.saleDate.trim(),
    placeOfIssue: optionalCollapsed(values.placeOfIssue),
    currency: 'PLN',
    seller: party(values.seller),
    buyer: party(values.buyer),
    lines: values.lines.map((line) => ({
      position: Number.parseInt(line.position.trim(), 10),
      name: collapseText(line.name),
      unit: optionalCollapsed(line.unit),
      quantity: optionalDecimal(line.quantity),
      unitNetPrice: optionalDecimal(line.unitNetPrice),
      netValue: normalizeDecimal(line.netValue),
      vatRate: line.vatRate as VatRate,
    })),
    rateTotals: values.rateTotals.map((total) => ({
      rate: total.rate as VatRate,
      net: normalizeDecimal(total.net),
      vat: normalizeDecimal(total.vat),
    })),
    totalNet: normalizeDecimal(values.totalNet),
    totalVat: normalizeDecimal(values.totalVat),
    totalGross: normalizeDecimal(values.totalGross),
    payment: {
      dueDate: values.payment.dueDate.trim() || null,
      form: values.payment.form || null,
      bankAccount: values.payment.bankAccount.trim() ? normalizeBankAccount(values.payment.bankAccount) : null,
      paid: values.payment.paid,
      paymentDate: values.payment.paymentDate.trim() || null,
    },
    exemptionBasis: optionalCollapsed(values.exemptionBasis),
  };
}

/** Form values to the request body, or the field problems (paths as in the contract, `lines[0].netValue`). */
export function parseInvoiceForm(
  values: unknown,
): { ok: true; data: InvoiceInput } | { ok: false; errors: { path: string; message: string }[] } {
  const result = invoiceFormSchema.safeParse(values);
  if (result.success) return { ok: true, data: toInvoiceInput(result.data) };
  return {
    ok: false,
    errors: result.error.issues.map((issue) => ({
      path: issue.path.reduce<string>(
        (path, segment) =>
          typeof segment === 'number' ? `${path}[${String(segment)}]` : path ? `${path}.${String(segment)}` : String(segment),
        '',
      ),
      message: issue.message,
    })),
  };
}
