// Translating contract codes: enum labels, error messages and finding sentences. The API
// never sends user-facing text; every code has a key in the `contract` namespace
// (checked by contract.test.ts). Views use these helpers instead of building keys.
import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';

import type { RecordCodeFamily, SCHEMA_ENUMS } from '../api/enums';
import { isApiError } from '../api/errors';
import type { Finding } from '../api/generated/schema';
import { formatAmount, formatDate } from './format';
import i18n, { currentLanguage, type Language } from './i18n';

export type EnumName = keyof typeof SCHEMA_ENUMS;
export type EnumValue<N extends EnumName> = (typeof SCHEMA_ENUMS)[N][number];

/** Any key of the contract namespace, unchecked (keys built from codes at run time). */
function contractText(key: string, options?: Record<string, unknown>): string {
  return (i18n.t as unknown as (key: string, options?: Record<string, unknown>) => string)(key, {
    ns: 'contract',
    ...options,
  });
}

function hasContractKey(key: string): boolean {
  return i18n.exists(key, { ns: 'contract' });
}

/** The label of an enum value, e.g. `enumLabel('DocumentStatus', 'NEEDS_REVIEW')`. */
export function enumLabel<N extends EnumName>(name: N, value: EnumValue<N>): string {
  return contractText(`enums.${name}.${value}`);
}

/** `enumLabel` that re-renders on language change. */
export function useEnumLabel(): <N extends EnumName>(name: N, value: EnumValue<N>) => string {
  useTranslation('contract');
  return enumLabel;
}

export function vatRateLabel(rate: string, language: Language = currentLanguage()): string {
  return hasContractKey(`vatRate.${rate}`) ? contractText(`vatRate.${rate}`, { lng: language }) : rate;
}

/**
 * The label of a code inside trainee-request or e-mail data (`requestKind`, `category`,
 * `urgency`), or the value as written when it is not one of the known codes (a rule then
 * reports it).
 */
export function recordCodeLabel(family: RecordCodeFamily, value: string, language: Language = currentLanguage()): string {
  const key = `recordCodes.${family}.${value}`;
  return hasContractKey(key) ? contractText(key, { lng: language }) : value;
}

/** A value in the language's quotation marks: „…” in Polish, “…” in English. */
export function quoted(text: string, language: Language = currentLanguage()): string {
  return language === 'pl' ? `„${text}”` : `“${text}”`;
}

export function paymentFormLabel(form: string): string {
  return hasContractKey(`paymentForm.${form}`) ? contractText(`paymentForm.${form}`) : form;
}

/**
 * The sentence for an error (ApiError code), or the generic one for anything else.
 * `too_many_requests` adds when the next attempt is accepted (`details.retryAfter`).
 */
export function errorMessage(error: unknown): string {
  const code = isApiError(error) ? error.code : 'unexpected_response';
  const sentence = contractText(`errors.codes.${code}`);
  const retryAfter = isApiError(error) ? error.details.retryAfter : undefined;
  if (code !== 'too_many_requests' || typeof retryAfter !== 'number' || !(retryAfter > 0)) return sentence;
  const wait =
    retryAfter < 60
      ? contractText('errors.retryAfterSeconds', { count: Math.ceil(retryAfter) })
      : contractText('errors.retryAfterMinutes', { count: Math.ceil(retryAfter / 60) });
  return `${sentence} ${wait}`;
}

/**
 * A message of the shared invoice schema (`lib/invoiceSchema.ts`): its Zod messages are
 * keys of the contract namespace (`validation.amount`), translated when shown so a
 * language switch also translates errors already on screen. Anything else is returned
 * as it is.
 */
export function validationMessage(message: string | undefined): string | undefined {
  if (!message) return undefined;
  return message.startsWith('validation.') && hasContractKey(message) ? contractText(message) : message;
}

/** A field problem reported by the server (`details.errors[].type`), translated. */
export function fieldErrorMessage(type: string): string {
  const key = `errors.fieldTypes.${type}`;
  return hasContractKey(key) ? contractText(key) : contractText('errors.fieldTypes.fallback');
}

// -------------------------------------------------------------------- findings

const AMOUNT_PARAMS = new Set(['value', 'expected', 'net', 'vat']);
const DATE_PARAMS = new Set(['due_date', 'issue_date', 'payment_date', 'reference_date', 'request_date']);
/** Codes whose `value`/`expected`/`net`/`vat` params are money amounts. */
const AMOUNT_CODES = new Set(['line_net_value', 'rate_totals', 'totals']);
/** Codes whose `allowed` param lists record codes, by the family they belong to. */
const ALLOWED_FAMILY: Partial<Record<string, RecordCodeFamily>> = {
  request_kind: 'requestKind',
  email_category: 'emailCategory',
  email_urgency: 'urgency',
};

/** Bank accounts in findings: an NRB (26 digits) in the groups it is printed in. */
const ACCOUNT_PARAMS = new Set(['account', 'known_accounts', 'bank_account']);

/** `61109010140000071219812874` -> `61 1090 1014 0000 0712 1981 2874`; anything else as it is. */
export function groupedAccount(value: string): string {
  if (!/^\d{26}$/.test(value)) return value;
  return `${value.slice(0, 2)} ${value.slice(2).replace(/(\d{4})(?=\d)/g, '$1 ')}`;
}

/** NIPs in findings (`buyer_organization` also gives ours as `expected`). */
const NIP_PARAMS = new Set(['nip', 'seller_nip', 'known_nips']);

/** `1234563218` -> `123-456-32-18`, the usual written form; anything else as it is. */
export function groupedNip(value: string): string {
  const match = /^(\d{3})(\d{3})(\d{2})(\d{2})$/.exec(value);
  return match ? match.slice(1).join('-') : value;
}

/** A comma-separated list from the backend, spaced (`a,b` -> `a, b`), each item mapped. */
function spacedList(raw: string, map: (item: string) => string = (item) => item): string {
  return raw
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean)
    .map(map)
    .join(', ');
}

/**
 * `params` as they go into the sentence: amounts and dates formatted for the language,
 * VAT rates and document types translated, comma-separated lists spaced. Keys stay
 * snake_case, exactly as the backend sends them (and as the sentences use them).
 */
export function formatFindingParams(finding: Pick<Finding, 'code' | 'params'>, language: Language): Record<string, string> {
  const out: Record<string, string> = {};
  const family = ALLOWED_FAMILY[finding.code];
  for (const [key, raw] of Object.entries(finding.params)) {
    if (AMOUNT_CODES.has(finding.code) && AMOUNT_PARAMS.has(key)) {
      out[key] = formatAmount(raw, language);
    } else if (DATE_PARAMS.has(key)) {
      out[key] = formatDate(raw, language);
    } else if (key === 'rate') {
      out[key] = vatRateLabel(raw, language);
    } else if (key === 'doc_type') {
      out[key] = hasContractKey(`enums.DocType.${raw}`) ? contractText(`enums.DocType.${raw}`, { lng: language }) : raw;
    } else if (ACCOUNT_PARAMS.has(key)) {
      out[key] = spacedList(raw, groupedAccount);
    } else if (NIP_PARAMS.has(key) || (finding.code === 'buyer_organization' && key === 'expected')) {
      out[key] = spacedList(raw, groupedNip);
    } else if (key === 'allowed' && family) {
      // The allowed codes as the labels the person sees at the field, each in quotes.
      out[key] = spacedList(raw, (item) => quoted(recordCodeLabel(family, item, language), language));
    } else if (['request_kind', 'category', 'urgency'].includes(key) && family) {
      // The value outside the list, as written.
      out[key] = quoted(raw, language);
    } else if (['positions', 'document_ids', 'allowed', 'enrolled', 'known_accounts'].includes(key)) {
      out[key] = spacedList(raw);
    } else {
      out[key] = raw;
    }
  }
  return out;
}

/**
 * The sentence for a failed finding, chosen by (`code`, `kind`) and filled from its
 * params; `unsupported_variant` names the variant and the file element. Falls back to a
 * generic sentence with the rule's name for a combination the panel does not know.
 */
export function findingMessage(finding: Pick<Finding, 'code' | 'kind' | 'params'>, language: Language = currentLanguage()): string {
  const params = formatFindingParams(finding, language);
  const lng = { lng: language };
  if (finding.code === 'unsupported_variant') {
    const kind = finding.kind ?? finding.params.reason ?? '';
    const variant = hasContractKey(`enums.FindingKind.${kind}`)
      ? contractText(`enums.FindingKind.${kind}`, lng)
      : kind;
    const sentence = contractText('findings.unsupported_variant.default', { ...lng, variant });
    if (!finding.params.element) return sentence;
    const detail = finding.params.value
      ? contractText('findings.unsupported_variant.elementValue', { ...lng, ...params })
      : contractText('findings.unsupported_variant.element', { ...lng, ...params });
    return `${sentence} ${detail}`;
  }
  const key = `findings.${finding.code}.${finding.kind ?? 'default'}`;
  if (hasContractKey(key)) return contractText(key, { ...lng, ...params });
  return contractText('findings.fallback', { ...lng, rule: contractText(`enums.FindingCode.${finding.code}`, lng) });
}

/** "13 checks passed" for the findings that held. */
export function passedChecksLabel(t: TFunction<'contract'>, count: number): string {
  return t('findings.passedCount', { count });
}
