# Build log

Decisions made while building without David present, and what was observed. Newest last. All are reversible unless marked.

## 2026-12-16

- **Order:** P0 spikes and the capture backend first, then capture UI, director, video, review, publish.
- **No-speech rule:** a recording counts as empty only if the browser and the server both hear no speech.
- **Recorder segments:** each page reload starts a new audio container, so captures carry explicit segments.
- **First topic (David):** n-gram / PLE weights: what they are, how they work, DeepSeek's way versus Qwen's, if they differ.
- **Speech, observed on one 6.6 s technical sentence (not a benchmark):** `kokoro-82m` (voice `af_heart`) and
  `phonon-31m` (voice `alloy`) return 24 kHz WAV in about 1 s. `qwen3-asr-1-7b` transcribed Kokoro's audio correctly apart from
  writing "ngram", with segment times only. `nemotron-3-5-asr-0-6b` returned word times but heard "eng" for "n-gram".
  `kitten-asr-medium` heard "engram".
- **Working choice:** words checked with Qwen ASR, timing from Nemotron words aligned to the approved script. To be tested properly.
- **Tooling (David):** uv, pnpm, React + TypeScript + Vite, Biome for linting, Postgres in a container.
- **Capture backend, first review:** 32 tests passed on rerun, but reading the code found audio-loss risks the tests missed (overlapping
  finalize, chunks arriving during joining, permanent gaps blocking a note, undeleted PCM). Sent back for fixes; not merged yet.
- **Sending with gaps:** if chunks are permanently lost, David can still send the rest, after being told what is missing.
- **Capture backend merged:** 44 tests pass, including SIGKILL recovery, five overlapping finalize calls and a chunk arriving during joining.
  Not tested yet: real phone audio (iOS records MP4, not WebM), real ASR. Known small gaps: after `accept_gaps`, chunks lost from the very end are not
  listed in `missing_seqs`; a recording segment that cannot be decoded is skipped without telling anyone.
- **Render spike merged:** 15 s, 1080x1920, 450 frames rendered in about 28 s on software GL; 40 frames identical in shuffled order; click sync
  within 0.5 ms. Reran typecheck, tests and ffprobe, and looked at frames from the MP4. Decision: direct Three.js + headless Chromium + ffmpeg, no Remotion.
  Software GL is pinned, because GPU pixels differ. **Still missing:** a real sandbox (Chromium ran with `--no-sandbox`; only page-level blocking was shown).
  For the real videos: labels closer to what they name, and use the whole portrait frame.
- **Model split (David):** use Qwen4 more, including for web research. DeepSeek keeps work that needs to see images.
- **Worker limits (David):** 1 DeepSeek, up to 4 Qwen4, 1 AGY on Gemini 4 Hydrogen, six in total. This replaces the earlier limit of 3.
- **Topic answer, first independent pass (Hydrogen), key facts rechecked by me in the published configs, code and paper:** there are two different
  mechanisms. Gemma's PLE looks up one token and feeds every layer. DeepSeek's Engram hashes short runs of tokens and feeds one or two layers.
  Qwen4 ships the Engram-style n-gram lookup but calls it `PLELayer`, which explains the mixed-up names. Rechecked: Qwen4-35B-A3B `ngram_size` 3, one layer
  (2 of 40), about 41 GB table, 4,096 bytes read per token; DeepSeek-V4.1-Flash n-grams up to 4, layers 1 and 14 (from 0), 196.6B parameters; Gemma 4 E2B 256 per layer
  x 35 layers. Benefit numbers are not rechecked yet; the fact-check covers them.
- **YouTube API research merged (docs only, the API was never called).** The publisher must always send an explicit privacy value, must never schedule in the past,
  and must never re-upload by itself when the outcome is unknown.
- **Frontend foundation merged:** 30 unit and 36 browser checks pass on rerun; shell compared by eye with the Home design at 1440x900 and 390x844. Screens are still stubs.
- **Adversarial review of voice note storage (Hydrogen): 12 reproduced problems, 5 rated high.** Worst: low disk or a partly unreadable recording
  could be shortened and still marked finished; a timeout on a long recording left it finished with no audio. Raw chunks were kept in those cases.
  My own review missed these.
- **Design change:** sending a note first freezes its chunks (`processing`), then joins them in a step that is retried until it works. Nothing is marked
  finished without usable audio, and any shortened audio is reported (`audio_problem`). Being rebuilt by Hydrogen; capture item is not passing until it lands.
- **Durable spike merged, 24 of 24 tests pass on my rerun.** Decision in ADR 0012: agent tasks are plain DBOS child workflows. Hazard found: changing workflow
  code under a running job makes that job fail, so old jobs must finish on old code or restart from saved work.
- **App contract written** (`docs/contracts/app.md`): flow from voice note to published video, data types, endpoints, events and rules.
- **Capture storage rebuilt and merged (Hydrogen).** 62 tests pass twice on my rerun, including a test per reproduced review finding. My own check: real Kokoro speech
  in 6 chunks with a reload in the middle, SIGKILL during joining, restart. It finished by itself in 0.2 s, the length matched, and Qwen ASR
  returned every sentence. Still untested: a real phone, iOS audio.
- **Sandbox spike merged:** 39 of 39 checks on my rerun; frames identical inside and outside. Corrected one claim: bubblewrap can cap disk use with `--size`. Decision in ADR 0013.
  **For David:** the renderer container needs unprivileged user namespaces on the cluster; untested there.
- **First-topic research merged (DeepSeek), agrees with Hydrogen's independent note.** I checked the hashing code, table sizes and main benchmark numbers at the source and
  corrected three mistakes. Qwen's config says "PLE" for a hashed n-gram table; Gemma's PLE is a different mechanism. The labs disagree on the benefit at equal size.
  A separate Qwen4 fact-check of every claim is queued.
- **Publisher first version (Qwen4), NOT merged.** Its 82 tests pass, but my review reproduced nine failures against the fake server, including two runners uploading two videos,
  uploading to a channel other than the approved one, and sending a file changed after the hash check. Tests for all nine are written; a fix is queued. No Google API was contacted.
- **Topic fact-check merged (Qwen4):** 85 of 85 claims confirmed, 13 statements listed that need a caveat. I confirmed the Gemma and DeepSeek table figures at the source too.
- **Speech module merged (Qwen4).** 66 voices tried; default Kokoro af_heart, nobody has listened yet. My review found the word check added up number lists ("two, three and four" became 9, so "nine"
  passed and the right words failed) and rejected "a KV cache". Fixed, with tests. The voice says "Engram" as "in-gram"; spelling it "En-gram" for the voice fixes it in most contexts, but the recogniser
  still often writes "n-gram". Captions start about 0.2 s late. Both are queued.
- **Home and Review (Qwen4), not merged yet.** Desktop is close to the designs. Phone Home had no visible mic, phone headers overlapped, and the full browser suite failed on my rerun although the report said it passed. 14 fixes queued. Contract: added revision retry; captions are only in the video picture.
- **Publisher repairs 1 and 2 done (Qwen4), not merged.** 7 of my 9 failing tests now pass; the 2 bulk edit ones are in part 3, running. Then Hydrogen tries to break it. I read the resume and lock code and passed on three suspicions.
- **Research tools merged (Qwen4).** Private addresses stayed blocked in 17 of 17 tries. My review found the quote check accepted cut-off numbers ("60" from "60.4", "reads 4" from "4,096") and half words; fixed, and it
  now flags a "not" just before a quote. Also fixed wrong Hugging Face links, weak search terms, arXiv rate limits and non-web ports. General web search uses DuckDuckGo Lite without a key: unofficial, it can stop working.
  **For David:** a SearXNG address or a search API key would make research more dependable.
- Publisher repairs finished: 102 tests pass, all nine of my review tests included. Hydrogen reviews it next. Contract now defines the publish page, settings and guidance. Briefed: Compare, Versions, Library; Publish, Publishing, Settings, Guidance.
- **Renderer merged (DeepSeek).** On my rerun: 19 tests, 40 of 40 attack checks, four demo MP4s at 1080x1920 with sound. An 8-second video takes about 8 s to render and 1.5 GB of memory. The Docker image is not built yet. Looking at the frames I found
  faults its layout check missed (arrow through a word, a value label beside the wrong bar, arrows stopping short, lone caption words); `renderer-polish` fixes them and adds checks.
- **App core merged (Hydrogen).** Projects, revisions, cards, library, settings, guidance and live events. It sat 97 minutes in a hung test (an endless event stream read through the in-memory client) before I noticed; there is now an alert for
  test runs over 15 minutes. My review fixed: answers were saved but never passed on, "answer by voice" closed the question before anything was said, a failed revision could not be retried, a video could be marked ready without checking its file,
  an older revision finishing late replaced a newer one, and the server listened on every network interface by default although there is no login.
- **Speech polish merged (Qwen4).** Captions now start with the first sound of each sentence instead of about 0.28 s late (the reported "0.000 s" error is by construction: the caption is snapped to the same sound it is measured against; words
  inside a sentence are about 0.1 s off on average). A second recogniser checks every suspected mistake, "Engram" is spoken as "En-gram", and bad sentences can be spoken again up to three times. "Qwen" is spoken as "Q WEN". **For David:** listen to
  how "Qwen" and "Engram" sound; software only checks that they are recognised.
- **Publisher review (Hydrogen): 24 more confirmed bugs** in code whose 102 tests all passed, six of them critical (a paused upload waking up and uploading twice, the token sent to the wrong port). Three repair tasks are queued; the publisher is not merged.
- Production is split: `produce-media` (no language model: voice, timing, render, checks) goes to Qwen4 next; `produce-creative` (script, scene code, looking at frames, revisions) goes to DeepSeek after the director is reviewed.
- Compare, Versions and Library screens are built and close to the designs (68 browser tests pass). Run against the real server, they showed what mocked data had hidden: the library cards were empty and one filter was refused, because the contract did not
  define that format. The server side is fixed; `screens-d` fixes the rest and adds a browser test that uses the real server without mocks.
- **Renderer pictures fixed (DeepSeek).** Bars stand on one level, arrows end at what they point to, labels stay with their object, and the layout check now catches these faults (25 tests, 41 of 41 attack checks). I changed captions so they stay fully
  visible while the words are spoken.
- **Capture is not accepted yet.** Its 13 tests pass, but I showed four ways a note gets stuck (8 of 8 new tests fail): recorded with no connection, the same after closing the tab, full browser storage, and losing the connection on Home before
  tapping the mic. On a phone, old interrupted recordings also push Stop off the screen. DeepSeek is repairing this now.
- **My mistake:** a 5 minute test limit I added after the hung core-api test also killed every live director run before it could finish. Lifted for live runs; the director was resumed at 23:49. The unfinished run did show real behaviour: one spoken note became two projects, with research tasks it invented itself.
- **Publish and Settings screens (Qwen4): not accepted yet.** 64 of 64 browser tests pass on my rerun and they look close to the designs, but I proved that text typed just before a save answers is lost (`publish-typing.spec.ts`, fails at both sizes). Seven smaller faults are in the same repair task.
- **Docker images and CI** had not been started; briefed for Qwen4.
- **Publisher repair 4 (Qwen4): 10 of the 24 proven bugs fixed, 14 left** (132 passed, 14 failed on my rerun). The Postgres store blocks double uploads, also with two real processes. My review found that a failed upload blocked its render forever (`test_review_store.py`, fails); it goes into repair 5 with a separate claims table.
- **A live director run froze in ffmpeg.** Started in the background from a terminal, ffmpeg read that terminal and the kernel stopped the job. Fixed in the speech module with a test that fails without the fix; the same line is fixed in the unfinished media pipeline.
- **Publish and Settings screens accepted with sample data** (82 browser tests on my rerun), to be committed with the rest of the frontend. I corrected a stopped upload claiming "nothing was published", a schedule without its year, a time zone taken from today instead of the scheduled date, and a silent change of a private upload. Trying and choosing voices needs a server endpoint that does not exist yet.
- **The director's brief step could never finish reliably:** DeepSeek writes 34 tokens/s (Qwen4: 176), so the longest allowed brief needs 8 minutes and the limit was 4. The limit now follows the allowed length (test added).
- **First real narrated video from the media pipeline (Qwen4), and it went black after 8 s while every check passed.** Found by looking at the frames. The sandbox's fixed 120 s CPU limit killed the browser's GPU process after about 240 heavy frames; all demos were exactly 240 frames long. Limits now grow with the length, a lost graphics context fails the job, and a 34 s render of the same scene is intact. Rendering that scene takes about 10 s per second of video.
- **First complete live director run (Hydrogen), 13 minutes, passed.** Two projects from one spoken note, 12 tasks it invented, 21 claims with checked quotes, two mental objects, 8 treatments. Weak: it never explains Gemma-style PLE, config facts stay "assumed", arithmetic is called "measured", one replaced treatment contains planning text, and token use of the tasks is recorded as 0.
- **Voice capture repaired (DeepSeek) and accepted.** On my rerun 26 of 26 real-time tests pass: notes made offline, a closed tab, a browser killed with SIGKILL, full storage, real words through a 10 s cut. Still simulated: the microphone. A real phone has not been tried.
- **Frontend committed.** 227 browser tests and 81 unit tests pass, plus screens checked against the real server at desktop and phone size. Missing: talking while watching (Review and Compare), Record narration, Whole conversation.
- **Docker images and CI (Qwen4).** Both images build, and the compose stack came up locally: health, page, migrations, director worker, and one demo rendered inside the renderer container. I fixed the workflow before its first run (an invalid database option, no ffmpeg, blocked user namespaces, no backend for the browser tests).
- **Voices (Qwen4): accepted.** Settings lists 28 Kokoro and 38 Phonon voices, plays one fixed sentence in each, and makes one the default. 30 server tests and 32 settings browser tests pass on my rerun. Four real samples were checked by the recogniser; Phonon's Easton said "Qwen" so that it was heard as "Q when". For David: `backend/out/voice/samples/`.

## 02:35, 2026-12-17
- GitHub: backend and renderer passed in run 3; the frontend failed on one route test I had missed (Settings asks for the voice list). Fixed, with a race that made the browser tests fail the first time on a fresh clone (several workers wrote the same sample video).
- Director: third live run, 10 claims, none only assumed; it found that "PLE" means different things at Google and Qwen. Follow-up repair is running.
- Capture: the fourth acceptance check (talk while watching, seek, change candidate) passes against the real server with a simulated microphone.
- Renderer: 2 to 10 times faster by skipping unchanged frames. The first version froze 10 of 11 kinds of change made with plain Three.js, without an error; fixed, with a test.
- Publisher: 24 of 24 proven bugs fixed, plus a crash of the losing process when two claim at the same instant. Never contacted Google.
- Narration in your own voice: server side works; the page is being connected and laid out as designed.
- Gap found: nothing turned a spoken review into pinned remarks. Brief written (review-remarks), waits for the director repair.

## 02:55
- GitHub run 50001116302 on 0dd77bc: backend, frontend, renderer and image builds all pass. Both images are on GHCR and refused without a login (403), so they are private.
- The first two real scripts are correct but do not teach: no explanation of an n-gram, exact nine-digit numbers read aloud, an opening question that is never answered. Follow-up brief: script-quality (one example, at most 4 rounded spoken numbers, a cold reader that must explain it back).

## 03:10
- Compared 12 of 14 screens with the designs on the real server: close. Faults that sample data had hidden are in the brief ui-truth ("undefined · 0:31" in Guidance, a card that cannot be shown, black boxes for missing video files, the phone review panel).
- Publishing endpoints exist. Review found three faults before commit: "approve again" queued nothing, a change could slip in between claim and upload, and an interrupted upload was retried without pause. Sent back with tests first.
- "Engram" and "n-gram" sound the same when spoken; scripts must show one of them instead of saying it.

## 04:10, first real use of the finished app (Docker image, real models, simulated microphone)

- Note spoken, transcribed word for word, project started and answered in under a minute. Research took 17 minutes.
- **Biggest faults found:** (1) four of six research tasks ran out of steps and returned no findings, yet were shown as finished, so the answer about Qwen was missed although its config file had been opened; (2) brief, claims, sources and the four video ideas were on no screen; (3) "Sent" never moved on; (4) home said work was running while the panel said nothing was; (5) the director asked what had been answered and wrote about David in the third person. Each has a job.
- **First scene written by a model:** renders, but starts empty, hardly moves and explains nothing. New job: storyboard first, then code, then review by eye over the whole video.
- Publish endpoints: committed after a second review. Stopping the app in the middle of an upload continues it later with one video (new test). The models did not know the new table, which would have made the next generated migration drop it; fixed.
- GitHub run 50011569571 failed twice over: Postgres port taken on the runner (now started with retries), and a race in one offline microphone test (the test, not the app).
- ADR 0017 had my workers' instructions recorded as David's decision about the app; corrected before commit.

## 05:05

- **Research page** committed: what you asked, the answer, the picture, four video ideas with "More like this" by voice, claims with quotes, sources. Checked with the rows of the real run.
- **The first full live video run reached the final render and threw the video away** over label placement. Rule changed: only integrity faults reject a video (ADR 0007), the rest is a warning on the revision. I found this late; it cost several long runs.
- **Lost update fixed** in the director: a status update could undo what an answer had just changed (reproduced with a lock in a test).
- **Renderer image:** the attack stage had become the default build target, so the published renderer would have been the attack tester. Found in review before any push. The Kubernetes text lacked `procMount: Unmasked`.
- New claim status `derived` (worked out from sourced claims), accepted by me as the reversible option; David has not confirmed it.

## 06:20

- **First complete live video and a revision from a spoken remark** (05:36 to 05:58, 18 min 52 s, real models, speech and renderer). The file is correct; as teaching it is weak: small, hardly moving, nine labels at once, "203 GB" beside the wrong object. Not counted as one of the four videos.
- **A mistake of fact found by looking at it:** DeepSeek numbers its layers from 0 and Qwen from 1, so both put the first table at the second layer. The video showed them at different heights.
- **The app did not start productions at all**; only the test did. A worker is connecting it.
- **Two live runs lost** because two workers tested on one database: the offline tests emptied the tables of the live run. Each test session now creates its own database. My mistake in planning.
- **Uploads:** a chunk of the stopped process that arrived late ended the upload for good (seen on GitHub, reproduced, fixed). The channel footer was shown as "exactly what is sent" but was not sent: fixed.
- **Ubuntu hosts:** Docker's AppArmor profile stops the sandbox; compose and the CI check now use `apparmor=unconfined`. Waiting for proof on GitHub.
- **Spoken review** sent a change to the wrong video: back to the worker.

## 2026-12-17 08:30

- **Voice notes over 10 minutes lost all their text.** Found by reading the code, confirmed with the real model: a 15-minute note came back with 0 words (the audio itself was kept). Fixed; the same note now gives 3,102 words. Word times that are missing are asked for again instead of leaving remarks without a moment.
- **The app now starts videos itself**: finished research queues up to four productions, remarks start a new version, one render at a time. Tested with scripted models and a fake renderer; not yet with real models through the app.
- **Scripts are written a new way.** Counting rules (repeat the example, explain words by pattern) produced lines nobody would say. Now: the owner's own questions, the checked facts and one good example on another subject; then one fact check. Code splits the text into lines, so no model can change a word while copying.
- Waiting for a busy model service now happens only for temporary errors. Before, a plain bug also waited five minutes.
- Two commits with a lint error reached main (e21f5a5, 1852586), my mistake: a pipe hid the failed check. Fixed in 293686f; checks and push now run from a script that stops on failure.

### 10:00, what changed this morning

- **Scenes.** Pages of rules were replaced by one good example scene on another subject (`renderer/demos/find-one-row`), a short list of questions and the owner's words. Words can now be things in a scene (`k.card`). Three drafts are written at the same time, a model that sees images picks one and names five changes.
- **The app image could not have made a video**: the writer's reference and example were not in it. They are now, and the image build stops when they cannot be read.
- **"Send it anyway" did not really send** a very quiet note: the screen said "Sent" and the server filed it as "no speech". Now speech recognition decides. Found because a test failed only sometimes.
- **Stop** works for a video being made; "Continue" goes on from what was finished.
- Two outdated test expectations turned GitHub red for one push (acc53f2); corrected in bb0fcbc. Every test run now has a database of its own.
- **Not built, on purpose: "+ New playlist"** on the publish page (design 06). Creating a playlist would be a change on YouTube outside the approved upload; contract, upload code and the fake YouTube have nothing for it. Existing playlists can be chosen. Needs a decision by David and an ADR if wanted.

### 12:20, midday

- **The renderer spoiled good scenes.** Planning the camera left every object as it stands at the end of the video, preview frames skipped through fades, and moving a table added its old position. The same scene code, unchanged, now shows the table, the row and the vector where it showed nothing. Also: every object has its time (`k.during`), half visible means darker, cards make room for each other, words on an object get a plate.
- **A deadlock could lose an answer to a question card.** Two actions at the same moment could block each other in the database; one was ended. Found through a GitHub failure, reproduced in a test. Events are now written last, just before the commit.
- **Scripts:** the four ideas are divided up before writing. Before, all four told the same story.
- The word check no longer shows the name of an internal error class.

### 15:45, afternoon

- **A false claim was stored as proven.** "Qwen indexes directly, DeepSeek hashes" carried a real quote that showed something else. Every claim is now checked against its quote before anything is built on it, and again after a repair (ADR 0018). The research page shows every quote and says why a claim is only assumed.
- **A research task hung for ever** when a model answer stopped halfway. A silent answer is now given up after five minutes.
- **Research explains first** in plain words and fills the brief afterwards.
- **Two productions that start together** could each divide the ideas in their own way and tell the same story. The first stored division now counts for all.
- **The owner's accepted style rules were never read by any prompt.** Found by searching for callers: there were none. Being built.
- **Test videos: none accepted yet.** 14:11 and 15:22 show the name of the first example as the answer for the second one; 14:48 has blank tiles. The model that sees images overlooked all three. The words on screen are now taken from the renderer's report and compared with the voice by a text model (12 of 15 caught, 6 of 27 false alarms; it never rejects a video).
- **The renderer mixed two sentences made of single word cards for the third time.** It had to guess what belongs together; a new building block lets the scene say it. Being built.
- **GitHub starts no checks** (payment or spending limit). Everything pushed this afternoon was checked in a clean clone on this machine instead.

## 2026-12-17 evening: first real run from a spoken note on current main

- Spoken note (fake microphone in Playwright) -> real ASR word for word -> research in 22 min: 19 sources, 13 sourced
  claims, 1 assumed claim with reason, 6 tasks the director invented. Director SIGKILLed during production and
  restarted: still 4 revisions, no duplicate jobs, work resumed.
- All four videos failed on our own checks, not on content: the word check emptied "En-gram's", read "384 million" as
  "384 1000000", treated neighbours/neighbors as different words; every retake sent identical text; a caption shown
  0.5 s ended a video. Fixed in 94397e8 (retakes vary speed and pauses, captions too brief are merged or warned).
- Usefulness notes from the project page: failure text is raw check output; "Claims 0" while research has 13;
  the sidebar says "Producing the videos" while all have failed.
- Full backend test run hangs in tests/core/test_publish_api.py after ~715 tests (passes alone); being investigated.
- Three deployment bugs that only the Docker stack shows (all three are why no scene ever rendered in Docker):
  compose never set `STUDIO_RENDERER_SPOOL` (previews went to a folder inside the app install); the renderer ran as
  uid 1001 and the app as 10001, so the director could not write into the shared spool; and the executor id came from
  the host name, so a recreated director never continued the old workflows (the earlier SIGKILL check passed only
  because `docker kill` keeps the container and its host name). A second Retry of the same revision reused the first
  retry's workflow id and did nothing. Compose and docs fixed; recovery and retry ids briefed.
- Usefulness: the failure text "No scene line compiled" was shown when the renderer was never reached.
- 2026-12-18 00:46: first video finished in Docker ("Three Keys, One Joined Answer", 81.3 s, 1080x1920). Checks: format,
  duration, captions, caption text, loudness, claims (5 sourced), final frames pass; warnings: "En-gram" heard as
  "N-gram", text smaller than 34 px at 0:28/0:52/1:09, two scene sentences not shown. Restart evidence: director killed
  and its container recreated (new container id) during production; it continued under the fixed executor id, still
  4 revisions, the slot and renders went on.
- My review of its frames: calm, large objects, readable captions; but the slabs (unigram/bigram/trigram) carry no
  sign of what they hold, an empty picture at 0:20 and nearly empty at 1:14, tiny chips ("vec", "h"). "Engram" and
  "n-gram" sound the same, so a listener cannot tell them apart. Prompt changes: a thing the speaker names shows what
  it is looked up by; alike-sounding names get a word that tells them apart.
- Usefulness: status texts go stale ("Waiting for a render slot" on the video that holds the slot, "Running final
  checks" on a ready video, "Waiting for the renderer" during a normal final render longer than 120 s).
- 2026-12-18 01:00: all four first-round videos finished in Docker (64-81 s, captions, loudness, claims pass). My
  review: video 3 (off-chip tables, token "the" -> rows #42/#117/#893 prefetched) follows a visible story; videos 2 and
  4 mostly pile name tags on one stack. The judge rated label-heavy scenes as readable because of the labels; the judge
  question now ignores name tags (tested on the real sheets: same pick, honest misses).
- Spoken feedback in the review screen (fake microphone) -> remark "Show read layers" -> revision 9072d5cf in 5 min.
  The old video still plays. But the new video is almost unchanged and its own check says "Not done": revisions edit
  scene.ts in one blind call (no plan, preview or judge), and the remark was pinned at 0 ms because the speech started
  before playback. Briefed: picture remarks rebuild the scene with the scene method, the quote names the sentence.
- Usefulness: the review panel shows the spoken form "En-gram's" instead of the written "Engram's".
- 2026-12-18 21:40: the model endpoint no longer serves deepseek-v4-1-flash (404); a spoken review remark stalled in the
  director. Qwen4 reads images correctly (tested on a real frame), so the director and vision defaults are now
  qwen4-35b-a3b (ADR 0021, reversible through settings). The pi DeepSeek worker lane also points at Qwen4 until it returns.
- 2026-12-18 21:50, usefulness pass 2 (Docker app, Qwen4 director):
  - Spoken feedback on "One Layer or Two" now rebuilds the scene with the scene method: the name-tag piles are gone and
    the stack lights two bands at "two designated layers" and one at "a single layer is sufficient". But the script
    step still rewrote the words for picture-only remarks (the request pasted into the first sentence, model names
    replaced by "one system"), all tags were dropped where "most" was asked, and the before/after check compared
    frames at 0 ms (empty) and said "Not done". Briefed: classify before the script step, compare at the named sentences.
  - The cleanup turned the recogniser's "in Graham" into "Qwen" (should be Engram); briefed: cleanup gets the project's
    vocabulary and glossary heard_as.
  - A voice note that failed (model 404) left "still finishing the transcript" forever with no retry; briefed.
  - A new-topic note from Home ("a second try… short videos, about a minute each") was turned into review remarks on an
    existing video and started a revision of it (stopped). Briefed: a non-review note is review feedback only when it
    clearly refers to an existing video.
  - Home: the poster box is empty, "1 running" with nothing visibly running, five unexplained Retry buttons.
- 2026-12-19 00:10, item 4 (review) on main af5c884 in Docker: spoken feedback on "Three Keys, One Joined Answer" ("I
  just see three coloured slabs… show me what each slab holds: the row for network, the row for neural network, and
  the row for the three words") → revision 73999f50 in ~45 min. Script identical to the old one (picture remarks no
  longer touch words). Frames: the slabs now carry their keys ("network", "neural network") and the stack grows slab by
  slab as the unigram/bigram/trigram rows are named. Its own check: Done / Partly (the third slab is labelled "network"
  again, not a three-word key; a stray "–" chip). The old version still plays, byte-identical.
  Found: the remark "show one fixed dial for Engram…" was pinned to the Engram video because the word is in its title
  (added to the routing brief); the dock still said "still finishing the transcript" (fixed in the retry change);
  the revision status said "Editing the scene code" for the whole ~30 min scene build; Qwen4 ran out of a 1500-token
  budget while thinking in the on-screen words check (briefed: token budgets for Qwen4).
- 2026-12-19 01:30: two gates and several workers sharing the test Postgres (yts-pg, 127.0.0.1:55440) hit "sorry, too
  many clients already" (100) and failed 20 + 17 durable tests that pass alone. Raised the dev test container to
  max_connections=300 (ALTER SYSTEM + restart; local dev container only). The tests-under-load task makes the suite
  itself use fewer connections and wait on progress rather than fixed timeouts.
- 2026-12-19 08:10, usefulness pass 3 (round-2 note from Home, Docker app on main 77e209c): the note was routed as new
  work (three research runs on the lookup-table project), not as feedback on an old video (the note-routing fix holds);
  the Sent page showed the transcript while the director worked. Seen and briefed: a stopped video's run stays
  "running" forever, so the header says "1 running" and Home lists the project as "producing · 3 h 53 min in"
  (stop-settles); failed research questions show the raw failure as orange paragraphs, the ready card's thumbnail is
  an empty box, "N to start" opens Capture without starting (home-truth). Not briefed yet: the cleanup turned "DeepSeek's
  Engram and Qwen's" into "DeepSeek's, Engram's, and Qwen's" (one system became two).
- 2026-12-19 10:00: round 2 found a design flaw: candidates were keyed by project + position, so a second research pass
  on the same project overwrote round 1's candidate titles and ideas, and the handoff produced nothing (the candidates
  already had videos). One note also started three research runs, two of which wrote 4 treatments each. Briefed
  round-two (run-scoped candidates, at most 4 new videos per note, repair of the overwritten rows).
- 2026-12-19 11:30, round-two implemented (backend): candidates are now scoped to the research run that wrote them
  (the project's first research run keeps the legacy `candidate:<project>:<pos>` ids for existing data; later runs
  write `candidate:<project>:<run>:<pos>` with positions continuing after the current max), the run's ids are stored
  in the `candidates:<run>` effect, and the handoff / `apply_candidate_titles` read the stored ids. A candidate with
  a revision is never overwritten. One owner note -> at most 4 new videos: sibling runs (same note text or same
  triage message) are waited on until all ended, then up to 4 treatments are taken round-robin in creation order,
  near-duplicate titles dropped (deterministic, no model call). Status: "Waiting for the other research on this
  note" while siblings run. Migration 0012 (idempotent, generic) restores overwritten produced candidates from
  their first revision + the earliest treatments artifact and clears the zero-creation `produce_handoff` effects so
  the sweep re-hands-off. Reversible choices: run-scoped ids keep the legacy scheme for first runs so no migration
  of ids is needed; the note-group link is note text + triage effect keys (if triage ever stops copying the note,
  siblings fall back to per-run handoffs - still never overwriting); near-duplicate titles are compared on case- and
  punctuation-folded words (a title reworded beyond that produces a second video). Tests: tests/director/
  test_round_two_candidates.py, tests/production_creative/test_round_two_titles.py.
- 2026-12-19 11:40: the orchestrator's gates ran Playwright against an old `frontend/dist/` (`vite preview` serves dist,
  `reuseExistingServer: true`, and the gate never rebuilt), so e2e results in gates since 2026-12-18 tested a stale
  build. A fresh build shows 3 desktop failures from the screens change (publish caption check, review quote
  punctuation, Restore on the newest version); briefed e2e-fresh, which also makes the e2e server build first. Gates
  now `rm -rf dist && pnpm build` before e2e. Every e2e result counted toward the goal is rerun on a fresh build.
- 2026-12-19 12:30, screen comparison pass 2 (work/ui-compare2, outside the repo): fixed since pass 1: titles on
  review/narrate/publish, remark clusters, SAYING at 0:00, publish fold, Home id leak, silent timer, offline icon.
  Briefed: review fit with 8 videos, script row collisions, 404 on every project route, offline /api/home storm,
  waveform, silence wording, mic OK, search hits, teleprompter, compare one-liners + DIRECTOR card, versions note
  quoting, publish plain word check + claims + playlists. Reversible choice: the design's live transcript while
  recording ("TRANSCRIPT · LIVE", "Heard so far") needs streaming recognition and stays not built for now; the
  transcript appears after Stop (noted in the product spec under Capture).
- 2026-12-19 07:50: the host (15 GB RAM, 8 GB swap) ran out of memory: the kernel killed headless Chrome repeatedly,
  a worker died silently and SIGKILL-recovery tests timed out at load 74 (they fail the same way on main under that
  load and pass when the machine is quiet). Cut parallel Qwen workers from 4 to 2 and run gates one at a time while
  videos render. Note for the owner: the full e2e + pytest suites and the renderer each want several GB.
- 2026-12-19 07:50, engram-rules follow-up: the contradiction the 2026-12-19 voice lab left is resolved - the measured rule wins
  (Engram spoken "EN gram" and n-gram spoken "n gram" are heard distinctly, 8/8 both recognisers). The blanket bans
  are removed: `sound_rule_errors` and `_sound_fault_sentences` retired (the refusal gate is form and claims only;
  `as_heard` keeps only the reviewed "ids"->"id" confusion), `speakability_faults` no longer bans n-gram, and the
  claims module's narration n-gram ban is gone. `homophone_pair_faults` (prompt + deterministic check) is the
  surviving rule: a sentence naming both terms must say "DeepSeek's Engram"/"the Engram module" and never a bare
  n-gram; a bare pair is repaired by the one rewrite or stored as a warning, never refused. Reversible: re-adding a
  ban is a small, contained change. Recorded in docs/research/2026-12-19-engram-vs-ngram-speech.md. Tests:
  tests/production_creative/test_script_quality.py pins the new behaviour.
- 2026-12-19 08:20: both retried round-2 videos failed again on 180 s render timeouts while the shared host swapped
  (another project's workers also run here). Holding further retries until render-wait (wait while a render makes
  progress) lands and the load drops.
- 2026-12-19 12:40: an independent primary-source fact check of the six ready videos (work/fact-check2, outside the repo)
  found wrong facts the app's claims check had marked "sourced": numbers attached to the wrong model (Qwen3.8-Flash-Next
  vs Qwen4 vs the N-gram PLE paper), parameters vs rows, "one address, one read" vs multi-head hashed rows, Engram's
  context-dependent gate called a fixed knob. Briefed claim-scope (claims carry subject and unit; the support check
  compares them). Until it lands, round-1 and round-2 videos carry these errors; none is approved for publishing.
- 2026-12-19 12:45: independent review of the frontend changes (work/review-front) found no blocking bug. Fixed: the
  Compare "expand mental model" button was a ~20 px tap target on phones (now 44 px). The frontend gate now fails if
  e2e leaves databases behind (the review could not confirm teardown sees the run suffix). Left as small follow-ups:
  Library search can highlight the first occurrence of a repeated word instead of the hit; the teleprompter does not
  re-centre on resize; the mental-model line stops early at "e.g."; Capture can show "Saved through 0:00" for one tick.
- 2026-12-19 13:00: owner-style click-through of the deployed app at desktop and phone (work/ui-walk, 41 screenshots).
  The deployed build predates four uncommitted screen fixes, so some items may already be fixed. Briefed: discard really
  discards (late chunk 409 left the screen stuck and a stale "Send it" banner); plain text for raw 429 / word-check
  details on Home and Publish; the Publish channel row contradicting "No channel connected"; the Home "WORKING NOW · 0"
  count; phone navigation dead ends in Library and Settings; unknown project id shown as a network error; Versions
  thumbnails and note text. To re-check after the next deploy: Review fits 1440x900, the SCRIPT row fragments,
  Compare clipping, teleprompter clipping, Library excerpts, the flat capture waveform.
- 2026-12-19 13:05: David asked to make the repo public so GitHub Actions runs (private-repo minutes had run out; every
  job failed with 0 steps). Before the switch: gitleaks over all 122 commits found no leaks; history has no Collective
  host, tailnet names, email or recordings (only test IPs for the network check and the username in two scratch paths).
  The repo is now public and CI jobs start again.
- 2026-12-19 13:15: "Discard for good" on Capture now also deletes the recording's raw audio (the existing purge call)
  after the server accepts the discard, and late chunk uploads get 410 instead of breaking the screen. Needs David:
  confirm that a discarded recording should be gone for good (until now its audio stayed on disk).
- 2026-12-19 15:10: the two round-2 videos that had failed on render timeouts are ready after render-wait (deploy
  0c44809). Frame review: "Key From Recent Tokens" is coherent (one near-empty frame at 0:03, a still ending). "One
  Citation, One Origin" shows invented row counts on screen (18,165,452 / 144,201 / 10,000,000 while the narration says
  about 384 million), a fragment label "scalar recovers", the non-sentence "Double the table what slows down?", dim
  unreadable tokens at 0:44, and the word check heard "EN gram" as "n-gram" once. Briefed screen-numbers (on-screen
  numbers must match the script or claims, fragments flagged, language errors block ready) and engram-context (measure
  the spoken form in real sentences). All four round-2 videos still need a revision before they meet the bar; none is
  approved for publishing.
- 2026-12-19 17:40: owner pass on the Docker app: a spoken review recorded after picking a video lost its video
  (the client sends candidate/revision events only when they change during a live session; the server read the
  revision only from those events and ignored the revision_id every playhead event carries). The director answered
  "I could not tell which video you meant" into a conversation the Review screen never shows, so the owner saw
  "Sent to the director" and then nothing. Fixed server-side (player events carry context; test reproduces the live
  case) and verified live: the same remark then pinned to 0:40 and started revision 2. Briefed the client side (send
  the current context when a session starts) and showing the director's reply in the dock. Also seen: the "not
  hearing anything" warning pushes the mic button below the fold at 1440x900.
- 2026-12-19 17:50: the shared model name qwen4-35b-a3b on the LLM Collective started failing every call (404
  model_not_found naming the muse-glimmer backend: the alias looks misrouted after today's renames), which failed a
  revision. The david-birks/ name works (6/6). Local stack switched with owner settings (Settings > models:
  director/image/task) and new compose passthroughs STUDIO_CREATIVE_{SCRIPT,SCENE,VISION}_MODEL. Needs David: the
  alias on the Collective; the home-k8s deployment may need the same overrides until it's fixed.
- 2026-12-19 18:20: owner pass, export: Review's "Publish…" opened /publish without a revision, so Publish showed
  another video ("Key From Recent Tokens") than the one on screen; an owner could approve the wrong video. Fixed: every
  Review action (Publish, Narrate, Compare, Versions) carries the watched video; e2e added. The export zip is correct
  (MP4 84.4 s = revision, SRT, VTT, details), but the default YouTube description is the internal mental-object note
  (run-on sentences, config identifiers, "You asked for a plain verdict"): briefed publish-description. The revision
  that answered the spoken remark shows the side-by-side gates at 0:40 as asked, but 0:28-0:39.5 is an empty picture
  the final check did not flag and a repeated clause survived: briefed revise-checks (a revision gets the same checks).
- 2026-12-19 23:40: 7fbbb83 is on main (gate E: backend 1467, vitest 266, e2e 394 passed / 19 skipped, databases
  136/136) and deployed locally. Gate D had failed twice on real things, fixed before landing: a director reply linked
  to its recording counted as a second voice note; a capture test closed its socket on a fixed 30 ms and raced a loaded
  host. Spoken reviews sent to all four round-2 videos from Review with a fake mic: each dock showed the video, time,
  scene and the director's reply. Reply text doubled a full stop ("stretch.'."): fixed with a test. Left as is: the
  cleaned transcript can split a sentence ("Only show numbers. The narration says."); the revise step still read it
  right.
- 2026-12-20 00:10: round-2 revisions on 7fbbb83. "One Citation, One Origin" rev2 failed after rendering: the
  before/after check asked the model to echo the owner's quote exactly, and a quote with odd punctuation ("Only show
  numbers. The narration says.") was retyped on every retry. Fixed: the quote comes from the request; an unusable
  comparison now keeps the video with "Not checked" instead of failing it. Retried on a local build with the fix.
  Seen in frames: "Why a Lookup Beats a Calculation" rev3 fills the empty 0:28-0:39 with the token window and the row,
  the repeated clause is gone; it labels an example row "row 4,281,903" (an invented index; illustrative, left).
  "Where The Table Lives" rev2 is fully in frame but the example key reads "the of" (the scene planner invented it) and
  0:23-0:29 barely moves (the new final check flagged it). "Key From Recent Tokens" rev2 shows the tokens from the
  first second; 0:39-0:48 is sparse. Second remarks sent for those two. My own test driver had seeked before the video
  loaded, so the first four remarks were filed at 0:00 (an artifact of the driver: a real seek goes through the app).
- 2026-12-20 05:45: round-2 second pass, frames opened for all four. "One Citation, One Origin" rev2 (the retried
  revision, on the comparison fix): invented row counts and the fragment label are gone; every spoken word matched.
  "Key From Recent Tokens" rev3 shows the tokens being hashed at 0:42; the word check said "colon. That's" were missing,
  but recognising 0:27-0:33 alone hears "...or a colon. That's a local pattern." (the full-length pass drops words).
  "Where The Table Lives" rev3 uses the real key "the city"; 0:38-0:45 still stood still, so a third remark is running.
  "Why a Lookup Beats a Calculation" rev3: the recogniser heard "EN gram" as n-gram twice in "Both the Engram system from
  DeepSeek and the PLE system from Qwen use n-gram lookup"; the two words sound alike by nature, the sentence names
  whose system each is and the picture labels them. Needs David's ear: is it clear to a listener?
- 2026-12-20 06:30: design round 5 (ad99d73, phone fixes) is being built by four workers, started at the home-k8s
  agent's request on David's behalf (the active /goal was not replaced; David sets goals). Done and checked against the
  design PNGs: Library (27), headers/menu/Versions picker (rule 1, 10, 26), Settings index + section pages + save bar
  (24, 25, rules 7, 8). Left as is: the phone Limits page also shows two real fields the design omits, including the
  capture chunk size in raw bytes ("26214400"); a worker saw the e2e teardown's "database in use" once more despite the
  retry (rerun clean, not reproduced; watch in the fresh-clone run).
- 2026-12-20 06:50: round 2 settled, frames opened for all four in the local Docker app: "Why a Lookup Beats a
  Calculation" rev3, "Where The Table Lives" rev4 (key "the city"; 0:38-0:45 now moves; final frame check passes),
  "Key From Recent Tokens" rev3, "One Citation, One Origin" rev2. No name-tag piles, nothing cut off, Engram labelled
  apart from n-gram (DeepSeek Engram vs Qwen's n-gram embedding tables). Open, all minor: the recogniser hears "EN gram"
  as n-gram at times and "off-chip" as "off-ship"; a 0.32 s caption cue in Table Lives; an invented example row index in
  Lookup. None approved or published: that is David's.
- 2026-12-20 10:30: final click-through of the real app at d8f3c93 (desktop 1440x900 and phone 390x844, every route,
  the six Settings sections, an unknown page and an unknown project): no horizontal scroll, no raw error text. Fixed
  from it: Home's ready card had an empty thumbnail; phone Home said "8 candidates"; the unknown page's phone header
  showed the raw path and the body said both "Not built yet." and "That page does not exist."; "Project not found" had
  no header on the phone; with 8 videos the phone Review sheet squeezed the title to "Key ...". Left: the desktop
  breadcrumb of an unknown route still shows the raw path segment (harmless).
- 2026-12-20 12:40: fresh clone of ac9e247 (new git clone, uv sync --frozen, pnpm install --frozen-lockfile, no
  caches): ruff ok, pyright 0 errors, pytest 1470 passed / 30 deselected (58 min), renderer 75 pass / 0 fail, biome
  ok, tsc ok, vitest 308 passed, e2e 429 passed / 4 failed / 24 skipped, databases 137/137. The 4 failures were a
  fresh-clone flake: out/test-media was empty, so each worker's first mock encoded the sample video with ffmpeg inside
  its test (about 28 s) and four conversation tests ran past their 30 s. Fixed: global setup makes every fixture video,
  poster and sound before the tests start. From empty test media again: e2e 433 passed / 24 skipped, first tests 1 s.
  sha-ac9e247 (CI all green) is live on the owner's cluster, rolled out by the home-k8s agent.

## 2026-12-20: where it stands, what's left, what needs David

Done this session, all through gate scripts with the full suites: the round-1 worker results and the white-slab fix
(0c44809, 68d0554); the owner pass as David on the Docker app (voice note, finished video, spoken review, revision,
export) and its fixes (7fbbb83); round-2 videos revised and checked frame by frame (all four ready, see 06:50 above);
design round 5 phone fixes (d8f3c93) and the final click-through fixes (ac9e247).

Needs David:
- Watch the four round-2 videos and listen. Engram and n-gram sound alike, so every Engram mention is now "DeepSeek's
  Engram module" (Lookup rev 4, Key rev 4; Table Lives and One Citation already said so) and the word check of all four
  no longer hears n-gram. Nothing is approved or published.
- Confirm "Discard for good" should delete a recording's raw audio (it does now).
- The Collective's shared model name qwen4-35b-a3b is broken; the local stack and the cluster use david-birks/qwen4-35b-a3b.
- ADRs 0018-0021 are built and tested; acceptance is still proposed.
- Try the phone pages on a real phone (round 5 was checked at 390x844 in Chromium, not on a device), including the mic.
- A new /goal for design work, if wanted: the home-k8s agent asked for one on David's behalf; the active goal was kept.

Left, small and written down above: the desktop breadcrumb of an unknown route shows the raw path; the phone Limits
page shows the capture chunk size in raw bytes; the not-found pages have a lighter lower half; Lookup labels an
example row "row 4,281,903"; a 0.32 s caption cue in Table Lives; the full-length recogniser sometimes drops words
that a short pass hears; the e2e teardown "database in use" was seen once by a worker and not reproduced.
- 2026-12-20 11:16: voice note through Capture on the phone (fake mic, 390x844, real app at ac9e247): saved, transcribed
  word for word, and the director answered in 13 s "Noted ... Nothing is starting from this note." The sent screen had
  said "Research usually takes about 20 minutes." while the director read it: now "If this starts research, it usually
  takes about 20 minutes." With this the owner pass is complete: voice note, finished video, spoken review, revision,
  export.
- 2026-12-20 12:40: Engram vs n-gram, final check of the four round-2 videos. The two words are pronounced alike
  (Engram, n-gram), so wording keeps them apart. Spoken forms in the final scripts: Table Lives and One Citation always
  say "DeepSeek's Engram paper" / "the Engram module from DeepSeek" (word check clean); Key says "while Engram uses"
  bare (word check clean); Lookup l10 starts "Engram reads through ..." bare, and the word check heard n-gram there and
  in l9. Measured (Kokoro af_heart, qwen3-asr, 2 runs each): "DeepSeek's Engram module ..." and "The Engram module
  from DeepSeek ..." heard right 4/4. Spoken reviews on Lookup and Key asked for "DeepSeek's Engram module" at every
  mention; both revisions failed with "the revision scene writer did not return valid code", and Review showed
  nothing: the director had said "I will change ...", and the screen still said "rev 3 · latest". Fixed: Review (desktop
  and phone sheet) says when a newer revision is being made or failed, in plain words, with Try again; the scene
  writer's failure reads "The picture for this change could not be drawn this time; try again."; the scene model's
  own reason is now logged (it was dropped).
- 2026-12-20 15:10: why the two Engram revisions failed, now that the model's reason is logged: "Model token limit
  (12000) exceeded while generating structured output, resulting in incomplete JSON". Every scene call returns the
  whole scene.ts inside JSON and scenes reach about 27 KB; Key's revision hit the limit twice in a row. Scene calls
  now get 20000 tokens (request timeout cap 240 s -> 420 s to cover it). Live on the local stack: Key's revision passed
  the scene step on the first try; Lookup rev 4 is ready (its scene fit, the first failure was the same cut-off):
  both Engram mentions now say "DeepSeek's Engram module" in speech, caption and label, and the word check no longer
  hears n-gram (only "token's"/"tokens" and "a hundred billion"/"100 billion" remain). Frames at 0:20, 0:45, 0:51,
  1:02 opened: labels apart, nothing cut off.
- 2026-12-20 15:20: after Try again the open Review page kept saying the revision could not be finished, although
  it was running. Cause, read in FastAPI 0.168's routing: request-scoped dependency exit code, where our session
  commits, runs after the response is sent, so the page's immediate refetch read the old row. All route session
  dependencies are function-scoped now (the commit happens before the response); a test sends the retry as raw ASGI
  and reads the row in another connection when the response starts ("failed" before, "queued" now). The SSE stream
  keeps its own sessions. The retry button no longer stays "Retrying…" after a retry that failed again.
- 2026-12-20 17:40: fresh clone of the final commit 5b3648d (new git clone, frozen lockfiles, no caches): ruff ok,
  pyright 0 errors, pytest 1471 passed / 30 deselected (55 min), renderer 75 pass / 0 fail, biome ok, tsc ok, vitest
  313 passed, e2e 433 passed / 24 skipped / 0 failed, databases 137/137. CI for 5b3648d green on every job; the
  home-k8s agent rolled sha-5b3648d out (healthz and readyz 200 at 0013). Key rev 4 is ready: all 230 words match
  the script, frames at 0:05, 0:30, 0:52, 1:06 opened.
