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
//    rejection reasons, VAT rates, payment forms) have the same values, and the
//    REST `InvoiceInput` has the same fields as the GraphQL `Invoice` (recursively).
// 3. Each GraphQL fixture (documents/*, users/*, stats.json) is executed against the
//    schema with a query selecting every field: enum values, nullability, list shapes
//    and custom scalars must hold, and the result must equal the fixture exactly (no
//    missing or extra keys).
// 4. Each REST/WebSocket fixture (users/*, rest/*, events/*) validates against its
//    OpenAPI component schema, and every invoice in a document fixture validates as
//    the REST `InvoiceInput` (what the panel shows can be sent back on approve).
// 5. A few invariants of the contract that a schema cannot express (see `invariants`).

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
if (!sameValues(components.PaymentForm.enum, PAYMENT_FORMS)) fail('enums', 'OpenAPI PaymentForm differs');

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
    if (doc[key]) validateAs(`${show(path)} ${key}`, 'InvoiceInput', withoutTypename(doc[key]));
  }
}

// ------------------------------------------------------------------ 5. invariants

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
  if (!['NEEDS_REVIEW', 'FAILED'].includes(doc.status) && doc.availableActions.length) {
    fail(where, `no actions are available in ${doc.status}`);
  }
  if (doc.file.url !== `/api/documents/${doc.id}/file`) fail(where, 'file.url');
  doc.pages.forEach((page, index) => {
    if (page.number !== index + 1 || page.url !== `/api/documents/${doc.id}/pages/${page.number}.png`) {
      fail(where, `pages[${index}]`);
    }
  });
  const data = doc.final ?? doc.extracted;
  if ((data === null) !== (doc.summary === null)) fail(where, 'summary must be set exactly with data');
  if (data && doc.summary.totalGross !== data.totalGross) fail(where, 'summary.totalGross');
  for (const entry of doc.fieldStates) {
    if ((entry.state === 'rule_failed') !== (entry.findings.length > 0)) {
      fail(where, `fieldStates ${entry.path}: findings must be listed exactly for rule_failed`);
    }
    for (const finding of entry.findings) {
      if (finding.field !== entry.path || finding.passed) fail(where, `fieldStates ${entry.path}: wrong finding`);
    }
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
