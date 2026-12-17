/**
 * Settings/guidance fixture data (backend-shaped defaults from
 * backend/src/studio/core/services/settings.py and the guidance service).
 */

import type {
  GuidanceResponse,
  SettingResponse,
  VoicesResponse,
} from '../../src/screens/settings/types';

const UPDATED = '2026-12-15T10:00:00Z';

export const SAMPLE_TEXT =
  'DeepSeek and Qwen both look up n-grams in a table; GQA and FP8 are something else.';

/** The voice list shape GET /api/voices answers (docs/contracts/app.md). */
export function voicesResponse(
  defaultModel = 'kokoro-82m',
  defaultVoice = 'af_heart',
): VoicesResponse {
  const kokoroVoices = ['af_heart', 'af_bella', 'bf_emma', 'am_adam'];
  const phononVoices = ['Easton', 'Harper', 'default'];
  return {
    server: { state: 'ok' },
    sample_text: SAMPLE_TEXT,
    default: { model: defaultModel, voice: defaultVoice },
    models: [
      {
        id: 'kokoro-82m',
        name: 'Kokoro 82M',
        voices: kokoroVoices.map((voice) => ({
          id: voice,
          name: voice,
          note: voice.startsWith('af_')
            ? 'American English, female'
            : voice.startsWith('bf_')
              ? 'British English, female'
              : 'American English, male',
          is_default: defaultModel === 'kokoro-82m' && defaultVoice === voice,
        })),
      },
      {
        id: 'phonon-31m',
        name: 'Phonon 31M',
        voices: phononVoices.map((voice) => ({
          id: voice,
          name: voice,
          note: '',
          is_default: defaultModel === 'phonon-31m' && defaultVoice === voice,
        })),
      },
    ],
    note: null,
  };
}

export function settingResponse(section: string): SettingResponse {
  if (section === 'voices') {
    return {
      section,
      data: {
        default_model: 'kokoro-82m',
        default_voice: 'af_heart',
        sample_rate: 24000,
        pause_s: 0.4,
        glossary: { GQA: 'G Q A', FP8: 'F P eight', vLLM: 'v L L M', KV: 'K V' },
      },
      secrets: {},
      updated_at: UPDATED,
    };
  }
  if (section === 'models') {
    return {
      section,
      data: {
        inference_base_url: 'http://127.0.0.1:8080/v1',
        asr_model: 'qwen3-asr-1-7b',
        asr_word_model: 'nemotron-3-5-asr-0-6b',
      },
      secrets: { inference_api_key: { configured: true } },
      updated_at: UPDATED,
    };
  }
  if (section === 'proactive') {
    return {
      section,
      data: { enabled: false, cadence_minutes: 60, max_ideas_per_day: 3 },
      secrets: {},
      updated_at: null,
    };
  }
  if (section === 'limits') {
    return {
      section,
      data: {
        max_concurrent_tasks: 3,
        max_depth: 2,
        silence_warning_s: 8,
        silence_autopause_s: 30,
        max_chunk_bytes: 26214400,
      },
      secrets: {},
      updated_at: UPDATED,
    };
  }
  // channel
  return {
    section,
    data: {
      channel_id: 'UC1234567890',
      channel_title: 'Growing shelf',
      default_visibility: 'private',
      description_footer: '— Growing shelf, explained simply —',
      default_playlists: ['LLM inference'],
    },
    secrets: { youtube_oauth_token: { configured: false } },
    updated_at: UPDATED,
  };
}

export function guidanceResponse(): GuidanceResponse {
  const evidence = [
    { revision_id: 'r2', at_ms: 14000, quote: 'too fast', label: 'KV cache rev 2' },
    { revision_id: 'r1', at_ms: 22000, quote: 'too fast', label: 'GQA rev 1' },
    { revision_id: 'r4', at_ms: 8000, quote: 'too fast', label: 'Prefill rev 3' },
  ];
  return {
    current: {
      id: 'g7',
      version: 7,
      teaching_guide: 'Pacing: calm but not sluggish. One idea per scene.',
      visual_guide: 'Dark bay, one accent colour, captions burned in.',
      pronunciation_glossary: { GQA: 'G Q A', vLLM: 'v L L M' },
      accepted_at: '2026-12-10T09:00:00Z',
    },
    versions: [
      {
        id: 'g7',
        version: 7,
        teaching_guide: 'Pacing: calm but not sluggish. One idea per scene.',
        visual_guide: 'Dark bay, one accent colour, captions burned in.',
        pronunciation_glossary: { GQA: 'G Q A', vLLM: 'v L L M' },
        accepted_at: '2026-12-10T09:00:00Z',
      },
      {
        id: 'g6',
        version: 6,
        teaching_guide: 'Pacing: brisk. Two ideas per scene is fine.',
        visual_guide: 'Dark bay, one accent colour.',
        pronunciation_glossary: { GQA: 'G Q A' },
        accepted_at: '2026-12-02T09:00:00Z',
      },
    ],
    proposals: [
      {
        id: 'prop1',
        project_id: 'p1',
        kind: 'teaching_guide',
        title: 'New ideas get more time on screen',
        reason: 'You said “too fast” 4 times in 3 projects, each time when a new concept appeared.',
        diff_text:
          '  Pacing: calm but not sluggish.\n+ Give a new concept at least 6 s on screen before narration moves on.',
        proposed_content: {
          teaching_guide:
            'Pacing: calm but not sluggish. One idea per scene.\nGive a new concept at least 6 s on screen before narration moves on.',
        },
        evidence,
        state: 'pending',
        created_at: '2026-12-16T08:00:00Z',
        resolved_at: null,
      },
      {
        id: 'prop2',
        project_id: null,
        kind: 'pronunciation_glossary',
        title: 'Say vLLM letter by letter',
        reason: 'You corrected it twice while reviewing.',
        diff_text: '+ vLLM → “v L L M”',
        proposed_content: { pronunciation_glossary: { GQA: 'G Q A', vLLM: 'v L L M' } },
        evidence: [{ revision_id: 'r3', at_ms: 31000, quote: 'vill-em', label: 'KV cache rev 3' }],
        state: 'pending',
        created_at: '2026-12-16T09:00:00Z',
        resolved_at: null,
      },
      {
        id: 'prop3',
        project_id: 'p2',
        kind: 'visual_guide',
        title: 'Warm up the error scenes',
        reason: 'Error scenes read as hostile in review.',
        diff_text:
          '- Error scenes use the record colour.\n+ Error scenes use a warm amber and say what to try next.',
        proposed_content: { visual_guide: 'Error scenes use a warm amber.' },
        evidence: [],
        state: 'accepted',
        created_at: '2026-12-12T08:00:00Z',
        resolved_at: '2026-12-13T08:00:00Z',
      },
    ],
  };
}
