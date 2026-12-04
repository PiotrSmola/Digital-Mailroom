#!/usr/bin/env node
// Checks the API contract files against each other and every fixture against them.
//
//   node docs/api/fixtures/check.mjs [--deps <dir>]
//
// `--deps` is a directory whose node_modules hold `graphql` (16), `yaml` (2), `ajv` (8)
// and `ajv-formats` (3); it defaults to the repository's `frontend/`. Exit code 0 when
// everything holds, 1 with a list of problems otherwise.
//
// What is checked:
// 1. schema.graphql builds; openapi.yaml parses.
// 2. Enums that exist on both sides (statuses, stages, types, departments, roles,
//    rejection reasons, VAT rates, payment forms) have the same values, the REST rule
//    codes and kinds (`POST /validate`) are GraphQL finding codes and kinds, and the
//    REST `InvoiceInput` has the same fields as the GraphQL `Invoice` (recursively).
// 3. Each GraphQL fixture (documents/*, users/*, stats.json) is executed against the
//    schema with a query selecting every field: enum values, nullability, list shapes
//    and custom scalars must hold, and the result must equal the fixture exactly (no
//    missing or extra keys).
// 4. Each REST/WebSocket fixture (users/*, rest/*, events/*) validates against its
//    OpenAPI component schema, and every invoice in a document fixture validates as
//    the REST `InvoiceInput` (what the panel shows can be sent back on approve).
// 5. A few invariants of the contract that a schema cannot express (see `invariants`),
//    among them the grounding evidence of field states (`checkEvidence`, contract 1.2).

import { readFileSync, readdirSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { isDeepStrictEqual } from 'node:util';

const here = dirname(fileURLToPath(import.meta.url));
const apiDir = resolve(here, '..');
const depsArg = process.argv.indexOf('--deps');
const depsDir =
  depsArg > 0 ? resolve(process.argv[depsArg + 1]) : resolve(apiDir, '..', '..', 'frontend');
const require = createRequire(join(depsDir, 'package.json'));

const graphql = require('graphql');
const YAML = require('yaml');
const ajvModule = require('ajv/dist/2020');
const Ajv2020 = ajvModule.default ?? ajvModule;
const formatsModule = require('ajv-formats');
const addFormats = formatsModule.default ?? formatsModule;

const problems = [];
const fail = (where, message) => problems.push(`${where}: ${message}`);
const readJson = (path) => JSON.parse(readFileSync(path, 'utf8'));
const show = (path) => relative(apiDir, path).replaceAll('\\', '/');
const listJson = (dir) =>
  readdirSync(dir)
    .filter((name) => name.endsWith('.json'))
    .sort()
    .map((name) => join(dir, name));

// ------------------------------------------------------------------------------ load

const schema = graphql.buildSchema(readFileSync(join(apiDir, 'schema.graphql'), 'utf8'));
const openapi = YAML.parse(readFileSync(join(apiDir, 'openapi.yaml'), 'utf8'));
const components = openapi.components.schemas;

const VAT_RATES = ['23', '8', '5', '0 KR', 'zw'];
const PAYMENT_FORMS = ['1', '2', '3', '4', '5', '6', '7'];

// Custom scalars refuse anything outside their documented form.
const scalarChecks = {
  DateTime: (v) =>
    typeof v === 'string' &&
    /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/.test(v) &&
    new Date(v).toISOString() === v,
  Date: (v) =>
    typeof v === 'string' &&
    /^\d{4}-\d{2}-\d{2}$/.test(v) &&
    !Number.isNaN(Date.parse(`${v}T00:00:00Z`)) &&
    new Date(`${v}T00:00:00Z`).toISOString().startsWith(v),
  Decimal: (v) => typeof v === 'string' && /^-?\d+(\.\d+)?$/.test(v),
  JSON: (v) =>
    v !== null &&
    typeof v === 'object' &&
    !Array.isArray(v) &&
    Object.values(v).every((item) => typeof item === 'string'),
  VatRate: (v) => VAT_RATES.includes(v),
  PaymentForm: (v) => PAYMENT_FORMS.includes(v),
};
for (const [name, check] of Object.entries(scalarChecks)) {
  const type = schema.getType(name);
  if (!type) {
    fail('schema.graphql', `scalar ${name} is missing`);
    continue;
  }
  type.serialize = (value) => {
    if (!check(value)) throw new TypeError(`${name} cannot represent ${JSON.stringify(value)}`);
    return value;
  };
}

// --------------------------------------------------------- 2. cross-file consistency

const graphqlEnum = (name) => schema.getType(name).getValues().map((value) => value.name);
const sameValues = (a, b) => isDeepStrictEqual([...a].sort(), [...b].sort());
const enumPairs = [
  ['DocumentStatus', 'DocumentStatus'],
  ['Stage', 'Stage'],
  ['DocType', 'DocType'],
  ['Department', 'Department'],
  ['UserRole', 'UserRole'],
  ['RejectionReason', 'RejectionReason'],
];
for (const [gql, rest] of enumPairs) {
  if (!sameValues(graphqlEnum(gql), components[rest].enum)) {
    fail('enums', `GraphQL ${gql} and OpenAPI ${rest} differ`);
  }
}
if (!sameValues(components.KnownDocType.enum, graphqlEnum('DocType').filter((v) => v !== 'unknown'))) {
  fail('enums', 'OpenAPI KnownDocType must be DocType without unknown');
}
if (!sameValues(components.VatRate.enum, VAT_RATES)) fail('enums', 'OpenAPI VatRate differs');
const subset = (rest, gql) => {
  const known = new Set(graphqlEnum(gql));
  for (const value of rest) if (!known.has(value)) fail('enums', `${value} is not a GraphQL ${gql}`);
};
subset(components.RuleCode.enum, 'FindingCode');
subset(components.RuleKind.enum, 'FindingKind');
subset(components.RuleFieldState.properties.state.enum, 'FieldState');
if (!sameValues(components.FieldStateBasis.enum, graphqlEnum('FieldStateBasis'))) {
  fail('enums', 'GraphQL FieldStateBasis and OpenAPI FieldStateBasis differ');
}
if (!sameValues(components.PaymentForm.enum, PAYMENT_FORMS)) fail('enums', 'OpenAPI PaymentForm differs');

/** Whether an OpenAPI property schema admits null (`type: [..., 'null']`, or a null branch). */
const allowsNull = (property) =>
  property.type === 'null' ||
  (Array.isArray(property.type) && property.type.includes('null')) ||
  [...(property.oneOf ?? []), ...(property.anyOf ?? [])].some(allowsNull);

// REST RuleFieldState <-> GraphQL FieldStateEntry: the same properties, required in REST
// exactly when non-null in GraphQL, and admitting null exactly when nullable.
{
  const fields = schema.getType('FieldStateEntry').getFields();
  const rest = components.RuleFieldState;
  if (!sameValues(Object.keys(fields), Object.keys(rest.properties))) {
    fail('field state shape', 'GraphQL FieldStateEntry and OpenAPI RuleFieldState have different fields');
  }
  const required = new Set(rest.required ?? []);
  for (const [name, field] of Object.entries(fields)) {
    const property = rest.properties[name];
    if (!property) continue;
    const nonNull = graphql.isNonNullType(field.type);
    if (nonNull !== required.has(name)) {
      fail('field state shape', `FieldStateEntry.${name}: GraphQL non-null=${nonNull}, REST required=${required.has(name)}`);
    }
    if (nonNull === allowsNull(property)) {
      fail('field state shape', `FieldStateEntry.${name}: GraphQL nullable=${!nonNull}, REST admits null=${allowsNull(property)}`);
    }
  }
}

// REST InvoiceInput <-> GraphQL Invoice, field by field.
const inputPairs = [
  ['Invoice', 'InvoiceInput'],
  ['Party', 'PartyInput'],
  ['InvoiceLine', 'InvoiceLineInput'],
  ['RateTotal', 'RateTotalInput'],
  ['Payment', 'PaymentInput'],
];
for (const [gql, rest] of inputPairs) {
  const fields = schema.getType(gql).getFields();
  const properties = components[rest].properties;
  if (!sameValues(Object.keys(fields), Object.keys(properties))) {
    fail('invoice shape', `GraphQL ${gql} and OpenAPI ${rest} have different fields`);
  }
  const required = new Set(components[rest].required ?? []);
  for (const [name, field] of Object.entries(fields)) {
    const nonNull = graphql.isNonNullType(field.type);
    // Non-null in GraphQL = required in REST, except fields with a server default.
    const hasDefault = properties[name] && 'default' in properties[name];
    if (nonNull !== required.has(name) && !(nonNull && hasDefault)) {
      fail('invoice shape', `${gql}.${name}: GraphQL non-null=${nonNull}, REST required=${required.has(name)}`);
    }
  }
}

// ------------------------------------------------------------- 3. GraphQL fixtures

/** A selection of every field of `type` (arguments with defaults only). */
function selectAll(type, depth = 0) {
  if (depth > 10) throw new Error(`selection too deep at ${type.name}`);
  const parts = [];
  for (const field of Object.values(type.getFields())) {
    const needsArgs = field.args.some(
      (arg) => graphql.isNonNullType(arg.type) && arg.defaultValue === undefined,
    );
    if (needsArgs) continue;
    const named = graphql.getNamedType(field.type);
    if (graphql.isObjectType(named)) {
      parts.push(`${field.name} { ${selectAll(named, depth + 1)} }`);
    } else if (graphql.isUnionType(named)) {
      const members = named
        .getTypes()
        .map((member) => `... on ${member.name} { ${selectAll(member, depth + 1)} }`)
        .join(' ');
      parts.push(`${field.name} { __typename ${members} }`);
    } else {
      parts.push(field.name);
    }
  }
  return parts.join(' ');
}

/** Paths where `actual` and `expected` differ (for readable failures). */
function differences(actual, expected, path = '$') {
  if (isDeepStrictEqual(actual, expected)) return [];
  if (
    actual &&
    expected &&
    typeof actual === 'object' &&
    typeof expected === 'object' &&
    Array.isArray(actual) === Array.isArray(expected)
  ) {
    const keys = new Set([...Object.keys(actual), ...Object.keys(expected)]);
    return [...keys].flatMap((key) => {
      if (!(key in actual)) return [`${path}.${key} is not in the schema (or not selected)`];
      if (!(key in expected)) return [`${path}.${key} is missing in the fixture`];
      return differences(actual[key], expected[key], `${path}.${key}`);
    });
  }
  return [`${path}: got ${JSON.stringify(actual)}, fixture has ${JSON.stringify(expected)}`];
}

function runQuery(where, source, rootValue, pick) {
  const result = graphql.graphqlSync({ schema, source, rootValue });
  if (result.errors?.length) {
    for (const error of result.errors) {
      fail(where, `${error.message} (at ${(error.path ?? []).join('.')})`);
    }
    return;
  }
  const { data, fixture } = pick(result.data);
  for (const difference of differences(data, fixture)) fail(where, difference);
}

const documentSelection = selectAll(schema.getType('Document'));
const userSelection = selectAll(schema.getType('User'));
const statsSelection = selectAll(schema.getType('Stats'));

const documentFiles = listJson(join(here, 'documents'));
const documents = documentFiles.map((path) => ({ path, doc: readJson(path) }));
for (const { path, doc } of documents) {
  runQuery(
    show(path),
    `query { document(id: ${JSON.stringify(doc.id)}) { ${documentSelection} } }`,
    { document: () => doc },
    (data) => ({ data: data.document, fixture: doc }),
  );
}

const userFiles = listJson(join(here, 'users'));
for (const path of userFiles) {
  const user = readJson(path);
  runQuery(show(path), `query { me { ${userSelection} } }`, { me: () => user }, (data) => ({
    data: data.me,
    fixture: user,
  }));
}

const statsPath = join(here, 'stats.json');
const stats = readJson(statsPath);
runQuery(
  show(statsPath),
  `query { stats(range: {from: ${JSON.stringify(stats.range.from)}, to: ${JSON.stringify(stats.range.to)}}) { ${statsSelection} } }`,
  { stats: () => stats },
  (data) => ({ data: data.stats, fixture: stats }),
);

// ------------------------------------------------------ 4. REST and WebSocket fixtures

const ajv = new Ajv2020({ strict: false, allErrors: true, validateSchema: false });
addFormats(ajv);
ajv.addFormat('password', true);
ajv.addFormat('binary', true);
ajv.addSchema(openapi, 'openapi');
const validator = (name) => {
  const validate = ajv.getSchema(`openapi#/components/schemas/${name}`);
  if (!validate) throw new Error(`OpenAPI schema ${name} not found`);
  return validate;
};
function validateAs(where, name, value) {
  const validate = validator(name);
  if (!validate(value)) {
    for (const error of validate.errors) {
      fail(where, `${name}${error.instancePath} ${error.message} ${JSON.stringify(error.params)}`);
    }
  }
}

const restSchemas = {
  'approve-with-corrections.request.json': 'ApproveRequest',
  'validate.request.json': 'ValidateRequest',
  'validate.response.json': 'ValidationResult',
  'too-many-requests.response.json': 'Error',
  'approve.response.json': 'ActionResult',
  'reject.request.json': 'RejectRequest',
  'retry.request.json': 'RetryRequest',
  'retry.response.json': 'ActionResult',
  'reclassify.request.json': 'ReclassifyRequest',
  'upload.response.json': 'DocumentAccepted',
  'upload-duplicate.response.json': 'DuplicateDocumentError',
  'version-conflict.response.json': 'Error',
  'invalid-document-data.response.json': 'Error',
  'token.response.json': 'TokenResponse',
};
for (const path of listJson(join(here, 'rest'))) {
  const name = path.split(/[\\/]/).pop();
  const schemaName = restSchemas[name];
  if (!schemaName) {
    fail(show(path), 'no OpenAPI schema mapped for this fixture (add it to restSchemas)');
    continue;
  }
  validateAs(show(path), schemaName, readJson(path));
}
for (const path of userFiles) validateAs(show(path), 'User', readJson(path));
// WebSocket messages: the member schema named by `type` (the discriminator mapping), so
// a broken message reports its own problems instead of every oneOf branch.
const eventSchemas = {
  ...components.WsServerMessage.discriminator.mapping,
  pong: '#/components/schemas/WsPong',
};
for (const path of listJson(join(here, 'events'))) {
  const message = readJson(path);
  const ref = eventSchemas[message.type];
  if (!ref) {
    fail(show(path), `unknown message type ${JSON.stringify(message.type)}`);
    continue;
  }
  validateAs(show(path), ref.split('/').pop(), message);
}

// GraphQL invoice data -> REST InvoiceInput (round trip of "approve with corrections").
const withoutTypename = (value) => {
  const { __typename, ...rest } = value;
  void __typename;
  return rest;
};
for (const { path, doc } of documents) {
  for (const key of ['extracted', 'final']) {
    if (doc[key]?.__typename === 'Invoice') {
      validateAs(`${show(path)} ${key}`, 'InvoiceInput', withoutTypename(doc[key]));
    }
  }
}

// ------------------------------------------------------------------ 5. invariants

/**
 * The summary the backend builds from the data (`api/graphql/types.py`, `summary`). For an
 * invoice only `totalGross` is compared (the other members are covered by the fixtures).
 */
function expectedSummary(data, summary) {
  const empty = {
    reference: null,
    counterpartyName: null,
    counterpartyNip: null,
    totalGross: null,
    currency: null,
    issueDate: null,
  };
  switch (data.__typename) {
    case 'Invoice':
      return { ...summary, totalGross: data.totalGross };
    case 'TraineeRequest':
      return { ...empty, reference: data.traineeNumber, counterpartyName: data.fullName, issueDate: data.requestDate };
    case 'CustomerEmail':
      return { ...empty, reference: data.subject, counterpartyName: data.sender };
    default:
      return null;
  }
}

const PROCESSING = ['RECEIVED', 'TEXT_READY', 'CLASSIFIED', 'EXTRACTED'];

/** Paths of the non-null leaves of invoice data (`lines[0].netValue`), without `__typename`. */
function leafPaths(value, prefix = '') {
  if (Array.isArray(value)) return value.flatMap((item, index) => leafPaths(item, `${prefix}[${index}]`));
  if (value !== null && typeof value === 'object') {
    return Object.entries(value)
      .filter(([key]) => key !== '__typename')
      .flatMap(([key, item]) => leafPaths(item, prefix ? `${prefix}.${key}` : key));
  }
  return value === null || value === undefined ? [] : [prefix];
}

/**
 * The grounding evidence of a field state (contract 1.2): offsets only with `source_text`
 * (both or neither, start < end), `rule` exactly with basis `rule`, a `rule_failed` leaf
 * rests on one of its own findings, a `confirmed` one on a rule only when that rule passed
 * (`findings`: the document's findings), and nothing vouches for
 * `uncertain`/`model_judgement`. `corrected`: data a person typed or checked, where only a
 * failed rule is evidence.
 */
function checkEvidence(where, entry, { contentKind = null, corrected = false, findings = [] } = {}) {
  const at = `${where} ${entry.path}`;
  const basis = entry.basis ?? null;
  const start = entry.start ?? null;
  const end = entry.end ?? null;
  const rule = entry.rule ?? null;
  if ((start === null) !== (end === null)) fail(at, 'start and end are set together');
  if (start !== null && (basis !== 'source_text' || !(start >= 0 && end > start))) {
    fail(at, 'offsets only with basis source_text, 0 <= start < end');
  }
  if ((basis === 'rule') !== (rule !== null)) fail(at, 'rule is set exactly with basis rule');
  if (entry.state === 'rule_failed') {
    if (basis !== 'rule' || !entry.findings.some((finding) => finding.code === rule)) {
      fail(at, 'a rule_failed leaf rests on the rule of one of its findings');
    }
  } else if (entry.state === 'confirmed') {
    if (corrected ? basis !== null : basis === null) {
      fail(at, corrected ? 'a confirmed leaf of corrected data has no basis' : 'a confirmed leaf says what it rests on');
    }
    if (basis === 'xml' && contentKind !== 'xml') fail(at, 'basis xml only for KSeF XML');
    if (basis === 'rule' && !findings.some((finding) => finding.passed && finding.code === rule)) {
      fail(at, `confirmed by rule ${rule}, which has no passed finding`);
    }
  } else if (basis !== null) {
    fail(at, `nothing vouches for ${entry.state}`);
  }
}

/** Rule results for corrected data (`finalFindings`/`finalFieldStates`, `POST /validate`). */
function checkRuleResult(where, data, findings, fieldStates) {
  for (const finding of findings) {
    if (finding.stage !== 'validate') fail(where, `finding ${finding.code}: stage must be validate`);
    if (!components.RuleCode.enum.includes(finding.code)) fail(where, `${finding.code} is not a rule code`);
  }
  const paths = fieldStates.map((entry) => entry.path);
  if (!isDeepStrictEqual(paths, leafPaths(data))) fail(where, 'field states must list every non-null leaf of the data, in order');
  for (const entry of fieldStates) {
    const failed = findings.filter((finding) => !finding.passed && finding.field === entry.path);
    if (!['confirmed', 'rule_failed'].includes(entry.state)) fail(where, `${entry.path}: state ${entry.state}`);
    if ((entry.state === 'rule_failed') !== (failed.length > 0)) fail(where, `${entry.path}: rule_failed exactly with a failed finding`);
    if (!isDeepStrictEqual(entry.findings, failed)) fail(where, `${entry.path}: findings must be the failed findings of this path`);
    checkEvidence(where, entry, { corrected: true });
  }
}

const validateRequest = readJson(join(here, 'rest', 'validate.request.json'));
const validateResponse = readJson(join(here, 'rest', 'validate.response.json'));
checkRuleResult('rest/validate.response.json', validateRequest.data, validateResponse.findings, validateResponse.fieldStates);

const ids = new Set();
for (const { path, doc } of documents) {
  const where = show(path);
  if (ids.has(doc.id)) fail(where, `duplicate id ${doc.id}`);
  ids.add(doc.id);
  if ((doc.status === 'FAILED') !== (doc.failure !== null)) {
    fail(where, 'failure must be set exactly when status is FAILED');
  }
  if (doc.review) {
    const expected = doc.review.decision === 'rejected' ? ['REJECTED'] : ['APPROVED', 'EXPORTED'];
    if (!expected.includes(doc.status)) fail(where, `review ${doc.review.decision} with status ${doc.status}`);
    if ((doc.review.decision === 'rejected') !== (doc.review.rejectionReason !== null)) {
      fail(where, 'rejectionReason must be set exactly for rejections');
    }
  }
  if (['APPROVED', 'EXPORTED'].includes(doc.status) && doc.docType === 'invoice' && !doc.final) {
    fail(where, 'an approved invoice has final data');
  }
  // `reviewAssignment.pending`: the review is pending (NEEDS_REVIEW, or FAILED at export
  // with a correctable refusal); a saved assignment of a finished review is not.
  const assignment = doc.reviewAssignment;
  if (doc.status === 'NEEDS_REVIEW' && !assignment?.pending) {
    fail(where, 'a NEEDS_REVIEW document has a pending reviewAssignment');
  }
  if (assignment?.pending) {
    const correctable = doc.status === 'FAILED' && doc.failure?.stage === 'export';
    if (doc.status !== 'NEEDS_REVIEW' && !correctable) {
      fail(where, `reviewAssignment.pending only for NEEDS_REVIEW or a refused export, not ${doc.status}`);
    }
  } else if (assignment && assignment.overdue) {
    fail(where, 'a finished review (pending: false) is never overdue');
  }
  if (PROCESSING.includes(doc.status)) {
    if (doc.availableActions.length && !isDeepStrictEqual(doc.availableActions, ['retry'])) {
      fail(where, `only retry (stuck, admin) is available in ${doc.status}`);
    }
  } else if (!['NEEDS_REVIEW', 'FAILED'].includes(doc.status) && doc.availableActions.length) {
    fail(where, `no actions are available in ${doc.status}`);
  }
  if (doc.finalFindings.length || doc.finalFieldStates.length) {
    if (!doc.review || doc.review.decision !== 'approved' || !doc.final) {
      fail(where, 'final findings exist only for data a person approved');
    } else {
      checkRuleResult(`${where} final`, doc.final, doc.finalFindings, doc.finalFieldStates);
    }
  }
  if (doc.file.url !== `/api/documents/${doc.id}/file`) fail(where, 'file.url');
  doc.pages.forEach((page, index) => {
    if (page.number !== index + 1 || page.url !== `/api/documents/${doc.id}/pages/${page.number}.png`) {
      fail(where, `pages[${index}]`);
    }
  });
  const data = doc.final ?? doc.extracted;
  if ((data === null) !== (doc.summary === null)) fail(where, 'summary must be set exactly with data');
  if (data) {
    const expected = expectedSummary(data, doc.summary);
    if (expected && !isDeepStrictEqual(doc.summary, expected)) {
      fail(where, `summary of ${data.__typename}: expected ${JSON.stringify(expected)}`);
    }
  }
  for (const entry of doc.fieldStates) {
    if ((entry.state === 'rule_failed') !== (entry.findings.length > 0)) {
      fail(where, `fieldStates ${entry.path}: findings must be listed exactly for rule_failed`);
    }
    for (const finding of entry.findings) {
      if (finding.field !== entry.path || finding.passed) fail(where, `fieldStates ${entry.path}: wrong finding`);
    }
    checkEvidence(`${where} fieldStates`, entry, { contentKind: doc.contentKind, findings: doc.findings });
  }
  let previous = '';
  for (const run of doc.stageRuns) {
    if (run.startedAt < previous || run.finishedAt < run.startedAt) fail(where, `stage run ${run.id} out of order`);
    if (Date.parse(run.finishedAt) - Date.parse(run.startedAt) !== run.durationMs) {
      fail(where, `stage run ${run.id}: durationMs`);
    }
    if ((run.outcome === 'retry' || run.outcome === 'failed') !== (run.errorCode !== null)) {
      fail(where, `stage run ${run.id}: errorCode must be set exactly for retry and failed`);
    }
    previous = run.finishedAt;
  }
}
if (stats.throughput.length === 0) fail('stats.json', 'empty throughput');
const received = stats.throughput.reduce((sum, day) => sum + day.received, 0);
if (received !== stats.received) fail('stats.json', `received ${stats.received} != sum of days ${received}`);
const stageOrder = graphqlEnum('Stage');
if (!isDeepStrictEqual(stats.stageDurations.map((entry) => entry.stage), stageOrder)) {
  fail('stats.json', 'stageDurations must list every stage in order');
}

// --------------------------------------------------------------------------- report

if (problems.length) {
  console.error(`API contract check failed (${problems.length}):`);
  for (const problem of problems) console.error(`  - ${problem}`);
  process.exit(1);
}
console.log(
  `API contract OK: ${documents.length} documents, ${userFiles.length} users, stats, ` +
    `${Object.keys(restSchemas).length} REST and ${listJson(join(here, 'events')).length} WebSocket fixtures.`,
);
