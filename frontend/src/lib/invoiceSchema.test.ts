// The shared invoice schema against the contract: its patterns are openapi.yaml's, every
// fixture invoice passes it and survives the round trip through the form, and its verdict
// on a body is the OpenAPI validator's.
import { describe, expect, it } from 'vitest';
import YAML from 'yaml';

import type { InvoiceInput } from '../api/types';
import { fixtureDocuments } from '../mocks/fixtures';
import { validateInvoiceInput } from '../mocks/validate';
import openapiSource from '@contract/openapi.yaml?raw';
import i18n, { LANGUAGES } from './i18n';
import {
  INVOICE_PATTERNS,
  TEXT_MAX,
  invoiceFormSchema,
  invoiceInputSchema,
  isIsoDate,
  normalizeBankAccount,
  normalizeDecimal,
  normalizeNip,
  parseInvoiceForm,
  toInvoiceFormValues,
  toInvoiceInput,
  type InvoiceFormValues,
  type InvoiceValidationKey,
} from './invoiceSchema';

interface SchemaNode {
  pattern?: string;
  maxLength?: number;
  properties?: Record<string, SchemaNode>;
}
const schemas = (YAML.parse(openapiSource) as { components: { schemas: Record<string, SchemaNode> } }).components.schemas;

function withoutTypename(value: unknown): InvoiceInput {
  return Object.fromEntries(Object.entries(value as object).filter(([key]) => key !== '__typename')) as InvoiceInput;
}

/** The first line of an invoice (every fixture has one). */
function line<T>(invoice: { lines: T[] }): T {
  const first = invoice.lines[0];
  if (!first) throw new Error('no line');
  return first;
}

const fixtureInvoices = fixtureDocuments().flatMap((document) =>
  (['extracted', 'final'] as const)
    // Invoices only: trainee requests and e-mails have no corrections form.
    .filter((key) => document[key]?.__typename === 'Invoice')
    .map((key) => ({ name: `${document.file.filename} ${key}`, invoice: withoutTypename(document[key]) })),
);

function validInput(): InvoiceInput {
  const first = fixtureInvoices[0];
  if (!first) throw new Error('no fixture invoice');
  return structuredClone(first.invoice);
}

function validForm(): InvoiceFormValues {
  return toInvoiceFormValues(validInput());
}

describe('patterns', () => {
  it('are the patterns of openapi.yaml', () => {
    expect(INVOICE_PATTERNS.money.source).toBe(schemas.Money?.pattern);
    expect(INVOICE_PATTERNS.unitPrice.source).toBe(schemas.UnitPrice?.pattern);
    expect(INVOICE_PATTERNS.quantity.source).toBe(schemas.Quantity?.pattern);
    expect(INVOICE_PATTERNS.text.source).toBe(schemas.Text256?.pattern);
    expect(INVOICE_PATTERNS.text.source).toBe(schemas.Text512?.pattern);
    expect(INVOICE_PATTERNS.nip.source).toBe(schemas.PartyInput?.properties?.nip?.pattern);
    expect(INVOICE_PATTERNS.countryCode.source).toBe(schemas.PartyInput?.properties?.countryCode?.pattern);
    expect(TEXT_MAX).toEqual({ short: schemas.Text256?.maxLength, long: schemas.Text512?.maxLength });
  });

  it('dates are real calendar days', () => {
    expect(isIsoDate('2026-11-23')).toBe(true);
    expect(isIsoDate('2024-02-29')).toBe(true);
    expect(isIsoDate('2026-02-29')).toBe(false);
    expect(isIsoDate('2026-13-01')).toBe(false);
    expect(isIsoDate('23.11.2026')).toBe(false);
  });

  it('normalisers accept what people type', () => {
    expect(normalizeDecimal('1 234,50')).toBe('1234.50');
    expect(normalizeDecimal('1 234,5')).toBe('1234.5');
    expect(normalizeNip('PL 583-274-10-92')).toBe('5832741092');
    expect(normalizeNip('583.274.10.92')).toBe('5832741092');
    expect(normalizeNip('583–274–10–92')).toBe('5832741092');
    expect(normalizeBankAccount('PL61 1090 1014 0000 0712 1981 2874')).toBe('61109010140000071219812874');
  });
});

describe('invoiceInputSchema (the request body)', () => {
  it.each(fixtureInvoices.map((entry) => [entry.name, entry.invoice] as const))(
    'accepts the fixture invoice %s',
    (_name, invoice) => {
      expect(invoiceInputSchema.safeParse(invoice).success).toBe(true);
    },
  );

  const mutations: [string, (input: InvoiceInput) => void][] = [
    ['an amount with 3 decimals', (input) => (input.totalGross = '12.345')],
    ['an amount with a comma', (input) => (input.totalNet = '12,34')],
    ['a negative unit price', (input) => (line(input).unitNetPrice = '-1.00')],
    ['a quantity of zero', (input) => (line(input).quantity = '0')],
    ['a quantity with 7 decimals', (input) => (line(input).quantity = '0.0000001')],
    ['a NIP with dashes', (input) => (input.seller.nip = '583-274-10-92')],
    ['a NIP starting with 0', (input) => (input.seller.nip = '0832741092')],
    ['a bank account with spaces', (input) => (input.payment.bankAccount = '61 1090 1014 0000 0712 1981 2874')],
    ['an impossible date', (input) => (input.issueDate = '2026-02-30')],
    ['an unknown VAT rate', (input) => ((input.lines[0] as { vatRate: string }).vatRate = '22')],
    ['an unknown payment form', (input) => ((input.payment as { form: string }).form = '8')],
    ['no lines', (input) => (input.lines = [])],
    ['no rate totals', (input) => (input.rateTotals = [])],
    ['a position of 0', (input) => (line(input).position = 0)],
    ['a name with leading space', (input) => (input.seller.name = ' Firma')],
    ['an empty number', (input) => (input.number = '')],
    ['a currency other than PLN', (input) => ((input as { currency: string }).currency = 'EUR')],
    ['a country code in lower case', (input) => (input.buyer.countryCode = 'pl')],
    ['an unknown field', (input) => ((input as unknown as Record<string, unknown>).discount = '1.00')],
    ['a number too long', (input) => (input.number = 'x'.repeat(257))],
  ];

  it.each(mutations)('refuses %s, like the OpenAPI validator', (_name, mutate) => {
    const input = validInput();
    mutate(input);
    expect(invoiceInputSchema.safeParse(input).success).toBe(false);
    expect(validateInvoiceInput(input)).not.toEqual([]);
  });

  it('accepts a negative amount, null optionals and absent defaults, like the OpenAPI validator', () => {
    const input = validInput();
    input.totalVat = '-12.00';
    input.placeOfIssue = null;
    input.exemptionBasis = null;
    delete input.currency;
    delete input.seller.countryCode;
    input.payment = {};
    expect(invoiceInputSchema.safeParse(input).success).toBe(true);
    expect(validateInvoiceInput(input)).toEqual([]);
  });
});

describe('invoiceFormSchema and the conversions', () => {
  it.each(fixtureInvoices.map((entry) => [entry.name, entry.invoice] as const))(
    'round-trips the fixture invoice %s through the form unchanged',
    (_name, invoice) => {
      const values = toInvoiceFormValues(invoice);
      expect(invoiceFormSchema.safeParse(values).success).toBe(true);
      expect(toInvoiceInput(values)).toEqual(invoice);
    },
  );

  it('the empty form (data typed in by hand) is refused with "required" messages', () => {
    const result = parseInvoiceForm(toInvoiceFormValues(null));
    expect(result.ok).toBe(false);
    if (result.ok) return;
    const byPath = new Map(result.errors.map((error) => [error.path, error.message]));
    expect(byPath.get('number')).toBe('validation.required');
    expect(byPath.get('seller.nip')).toBe('validation.required');
    expect(byPath.get('lines[0].netValue')).toBe('validation.required');
    expect(byPath.get('lines[0].vatRate')).toBe('validation.vatRate');
    expect(byPath.get('rateTotals[0].rate')).toBe('validation.vatRate');
    // Optional fields stay optional.
    expect(byPath.has('payment.dueDate')).toBe(false);
    expect(byPath.has('lines[0].quantity')).toBe(false);
  });

  it('accepts what people type and sends the contract form', () => {
    const values = validForm();
    values.totalGross = '1 234,50';
    values.seller.nip = 'PL 583-274-10-92';
    values.payment.bankAccount = 'PL61 1090 1014 0000 0712 1981 2874';
    line(values).quantity = '0,5';
    line(values).name = '  Usługa   serwisowa ';
    values.buyer.countryCode = 'pl';
    values.payment.dueDate = '';
    values.payment.form = '';
    const result = parseInvoiceForm(values);
    expect(result.ok).toBe(true);
    if (!result.ok) return;
    expect(result.data.totalGross).toBe('1234.50');
    expect(result.data.seller.nip).toBe('5832741092');
    expect(result.data.payment.bankAccount).toBe('61109010140000071219812874');
    expect(result.data.lines[0]?.quantity).toBe('0.5');
    expect(result.data.lines[0]?.name).toBe('Usługa serwisowa');
    expect(result.data.buyer.countryCode).toBe('PL');
    expect(result.data.payment.dueDate).toBeNull();
    expect(result.data.payment.form).toBeNull();
    expect(invoiceInputSchema.safeParse(result.data).success).toBe(true);
    expect(validateInvoiceInput(result.data)).toEqual([]);
  });

  const formMistakes: [string, (values: InvoiceFormValues) => void, string, InvoiceValidationKey][] = [
    ['an amount with 3 decimals', (v) => (v.totalNet = '12,345'), 'totalNet', 'validation.amount'],
    ['a negative unit price', (v) => (line(v).unitNetPrice = '-3'), 'lines[0].unitNetPrice', 'validation.unitPrice'],
    ['a quantity of zero', (v) => (line(v).quantity = '0'), 'lines[0].quantity', 'validation.quantity'],
    ['a NIP of 9 digits', (v) => (v.buyer.nip = '583274109'), 'buyer.nip', 'validation.nip'],
    ['a short account', (v) => (v.payment.bankAccount = '61 1090'), 'payment.bankAccount', 'validation.bankAccount'],
    ['an impossible date', (v) => (v.payment.paymentDate = '2026-02-30'), 'payment.paymentDate', 'validation.date'],
    ['a date in the Polish format', (v) => (v.issueDate = '23.11.2026'), 'issueDate', 'validation.date'],
    ['a position of 0', (v) => (line(v).position = '0'), 'lines[0].position', 'validation.position'],
    ['a country of 3 letters', (v) => (v.seller.countryCode = 'POL'), 'seller.countryCode', 'validation.countryCode'],
    ['a name too long', (v) => (v.seller.name = 'x'.repeat(513)), 'seller.name', 'validation.tooLong'],
    ['no lines', (v) => (v.lines = []), 'lines', 'validation.minLines'],
    ['no rate totals', (v) => (v.rateTotals = []), 'rateTotals', 'validation.minRates'],
    ['an unknown payment form', (v) => ((v.payment as { form: string }).form = '9'), 'payment.form', 'validation.paymentForm'],
  ];

  it.each(formMistakes)('reports %s at its field', (_name, mutate, path, key) => {
    const values = validForm();
    mutate(values);
    const result = parseInvoiceForm(values);
    expect(result.ok).toBe(false);
    if (result.ok) return;
    expect(result.errors).toContainEqual({ path, message: key });
  });

  it('a paid invoice without a payment date is a rule problem, not a format error', () => {
    const values = validForm();
    values.payment.paid = true;
    values.payment.paymentDate = '';
    expect(parseInvoiceForm(values).ok).toBe(true);
  });

  it.each(LANGUAGES)('every message is translated in %s', (language) => {
    const keys = formMistakes.map(([, , , key]) => key);
    keys.push('validation.required', 'validation.vatRate');
    const missing = keys.filter((key) => !i18n.exists(key, { ns: 'contract', lng: language, fallbackLng: false }));
    expect(missing).toEqual([]);
  });
});
