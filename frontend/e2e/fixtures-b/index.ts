/**
 * Fixtures for the compare/versions/library specs (kept separate from
 * e2e/fixtures, which another slice owns).
 */

export type { FixtureState } from './data';
export * as data from './data';
export { ensurePostersB, ensureSampleVideoB, fulfillMediaB } from './media';
export { type FixtureRequestsB, type MockOptionsB, mockApiB } from './mockApi';
