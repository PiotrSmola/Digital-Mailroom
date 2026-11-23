// Request validation of the mock against the real OpenAPI schemas, with errors shaped
// like the backend's (Pydantic types, camelCase paths with 0-based indexes).
import Ajv2020, { type ErrorObject, type ValidateFunction } from 'ajv/dist/2020';
import addFormats from 'ajv-formats';
import YAML from 'yaml';

import type { FieldError } from '../api/types';
import openapiSource from '@contract/openapi.yaml?raw';

let ajv: Ajv2020 | undefined;
const validators = new Map<string, ValidateFunction>();

function validator(schemaName: string): ValidateFunction {
  let validate = validators.get(schemaName);
  if (validate) return validate;
  if (!ajv) {
    ajv = new Ajv2020({ strict: false, allErrors: true, validateSchema: false });
    addFormats(ajv);
    ajv.addFormat('password', true);
    ajv.addFormat('binary', true);
    ajv.addSchema(YAML.parse(openapiSource) as object, 'openapi');
  }
  validate = ajv.getSchema(`openapi#/components/schemas/${schemaName}`);
  if (!validate) throw new Error(`OpenAPI schema ${schemaName} not found`);
  validators.set(schemaName, validate);
  return validate;
}

/** `/lines/1/quantity` -> `lines[1].quantity`. */
function toPath(pointer: string, extra?: string): string {
  const segments = pointer.split('/').filter(Boolean);
  if (extra) segments.push(extra);
  return segments.reduce(
    (path, segment) => (/^\d+$/.test(segment) ? `${path}[${segment}]` : path ? `${path}.${segment}` : segment),
    '',
  );
}

const PYDANTIC_TYPES: Record<string, string> = {
  required: 'missing',
  additionalProperties: 'extra_forbidden',
  pattern: 'string_pattern_mismatch',
  minLength: 'string_too_short',
  maxLength: 'string_too_long',
  minimum: 'greater_than_equal',
  maximum: 'less_than_equal',
  minItems: 'too_short',
  const: 'literal_error',
  enum: 'enum',
  format: 'date_from_datetime_parsing',
};

function toFieldError(error: ErrorObject): FieldError | null {
  if (error.keyword === 'oneOf' || error.keyword === 'anyOf') return null;
  const params = error.params as { missingProperty?: string; additionalProperty?: string; type?: string };
  const extra = params.missingProperty ?? params.additionalProperty;
  const type =
    error.keyword === 'type' ? `${params.type ?? 'value'}_type` : (PYDANTIC_TYPES[error.keyword] ?? 'value_error');
  return { path: toPath(error.instancePath, extra), type };
}

/** Field errors of a REST body against an OpenAPI component schema (empty when valid). */
export function validateAgainst(schemaName: string, value: unknown): FieldError[] {
  const validate = validator(schemaName);
  if (validate(value)) return [];
  const seen = new Set<string>();
  const errors: FieldError[] = [];
  for (const error of validate.errors ?? []) {
    const fieldError = toFieldError(error);
    if (!fieldError) continue;
    const key = `${fieldError.path} ${fieldError.type}`;
    // `oneOf: [X, null]` reports the value against both branches; keep one entry per path.
    if (seen.has(fieldError.path) || seen.has(key)) continue;
    seen.add(fieldError.path);
    seen.add(key);
    errors.push(fieldError);
  }
  return errors;
}

/** `invalid_document_data` errors (paths relative to `data`). */
export function validateInvoiceInput(data: unknown): FieldError[] {
  return validateAgainst('InvoiceInput', data);
}
