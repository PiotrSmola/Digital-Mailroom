// The validate-stage rules of the backend (domain/rules/consistency.py, invoice.py and
// pipeline/stages/validate.py), ported for the mock's `POST /validate` and for approving
// with corrections: the same codes, kinds, fields (camelCase) and params, in the same
// order, with exact decimal arithmetic on BigInt (amounts never become floats).
import type { Invoice } from '../api/generated/schema';
import type { RuleFieldState, RuleFinding } from '../api/types';

/** `domain/organization.py` ORGANIZATION_NIP: the buyer every invoice should name. */
export const ORGANIZATION_NIP = '5832741092';

/** Amount comparisons accept a difference up to 1 grosz (`DEFAULT_TOLERANCE`). */
const TOLERANCE = 1n;

const RATE_ORDER = ['23', '8', '5', '0 KR', 'zw'] as const;
const RATE_PERCENT: Record<string, bigint | null> = { '23': 23n, '8': 8n, '5': 5n, '0 KR': 0n, zw: null };

const CONSISTENCY_CODES = [
  'line_positions',
  'line_net_value',
  'rate_totals',
  'totals',
  'due_date',
  'payment',
  'seller_nip',
  'buyer_nip',
  'bank_account',
  'exemption_basis',
] as const;
const INVOICE_RULE_CODES = ['buyer_organization', 'seller_not_buyer', 'issue_date', 'duplicate'] as const;
export const RULE_CODES = [...CONSISTENCY_CODES, ...INVOICE_RULE_CODES] as const;

// ------------------------------------------------------------------ decimals

/** A decimal string as an integer scaled by 10^places (`"12.5"`, 2 -> 1250n). */
function scaled(value: string, places: number): bigint {
  const negative = value.startsWith('-');
  const [whole = '0', fraction = ''] = value.replace('-', '').split('.');
  const result = BigInt(whole) * 10n ** BigInt(places) + BigInt((fraction + '0'.repeat(places)).slice(0, places) || '0');
  return negative ? -result : result;
}

/** `n / d` rounded half away from zero (Python's ROUND_HALF_UP). */
function divRound(n: bigint, d: bigint): bigint {
  const negative = n < 0n !== d < 0n;
  const a = n < 0n ? -n : n;
  const b = d < 0n ? -d : d;
  const q = (a + b / 2n) / b;
  return negative ? -q : q;
}

const cents = (value: string): bigint => scaled(value, 2);

/** Integer grosze as the backend writes a Decimal amount: `"1234.50"`, `"-0.10"`. */
function money(value: bigint): string {
  const negative = value < 0n;
  const abs = negative ? -value : value;
  return `${negative ? '-' : ''}${(abs / 100n).toString()}.${(abs % 100n).toString().padStart(2, '0')}`;
}

const abs = (value: bigint): bigint => (value < 0n ? -value : value);

function lineNetValue(quantity: string, unitNetPrice: string): bigint {
  // quantity: at most 6 decimals, unit price: at most 8 -> product scaled 10^14.
  return divRound(scaled(quantity, 6) * scaled(unitNetPrice, 8), 10n ** 12n);
}

function vatFor(net: bigint, rate: string): bigint {
  const percent = RATE_PERCENT[rate];
  if (percent === null || percent === undefined) return 0n;
  return divRound(net * percent, 100n);
}

// --------------------------------------------------------------- identifiers

const NIP_WEIGHTS = [6, 5, 7, 2, 3, 4, 5, 6, 7];

function normalizeNip(value: string): string {
  return value.replace(/[\s‐-―.-]/g, '').replace(/^PL/i, '');
}

export function isValidNip(value: string): boolean {
  const nip = normalizeNip(value);
  if (!/^[1-9]((\d[1-9])|([1-9]\d))\d{7}$/.test(nip)) return false;
  const sum = NIP_WEIGHTS.reduce((total, weight, index) => total + weight * Number(nip[index]), 0);
  const control = sum % 11;
  return control !== 10 && control === Number(nip[9]);
}

export function isValidNrb(value: string): boolean {
  const nrb = value.replace(/[\s‐-―-]/g, '').replace(/^PL/i, '');
  if (!/^\d{26}$/.test(nrb)) return false;
  // IBAN mod 97 with the country code PL (P = 25, L = 21) moved to the end.
  return BigInt(`${nrb.slice(2)}2521${nrb.slice(0, 2)}`) % 97n === 1n;
}

// --------------------------------------------------------------------- rules

type Problem = Omit<RuleFinding, 'passed' | 'stage'>;

function problem(code: RuleFinding['code'], kind: NonNullable<RuleFinding['kind']>, field: string, params: Record<string, string> = {}): Problem {
  return { code, kind, field, params };
}

function lineProblems(invoice: Invoice): Problem[] {
  const problems: Problem[] = [];
  const positions = invoice.lines.map((line) => line.position);
  if (positions.some((position, index) => position !== index + 1)) {
    problems.push(problem('line_positions', 'not_sequential', 'lines', { positions: positions.join(',') }));
  }
  invoice.lines.forEach((line, index) => {
    if (line.quantity == null || line.unitNetPrice == null) return;
    const expected = lineNetValue(line.quantity, line.unitNetPrice);
    if (abs(cents(line.netValue) - expected) > TOLERANCE) {
      problems.push(
        problem('line_net_value', 'mismatch', `lines[${String(index)}].netValue`, {
          position: String(line.position),
          value: money(cents(line.netValue)),
          expected: money(expected),
        }),
      );
    }
  });
  return problems;
}

function rateTotalProblems(invoice: Invoice): Problem[] {
  const sums = new Map<string, bigint>();
  const counts = new Map<string, number>();
  for (const line of invoice.lines) {
    sums.set(line.vatRate, (sums.get(line.vatRate) ?? 0n) + cents(line.netValue));
    counts.set(line.vatRate, (counts.get(line.vatRate) ?? 0) + 1);
  }
  const problems: Problem[] = [];
  const seen = new Set<string>();
  invoice.rateTotals.forEach((total, index) => {
    const net = cents(total.net);
    const vat = cents(total.vat);
    if (net === 0n && vat === 0n && !sums.get(total.rate)) return; // a row of zeros adds nothing
    const path = `rateTotals[${String(index)}]`;
    if (seen.has(total.rate)) {
      problems.push(problem('rate_totals', 'duplicate_rate', path, { rate: total.rate }));
      return;
    }
    seen.add(total.rate);
    const lineSum = sums.get(total.rate);
    if (lineSum === undefined) {
      problems.push(problem('rate_totals', 'unexpected_rate', path, { rate: total.rate, net: money(net), vat: money(vat) }));
      return;
    }
    if (abs(net - lineSum) > TOLERANCE) {
      problems.push(
        problem('rate_totals', 'net_mismatch', `${path}.net`, { rate: total.rate, value: money(net), expected: money(lineSum) }),
      );
    }
    const expectedVat = vatFor(net, total.rate);
    if (abs(vat - expectedVat) > TOLERANCE * BigInt(counts.get(total.rate) ?? 1)) {
      problems.push(
        problem('rate_totals', 'vat_mismatch', `${path}.vat`, { rate: total.rate, value: money(vat), expected: money(expectedVat) }),
      );
    }
  });
  for (const rate of RATE_ORDER) {
    const lineSum = sums.get(rate) ?? 0n;
    if (lineSum !== 0n && !seen.has(rate)) {
      problems.push(problem('rate_totals', 'missing_rate', 'rateTotals', { rate, expected: money(lineSum) }));
    }
  }
  return problems;
}

function totalProblems(invoice: Invoice): Problem[] {
  const net = invoice.rateTotals.reduce((sum, total) => sum + cents(total.net), 0n);
  const vat = invoice.rateTotals.reduce((sum, total) => sum + cents(total.vat), 0n);
  const comparisons: [NonNullable<RuleFinding['kind']>, string, bigint, bigint][] = [
    ['net_mismatch', 'totalNet', cents(invoice.totalNet), net],
    ['vat_mismatch', 'totalVat', cents(invoice.totalVat), vat],
    ['gross_mismatch', 'totalGross', cents(invoice.totalGross), cents(invoice.totalNet) + cents(invoice.totalVat)],
  ];
  return comparisons
    .filter(([, , value, expected]) => abs(value - expected) > TOLERANCE)
    .map(([kind, field, value, expected]) => problem('totals', kind, field, { value: money(value), expected: money(expected) }));
}

function dateAndIdentifierProblems(invoice: Invoice): Problem[] {
  const problems: Problem[] = [];
  const { payment } = invoice;
  if (!payment.paid && payment.dueDate && payment.dueDate < invoice.issueDate) {
    problems.push(
      problem('due_date', 'before_issue_date', 'payment.dueDate', { due_date: payment.dueDate, issue_date: invoice.issueDate }),
    );
  }
  if (payment.paid && !payment.paymentDate) problems.push(problem('payment', 'paid_without_date', 'payment.paymentDate'));
  if (!payment.paid && payment.paymentDate) {
    problems.push(problem('payment', 'date_without_paid', 'payment.paid', { payment_date: payment.paymentDate }));
  }
  for (const [code, role] of [
    ['seller_nip', 'seller'],
    ['buyer_nip', 'buyer'],
  ] as const) {
    const nip = invoice[role].nip;
    if (!isValidNip(nip)) problems.push(problem(code, 'checksum', `${role}.nip`, { nip }));
  }
  const account = payment.bankAccount;
  if (!payment.paid && !account && payment.form === '6') {
    problems.push(problem('bank_account', 'missing', 'payment.bankAccount'));
  }
  if (account && !isValidNrb(account)) {
    problems.push(problem('bank_account', 'checksum', 'payment.bankAccount', { bank_account: account }));
  }
  const exempt = invoice.lines.some((line) => line.vatRate === 'zw');
  if (exempt && !invoice.exemptionBasis) problems.push(problem('exemption_basis', 'missing', 'exemptionBasis'));
  if (!exempt && invoice.exemptionBasis) {
    problems.push(problem('exemption_basis', 'unexpected', 'exemptionBasis', { exemption_basis: invoice.exemptionBasis }));
  }
  return problems;
}

function invoiceRuleProblems(invoice: Invoice, referenceDate: string, duplicates: readonly string[]): Problem[] {
  const problems: Problem[] = [];
  const buyerNip = normalizeNip(invoice.buyer.nip);
  if (buyerNip !== ORGANIZATION_NIP) {
    problems.push(problem('buyer_organization', 'not_organization', 'buyer.nip', { nip: buyerNip, expected: ORGANIZATION_NIP }));
  }
  const sellerNip = normalizeNip(invoice.seller.nip);
  if (sellerNip === buyerNip) {
    problems.push(problem('seller_not_buyer', 'same_as_buyer', 'seller.nip', { nip: sellerNip }));
  } else if (sellerNip === ORGANIZATION_NIP) {
    problems.push(problem('seller_not_buyer', 'organization_seller', 'seller.nip', { nip: sellerNip }));
  }
  if (invoice.issueDate > referenceDate) {
    problems.push(
      problem('issue_date', 'after_reference_date', 'issueDate', { issue_date: invoice.issueDate, reference_date: referenceDate }),
    );
  }
  if (duplicates.length) {
    problems.push(
      problem('duplicate', 'already_received', 'number', {
        number: invoice.number,
        seller_nip: invoice.seller.nip,
        document_ids: [...duplicates].sort().join(','),
      }),
    );
  }
  return problems;
}

/** Paths of the non-null leaves of invoice data (`lines[0].netValue`), in field order. */
export function leafPaths(value: unknown, prefix = ''): string[] {
  if (Array.isArray(value)) return value.flatMap((item, index) => leafPaths(item, `${prefix}[${String(index)}]`));
  if (value !== null && typeof value === 'object') {
    return Object.entries(value)
      .filter(([key]) => key !== '__typename')
      .flatMap(([key, item]) => leafPaths(item, prefix ? `${prefix}.${key}` : key));
  }
  return value === null || value === undefined ? [] : [prefix];
}

/**
 * The rule results for corrected data (`POST /validate`, and `finalFindings` /
 * `finalFieldStates` on approval): every problem, then one passed finding per rule that
 * held; a leaf is `rule_failed` when a failed finding points at it, else `confirmed`.
 */
export function validateInvoice(
  invoice: Invoice,
  { referenceDate, duplicates = [], additionalFindings = [] }: {
    referenceDate: string;
    duplicates?: readonly string[];
    additionalFindings?: readonly RuleFinding[];
  },
): { findings: RuleFinding[]; fieldStates: RuleFieldState[] } {
  const problems = [
    ...lineProblems(invoice),
    ...rateTotalProblems(invoice),
    ...totalProblems(invoice),
    ...dateAndIdentifierProblems(invoice),
    ...invoiceRuleProblems(invoice, referenceDate, duplicates),
  ];
  const failed: RuleFinding[] = problems.map((entry) => ({ ...entry, passed: false, stage: 'validate' }));
  const failedCodes = new Set(failed.map((finding) => finding.code));
  const passed: RuleFinding[] = RULE_CODES.filter((code) => !failedCodes.has(code)).map((code) => ({
    code,
    kind: null,
    field: null,
    passed: true,
    params: {},
    stage: 'validate',
  }));
  const allFailed = [...failed, ...additionalFindings.filter((finding) => !finding.passed)];
  const fieldStates = leafPaths(invoice).map((path): RuleFieldState => {
    const findings = allFailed.filter((finding) => finding.field === path);
    // A person typed or checked every value: only a failed rule is evidence (contract 1.2).
    const rule = findings[0]?.code ?? null;
    return {
      path,
      state: rule ? 'rule_failed' : 'confirmed',
      basis: rule ? 'rule' : null,
      start: null,
      end: null,
      rule,
      findings,
    };
  });
  return { findings: [...failed, ...passed, ...additionalFindings], fieldStates };
}
