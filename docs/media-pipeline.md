# Media, speech and captions

Status: requirements and proposed contracts; test with actual self-hosted endpoints.

## Voice capture

Use browser microphone (permission; HTTPS) and a recording session ID. Record/stream chunks, acknowledge durable writes with sequence/offsets, resume uploads, deduplicate and finalize; timeslice is delivery behavior, not a reliable audio clock. Keep original recording, raw transcript, cleaned interpretation, timestamped review context and user edits as distinct artifacts. Transcribe on backend through configurable ASR, not external browser-only speech recognition. Preserve audio when connectivity drops; allow cancellation, redo, privacy deletion. For long dumps, chunk audio for inference with overlap/reconciliation and glossary when needed, never silently drop tail words. Partial transcript is provisional until final reconciliation. Review feedback associates recording elapsed time with candidate/revision, scene/playhead and artifact changes, not just the final open panel.

David's home-k8s repo currently documents Qwen3-ASR using CrispASR as active replacement for older Qwen ASR, through the LLM Collective; Phonon TTS is available in manifests, Qwen3-TTS voice design/base currently scaled down in the inspected repo. Verify live model/voice endpoints with owner-provided connection settings. Use an adapter interface, OpenAI-compatible when supported; no hardcoded private addresses/keys or assumptions about backend timestamp support.

Mic robustness (owner requirement, 2026-12-16): show a live input level and the device in use; warn after ~8 s without speech-level input and auto-pause after ~30 s (both configurable); never send a speech-free recording to transcription or the director; keep unacknowledged chunks in browser storage across reloads and offer interrupted recordings on next open. Acceptance checks are in the [design handoff](../design/handoff/README.md#speech-capture-hard-requirements).

## Narration

Default synthetic complete draft; settings include audition page with the same short technical script, voice/model/profile/control parameters and output history. Version selected voice profile. Record personal narration with video muted and optional scrollable teleprompter; allow pause, re-recording a segment, manual or AI-assisted script changes, retain takes without destructive overwrite. Real recording may differ from script; reconcile actual speech then retime visuals/captions; do not force it to match intended text.

Maintain three separate textual layers: canonical written script, spoken/preprocessed input (pronunciation overrides), and canonical caption text linked by token/span mapping. Example written/caption: "The GPU uses FP8 for the KV cache." Spoken input may be "The G P U uses F P eight for the K V cache." Set approved glossary of proper names, versions, units, code symbols, aliases and pronunciation. Audio must actually match meaning/words. Segment audio at natural boundaries; regenerate specific segments, with consistent timbre, loudness and smooth joins; don't silently time-stretch unnatural speech. Save audio and duration; exact voice choice pending auditions. Optional music is a separate, licensed and attributed track at subtle levels; default policy to be decided.

## Verified subtitle pipeline

1. Proofread canonical written script and captions with specialist agents; verify term spellings against primary docs or owner glossary. Track revisions.
2. Generate narration by segment (preferred stable segments), or use actual owner-recorded audio.
3. Independently transcribe rendered audio, compare normalized spoken text against expected spoken input or reconciled actual text. Maintain explicit normalization rules for acronyms, punctuation, digits and code, not broad equivalence that hides substitutions. Flag omitted, added or changed meaning/word/number/name, pronunciation issue or uncertain span. Use alternative ASR/forced aligner where helpful; do not blindly "correct" the script to a hallucinated transcript.
4. Forced alignment to the known canonical speech mapping provides word/character timestamps. Qwen3-ForcedAligner-0.6B is promising; independent WhisperX as comparison. Don't assume the existing CrispASR endpoint exposes reliable word timestamps; test. Forced alignment alone is not proof of correct spoken words.
5. Build natural phrase cues from verified text and word alignment; avoid one-word flashing. Wrap to sensible lines, use real measured pixel width/fonts and readable durations; keep contrast/placement away from important visuals and official player overlays. Caption words exactly reflect spoken content subject to explicit readable normalization; separate accessible closed captions (include significant sound cues when necessary) and optional styled burned-in captions from one authoritative cue model. Preview toggle, editable text and timing, export SRT/WebVTT; caption track must include timings for YouTube. Both outputs stay consistent with selected revision.
6. Inspect actual final MP4 audio and sampled/critical frames; compare text via OCR and programmatic exports, validate cue ordering/bounds, timing/synchronization and clipping, transcript mismatch resolution. Review full playback at phone size. Flag uncertainty; owner hears/approves. No automated method guarantees perfect ASR or pronunciation. Do not claim verification by simply seeing an aligner returned times.

## Render and revision chain

Evidence/mental model -> timed scene plan + script -> speech audio + verified alignment -> time-driven scenes -> preview -> final encode. Store checksums, versions and dependencies of each artifact. A script/voice change invalidates affected audio/timing/captions/render; a visual change invalidates related renders; metadata-only edit does not force media rebuild. Cache and dedup content-addressed outputs as appropriate; do not lose rejected/replaced versions. Worker streams progress and diagnostics, bounded retries and cancellation; re-renders consistent by seed/version. Render media from offline pinned assets; frame extraction, contact sheets, visual review and A/V sync verification. Default 9:16 1080x1920, H.264 MP4 with AAC audio, starting 30 fps; validate actual files with ffprobe, aspect, duration, no clipping, safe regions and quality. Final video version must match approval/publish target.

## Documentation checked 2026-12-16

- [Qwen3-ASR and ForcedAligner](https://github.com/QwenLM/Qwen3-ASR/blob/main/README.md)
- [WhisperX](https://github.com/m-bain/whisperX)
- [CrispASR server](https://github.com/CrispStrobe/CrispASR/blob/main/docs/server.md)
- [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS), [Phonon TTS server](https://github.com/gradium-ai/xn-ptts/blob/main/ptts-openai-server/README.md)
- [MediaRecorder](https://developer.mozilla.org/en-US/docs/Web/API/MediaRecorder), [dataavailable](https://developer.mozilla.org/en-US/docs/Web/API/MediaRecorder/dataavailable_event)
- [YouTube captions.insert](https://developers.google.com/youtube/data/reference/rest/v3/captions/insert)
- [Audio Library attribution](https://support.google.com/youtube/answer/3376882)
No live endpoint or audio tests performed yet; use [research backlog](research/README.md).
