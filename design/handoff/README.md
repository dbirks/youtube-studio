# Admin interface: design handoff for the coding agent

Last updated: 2026-12-19 (round 5: phone fixes after David used the app). Design approved 2026-12-16. Owner: David. A copy lives in the claude.ai "dev" project as `claude/youtube-studio-design-handoff.md`; keep the two in sync.

This folder is the brief for building the studio's admin interface (the Vite/React app in [ADR 0005](../../docs/adr/0005-agent-driven-ui.md)). It records what David decided, what each screen shows and does, the speech-capture rules he asked for, the cards the director may put on screen, the tokens, and what to check while building. It completes the design rounds in [`docs/ux-design-brief.md`](../../docs/ux-design-brief.md). Where this file is more specific than the brief, this file wins.

It is a design handoff, not an implementation plan. The repo's working agreement still applies: the technical spikes in [`docs/research/`](../../docs/research/README.md) decide transports and storage, mock data stays visibly labelled, and nothing is "done" until its behaviour has been verified.

## What's in this folder

| Path | What it is |
|---|---|
| `README.md` | This handoff. |
| `screens/01-15*.png` | **The target design**, one picture per screen. Rendered from the canvas in a sandbox that could not load IBM Plex, so type shows in a fallback face: the real faces are **IBM Plex Sans** and **IBM Plex Mono** (see Visual system). Video frames are drawn stand-ins (mock data). The cards picture is slightly scaled down. |
| `screens/20-27*.png` | **Phone fixes (round 5, Dec 19).** These replace `14-phone-review.png` and set the rules for every phone page. See "Phone (round 5)" below. |
| `screens/x-round1-review-superseded.png` | The round 1 review screen with tabs. Superseded by `02-review.png`; kept for the record. |
| `canvas/*.dc.html`, `canvas/canvas.json` | Source of the design canvas (an HTML-like design format). Reference only: read it for exact colours, sizes, spacing and copy; do not import it. `R2-*` and `ANav`/`Clip` are the chosen design; `A-*`, `B-*`, `C-*`, `D-*`, `Main` are round 1 directions; `R2-panel-*` are the four panel options. |

Design canvas (live, David's, clickable with Play): https://claude.ai/artifact/RGLkjbAgRrHGbNd1reyc4U

## Decisions log

- **R1 (Dec 16):** four directions drawn: A Editing bay, B Lab notebook, C Iso floor, D Director thread.
- **R2:** **A · Editing bay** chosen. Dark graphite, IBM Plex, one orange accent reserved for the mic and recording. Video is the stage; context sits beside it. The rest of the screens were built in A; four ways of showing context beside the video were drawn.
- **R3, David's review:**
  - **Context panel:** the **timeline under the video** (scenes, script lines and his remarks following the playhead) plus a **one-scroll side panel** whose first section is **Now** (what is being said, what is shown, where the picture simplifies, claims in this scene). Index chips: Now · Model · Claims · Script · Director. On the **phone** the timeline becomes scene ticks on the scrubber, with the same panel as a pull-up sheet.
  - **Voice notes are ephemeral.** They are David talking to the director, not an archive. Home shows the **director conversation** (his spoken messages and the director's replies and actions), not a notes list. The review panel has a Director section for the current project.
  - **All of David's input is speech to text, and it must be robust.** See Speech capture below: never record nothing without saying so, never lose audio.
  - **Versions** and **record your own narration**: keep.
  - **Publish** with playlists and approve-and-upload: approved as drawn.
  - **No bulk-edit screen.** David will ask the director. The director gets tools for it and must show a before/after card he approves (see Director cards).
  - **Voices** settings: optional. He may pick one voice and keep it.
  - Library, Guidance, phone screens: approved as drawn.
- **R4:** combined panel confirmed. **Dark only.** Director cards and tokens drawn. Handoff approved.
- **R5 (Dec 19), after David used the app on his phone (main at `68d0554`):** the phone pages "look like a bunch of random buttons together", Settings worst of all; on review, after Watch the panel was stuck open and couldn't be slid down; he expected it **small by default with play/pause and the mic**, and **could not find how to switch between the three videos**. Part of this was the design: screen 14 had no visible switcher, no play control and a fixed-height panel. Redrawn as screens 20–27 with phone page rules (below).

## Visual system (A · Editing bay)

Dark only. App chrome stays grey so every video's own palette stands out ([visual language](../../docs/visual-language.md)); never tint chrome with a video's colours.

| Token | Value | Use |
|---|---|---|
| bg | `#0E0F12` | page |
| panel | `#121418` | side panel, timeline box, right column |
| surface | `#16181D` | cards, secondary buttons |
| raised | `#1D2027` | selected rows, chips, active nav item |
| line | `#23262E` | dividers, card borders |
| line-strong | `#343842` | button and input borders, emphasised cards |
| text | `#ECEDEF` | primary text; primary button fill |
| text-2 | `#C9CCD3` | secondary text |
| muted | `#9EA2AC` | meta, captions |
| label | `#8B8F99` | mono section labels |
| record | `#FF6A3D` | **mic and recording only**; remark pins on the timeline |
| on-record | `#1A0A04` | icon on the record colour |
| running | `#7FB2FF` | dots and bars for running work |
| info | `#A9C8FF` | links inside content, director ideas, "approved" state |
| needs-you | `#FFB08F` | "a question for you", failed task text |
| ok | `#9FD9B1` (border `#4E8A62`) | "source" tags, mic OK, added diff lines (bg `#16301F`) |
| assumed | `#F2C98A` (border `#8A6A3A`) | "assumed" tags, warnings |
| warn-bg | `#2A2214` (border `#6B5225`, title `#F7DDB0`, body `#E6CFA6`) | mic silent, offline banners |

- **Type:** IBM Plex Sans 400/500/600 for UI and content; IBM Plex Mono 400–600 for timecodes, revision ids, hashes, meta and section labels. **Self-host both** (the app runs on a private Tailnet and must not depend on Google Fonts). Scale: page title 22/600, spoken line 17–19, body 15/1.5, UI 14, secondary 13, meta 12 mono, section label 11 mono uppercase with 0.06em tracking. Tabular numbers for timecodes, sizes and percentages.
- **Shape:** buttons and inputs 8px radius, 40–44px tall (primary: `text` fill with `bg` text, weight 600). Cards 12px radius with a 1px `line` or `line-strong` border, no shadows. Chips 999px. Mic: a circle, 56px on desktop docks, 64–80px on phone capture, `record` fill.
- **Layout (desktop):** header 56px (STUDIO wordmark in mono, breadcrumbs, running-tasks pill, search). Side menu 240px (`canvas/ANav.dc.html`). Content fluid; side panels 380–400px. Breakpoints: below ~1000px the side panel drops under the stage; below ~700px use the phone layouts.
- **Icons:** simple 24px stroke icons in `currentColor` (shapes in the canvas files). No emoji.

## Navigation

- **Side menu (desktop):** Home (badge: items that need David) · Projects · Library · Publishing · Settings; then **Active** projects with a one-line state (`4 candidates ready`, `Researching · 3 tasks`, `A question for you` in needs-you colour, `Idea from …`); at the bottom a running-tasks link. Projects opens the most recent project's review.
- **Breadcrumbs** in the header are links (Projects › project › candidate › page).
- **Phone:** Home is the hub (latest ready, questions, director's last message, a big mic). Review and capture are full screen with a back button. No side menu on the phone.
- **Keyboard (desktop):** ← → switch candidates, Space play/pause, J/L seek ±5 s, N new note, M start/stop talking about what's on screen, Esc closes sheets. Show these in a `?` overlay.

## Screens

Pictures in `screens/`. Behaviour notes:

**01 Home.** "Ready for you": the latest project with finished candidates, a thumbnail, one line from the director on which to watch first, chips for each candidate (rendering ones dashed with %), **Watch latest** (opens 02 on the director's suggested candidate) and **Compare all**. Questions from the director as cards, each marked **not blocking** with the assumption it made so far, choices, and "Answer by voice". Director ideas (Draft the videos / Read the brief / Not now). Right column: **New note** mic with mic status; the **director conversation** (David's spoken messages as bubbles with time and spoken length, the director's replies and what it did; a pending transcription shows inline with %; "Whole conversation" opens the full thread); **Working now** (task goal, project, state, progress, Stop; "Limits" links to settings).

**02 Review (the main screen).** Title row: candidate name, `rev · length · ready … ago · latest`, buttons Compare, Versions, Narrate, **Publish…**. Stage: the video (9:16, 270×480 at 1440 wide; larger if space allows) with play/pause, scrubber and timecode; candidate list beside it (thumbnail, name, length, state; rendering ones dashed with %; ← → switches). Default is the **latest completed** candidate, even while others render. **Timeline strip** under the stage, same time axis as the video: **Scenes** (named segments; current one highlighted; click seeks), **Script** (spoken lines placed at their aligned times, current one bold, truncated with an ellipsis), **You** (David's remarks as orange pins at the times they were made; click opens the remark). A white playhead line runs through all three rows. **Side panel**, one scroll with sticky index chips Now · Model · Claims · Script · Director: **Now** follows the playhead (scene name and time range; *Saying* the current line; *Showing* what is on screen; *Where the picture simplifies*; claims used in this scene with source links), then Model (the mental object and where it stops matching), Claims (all, with source/assumed tags), Script (full, current line highlighted, timecodes), Director (this project's conversation and cards). **Feedback dock** at the bottom: the mic, "Talk while you watch", a live input level meter with "mic OK", and chips showing exactly what remarks are being pinned to (candidate + revision, time + scene, open panel section). Remarks are captured with the context at the moment they are spoken (see Speech capture).

**03 Compare.** Two candidates side by side with candidate pickers (any candidate or revision), synced playback (Pause both, Sync by scene), one line on each candidate's mental model. **Combine**: "Visuals from" + "Explanation and script from" → **Ask for a combined revision** (creates a new revision; both originals untouched). Director's comparison note. Feedback dock pinned to both revisions.

**04 Versions.** List of revisions for one candidate, newest first: rev id (mono), state (`latest · watching`, `branch`, `approved Dec 14 · private on YouTube`, `first draft`), time, what changed, and **the remark that caused it** (quoted). Branches are indented. Preview of the selected revision with **Restore as rev N** (a new revision, nothing overwritten), **Branch from here**, **Compare with …**. Note under it: an approval covers only that revision's exact render.

**05 Record narration.** Video muted (labelled) and following the voice; teleprompter with done lines dimmed, the current line large, the next lines readable; stop (orange), **Redo this line**, Pause; a note that afterwards the director compares what was said with the script and re-times visuals and captions, and that no take is overwritten. Takes list: each take, its span and length, state (`recording now`, `kept · 2 words differ from script`), Play; the synthetic voice is listed too.

**06 Publish.** Left: preview and checks (render hash matches the revision, resolution, codec; captions verified against the audio with cue count and mismatches; claims sourced vs assumed, assumed shown as a warning, not a blocker; synthetic content disclosed). Middle: Title, Description (channel footer appended from Settings), Playlists (chips, add new), Visibility (Private default, Unlisted, Public, Scheduled with date/time), Channel, Caption track. Right: **Approval** card stating exactly what is being approved ("this exact render and these fields, for [channel], as Private"), that any change clears the approval, that the director can't publish; **Approve and upload**; "Download MP4 + SRT instead". After approval this page shows upload progress, YouTube processing state and the video link (not drawn; use the working-row style). Approval is a fixed, trusted control bound server-side to render hash + metadata + channel + visibility/schedule ([ADR 0009](../../docs/adr/0009-publishing-boundaries.md)).

**07 Library.** Search box over projects, research notes, voice-note transcripts and scripts; filter chips (All, Published, Drafts, Research only, Playlist). Project cards (thumbnail, title, state, "On YouTube ↗" or "Review" or "Research"). Text hits on the right with the match highlighted in assumed colour and where it came from.

**08 Settings › Guidance.** Settings menu: Voices, Models and endpoints, Guidance, Proactive work, Limits and queues, YouTube channel. Guidance shows the current guide version and date, then director-proposed changes: kind (teaching guide, visual guide, pronunciation glossary), title, why (the repeated feedback), a diff of the guide text, links to the evidence (revision + time), and **Accept**, Edit first, Reject, Only for this project. Old revisions keep the version they were made with ([ADR 0010](../../docs/adr/0010-living-editorial-guidance.md)).

**09 Settings › Voices (optional).** Audition passage, generate with every voice, per-voice misreadings found by checking the audio against the passage, Make default, pronunciation glossary chips. Lowest priority: a plain "default voice" picker is enough at first.

Settings pages not drawn (Models and endpoints, Proactive work, Limits and queues, YouTube channel): plain forms in the same style, grouped in cards; secrets are references, never shown.

**10 Phone home.** Ready card (thumbnail, project, "Start with …", Watch ›), questions count with the first question, director idea, the director's last message, and an 80px mic ("Tap to talk").

**11 Phone capture, recording.** Big timer (mono), "Saved on the server through mm:ss" with a check, live waveform (recent bars orange), live provisional transcript (the newest words dimmer), "Heard so far" chips (how the director is filing it), Discard · Stop (orange, sends) · Pause.

**12 Phone capture, no sound.** See Speech capture. Timer greyed, flat waveform, warn banner "I'm not hearing anything. No sound for 8 seconds. Check that the right microphone is on and not muted. Silence isn't saved as a note." with **Switch microphone** and **Keep listening**; the current input device named at the top; the auto-pause rule stated.

**13 Phone capture, offline.** Recording continues; warn banner "No connection. Keep talking. Audio is saved on this phone; 3:10 will upload when you're back online. Saved on the server through 10:52." Transcript paused with "The rest appears after upload". Stop still works (sends when online).

**14 Phone review (superseded by 20–23, round 5).** Video at the top (9:16, letterboxed on the phone's grey), back button, scrubber with **scene ticks** and "Scene 2 of 4 · name" plus timecode under it, swipe left/right for candidates, then a pull-up sheet with the same chips (Now · Model · Claims · Script · Director) and the Now content, and the mic ("Remarks pin to 0:14 and this panel").

**15 Director cards and tokens.** See below.

## Phone (round 5)

Canvas page "Round 3 · Phone fixes". Build these before more desktop work; test on David's phone.

### Phone page rules

1. **Header:** back (44px target), the page title, a compact running count (dot + number), the menu. The page body does **not** repeat the title as a heading and does **not** add a second back link ("← Review", "← Home").
2. **Places to go are a list**, not buttons: grouped rows, 56px tall, label left, current value right, chevron. Settings is such an index; each section is its own page whose back goes to Settings.
3. **One choice, one control.** Choosing one of several videos is one picker (a select or a bottom sheet list showing "Growing shelf · 1 of 5"), never a block of chips that wraps.
4. **Filter chips stay on one line** and scroll sideways; nothing wraps into a grid.
5. **Search or the main input is full width** under the header, not beside the title.
6. **List rows** are thumbnail left, text right, chevron; never a thumbnail stacked above its text.
7. **Save** for forms sits in a bottom bar that appears only when something changed ("1 unsaved change · Undo · Save"). No disabled grey Save buttons sitting under the form.
8. **Colour keeps its meaning.** needs-you (`#FFB08F`) only for things that need David ("not connected", a question). Descriptions such as a voice's language are muted text.
9. **Touch targets ≥44px; type ≥14px** for anything tappable or read; 16px in inputs (stops iOS zoom).
10. **The menu** lists Home, Library, Publishing, Conversation, Settings and the current project, as 56px rows.

### Review on the phone (20–23)

**20 Default.** The video fills everything above a **small sheet** (about 240px). The sheet always shows: a drag handle; a **row of the project's videos as thumbnails** (the playing one ringed; a rendering one dashed with %), the playing video's title and "rev 3 · 1 of 3 ready"; the scrubber with scene ticks, "Scene 2 of 4 · name" and the time; and the **transport: −5 s, play/pause, +5 s, and the mic**. Tapping a thumbnail switches video and starts it from 0:00. Swiping the video sideways also switches (kept from before).

**21 Dragged up.** Dragging the sheet up (or tapping the handle, or a chip) moves it to a tall position (about 60% of the screen). The video shrinks to a mini player above it with its scrubber; it keeps playing. The sheet shows title + "Scene 2 · 0:14", the chips Now · Model · Claims · Script · Director, the section's content (scrolls inside the sheet), and **the same transport pinned at the bottom**. Dragging down returns to the small sheet. There are exactly two positions; the controls are never hidden.

**22 Talking.** Same layout. The mic becomes Stop; next to it the live level, elapsed time and "saved through". A line above says what remarks pin to ("Talking about Growing shelf rev 3 · pinned to 0:14") with Pause; the provisional transcript shows under it. Switching video or seeking while talking re-anchors the remarks (handoff speech rule 7).

**23 First visit.** The first time review opens on the phone, a one-line hint over the video ("Swipe sideways or tap a thumbnail") and a slim edge tab at the right side. Shown once, then remembered.

Build notes: the sheet is a real drag (pointer events on the handle and the sheet header, snap to the nearest of two positions, a quick flick moves one position); the video box resizes to the space above the sheet rather than sitting under it; respect `prefers-reduced-motion` (snap without animation). In code today the sheet starts expanded (`useReview.ts`, `sheetExpanded` initial `true`), only toggles from the 72×44 handle, hides the mic when collapsed, and leaves the freed space empty (`PhoneReview.tsx`).

### Other phone pages (24–27)

**24 Settings** is an index: groups *Making videos* (Voice, Guidance, Proactive work), *Machines* (Models and endpoints, Limits and queues), *Publishing* (YouTube channel), each row showing its current value. **25** a section page: the header says the section and goes back to Settings; fields full width, 48px tall; the save bar from rule 7. **26 Versions**: one video picker ("Growing shelf · 1 of 5"), then the revision rows. **27 Library**: full-width search, one scrolling filter row, list rows.

### Fix list from the Dec 19 walk of `main` (68d0554, 390×844, mocked API)

| Where | Seen | Do |
|---|---|---|
| Review (`screens/review/PhoneReview.tsx`, `useReview.ts`) | Sheet opens tall and only toggles from the handle; collapsed state hides the mic and leaves empty space; no play/pause control; no visible way to switch videos | Screens 20–23 and the build notes above |
| Settings (`screens/settings`) | Six section pills wrap into three rows above the page; voice language shown in needs-you orange; grey Save under each form | Index (24) + section pages (25); rules 7 and 8 |
| Every phone page header | Title repeated as an H1 (Compare, Versions, Conversation, Publishing); a second back link on Narrate ("← Review") and Conversation ("← Home") | Rule 1 |
| Versions | Five video chips wrap into three rows | One picker (26) |
| Library | Title squeezed beside the search box; filters wrap to two rows | 27 |
| Publishing list | Thumbnail stacked above the title | Rule 6 |
| Narrate | Title, meta and back link crowd one row | Rule 1; meta on its own line |
| Phone menu | Only Home, Library, Settings | Rule 10 |
| Compare on the phone | Two players stacked, the second below the fold | Suggestion: one player with an A / B toggle that keeps the time, plus the same transport as review |
| Publish without `?revision=` | With the base mock the page crashed ("Cannot read properties of undefined (reading 'candidate_id')") | Check the real route without a revision; show the empty state instead of crashing |

### Phone acceptance checks (Playwright, 390×844, `hasTouch`)

- Review opens with the small sheet; play/pause, ±5 s, the mic and every video thumbnail are visible without scrolling or tapping.
- Dragging the handle up ~200px snaps to tall; down snaps to small; the mic is visible in both; the video never sits under the sheet.
- Tapping the second thumbnail plays the second video; swiping the video does the same.
- `/settings` shows a list of six rows and no pill row; a section's back goes to `/settings`; editing a field shows the save bar.
- No phone page shows its title twice or two back links; no row of chips wraps.
- Screenshots of every phone page compared side by side with `screens/10-13` and `20-27`.

## Speech capture (hard requirements)

All of David's input is speech. Losing a long voice note, or silently recording nothing, is the worst failure this app can have. Build and test these before polishing anything else. Details of chunking and transcription are in [`docs/media-pipeline.md`](../../docs/media-pipeline.md).

1. **Show that the mic hears him.** Wherever a mic button is, show the input level live while recording and a "mic OK" state when the level has crossed a speech threshold recently. Name the input device; let him switch it from the capture screen.
2. **Silence warning.** If no speech-level input arrives for **8 s** (configurable) after starting or during a recording, show "I'm not hearing anything" (12) with Switch microphone / Keep listening. If the warning is ignored, **auto-pause after 30 s** of silence (configurable) and say so. Speech resumes recording only on an explicit tap.
3. **Never file nothing.** A recording with no detected speech is not sent to transcription or the director and does not appear in the conversation. Tell him ("Nothing was heard, so nothing was sent") and keep the raw file until he dismisses it.
4. **Never lose audio.** Record in short chunks (a few seconds) with sequence numbers; upload each as it is made; the server acknowledges durable writes and the UI shows "Saved on the server through mm:ss". Chunks not yet acknowledged are kept in the browser (IndexedDB) and retried with backoff, across reloads and app restarts, and the UI says how much is waiting. Offline (13) keeps recording locally. On reconnect, resume from the last acknowledged sequence; deduplicate on the server.
5. **Recover.** If the page reloads or crashes mid-recording, on next open show "A recording from 5:18 PM was interrupted · 11:20 saved · Send / Discard". Never silently drop it.
6. **Provisional vs final transcript.** Show the live transcript as provisional; the final one replaces it after server-side reconciliation. Raw audio, raw transcript and the director's interpretation are separate records.
7. **Context while reviewing.** During a review session, record context change events against recording time: candidate, immutable revision, playhead time, scene, play/pause/seek, open panel section, selected card. The director receives the transcript with these anchors, so "this part" resolves to the right revision and time. The dock chips show the current anchor.
8. **Long sessions.** 20+ minutes must work on a phone with the screen locked where the platform allows; warn before the platform would stop recording (for example a backgrounded browser tab).

Acceptance checks (automate what can be automated with Playwright and a fake audio device):
- Start recording with a muted/fake-silent input: warning at ~8 s, auto-pause at ~30 s, nothing sent to the director.
- Record 2 minutes with the network cut for 40 s in the middle: no gap in the stored audio; "saved through" catches up; one note, not two.
- Kill the tab at 1:30 and reopen: the interrupted recording is offered with the saved length.
- Review session that crosses two candidates and a seek: each remark is anchored to the right revision and time.

## Director cards (agent-composed surfaces)

The director may show text, or one of these typed cards, in the Home conversation, the review panel's Director section, and the phone. Each card is a versioned record validated on the server against an allowlisted schema; actions are fixed **intents** the server checks against current state and permissions. No agent-authored code, HTML, scripts or URLs to call. Implement as a small internal catalog first; keep it shaped so an A2UI adapter can sit on top if the spike recommends it ([ADR 0005](../../docs/adr/0005-agent-driven-ui.md)).

| Card | Fields (sketch) | Actions (intents) |
|---|---|---|
| `question` | project, prompt, choices[], assumption_so_far, blocking=false | `answer(choice_id)`, `answer_by_voice` |
| `candidate_gallery` | project, candidates[] (revision_id, title, duration, state) | `open_review(revision_id)`, `compare(revision_ids)` |
| `evidence` | claim, status (sourced/assumed/disputed/measured), source (title, url, locator, retrieved_at), used_in[] | `open_source`, `open_usage` |
| `change_to_approve` | target (channel/playlist/videos), summary, items[] (video, field, before, after), kept_fields[], skipped[] with reason | `approve(change_id)`, `edit`, `reject` |
| `work_row` | task goal, project, state (queued/running/stopped/failed/done), progress, detail, steps[] | `stop`, `retry`, `expand` |
| `idea` | title, summary, source (note/date), brief_ref | `draft`, `read_brief`, `not_now` |
| `fallback` | plain text | none |

Rules:
- **Anything that writes to YouTube or to durable guidance goes through `change_to_approve` or the Publish page.** The Approve control is rendered by the app, not described by the agent; approval binds to the exact change set and is invalidated if it changes.
- **Bulk metadata edits (no screen):** give the director tools to list and filter channel videos (status, playlist, tag, date), re-fetch current metadata, and prepare append/prepend/replace changes. It shows a `change_to_approve` card with per-video before/after and the fields kept. Writes happen only after Approve, re-fetch each video just before writing, preserve unrelated fields, and report per-video results (retry failed ones only) ([`docs/publishing.md`](../../docs/publishing.md)).
- A card that fails validation or rendering shows as `fallback` text with its actions removed, and the failure is logged.
- Cards and answers persist; reconnecting clients see the same cards in the same state.

## States to build (not all drawn)

- **Empty:** first run (no projects: a mic and one line, "Tell the director what you want to understand"), a project with no finished candidates (show the work rows and an estimate), empty library search.
- **Partial:** candidates rendering beside finished ones (dashed with %), transcript still processing.
- **Errors:** task failed (needs-you text, partial results kept, Retry), model endpoint down (banner in Working now; capture still works and queues), render failed (on the candidate row), publish failed or ambiguous (show "Checking YouTube…" while reconciling; never re-upload blindly).
- **Approval invalidated:** after the video or a field changes, the approval card says so and Approve is needed again.
- **Mic:** silent, offline, interrupted (above).

## Things to watch while building

- **Mock data:** every screen uses mock projects and frames now. Anything mock in the running app must be visibly labelled until it is real.
- **Video stays the stage.** Do not let panels shrink the video below the size in the pictures at 1440×900.
- **Accessibility:** real buttons and links; focus ring 2px `#ECEDEF` with 2px offset; contrast ≥4.5:1 for text (the label colour passes on `bg` and `panel`); targets ≥44px on the phone; captions on every video; respect `prefers-reduced-motion` (no animated scroll or meter motion when reduced; show the level as text).
- **Timeline geometry:** scenes, script lines and pins use the same time scale as the scrubber; derive positions from the aligned timing data, never from estimated speech rate.
- **Backend is authoritative** ([ADR 0005](../../docs/adr/0005-agent-driven-ui.md), [architecture](../../docs/architecture.md)): the client observes durable jobs and sends typed actions; it never holds the only copy of anything.
- **Fonts and assets offline:** self-host Plex; no external CDNs.

## Testing loop

1. Unit and component tests per screen as it is built; Playwright for capture robustness (the acceptance checks above) and for review context anchoring.
2. Walk every screen in a real browser at 1440×900 and 1280×800, and on a phone-sized viewport (390×844), with seeded mock data in every state listed above. Save screenshots next to these and compare with `screens/`.
3. Test on David's actual phone over Tailscale for the mic, lock screen and offline behaviour before calling capture done.

## Open questions

| # | Question | Notes |
|---|---|---|
| 1 | Exact silence thresholds | 8 s warning / 30 s auto-pause are starting values; make them settings and tune on the real phone. |
| 2 | How much conversation history Home shows | Drawn with the last few exchanges and "Whole conversation". |
| 3 | Phone navigation beyond Home | Drawn as Home-as-hub with back buttons; revisit once Library and Publishing are used on the phone. |

## How to keep this file current

Each design change updates the decisions log, the affected screen notes and the open questions, and re-exports `screens/` from the canvas. Keep the copy in the claude.ai "dev" project in sync.
