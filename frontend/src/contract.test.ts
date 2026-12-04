// The panel against the API contract (docs/api): every code family the contract defines
// is known to the panel (same values, same order) and translated in both languages, and
// every finding (code, kind) of the contract's table has its own sentence.
import { buildSchema, isEnumType } from 'graphql';
import { describe, expect, it } from 'vitest';
import YAML from 'yaml';

import { SCHEMA_ENUMS, UNSUPPORTED_VARIANTS } from './api/enums';
import { CLIENT_ERROR_CODES, ERROR_CODES, PAYMENT_FORMS, VAT_RATES } from './api/types';
import { findingMessage } from './lib/codes';
import i18n, { LANGUAGES } from './lib/i18n';
import readme from '@contract/README.md?raw';
import openapiSource from '@contract/openapi.yaml?raw';
import schemaSource from '@contract/schema.graphql?raw';

const schema = buildSchema(schemaSource);
const openapi = YAML.parse(openapiSource) as {
  components: { schemas: Record<string, { enum?: string[] }> };
};

const schemaEnums = Object.values(schema.getTypeMap()).filter(
  (type) => isEnumType(type) && !type.name.startsWith('__'),
);

describe('enums of schema.graphql', () => {
  it('are all listed in api/enums.ts', () => {
    expect(Object.keys(SCHEMA_ENUMS).sort()).toEqual(schemaEnums.map((type) => type.name).sort());
  });

  it.each(Object.entries(SCHEMA_ENUMS))('%s has the same values in the same order', (name, values) => {
    const type = schema.getType(name);
    if (!isEnumType(type)) throw new Error(`${name} is not an enum`);
    expect([...values]).toEqual(type.getValues().map((value) => value.name));
  });

  it('UNSUPPORTED_VARIANTS lists the 25 kinds of unsupported_variant (extraction/ksef/variants.py)', () => {
    expect(UNSUPPORTED_VARIANTS).toHaveLength(25);
  });
});

describe('codes of openapi.yaml', () => {
  it('ErrorCode matches api/types.ts', () => {
    expect([...ERROR_CODES]).toEqual(openapi.components.schemas.ErrorCode?.enum);
  });

  it('VatRate and PaymentForm match api/types.ts', () => {
    expect([...VAT_RATES]).toEqual(openapi.components.schemas.VatRate?.enum);
    expect([...PAYMENT_FORMS]).toEqual(openapi.components.schemas.PaymentForm?.enum);
  });
});

describe.each(LANGUAGES)('translations (%s)', (language) => {
  const t = i18n.getFixedT(language, 'contract');
  const has = (key: string) => i18n.exists(key, { ns: 'contract', lng: language, fallbackLng: false });

  it.each(Object.entries(SCHEMA_ENUMS))('every %s value has a label', (name, values) => {
    const missing = values.filter((value) => !has(`enums.${name}.${value}`));
    expect(missing).toEqual([]);
  });

  it('every error code (contract and client) has a message', () => {
    const missing = [...ERROR_CODES, ...CLIENT_ERROR_CODES].filter((code) => !has(`errors.codes.${code}`));
    expect(missing).toEqual([]);
  });

  it('every VAT rate and payment form has a label', () => {
    expect(VAT_RATES.filter((rate) => !has(`vatRate.${rate}`))).toEqual([]);
    expect(PAYMENT_FORMS.filter((form) => !has(`paymentForm.${form}`))).toEqual([]);
  });

  it('every field state has a hint', () => {
    expect(SCHEMA_ENUMS.FieldState.filter((state) => !has(`fieldStateHint.${state}`))).toEqual([]);
  });

  it('every basis of a field state has a hint (contract 1.2)', () => {
    expect(SCHEMA_ENUMS.FieldStateBasis.filter((basis) => !has(`fieldStateBasisHint.${basis}`))).toEqual([]);
  });

  it('labels are not the raw codes (except proper names)', () => {
    expect(t('enums.DocumentStatus.NEEDS_REVIEW')).not.toBe('NEEDS_REVIEW');
    expect(t('enums.DocType.invoice')).not.toBe('invoice');
  });
});

// ------------------------------------------------------------------------- findings

/**
 * Rows of the README's findings table: `| \`code\` | \`kind\` or (none) | ... |`; an
 * informational finding is marked `\`code\` (passed)`.
 */
function findingRows(): { code: string; kind: string | null; params: string[] }[] {
  const rows: { code: string; kind: string | null; params: string[] }[] = [];
  for (const line of readme.split('\n')) {
    const cells = line.split('|').map((cell) => cell.trim());
    const code = /^`([a-z_]+)`(?: \(passed\))?$/.exec(cells[1] ?? '')?.[1];
    if (!code || !(SCHEMA_ENUMS.FindingCode as readonly string[]).includes(code)) continue;
    const kindCell = cells[2] ?? '';
    const kinds = [...kindCell.matchAll(/`([a-z_0-9]+)`/g)].map((match) => match[1] ?? '');
    const params = [...(cells[4] ?? '').matchAll(/`([a-z_]+)`/g)].map((match) => match[1] ?? '');
    if (code === 'unsupported_variant') {
      for (const kind of UNSUPPORTED_VARIANTS) rows.push({ code, kind, params });
    } else if (kinds.length === 0) {
      rows.push({ code, kind: null, params });
    } else {
      for (const kind of kinds) rows.push({ code, kind, params });
    }
  }
  return rows;
}

describe('finding sentences', () => {
  const rows = findingRows();

  it('the README table was read', () => {
    // Preserve coverage of the expanded unsupported variants and extraction error kinds.
    expect(rows.length).toBeGreaterThan(40);
    expect(new Set(rows.map((row) => row.code))).toEqual(new Set(SCHEMA_ENUMS.FindingCode));
  });

  it.each(LANGUAGES)('every (code, kind) of the contract has its own sentence in %s, with every param filled', (language) => {
    const problems: string[] = [];
    for (const { code, kind, params } of rows) {
      const values = Object.fromEntries(params.map((param, index) => [param, sampleValue(param, index)]));
      const message = findingMessage(
        { code: code as never, kind: kind as never, params: values },
        language,
      );
      const fallback = findingMessage({ code: code as never, kind: 'not_a_kind' as never, params: {} }, language);
      if (code !== 'unsupported_variant' && message === fallback) problems.push(`${code}/${String(kind)}: no sentence`);
      if (message.includes('{{')) problems.push(`${code}/${String(kind)}: unfilled placeholder in "${message}"`);
    }
    expect(problems).toEqual([]);
  });
});

function sampleValue(param: string, index: number): string {
  if (param.endsWith('date')) return '2026-11-23';
  if (['value', 'expected', 'net', 'vat'].includes(param)) return `${String(100 + index)}.50`;
  if (param === 'rate') return '23';
  if (param === 'doc_type') return 'trainee_request';
  if (param === 'count') return '3';
  return `x${String(index)}`;
}
