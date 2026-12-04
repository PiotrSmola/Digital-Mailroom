// Counts of the contract fixtures (docs/api/fixtures/documents) for assertions, so adding
// a fixture does not mean editing numbers across the tests. Seen by the admin (all of them).
import { fixtureDocuments } from '../mocks/fixtures';

const documents = fixtureDocuments();

/** Every fixture document. */
export const FIXTURE_TOTAL = documents.length;

/** Fixture documents waiting for a person (`NEEDS_REVIEW`). */
export const FIXTURE_NEEDS_REVIEW = documents.filter((document) => document.status === 'NEEDS_REVIEW').length;
