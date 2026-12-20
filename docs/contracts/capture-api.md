# Capture API contract (v1)

Status: working contract for the first implementation, 2026-12-16. Implements the server half of the
[speech capture requirements](../../design/handoff/README.md#speech-capture-hard-requirements).
Not yet verified on a real phone or with a live ASR endpoint.

## Rules

1. An acknowledgement means durable: chunk file written, fsynced, atomically renamed, directory fsynced, and the
   row committed, in that order, before the response is sent.
2. Chunks are idempotent by `(capture_id, seq)`. Same hash again: 200. Different hash: 409 `chunk_conflict`, stored chunk untouched.
3. Chunks may arrive out of order. `saved_through_ms` covers only the contiguous run from seq 0.
4. `seq` is global to the capture, from 0. `segment` counts MediaRecorder instances, from 0. Every page reload or
   recorder restart starts a new segment, because it starts a new container header. Bytes are concatenated only
   within a segment; segments are decoded separately and then joined.
5. Audio is never silently dropped. No-speech and discarded captures keep their raw files until an explicit purge.
6. Finalizing has two steps. Step one, in one short transaction: check completeness, freeze the chunk set, state becomes
   `processing`. From then on no chunk is accepted. Step two joins the frozen chunks, decides speech, and moves to `finalized` or
   `no_speech`, queueing at most one transcription job. Step two can always be repeated from the raw chunks: after a crash, timeout
   or full disk the capture stays `processing` and is retried, at startup and with backoff. It never becomes `finalized` without usable
   joined audio. Finalize waits up to 25 s for step two, then returns the capture still `processing`; the client polls.
7. If chunks are permanently lost (for example the browser's storage was cleared), the owner can still send what exists:
   `accept_gaps: true` finalizes with the stored chunks. The client sends it only after telling the owner what is missing.
   The capture then reports `missing_seqs`, so the gap stays visible.

## Capture object

{ "id": "uuid", "client_id": "uuid", "kind": "note" | "review", "state": "recording" | "processing" | "finalized" | "no_speech" | "discarded",
  "mime_type": "audio/webm;codecs=opus", "device_label": "string|null", "started_at": "RFC3339", "last_activity_at": "RFC3339",
  "finalized_at": "RFC3339|null", "next_seq": 12, "saved_through_ms": 36000, "missing_seqs": [], "interrupted": false,
  "transcription": null | "pending" | "queued" | "running" | "done" | "failed",
  "transcription_failure": "string|null", "audio_problem": null | { "code": "...", "message": "plain words" },
  "reply": null | { "message_id": "uuid", "text": "string", "project_id": "uuid|null" } }

- `next_seq`: lowest seq not in the contiguous run; the client resumes uploading here.
- `missing_seqs`: gaps below the highest stored seq.
- `interrupted`: derived; state is `recording` and no activity for `STUDIO_INTERRUPTED_AFTER_S` (default 30).
- `transcription`: the capture's transcription job state, exactly as the job row holds it;
  `null` until finalize creates the job. `queued` means a Retry press re-queued a failed job.
  `failed` jobs carry a one-line `transcription_failure` (the first line of the exception) for the
  owner's "Try again".
- The job only reaches `done` when triage finishes, so this field can lag the visible steps. The
  message read model (`GET /api/messages`, `Message.transcription`, docs/contracts/app.md) derives
  the display state instead: a finished transcript row for the capture reads as `done` while the
  job is still `pending`/`running`, unless the job is `failed` (its failure wins) or `queued`
  (a Retry press reads as `pending`, the waiting text). The Sent view uses that derived state, so
  the "Transcribed" step shows the text the moment the transcript exists.
- `reply`: the director's answer to a review session, once the workflow wrote it: the director
  message linked to the capture (`message.capture_id`, written by the review and triage replies).
  `null` until the reply arrives and for every other capture. The review dock polls the capture
  and shows the reply text with a link to the whole conversation when it lands.
- All times ending `_ms` are integer milliseconds of recording time, excluding pauses.

## Endpoints

| Method and path | Request | Response |
|---|---|---|
| `POST /api/captures` | `{client_id, kind, mime_type, device_label?, started_at}` | 201 capture; 200 existing capture when `client_id` repeats |
| `GET /api/captures?state=&interrupted=` | | `{captures: [...]}` newest first |
| `GET /api/captures/{id}` | | capture |
| `PUT /api/captures/{id}/chunks/{seq}` | raw bytes + headers below | 200 `{seq, duplicate, next_seq, saved_through_ms, missing_seqs}` |
| `POST /api/captures/{id}/events` | `{events: [{client_seq, at_ms, type, payload}]}` | 200 `{accepted, duplicates}` |
| `POST /api/captures/{id}/finalize` | `{last_seq, accept_gaps?: false}` | 200 capture; 409 `incomplete` with `missing_seqs` |
| `POST /api/captures/{id}/discard` | | 200 capture (raw files kept) |
| `POST /api/captures/{id}/retry` | | 202 capture with `transcription: "queued"`; only when the transcription job is `failed`, else 409 `invalid_state` |
| `DELETE /api/captures/{id}/audio` | | 204; only for `no_speech` or `discarded`, otherwise 409 |
| `GET /api/captures/{id}/audio` | | joined audio as `audio/ogg` (Opus); 404 before finalize |
| `GET /healthz` | | 200 `{status:"ok"}` when DB and media dir are usable, else 503 |

Chunk headers: `X-Chunk-Sha256` (hex, required), `X-Chunk-Segment`, `X-Chunk-Start-Ms`, `X-Chunk-Duration-Ms`,
`X-Chunk-Speech-Ms` (speech the client's level meter detected). Body hash mismatch: 422 `hash_mismatch`.
Empty body: 422. Larger than `STUDIO_MAX_CHUNK_BYTES` (default 5 MiB): 413.
A new chunk for a capture that is not `recording`: 409 `not_recording`; a new chunk for a `discarded` capture: 410 `capture_discarded` (an upload in flight when the owner discarded is treated as done, never as an error); an identical duplicate still returns 200.

Errors are always `{"error": {"code": "snake_case", "message": "plain words", ...details}}`.

## Audio problems

Nothing is shortened silently. The decoded length is compared with the stored chunk durations. If some audio cannot be decoded, or more than
1 s is missing, everything that decodes is kept, `audio_problem` says so in plain words, and the capture counts as speech. If nothing can be
decoded after the retries, the state is `finalized` with `audio_problem.code = "undecodable"`, no transcription job, and raw files kept.

Chunks are ordered by `seq`. A new decode run starts when `segment` changes or a chunk begins with its own container header (EBML or
MP4 `ftyp`). After a gap inside a WebM run, later chunks are recovered by prefixing the run's header, not dropped.
Finalize with `last_seq` below the highest stored seq: 409 `more_audio_exists`.

## Context events

`type` is one of `candidate`, `revision`, `playhead`, `scene`, `play`, `pause`, `seek`, `panel`, `card`. `payload` is a
JSON object. Idempotent by `(capture_id, client_seq)`. `at_ms` is recording time. Accepted until finalize.

## Deciding there was no speech

A capture becomes `no_speech` only if BOTH agree: client `speech_ms` totals 0, and server analysis of the decoded audio
finds no speech-level input. If they disagree, or analysis fails, treat it as speech: filing a quiet note is better than
losing it. `no_speech` never creates a transcription job.
"Send it anyway" sends the chunks again without `X-Chunk-Speech-Ms` (unknown is not zero), so the owner's word is enough
and speech recognition decides.

## Mutating requests

Reject with 403 `bad_origin` when an `Origin` header is present and not in `STUDIO_ALLOWED_ORIGINS`.
