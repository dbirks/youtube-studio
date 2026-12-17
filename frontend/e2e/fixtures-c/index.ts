/**
 * Fixtures for the publish/publishing/settings specs (kept separate from
 * e2e/fixtures and e2e/fixtures-b, which other slices own).
 */

export type { PublishFixtureState, PublishingFixtureState } from './data';
export { computeDigest } from './data';
export { data } from './dataExports';
export {
  ensurePostersC,
  ensureSampleToneC,
  ensureSampleVideoC,
  ensureSampleVoiceWavC,
  fulfillMediaC,
} from './media';
export { type FixtureRequestsC, type MockOptionsC, mockApiC } from './mockApi';
export { guidanceResponse, settingResponse } from './settingsData';
