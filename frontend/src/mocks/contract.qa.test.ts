/* eslint-disable @typescript-eslint/no-non-null-assertion, @typescript-eslint/no-confusing-void-expression -- QA tests index into known fixtures and use one-line callbacks */
// QA: the mock API against the contract. Every GraphQL result validates against
// schema.graphql (types, enums, scalar formats), REST answers against openapi.yaml, the
// actions follow the contract's action table, versions and the reviewer scope hold for
// lists, details, actions and WebSocket events.
import {
  getNamedType,
  GraphQLError,
  isEnumType,
  isListType,
  isNonNullType,
  isObjectType,
  isScalarType,
  isUnionType,
  type GraphQLNamedType,
  type GraphQLObjectType,
  type GraphQLOutputType,
} from 'graphql';
import { describe, expect, it, onTestFinished } from 'vitest';

import { PAYMENT_FORMS, VAT_RATES, type DocumentEvent, type InvoiceInput, type User } from '../api/types';
import { ERROR_CODES } from '../api/types';
import { ACCOUNTING_REVIEWER, ADMIN } from './fixtures';
import { computeActions, MockDb } from './db';
import { contractSchema, executeGraphql } from './graphql';
import { validateAgainst } from './validate';
import { mockDb } from '../test/server';
import readme from '@contract/README.md?raw';
import approveWithCorrections from '@contract/fixtures/rest/approve-with-corrections.request.json';

const base = () => window.location.origin;

// ---------------------------------------------------------------- GraphQL validation

const SCALAR_FORMATS: Record<string, (value: unknown) => boolean> = {
  ID: (value) => typeof value === 'string' && value.length > 0,
  String: (value) => typeof value === 'string',
  Int: (value) => Number.isInteger(value),
  Boolean: (value) => typeof value === 'boolean',
  Float: (value) => typeof value === 'number',
  DateTime: (value) => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/.test(value) && !Number.isNaN(Date.parse(value)),
  Date: (value) => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value) && !Number.isNaN(Date.parse(value)),
  Decimal: (value) => typeof value === 'string' && /^-?\d+(\.\d+)?$/.test(value),
  VatRate: (value) => (VAT_RATES as readonly unknown[]).includes(value),
  PaymentForm: (value) => (PAYMENT_FORMS as readonly unknown[]).includes(value),
  JSON: (value) => value !== null && typeof value === 'object' && Object.values(value).every((entry) => typeof entry === 'string'),
};

function selectionOf(type: GraphQLNamedType, depth = 0): string {
  if (depth > 8) throw new Error('selection too deep (cycle in the schema?)');
  if (isUnionType(type)) {
    const members = type.getTypes().map((member) => `... on ${member.name} ${selectionOf(member, depth + 1)}`);
    return `{ __typename ${members.join(' ')} }`;
  }
  if (!isObjectType(type)) return '';
  const parts = Object.values(type.getFields()).map((field) => {
    if (field.args.length > 0) throw new Error(`${type.name}.${field.name} takes arguments`);
    const named = getNamedType(field.type);
    return isObjectType(named) || isUnionType(named) ? `${field.name} ${selectionOf(named, depth + 1)}` : field.name;
  });
  return `{ ${parts.join(' ')} }`;
}

function fullSelection(typeName: string): string {
  const type = contractSchema().getType(typeName);
  if (!type) throw new Error(`no type ${typeName}`);
  return selectionOf(type);
}

/** Checks `value` against the output type; returns what is wrong (empty when valid). */
function problemsOf(type: GraphQLOutputType, value: unknown, path: string, out: string[] = []): string[] {
  if (isNonNullType(type)) {
    if (value === null || value === undefined) out.push(`${path}: null for a non-null field`);
    else problemsOf(type.ofType, value, path, out);
    return out;
  }
  if (value === null) return out;
  if (value === undefined) {
    out.push(`${path}: missing`);
    return out;
  }
  if (isListType(type)) {
    if (!Array.isArray(value)) out.push(`${path}: not a list`);
    else value.forEach((item, index) => problemsOf(type.ofType, item, `${path}[${String(index)}]`, out));
    return out;
  }
  if (isEnumType(type)) {
    if (!type.getValues().some((entry) => entry.value === value)) out.push(`${path}: ${JSON.stringify(value)} is not a ${type.name}`);
    return out;
  }
  if (isScalarType(type)) {
    const check = SCALAR_FORMATS[type.name];
    if (!check) out.push(`${path}: no format check for scalar ${type.name}`);
    else if (!check(value)) out.push(`${path}: ${JSON.stringify(value)} is not a valid ${type.name}`);
    return out;
  }
  if (isUnionType(type)) {
    const typename = (value as { __typename?: string }).__typename;
    const member = type.getTypes().find((candidate) => candidate.name === typename);
    if (!member) out.push(`${path}: ${String(typename)} is not a member of ${type.name}`);
    else problemsOf(member, value, path, out);
    return out;
  }
  if (isObjectType(type)) {
    const record = value as Record<string, unknown>;
    for (const field of Object.values((type as GraphQLObjectType).getFields())) {
      problemsOf(field.type, record[field.name], `${path}.${field.name}`, out);
    }
  }
  return out;
}

async function gql(db: MockDb, user: User, query: string, variables?: Record<string, unknown>) {
  const result = await executeGraphql(db, user, { query, variables });
  if (result.errors?.length) throw new Error(result.errors.map((error: GraphQLError) => error.message).join('; '));
  return result.data as Record<string, unknown>;
}

function queryType(): GraphQLObjectType {
  return contractSchema().getQueryType()!;
}

/** Runs every root field with every field selected and validates what comes back. */
async function validateEverything(db: MockDb, user: User, label: string): Promise<void> {
  const documentSelection = fullSelection('Document');
  const connection = () => `{ nodes ${documentSelection} totalCount pageInfo ${fullSelection('PageInfo')} statusCounts ${fullSelection('StatusCount')} }`;
  const data = await gql(
    db,
    user,
    `query {
      me ${fullSelection('User')}
      documents(page: { first: 100 }) ${connection()}
      failedDocuments(page: { first: 100 }) ${connection()}
      stats(range: { from: "2026-10-25", to: "2026-11-23" }) ${fullSelection('Stats')}
      other: stats(range: { from: "2026-11-01", to: "2026-11-05" }) ${fullSelection('Stats')}
    }`,
  );
  const fields = queryType().getFields();
  const problems: string[] = [];
  for (const [name, value] of Object.entries(data)) {
    const field = fields[name === 'other' ? 'stats' : name];
    if (!field) throw new Error(`no root field ${name}`);
    problemsOf(field.type, value, `${label}.${name}`, problems);
  }
  expect(problems).toEqual([]);

  const nodes = (data.documents as { nodes: { id: string }[] }).nodes;
  for (const { id } of nodes) {
    const one = await gql(db, user, `query One($id: ID!) { document(id: $id) ${documentSelection} }`, { id });
    problemsOf(fields.document!.type, one.document, `${label}.document(${id})`, problems);
  }
  expect(problems).toEqual([]);
}

describe('GraphQL results validate against schema.graphql', () => {
  it('admin: every root field, every field of every fixture document', async () => {
    await validateEverything(mockDb, ADMIN, 'admin');
  });

  it('reviewer: the same, for the scoped data', async () => {
    await validateEverything(mockDb, ACCOUNTING_REVIEWER, 'reviewer');
  });

  it('the schema walker really catches a violation (the check is not vacuous)', () => {
    const documentType = queryType().getFields().document!.type;
    expect(problemsOf(documentType, { id: 'x', version: 'one' }, 'doc').length).toBeGreaterThan(0);
    expect(problemsOf(contractSchema().getQueryType()!.getFields().stats!.type, { received: -1 }, 's').length).toBeGreaterThan(0);
  });

  it('stays valid after every kind of change: approve with corrections, reject, retry, reclassify, upload and the pipeline', async () => {
    const db = new MockDb({ stepDelay: 'manual' });
    const find = (predicate: (document: ReturnType<MockDb['all']>[number]) => boolean) => {
      const found = db.all().find(predicate);
      if (!found) throw new Error('fixture missing');
      return found;
    };
    const needsReview = find((document) => document.status === 'NEEDS_REVIEW' && document.docType === 'invoice' && document.extracted !== null);
    db.approve(ADMIN, needsReview.id, approveWithCorrections as { version: number; data: InvoiceInput });
    const failed = find((document) => document.status === 'FAILED' && document.department === 'accounting');
    db.retry(ADMIN, failed.id, { version: failed.version });
    const unknown = find((document) => document.status === 'NEEDS_REVIEW' && document.docType === 'unknown');
    db.reject(ADMIN, unknown.id, { version: unknown.version, reason: 'other', note: 'x' });
    const other = find((document) => document.status === 'NEEDS_REVIEW' && document.docType === 'invoice' && document.id !== needsReview.id);
    db.reclassify(ADMIN, other.id, { version: other.version, docType: 'trainee_request' });
    for (const [name, type] of [['a.pdf', 'application/pdf'], ['b.xml', 'application/xml'], ['c.eml', 'message/rfc822'], ['d.png', 'image/png'], ['e.jpg', 'image/jpeg']] as const) {
      db.upload(ADMIN, { name, type, size: 10, sha256: name.repeat(8) });
    }
    await validateEverything(db, ADMIN, 'changed');
    db.settle();
    await validateEverything(db, ADMIN, 'settled');
    await validateEverything(db, ACCOUNTING_REVIEWER, 'settled-reviewer');
  });

  it('me over GraphQL is the user REST returns', async () => {
    const data = await gql(mockDb, ACCOUNTING_REVIEWER, 'query { me { id email displayName role department } }');
    expect(data.me).toEqual(ACCOUNTING_REVIEWER);
  });

  it('stats are limited to the reviewer scope (not the whole organisation)', async () => {
    const query = 'query { stats(range: { from: "2026-10-25", to: "2026-11-23" }) { received failureRate { count total } } }';
    const admin = await gql(mockDb, ADMIN, query);
    const reviewer = await gql(mockDb, ACCOUNTING_REVIEWER, query);
    expect(reviewer).not.toEqual(admin);
  });
});

// ------------------------------------------------------------------- action table

type Doc = ReturnType<MockDb['all']>[number];

/** The moment the fixtures show (events/hello.json): their availableActions are the admin's then. */
const FIXTURE_NOW = new Date('2026-11-23T11:00:00.000Z');
const PROCESSING = ['RECEIVED', 'TEXT_READY', 'CLASSIFIED', 'EXTRACTED'];

/** The README table, written out independently of the mock's computeActions(). */
function tableActions(document: Doc, role: User['role'] = 'admin', now: Date = FIXTURE_NOW): string[] {
  if (document.status === 'FAILED') return ['retry', 'reject'];
  if (PROCESSING.includes(document.status)) {
    // Stuck: unchanged for more than 15 minutes; only admins retry it.
    return role === 'admin' && now.getTime() - Date.parse(document.updatedAt) > 15 * 60 * 1000 ? ['retry'] : [];
  }
  if (document.status !== 'NEEDS_REVIEW') return [];
  if (document.docType === 'unknown') return ['reject', 'reclassify'];
  if (document.docType === 'invoice') {
    return document.extracted ? ['approve', 'approve_with_corrections', 'reject', 'reclassify'] : ['approve_with_corrections', 'reject', 'reclassify'];
  }
  return ['approve', 'reject', 'reclassify'];
}

const VALID_INVOICE = approveWithCorrections.data as InvoiceInput;

function attempt(db: MockDb, user: User, document: Doc, action: 'approve' | 'approve_data' | 'reject' | 'retry' | 'reclassify') {
  const version = document.version;
  try {
    switch (action) {
      case 'approve':
        return { ok: db.approve(user, document.id, { version }) } as const;
      case 'approve_data':
        return { ok: db.approve(user, document.id, { version, data: VALID_INVOICE }) } as const;
      case 'reject':
        return { ok: db.reject(user, document.id, { version, reason: 'illegible' }) } as const;
      case 'retry':
        return { ok: db.retry(user, document.id, { version }) } as const;
      case 'reclassify':
        return { ok: db.reclassify(user, document.id, { version, docType: 'invoice' }) } as const;
    }
  } catch (error) {
    const { code, details } = (error as { body: { code: string; details?: Record<string, unknown> } }).body;
    return { error: code, details, status: (error as { status: number }).status } as const;
  }
}

const REFUSAL: Record<string, string> = {
  approve: 'document_not_reviewable',
  approve_data: 'document_not_reviewable',
  reject: 'document_not_rejectable',
  retry: 'document_not_retryable',
  reclassify: 'document_not_reclassifiable',
};
const NEEDED: Record<string, string> = {
  approve: 'approve',
  approve_data: 'approve_with_corrections',
  reject: 'reject',
  retry: 'retry',
  reclassify: 'reclassify',
};

describe('actions follow the contract table', () => {
  it('availableActions of every fixture and of the mock computation equal the README table', () => {
    const db = new MockDb({ stepDelay: 'manual' });
    for (const document of db.all()) {
      expect(document.availableActions, document.file.filename).toEqual(tableActions(document));
      expect(computeActions(document, 'admin', FIXTURE_NOW), document.file.filename).toEqual(tableActions(document));
    }
  });

  const actions = ['approve', 'approve_data', 'reject', 'retry', 'reclassify'] as const;
  const names = new MockDb({ stepDelay: 'manual' }).all().map((document) => document.file.filename);

  describe.each([ADMIN, ACCOUNTING_REVIEWER])('as $role', (user) => {
    it.each(names)('%s: each action is allowed exactly when availableActions lists it', (filename) => {
      for (const action of actions) {
        const db = new MockDb({ stepDelay: 'manual' });
        const document = db.all().find((candidate) => candidate.file.filename === filename)!;
        const inScope = user.role === 'admin' || document.department === user.department || (document.department == null && document.uploadedBy?.id === user.id);
        // What GraphQL offers this user now (the fixture lists the admin's at FIXTURE_NOW).
        const listed = tableActions(document, user.role, new Date()).includes(NEEDED[action] as never);
        const extracted = document.extracted !== null && document.extracted !== undefined;
        const status = document.status;
        const docType = document.docType;
        const outcome = attempt(db, user, document, action);
        const label = `${filename} ${action}`;

        if (!inScope) {
          expect(outcome, label).toMatchObject({ status: 404, error: 'document_not_found' });
          continue;
        }
        if (listed && !(action === 'approve' && !extracted)) {
          expect(outcome, label).toHaveProperty('ok');
        } else {
          expect(outcome, label).toHaveProperty('error');
          const { error, status: http } = outcome as { error: string; status: number };
          expect(http, label).toBeGreaterThanOrEqual(409);
          if (status !== 'NEEDS_REVIEW' && !(action === 'reject' && status === 'FAILED')) {
            expect(error, label).toBe(action === 'retry' && PROCESSING.includes(status) ? 'document_not_stuck' : REFUSAL[action]);
          } else if (status === 'NEEDS_REVIEW' && docType === 'unknown' && action.startsWith('approve')) {
            expect(error, label).toBe('document_type_required');
          }
        }
      }
    });
  });

  it('a refusal for a wrong status names the status the document has', () => {
    const db = new MockDb({ stepDelay: 'manual' });
    const approved = db.all().find((document) => document.status === 'APPROVED')!;
    for (const action of ['approve', 'reject', 'retry', 'reclassify'] as const) {
      const outcome = attempt(db, ADMIN, approved, action) as unknown as { error: string; details: { status: string } };
      expect(outcome.details, action).toEqual({ status: 'APPROVED' });
    }
  });

  it('REJECTED and EXPORTED allow nothing, whatever is asked', () => {
    const db = new MockDb({ stepDelay: 'manual' });
    for (const status of ['REJECTED', 'EXPORTED'] as const) {
      const document = db.all().find((candidate) => candidate.status === status)!;
      for (const action of actions) expect(attempt(db, ADMIN, document, action), `${status} ${action}`).toHaveProperty('error');
    }
  });

  it('after a pipeline pass the offered actions still follow the table (upload, reclassify, retry)', () => {
    const db = new MockDb({ stepDelay: 'manual' });
    const upload = db.upload(ADMIN, { name: 'x.pdf', type: 'application/pdf', size: 5, sha256: 'ab'.repeat(32) });
    db.settle();
    expect(db.find(upload.id)?.availableActions).toEqual(tableActions(db.find(upload.id)!));
    db.reclassify(ADMIN, upload.id, { version: db.find(upload.id)!.version, docType: 'invoice' });
    db.settle();
    expect(db.find(upload.id)).toMatchObject({ status: 'NEEDS_REVIEW', docType: 'invoice', department: 'accounting' });
    expect(db.find(upload.id)?.availableActions).toEqual(['approve_with_corrections', 'reject', 'reclassify']);
    db.reclassify(ADMIN, upload.id, { version: db.find(upload.id)!.version, docType: 'customer_email' });
    db.settle();
    expect(db.find(upload.id)?.availableActions).toEqual(tableActions(db.find(upload.id)!));
  });

  it('a document of a type without a data schema can be approved as the table offers', () => {
    const db = new MockDb({ stepDelay: 'manual' });
    const upload = db.upload(ADMIN, { name: 'y.pdf', type: 'application/pdf', size: 5, sha256: 'cd'.repeat(32) });
    db.settle();
    db.reclassify(ADMIN, upload.id, { version: db.find(upload.id)!.version, docType: 'customer_email' });
    db.settle();
    const document = db.find(upload.id)!;
    expect(document.availableActions).toContain('approve');
    expect(() => db.approve(ADMIN, upload.id, { version: document.version })).not.toThrow();
  });

  it('approve with data for a type that has no data schema is document_data_not_supported', () => {
    const db = new MockDb({ stepDelay: 'manual' });
    const upload = db.upload(ADMIN, { name: 'z.pdf', type: 'application/pdf', size: 5, sha256: 'ef'.repeat(32) });
    db.settle();
    db.reclassify(ADMIN, upload.id, { version: db.find(upload.id)!.version, docType: 'customer_email' });
    db.settle();
    const outcome = attempt(db, ADMIN, db.find(upload.id)!, 'approve_data');
    expect(outcome).toMatchObject({ error: 'document_data_not_supported', status: 422 });
  });

  it('an unsupported invoice (no extracted data) cannot be approved without data, only with it', () => {
    const db = new MockDb({ stepDelay: 'manual' });
    const unsupported = db.all().find((document) => document.status === 'NEEDS_REVIEW' && document.docType === 'invoice' && !document.extracted)!;
    expect(attempt(db, ADMIN, unsupported, 'approve')).toMatchObject({ error: 'document_data_required', status: 422 });
    const outcome = attempt(db, ADMIN, unsupported, 'approve_data');
    expect(outcome).toHaveProperty('ok');
    expect(db.find(unsupported.id)?.review?.correctedFields).toEqual([]);
  });

  it('approved amounts are normalised to two decimals', () => {
    const db = new MockDb({ stepDelay: 'manual' });
    const document = db.all().find((candidate) => candidate.status === 'NEEDS_REVIEW' && candidate.docType === 'invoice' && candidate.extracted)!;
    const data = structuredClone(VALID_INVOICE);
    data.totalGross = '3221.5';
    data.totalNet = '2619';
    db.approve(ADMIN, document.id, { version: document.version, data });
    const final = db.find(document.id)!.final as { totalGross: string; totalNet: string };
    expect([final.totalGross, final.totalNet]).toEqual(['3221.50', '2619.00']);
    expect(db.find(document.id)?.summary?.totalGross).toBe('3221.50');
  });

  it('approved unit prices have at least two decimals and quantities no trailing zeros', () => {
    const db = new MockDb({ stepDelay: 'manual' });
    const document = db.all().find((candidate) => candidate.status === 'NEEDS_REVIEW' && candidate.docType === 'invoice' && candidate.extracted)!;
    const data = structuredClone(VALID_INVOICE);
    data.lines[0]!.unitNetPrice = '12.5';
    data.lines[0]!.quantity = '2.50';
    db.approve(ADMIN, document.id, { version: document.version, data });
    const line = (db.find(document.id)!.final as { lines: { unitNetPrice: string; quantity: string }[] }).lines[0]!;
    expect([line.unitNetPrice, line.quantity]).toEqual(['12.50', '2.5']);
  });
});

// ----------------------------------------------------------------------- versions

describe('versions', () => {
  it('every successful action bumps the version by exactly one, and REST and GraphQL agree', async () => {
    const db = new MockDb({ stepDelay: 'manual' });
    const review = db.all().find((document) => document.status === 'NEEDS_REVIEW' && document.docType === 'invoice' && document.extracted)!;
    const failed = db.all().find((document) => document.status === 'FAILED' && document.department === 'accounting')!;
    const cases: [Doc, () => { version: number }][] = [
      [review, () => db.reclassify(ADMIN, review.id, { version: review.version, docType: 'invoice' })],
      [failed, () => db.retry(ADMIN, failed.id, { version: failed.version })],
    ];
    for (const [document, act] of cases) {
      const before = document.version;
      const result = act();
      expect(result.version).toBe(before + 1);
      const data = await gql(db, ADMIN, 'query($id: ID!) { document(id: $id) { version } }', { id: document.id });
      expect((data.document as { version: number }).version).toBe(result.version);
    }
    const next = db.all().find((document) => document.status === 'NEEDS_REVIEW' && document.id !== review.id)!;
    const before = next.version;
    expect(db.reject(ADMIN, next.id, { version: before, reason: 'illegible' }).version).toBe(before + 1);
  });

  it('every pipeline step bumps it too, so events can be ordered', () => {
    const db = new MockDb({ stepDelay: 'manual' });
    const versions: number[] = [];
    const upload = db.upload(ADMIN, { name: 'v.pdf', type: 'application/pdf', size: 5, sha256: '12'.repeat(32) });
    versions.push(upload.version);
    db.subscribe((change) => {
      if (change.after.id === upload.id) versions.push(change.after.version);
    });
    db.settle();
    expect(versions).toEqual([1, 2, 3]);
  });

  it.each([
    ['older', -1],
    ['newer', 1],
  ])('a %s version is document_version_conflict with the current status and version, for every action', (_name, delta) => {
    const actions = ['approve', 'reject', 'retry', 'reclassify'] as const;
    for (const action of actions) {
      const db = new MockDb({ stepDelay: 'manual' });
      const pool = action === 'retry' ? db.all().filter((document) => document.status === 'FAILED') : db.all().filter((document) => document.status === 'NEEDS_REVIEW' && document.extracted);
      const document = pool[0]!;
      const version = document.version + delta;
      const run = () => {
        switch (action) {
          case 'approve':
            return db.approve(ADMIN, document.id, { version });
          case 'reject':
            return db.reject(ADMIN, document.id, { version, reason: 'illegible' });
          case 'retry':
            return db.retry(ADMIN, document.id, { version });
          case 'reclassify':
            return db.reclassify(ADMIN, document.id, { version, docType: 'invoice' });
        }
      };
      expect(run, action).toThrow();
      try {
        run();
      } catch (error) {
        expect((error as { status: number }).status).toBe(409);
        expect((error as { body: unknown }).body).toEqual({ code: 'document_version_conflict', details: { status: document.status, version: document.version } });
      }
      expect(db.find(document.id)?.version, 'nothing changed').toBe(document.version);
    }
  });

  it('the version of a stale request is checked before the status', () => {
    const db = new MockDb({ stepDelay: 'manual' });
    const approved = db.all().find((document) => document.status === 'APPROVED')!;
    const outcome = attempt(db, ADMIN, { ...approved, version: approved.version + 5 }, 'approve');
    expect(outcome).toMatchObject({ status: 409, error: 'document_version_conflict' });
  });

  it('an integration may omit the version (the action then runs on the current one)', () => {
    const db = new MockDb({ stepDelay: 'manual' });
    const failed = db.all().find((document) => document.status === 'FAILED')!;
    expect(db.retry(ADMIN, failed.id, {} as { version: number }).version).toBe(failed.version);
  });
});

// ---------------------------------------------------------------------- reviewer scope

describe('reviewer scope', () => {
  const reviewerVisible = async () => {
    const data = await gql(mockDb, ACCOUNTING_REVIEWER, 'query { documents(page: { first: 100 }) { totalCount nodes { id department uploadedBy { id } } statusCounts { status count } } }');
    return data.documents as { totalCount: number; nodes: { id: string; department: string | null; uploadedBy: { id: string } | null }[]; statusCounts: { count: number }[] };
  };

  it('lists only the department and own department-less uploads (01-07, 09, 10, 11)', async () => {
    const all = mockDb.all();
    const expected = [1, 2, 3, 4, 5, 6, 7, 9, 10, 11].map((number) => all[number - 1]!.id);
    const { nodes, totalCount } = await reviewerVisible();
    expect(nodes.map((node) => node.id).sort()).toEqual([...expected].sort());
    expect(totalCount).toBe(10);
    for (const node of nodes) expect(node.department === 'accounting' || (node.department === null && node.uploadedBy?.id === ACCOUNTING_REVIEWER.id)).toBe(true);
  });

  it('status counts and totals never include what the reviewer may not see, under any filter', async () => {
    const { statusCounts, totalCount } = await reviewerVisible();
    expect(statusCounts.reduce((sum, entry) => sum + entry.count, 0)).toBe(totalCount);

    for (const filter of ['{ department: [customer_service] }', '{ department: [trainee_office] }', '{ search: "wektra" }', '{ docType: [unknown] }', '{ status: [REJECTED] }']) {
      const data = await gql(mockDb, ACCOUNTING_REVIEWER, `query { documents(filter: ${filter}) { totalCount nodes { id } statusCounts { count } } }`);
      const result = data.documents as { totalCount: number; nodes: { id: string }[]; statusCounts: { count: number }[] };
      const hidden = new Set(mockDb.all().filter((document) => document.department !== 'accounting' && document.uploadedBy?.id !== ACCOUNTING_REVIEWER.id).map((document) => document.id));
      expect(result.nodes.filter((node) => hidden.has(node.id)), filter).toEqual([]);
      expect(result.statusCounts.reduce((sum, entry) => sum + entry.count, 0), filter).toBeLessThanOrEqual(10);
    }
  });

  it('searching for an out-of-scope document by file name finds nothing', async () => {
    const hidden = mockDb.all()[7]!; // 08, admin's department-less upload
    const data = await gql(mockDb, ACCOUNTING_REVIEWER, 'query($s: String) { documents(filter: { search: $s }) { totalCount } }', { s: hidden.file.filename });
    expect((data.documents as { totalCount: number }).totalCount).toBe(0);
  });

  it('failedDocuments lists only the failures in scope (09, not 08)', async () => {
    const data = await gql(mockDb, ACCOUNTING_REVIEWER, 'query { failedDocuments { totalCount nodes { id } } }');
    const failed = data.failedDocuments as { totalCount: number; nodes: { id: string }[] };
    expect(failed.nodes.map((node) => node.id)).toEqual([mockDb.all()[8]!.id]);
    expect(failed.totalCount).toBe(1);
  });

  it('a malformed id, a missing id and an out-of-scope id are the same null over GraphQL and the same 404 over REST', async () => {
    const outOfScope = mockDb.all()[7]!.id;
    mockDb.signInAs(ACCOUNTING_REVIEWER);
    const bodies: unknown[] = [];
    for (const id of [outOfScope, 'nonsense', '00000000-0000-4000-8000-000000000000']) {
      const data = await gql(mockDb, ACCOUNTING_REVIEWER, 'query($id: ID!) { document(id: $id) { id } }', { id });
      expect(data.document, id).toBeNull();
      const response = await fetch(new URL(`/api/documents/${id}/file`, base()));
      expect(response.status, id).toBe(404);
      bodies.push(await response.json());
    }
    expect(bodies[0]).toEqual(bodies[1]);
    expect(bodies[1]).toEqual(bodies[2]);
    expect(bodies[0]).toEqual({ code: 'document_not_found' });
  });

  it('out-of-scope documents answer 404 document_not_found to every REST action, with the same body as a missing one', async () => {
    const outOfScope = mockDb.all()[7]!;
    mockDb.signInAs(ACCOUNTING_REVIEWER);
    const send = async (id: string, action: string, body: unknown) => {
      const response = await fetch(new URL(`/api/documents/${id}/${action}`, base()), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      return { status: response.status, body: (await response.json()) as unknown };
    };
    for (const [action, body] of [['approve', { version: 1 }], ['reject', { version: 1, reason: 'illegible' }], ['retry', { version: 1 }], ['reclassify', { version: 1, docType: 'invoice' }]] as const) {
      const hidden = await send(outOfScope.id, action, body);
      const missing = await send('00000000-0000-4000-8000-000000000000', action, body);
      expect(hidden, action).toEqual(missing);
      expect(hidden.status, action).toBe(404);
    }
    expect(mockDb.find(outOfScope.id)?.version).toBe(outOfScope.version);
  });

  it('previews and files of out-of-scope documents are 404, in-scope ones 200', async () => {
    mockDb.signInAs(ACCOUNTING_REVIEWER);
    const inScope = mockDb.all()[5]!;
    const outOfScope = mockDb.all()[11]!; // 12: 2-page PDF letter, no department
    expect((await fetch(new URL(inScope.file.url, base()))).status).toBe(200);
    expect((await fetch(new URL(`/api/documents/${outOfScope.id}/pages/1.png`, base()))).status).toBe(404);
    expect((await fetch(new URL(outOfScope.file.url, base()))).status).toBe(404);
  });

  it('technical stage messages are for admins only, in every document', async () => {
    const data = await gql(mockDb, ACCOUNTING_REVIEWER, 'query { documents(page: { first: 100 }) { nodes { stageRuns { errorMessage } } } }');
    const runs = (data.documents as { nodes: { stageRuns: { errorMessage: string | null }[] }[] }).nodes.flatMap((node) => node.stageRuns);
    expect(runs.length).toBeGreaterThan(0);
    expect(runs.every((run) => run.errorMessage === null)).toBe(true);
  });

  it('a reviewer who reclassifies out of their department loses the document at once, everywhere', async () => {
    const target = mockDb.all()[5]!;
    mockDb.signInAs(ACCOUNTING_REVIEWER);
    await fetch(new URL(`/api/documents/${target.id}/reclassify`, base()), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ version: target.version, docType: 'trainee_request' }),
    });
    const { nodes } = await reviewerVisible();
    expect(nodes.map((node) => node.id)).not.toContain(target.id);
    const data = await gql(mockDb, ACCOUNTING_REVIEWER, 'query($id: ID!) { document(id: $id) { id } }', { id: target.id });
    expect(data.document).toBeNull();
  });

  it('an own upload is visible while it has no department, and not to another reviewer or after leaving the scope', () => {
    const db = new MockDb({ stepDelay: 'manual' });
    const upload = db.upload(ACCOUNTING_REVIEWER, { name: 'mine.pdf', type: 'application/pdf', size: 5, sha256: '34'.repeat(32) });
    expect(() => db.findVisible(ACCOUNTING_REVIEWER, upload.id)).not.toThrow();
    const other: User = { ...ACCOUNTING_REVIEWER, id: '11111111-1111-4111-8111-111111111111', department: 'trainee_office' };
    expect(() => db.findVisible(other, upload.id)).toThrow();
    db.settle();
    db.reclassify(ACCOUNTING_REVIEWER, upload.id, { version: db.find(upload.id)!.version, docType: 'trainee_request' });
    expect(() => db.findVisible(ACCOUNTING_REVIEWER, upload.id)).toThrow();
    expect(() => db.findVisible(other, upload.id)).not.toThrow();
    expect(() => db.findVisible(ADMIN, upload.id)).not.toThrow();
  });
});

// --------------------------------------------------------------- REST vs openapi.yaml

/** Rows of the README error table: code -> HTTP status (only rows with a numeric status). */
function documentedStatuses(): Map<string, number> {
  const map = new Map<string, number>();
  for (const line of readme.split('\n')) {
    const cells = line.split('|').map((cell) => cell.trim());
    const code = /^`([a-z_]+)`$/.exec(cells[1] ?? '')?.[1];
    const status = /^\d{3}$/.test(cells[2] ?? '') ? Number(cells[2]) : undefined;
    if (code && status && (ERROR_CODES as readonly string[]).includes(code)) map.set(code, status);
  }
  return map;
}

async function call(method: string, path: string, body?: unknown) {
  const isForm = body instanceof FormData;
  const response = await fetch(new URL(path, base()), {
    method,
    headers: body === undefined || isForm ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : isForm ? body : JSON.stringify(body),
  });
  const text = await response.text();
  let json: unknown = null;
  try {
    json = text ? (JSON.parse(text) as unknown) : null;
  } catch {
    // not JSON
  }
  return { status: response.status, json, headers: response.headers };
}

const upload = (name: string, content = 'x', type = '') => {
  const form = new FormData();
  form.append('file', new File([content], name, type ? { type } : undefined));
  return form;
};

describe('REST answers validate against openapi.yaml', () => {
  const NEEDS_REVIEW = () => mockDb.all()[5]!; // 06
  const FAILED = () => mockDb.all()[8]!; // 09

  it('success bodies: login, me, upload, approve, reject, retry, reclassify', async () => {
    const review = { id: NEEDS_REVIEW().id, version: NEEDS_REVIEW().version };
    const failed = { id: FAILED().id, version: FAILED().version };
    const rejectable = { id: mockDb.all()[3]!.id, version: mockDb.all()[3]!.version };
    const target = { id: mockDb.all()[9]!.id, version: mockDb.all()[9]!.version };
    const login = await call('POST', '/api/auth/login', { email: 'admin@wektra.example', password: 'demo' });
    expect(login.status).toBe(200);
    expect(validateAgainst('User', login.json)).toEqual([]);
    const me = await call('GET', '/api/auth/me');
    expect(me.status).toBe(200);
    expect(validateAgainst('User', me.json)).toEqual([]);
    expect(me.json).toEqual(login.json);

    const accepted = await call('POST', '/api/documents', upload('new.pdf', 'pdf bytes'));
    expect(accepted.status).toBe(202);
    expect(validateAgainst('DocumentAccepted', accepted.json)).toEqual([]);

    const approve = await call('POST', `/api/documents/${review.id}/approve`, { version: review.version });
    expect(approve.status).toBe(200);
    expect(validateAgainst('ActionResult', approve.json)).toEqual([]);

    const reject = await call('POST', `/api/documents/${rejectable.id}/reject`, { version: rejectable.version, reason: 'illegible' });
    expect(reject.status).toBe(200);
    expect(validateAgainst('ActionResult', reject.json)).toEqual([]);

    const retry = await call('POST', `/api/documents/${failed.id}/retry`, { version: failed.version });
    expect(retry.status).toBe(202);
    expect(validateAgainst('ActionResult', retry.json)).toEqual([]);
    expect((retry.json as { resumedStage: string }).resumedStage).toBe('extract');

    const reclassify = await call('POST', `/api/documents/${target.id}/reclassify`, { version: target.version, docType: 'customer_email' });
    expect(reclassify.status).toBe(202);
    expect(validateAgainst('ActionResult', reclassify.json)).toEqual([]);
  });

  it('logout is 204 with no body and ends the session', async () => {
    mockDb.signInAs(ADMIN);
    const out = await call('POST', '/api/auth/logout');
    expect(out.status).toBe(204);
    expect(out.json).toBeNull();
    expect((await call('GET', '/api/auth/me')).status).toBe(401);
  });

  it('login does not say whether the e-mail or the password was wrong', async () => {
    const unknown = await call('POST', '/api/auth/login', { email: 'nobody@wektra.example', password: 'demo' });
    const wrong = await call('POST', '/api/auth/login', { email: 'admin@wektra.example', password: 'nope' });
    expect(unknown).toMatchObject({ status: 401, json: { code: 'invalid_credentials' } });
    expect(wrong.json).toEqual(unknown.json);
    expect(wrong.status).toBe(401);
  });

  it('every documented error: HTTP status as in the README table, body valid against the Error schema, details as documented', async () => {
    const statuses = documentedStatuses();
    expect(statuses.get('document_version_conflict')).toBe(409);
    statuses.set('invalid_request', 422); // README: "422 / GraphQL"
    // Everything the table documents is exercised below, except the GraphQL-only codes and
    // the codes of routes the mock does not serve (exports, tokens, health).
    mockDb.signInAs(ADMIN);
    const review = NEEDS_REVIEW();
    const unknown = mockDb.all()[13]!; // 14
    const unsupported = mockDb.all()[9]!; // 10, invoice without data
    const approved = mockDb.all().find((document) => document.status === 'APPROVED')!;
    const existing = mockDb.all()[0]!;
    const bad = structuredClone(VALID_INVOICE);
    bad.payment.bankAccount = 'PL12';
    const big = new File([new Uint8Array(10 * 1024 * 1024 + 1)], 'big.pdf');
    const bigForm = new FormData();
    bigForm.append('file', big);

    const cases: [string, () => Promise<Awaited<ReturnType<typeof call>>>, ((json: { details?: Record<string, unknown> }) => void)?][] = [
      ['invalid_credentials', () => call('POST', '/api/auth/login', { email: 'a@b.pl', password: 'x' })],
      ['invalid_request', () => call('POST', '/api/auth/login', { email: 'a@b.pl' }), (json) => expect(json.details?.errors).toEqual([{ path: 'password', type: 'missing' }])],
      ['document_not_found', () => call('POST', '/api/documents/00000000-0000-4000-8000-000000000000/retry', { version: 1 })],
      ['page_not_found', () => call('GET', `/api/documents/${review.id}/pages/99.png`)],
      ['document_version_conflict', () => call('POST', `/api/documents/${review.id}/approve`, { version: review.version + 1 }), (json) => expect(json.details).toEqual({ status: 'NEEDS_REVIEW', version: review.version })],
      ['document_not_reviewable', () => call('POST', `/api/documents/${approved.id}/approve`, { version: approved.version }), (json) => expect(json.details).toEqual({ status: 'APPROVED' })],
      ['document_not_rejectable', () => call('POST', `/api/documents/${approved.id}/reject`, { version: approved.version, reason: 'illegible' }), (json) => expect(json.details).toEqual({ status: 'APPROVED' })],
      ['document_not_retryable', () => call('POST', `/api/documents/${review.id}/retry`, { version: review.version }), (json) => expect(json.details).toEqual({ status: 'NEEDS_REVIEW' })],
      ['document_not_reclassifiable', () => call('POST', `/api/documents/${approved.id}/reclassify`, { version: approved.version, docType: 'invoice' }), (json) => expect(json.details).toEqual({ status: 'APPROVED' })],
      ['document_type_required', () => call('POST', `/api/documents/${unknown.id}/approve`, { version: unknown.version })],
      ['invalid_document_data', () => call('POST', `/api/documents/${review.id}/approve`, { version: review.version, data: bad }), (json) => expect(json.details?.errors).toContainEqual({ path: 'payment.bankAccount', type: 'string_pattern_mismatch' })],
      ['document_data_required', () => call('POST', `/api/documents/${unsupported.id}/approve`, { version: unsupported.version })],
      ['note_required', () => call('POST', `/api/documents/${review.id}/reject`, { version: review.version, reason: 'other' })],
      ['missing_file', () => call('POST', '/api/documents', new FormData())],
      ['empty_file', () => call('POST', '/api/documents', upload('e.pdf', ''))],
      ['unsupported_file_type', () => call('POST', '/api/documents', upload('a.docx'))],
      ['file_too_large', () => call('POST', '/api/documents', bigForm), (json) => expect(json.details).toEqual({ maxBytes: 10 * 1024 * 1024 })],
    ];
    for (const [code, run, extra] of cases) {
      const answer = await run();
      expect(answer.status, code).toBe(statuses.get(code));
      expect(answer.json, code).toMatchObject({ code });
      expect(validateAgainst('Error', answer.json), code).toEqual([]);
      extra?.(answer.json as { details?: Record<string, unknown> });
    }

    const first = await call('POST', '/api/documents', upload('dup-1.pdf', 'same bytes'));
    const duplicate = await call('POST', '/api/documents', upload('dup-2.pdf', 'same bytes'));
    expect(duplicate.status).toBe(statuses.get('duplicate_document'));
    expect(validateAgainst('DuplicateDocumentError', duplicate.json)).toEqual([]);
    expect((duplicate.json as { id: string }).id).toBe((first.json as { id: string }).id);
    expect(existing.id).toBeTruthy();
  });

  it('not_authenticated is a 401 for every endpoint without a session', async () => {
    const id = mockDb.all()[5]!.id;
    for (const [method, path, body] of [
      ['GET', '/api/auth/me'],
      ['POST', '/api/documents', upload('a.pdf')],
      ['POST', `/api/documents/${id}/approve`, { version: 1 }],
      ['POST', `/api/documents/${id}/reject`, { version: 1, reason: 'illegible' }],
      ['POST', `/api/documents/${id}/retry`, { version: 1 }],
      ['POST', `/api/documents/${id}/reclassify`, { version: 1, docType: 'invoice' }],
      ['GET', `/api/documents/${id}/file`],
      ['GET', `/api/documents/${id}/pages/1.png`],
      ['POST', '/graphql', { query: '{ me { id } }' }],
    ] as const) {
      const answer = await call(method, path, body);
      expect(answer.status, `${method} ${path}`).toBe(401);
      expect(answer.json, `${method} ${path}`).toEqual({ code: 'not_authenticated' });
    }
  });

  it.each([
    ['zero', 0],
    ['negative', -1],
    ['fractional', 1.5],
    ['a string', '5'],
    ['null', null],
  ])('a version that is %s is invalid_request (422) naming the field', async (_name, version) => {
    mockDb.signInAs(ADMIN);
    const answer = await call('POST', `/api/documents/${FAILED().id}/retry`, { version });
    expect(answer.status).toBe(422);
    expect(answer.json).toMatchObject({ code: 'invalid_request' });
    expect(JSON.stringify((answer.json as { details: unknown }).details)).toContain('version');
    expect(FAILED().status).toBe('FAILED');
  });

  it('unknown body fields and a malformed JSON body are 422 invalid_request', async () => {
    mockDb.signInAs(ADMIN);
    const extra = await call('POST', `/api/documents/${FAILED().id}/retry`, { version: FAILED().version, surprise: true });
    expect(extra).toMatchObject({ status: 422, json: { code: 'invalid_request', details: { errors: [{ path: 'surprise', type: 'extra_forbidden' }] } } });
    const response = await fetch(new URL(`/api/documents/${FAILED().id}/retry`, base()), { method: 'POST', body: '{nope', headers: { 'Content-Type': 'application/json' } });
    expect(response.status).toBe(422);
  });

  it('the file endpoint: attachment for download=1 and for e-mails, inline otherwise', async () => {
    mockDb.signInAs(ADMIN);
    const pdf = mockDb.all()[3]!;
    const email = mockDb.all()[10]!;
    expect((await fetch(new URL(pdf.file.url, base()))).headers.get('content-disposition')).toMatch(/^inline;/);
    expect((await fetch(new URL(pdf.file.downloadUrl, base()))).headers.get('content-disposition')).toMatch(/^attachment;/);
    const mail = await fetch(new URL(email.file.url, base()));
    expect(mail.headers.get('content-disposition')).toMatch(/^attachment;/);
    expect(mail.headers.get('x-content-type-options')).toBe('nosniff');
  });
});

// ---------------------------------------------------------------- WebSocket events

describe('WebSocket events', () => {
  // The mock has one session at a time and a socket only hears events while its own user
  // is signed in, so "another user's" actions are made on the database directly.
  async function listen(user: User) {
    mockDb.signInAs(user);
    const messages: unknown[] = [];
    const socket = new WebSocket(`ws://${window.location.host}/ws`);
    socket.addEventListener('message', (event: MessageEvent<string>) => {
      messages.push(JSON.parse(event.data));
    });
    onTestFinished(() => {
      socket.close();
    });
    await new Promise<void>((resolve, reject) => {
      socket.addEventListener('close', () => {
        reject(new Error('closed'));
      });
      const timer = setInterval(() => {
        if (messages.length > 0) {
          clearInterval(timer);
          resolve();
        }
      }, 5);
    });
    return {
      messages,
      events: () => messages.slice(1) as DocumentEvent[],
      settleEvents: () => new Promise((resolve) => setTimeout(resolve, 50)),
    };
  }

  it('hello and every event validate against the WsServerMessage schema, with the version GraphQL shows after the change', async () => {
    const review = { id: mockDb.all()[5]!.id, version: mockDb.all()[5]!.version };
    const admin = await listen(ADMIN);
    expect(validateAgainst('WsServerMessage', admin.messages[0])).toEqual([]);

    const accepted = await call('POST', '/api/documents', upload('live.pdf', 'live bytes'));
    const id = (accepted.json as { id: string }).id;
    mockDb.settle();
    await call('POST', `/api/documents/${review.id}/reject`, { version: review.version, reason: 'illegible' });
    await admin.settleEvents();

    const events = admin.events();
    expect(events.map((event) => event.type)).toEqual(['document.created', 'document.status_changed', 'document.status_changed', 'document.status_changed']);
    for (const event of events) expect(validateAgainst('WsServerMessage', event), JSON.stringify(event)).toEqual([]);
    expect(events[0]).toMatchObject({ id, status: 'RECEIVED', department: null, version: 1 });
    expect(events.filter((event) => event.id === id).map((event) => event.version)).toEqual([1, 2, 3]);
    expect(events.at(-1)).toMatchObject({ id: review.id, status: 'REJECTED', version: review.version + 1 });
    const data = await gql(mockDb, ADMIN, 'query($id: ID!) { document(id: $id) { version status } }', { id });
    expect(data.document).toMatchObject({ version: 3, status: 'NEEDS_REVIEW' });
  });

  it("a reviewer hears about their own uploads, not about the admin's department-less ones", async () => {
    const reviewer = await listen(ACCOUNTING_REVIEWER);
    mockDb.upload(ADMIN, { name: 'admin-upload.pdf', type: 'application/pdf', size: 5, sha256: 'aa'.repeat(32) });
    const own = mockDb.upload(ACCOUNTING_REVIEWER, { name: 'own-upload.pdf', type: 'application/pdf', size: 5, sha256: 'bb'.repeat(32) });
    mockDb.settle();
    await reviewer.settleEvents();

    expect(new Set(reviewer.events().map((event) => event.id))).toEqual(new Set([own.id]));
    expect(reviewer.events().map((event) => event.type)).toEqual(['document.created', 'document.status_changed', 'document.status_changed']);
  });

  it('a change outside the reviewer scope sends nothing, and leaving it sends document.removed with the new version', async () => {
    const hidden = mockDb.all()[7]!; // 08, FAILED, admin only
    const target = { id: mockDb.all()[5]!.id, version: mockDb.all()[5]!.version };
    const reviewer = await listen(ACCOUNTING_REVIEWER);
    mockDb.retry(ADMIN, hidden.id, { version: hidden.version });
    mockDb.settle();
    await reviewer.settleEvents();
    expect(reviewer.events()).toEqual([]);

    await call('POST', `/api/documents/${target.id}/reclassify`, { version: target.version, docType: 'trainee_request' });
    mockDb.settle();
    await reviewer.settleEvents();

    expect(reviewer.events()).toEqual([
      { type: 'document.removed', id: target.id, at: expect.any(String) as string, version: target.version + 1, assignmentVersion: 1 },
    ]);
    expect(validateAgainst('WsServerMessage', reviewer.events()[0])).toEqual([]);
  });

  it("a document moved into the reviewer's department arrives as a status change (it entered the scope)", async () => {
    const moved = mockDb.all().find((document) => document.status === 'NEEDS_REVIEW' && document.docType === 'unknown')!; // 14
    const version = moved.version;
    const reviewer = await listen(ACCOUNTING_REVIEWER);
    mockDb.reclassify(ADMIN, moved.id, { version, docType: 'invoice' });
    await reviewer.settleEvents();

    expect(reviewer.events()).toEqual([expect.objectContaining({ type: 'document.status_changed', id: moved.id, department: 'accounting', status: 'CLASSIFIED', version: version + 1 })]);
  });

  it('events stop after the session ends', async () => {
    const review = mockDb.all()[5]!;
    const admin = await listen(ADMIN);
    mockDb.logout();
    mockDb.reject(ADMIN, review.id, { version: review.version, reason: 'illegible' });
    await admin.settleEvents();
    expect(admin.events()).toEqual([]);
  });
});
