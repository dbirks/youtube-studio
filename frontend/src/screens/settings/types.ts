/**
 * Settings screen types.
 *
 * Setting/Guidance contracts are documented in docs/contracts/app.md but not
 * exported from src/api/types.ts (owned by another slice), so they are
 * mirrored here verbatim.
 */

/* ---------- Settings sections ---------- */

export type SettingSectionName = 'voices' | 'models' | 'proactive' | 'limits' | 'channel';

export const SETTING_SECTION_NAMES: SettingSectionName[] = [
  'voices',
  'models',
  'proactive',
  'limits',
  'channel',
];

export interface SecretStatus {
  configured: boolean;
}

export interface SettingResponse {
  section: string;
  data: Record<string, unknown>;
  secrets: Record<string, SecretStatus>;
  updated_at: string | null;
}

/** Menu order and labels from the design (canvas R2-guidance.dc.html nav). */
export const SETTINGS_MENU: { slug: string; label: string }[] = [
  { slug: 'voices', label: 'Voices' },
  { slug: 'models', label: 'Models and endpoints' },
  { slug: 'guidance', label: 'Guidance' },
  { slug: 'proactive', label: 'Proactive work' },
  { slug: 'limits', label: 'Limits and queues' },
  { slug: 'channel', label: 'YouTube channel' },
];

/**
 * Environment variable to set for each secret. The backend reads the
 * inference key from LLMC_API_KEY or STUDIO_INFERENCE_API_KEY (config.py);
 * the YouTube token has no backend env wiring yet — STUDIO_YOUTUBE_OAUTH_TOKEN
 * follows the STUDIO_ convention and is noted in NOTES.
 */
export const SECRET_ENV_VARS: Record<string, string> = {
  inference_api_key: 'STUDIO_INFERENCE_API_KEY',
  youtube_oauth_token: 'STUDIO_YOUTUBE_OAUTH_TOKEN',
};

/* ---------- Section data shapes (backend defaults) ---------- */

export interface VoicesData {
  default_model: string;
  default_voice: string;
  sample_rate: number;
  pause_s: number;
  glossary: Record<string, string>;
}

export interface ModelsData {
  inference_base_url: string;
  asr_model: string;
  asr_word_model: string;
}

export interface ProactiveData {
  enabled: boolean;
  cadence_minutes: number;
  max_ideas_per_day: number;
}

export interface LimitsData {
  max_concurrent_tasks: number;
  max_depth: number;
  silence_warning_s: number;
  silence_autopause_s: number;
  max_chunk_bytes: number;
}

export interface ChannelData {
  channel_id: string;
  channel_title: string;
  default_visibility: 'private' | 'unlisted' | 'public';
  description_footer: string;
  default_playlists: string[];
}

/* ---------- Voices (GET /api/voices, docs/contracts/app.md) ---------- */

export interface VoiceOption {
  id: string;
  name: string;
  note: string;
  is_default: boolean;
}

export interface VoiceModel {
  id: string;
  name: string;
  voices: VoiceOption[];
}

export interface VoicesResponse {
  server: { state: string };
  /** The fixed sentence every sample speaks (glossary applied). */
  sample_text: string;
  default: { model: string; voice: string } | null;
  models: VoiceModel[];
  /** Set when the server is reachable but offers no speech model. */
  note: string | null;
}

/** Stable testid fragment for a model/voice pair. */
export function voiceSlug(model: string, voice: string): string {
  return `${model}--${voice}`.toLowerCase().replace(/[^a-z0-9]+/g, '-');
}

/* ---------- Guidance (docs/contracts/app.md) ---------- */

/** The backend emits the full names; the contract doc uses the short ones. */
export type GuidanceKind =
  'teaching_guide' | 'visual_guide' | 'pronunciation_glossary' | 'teaching' | 'visual' | 'glossary';

export function guidanceKindLabel(kind: GuidanceKind): string {
  const labels: Record<GuidanceKind, string> = {
    teaching_guide: 'Teaching guide',
    teaching: 'Teaching guide',
    visual_guide: 'Visual guide',
    visual: 'Visual guide',
    pronunciation_glossary: 'Pronunciation glossary',
    glossary: 'Pronunciation glossary',
  };
  return labels[kind] ?? kind;
}

export interface GuidanceVersion {
  id: string;
  version: number;
  teaching_guide: string;
  visual_guide: string;
  pronunciation_glossary: Record<string, string>;
  accepted_at: string;
}

export interface GuidanceEvidence {
  revision_id: string;
  at_ms: number;
  quote: string;
  label: string;
}

export interface GuidanceProposal {
  id: string;
  project_id: string | null;
  kind: GuidanceKind;
  title: string;
  reason: string;
  diff_text: string;
  proposed_content: Record<string, unknown>;
  evidence: GuidanceEvidence[];
  state: string;
  created_at: string;
  resolved_at: string | null;
}

export interface GuidanceResponse {
  current: GuidanceVersion | null;
  versions: GuidanceVersion[];
  proposals: GuidanceProposal[];
}

export const GUIDANCE_PENDING_STATES = ['pending'] as const;

export function guidanceProposalStateWord(state: string): string {
  const words: Record<string, string> = {
    pending: 'Waiting for you',
    accepted: 'Accepted',
    rejected: 'Rejected',
    project_only: 'Only for this project',
  };
  return words[state] ?? state;
}
