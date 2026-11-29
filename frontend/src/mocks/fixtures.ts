// The contract fixtures (docs/api/fixtures), loaded through Vite so the same code runs in
// the browser (dev server with mocks) and in Vitest. Only the mocks import this module.
import type { Document, Stats } from '../api/generated/schema';
import type { User } from '../api/types';
import adminUser from '@contract/fixtures/users/admin.json';
import reviewerUser from '@contract/fixtures/users/reviewer-accounting.json';
import statsFixture from '@contract/fixtures/stats.json';

/**
 * A document as GraphQL returns it with every field selected (the fixture shape). The
 * generated type marks `__typename` optional and nests the union as `Invoice`.
 */
export type DocumentRecord = Omit<Document, '__typename'>;

const documentModules = import.meta.glob<DocumentRecord>('@contract/fixtures/documents/*.json', {
  eager: true,
  import: 'default',
});

/** Fixture documents in file order (01..14), each a fresh deep copy. */
export function fixtureDocuments(): DocumentRecord[] {
  return Object.entries(documentModules)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([, document]) => structuredClone(document));
}

/** The password every mock user signs in with (shown on the login screen in mock mode). */
export const MOCK_PASSWORD = 'demo';

/** Signed-in identities of the mocks: the fixture admin and the accounting reviewer. */
export const ADMIN = adminUser as User;
export const ACCOUNTING_REVIEWER = reviewerUser as User;
export const MOCK_USERS: readonly User[] = [ADMIN, ACCOUNTING_REVIEWER];

export function fixtureStats(): Stats {
  return structuredClone(statsFixture) as Stats;
}
