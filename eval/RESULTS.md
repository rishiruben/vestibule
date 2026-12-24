# Eval results

## Phase 0 smoke test — 2026-11-20

**Question:** can a small vision model, served locally by Lemonade on a laptop, turn one camera
frame into a usable structured scene description?

**Setup:**
- Lemonade 2026.47.1 on an Apple M2 with 16 GB RAM, using the `llamacpp:metal` backend
  (`lemonade status` shows the model on the GPU).
- One request per image with the combined scene prompt in [`scripts/vlm_smoke.py`](../scripts/vlm_smoke.py).
- Scored against the 4 CC0 images in [`samples/`](samples/). The expected objects come from each
  image's Wikimedia title ([`labels.json`](samples/labels.json)).
- Thinking is disabled (`enable_thinking: false`). Raw answers are in [`results/smoke.json`](results/smoke.json).

| Model | Size on disk | Load + first call | Seconds per frame (4 images) | Valid JSON in schema | Expected objects named | People count correct |
|---|---|---|---|---|---|---|
| LFM3-VL-2B (Q4) | 1.4 GB | 7.7 s | 3.5 – 7.8 (avg 6.0) | 4/4 | 11/16 | 4/4 |
| Qwen3-VL-4B-Instruct (Q4_K_M) | 3.1 GB | 26.1 s | 5.5 – 17.9 (avg 10.4) | 4/4 | 12/16 | 4/4 |

**What it shows**
- The core idea works on this laptop. Both models return valid JSON in the scene format for every
  image, in roughly 4–18 seconds per frame. That's fine for event-triggered snapshots, but far
  too slow to process every frame of live video. It confirms the motion gate and the
  "latest frame wins" design.
- The misses are fine-grained: "salmon" for trout, "shredded vegetables" for celery and carrots.
  Keys, light bulb, laptop, phone, book and pencils were all found by both models.
- The 2B model is about 1.7× faster for one fewer hit. It's the default candidate for continuous
  indexing, with the 4B model for questions that need more detail.

**Gotcha:** LFM3-VL is a reasoning model. With thinking left on, it spent all 600 output tokens
reasoning and returned an empty answer every time, even though its reasoning described the images
correctly. Passing `chat_template_kwargs: {"enable_thinking": false}` fixed it.

**Limits (this is a smoke test, not an evaluation)**
- Only 4 images, and no people or pets in any of them. "People count correct" only tests that the
  models don't invent people.
- Next: a labelled set with people, pets, rooms and night/IR frames, and the model ladder
  (Qwen3-VL-8B, Qwen2.5-VL-7B, MiniCPM-o, then larger models in the cloud on public images only).

## Phase 1 model ladder — 2026-11-20

**Setup:**
- Scored with [`scripts/eval_scenes.py`](../scripts/eval_scenes.py) against [`labels.json`](labels.json).
- 21 public photos: 17 new from [`images/`](images/) plus the 4 smoke-test samples. They cover single
  people, a family of six, a crowded room, a sleeper, a person only partly in frame, dogs, cats, empty
  rooms and a doorstep parcel.
- 10 synthetic variants of those photos: `dim` (lamp light) and `night` (infrared-like grayscale with
  noise). 31 frames per model in total.
- Lemonade 2026.47.1 on an M2 with 16 GB RAM (Metal). Images downscaled to 768 px, thinking disabled.
- Raw scenes are in [`results/ladder_2026-11-20.json`](results/ladder_2026-11-20.json).

| Model | Disk | People count | Anyone present | Pets | Room | Activity | Objects named | p50 s/frame | p95 s/frame |
|---|---|---|---|---|---|---|---|---|---|
| LFM3-VL-2B | 1.4 GB | 31/31 | 31/31 | 29/29 | 14/20 | 18/19 | 29/35 | **3.6** | **5.9** |
| Qwen3-VL-4B-Instruct | 3.1 GB | 30/31 | 31/31 | 29/29 | 16/20 | 18/19 | 32/35 | 12.9 | 28.7 |
| Qwen3-VL-8B-Instruct | 6.2 GB | 31/31 | 31/31 | 29/29 | **19/20** | 18/19 | **33/35** | 32.0 | 62.9 |

All three models returned a usable scene for 31/31 frames, and the dim and night variants scored as
well as the originals on people and pets.

**What it shows**
- **Presence, people and pets are solved even at 2B** on this set. They're the core signals for
  "who's home" and pets, and the 2B model gets them in about 4 seconds on a laptop.
- **Bigger models buy finer detail, at a steep price in speed.** Room labels went from 14 to 16 to 19
  out of 20, and objects from 29 to 32 to 33 out of 35. Each step up costs roughly 3× the time per frame.
- **Most of the 2B model's room misses are "unknown".** It declines to guess rather than guessing
  wrong, which is acceptable behaviour for a privacy product.
- **Design consequence:** use the 2B model to index continuously (presence, pets, objects), and
  re-ask a bigger model only when needed (detail queries, low-confidence frames). Faster hardware would
  let the 8B-class model do the indexing at 2B-class speed.

**Two bugs found and fixed while running this, both in my parsing and cleanup, not in the models**
1. **Trailing commas:** the 2B model sometimes writes `["reading"],}`. The old parser then fell back to
   the first valid nested fragment and scored the frame as an empty room. That showed up as the
   model "missing" people on 5 frames. The parser now accepts trailing commas, rescues answers cut
   off by the length limit, and never returns a nested fragment.
2. **Placeholder pets:** the 2B model pads its pet list with `{"kind": "other", "activity": "not
   visible"}`. The cleanup step now drops entries like that. These scores are from re-applying the
   cleanup to the saved answers (`--rescore`), with no model re-run.

**Caveats**
- **Small set, labelled by me:** 21 photos, labelled from a contact sheet. Treat these numbers as
  rough; they aren't proof.
- **Fixed after seeing results:** both fixes are generic (no per-image rules), but they were made
  after looking at this set's answers. A held-out set is needed before trusting fine differences.
- **Timings are pessimistic:** the Mac was under heavy memory pressure, with about 7 of 8 GB of swap
  in use by other apps. The 8B model's 63 s worst case was a night frame.
- **Synthetic night frames:** they approximate infrared but aren't real IR footage.
- **Not yet compared:** cloud models larger than 8B (waiting on a free endpoint), and real home
  frames (local only, on a real camera).

## Phase 2 memory + ask — 2026-11-20

**Setup:**
- A scripted day ([`ask_day.json`](ask_day.json)) on 3 cameras (kitchen, living room, porch).
- 154 frames of scene text with seeded model-style noise: objects dropped for a frame (15%),
  locations reworded, activities shortened.
- The text goes through the real change tracker and SQLite memory, then
  [`scripts/eval_ask.py`](../scripts/eval_ask.py) asks 12 questions and requests a daily recap.
- Answers are graded on required and forbidden keywords, with citation tags stripped first.
- Synthetic text only, no images. Raw answers are in [`results/ask_2026-11-20.json`](results/ask_2026-11-20.json).

**Memory:** 154 frames became **21 stored moments and 37 events**, a clean timeline. Examples: one
"keys moved from coffee table to bookshelf" event, and no phantom moves from rewording
("doorstep" ~ "front door step").

| Answerer | Questions right | Recap covers the day | Grounding issues (answers / recap) | s per answer |
|---|---|---|---|---|
| No model (deterministic fallback) | 12/12 | yes | n/a | 0 |
| LFM3-VL-2B | 10/12 | yes | 0 / 1 | 1.0 |
| Qwen3-VL-4B-Instruct | 12/12 | yes | 5 / 9 (mostly uncited sentences) | 2.6 |
| Qwen3-VL-8B-Instruct | 12/12 | yes | 4 / 1 | 6.7 |

**What it shows**
- **Getting the facts right is the code's job, not the model's.** Retrieval is deterministic:
  intent, time window ("this morning", "last night"), room, named subjects plus nearby context.
  So even with no model, all 12 answers contain the right facts. The model's job is turning a list
  of facts into an answer a person would say.
- **The 4B model gives the best answers** (12/12, about 2.6 s). The 2B model is fastest but drops
  details. In one run it answered "when was the package picked up?" with only a citation, and it
  left out "two people" for who was cooking. Answers vary from run to run (temperature 0.2).
- **Recaps from small models get some times wrong.** The 8B model moved the dog's first appearance
  to 8:20 (the keys' time; it was 9:00). The 4B model put the dog's waiting at 11:30 (the
  package's time) and omitted the package arriving. Keyword grading missed both, so I added a
  sentence-level grounding check (`grounding_issues` in [`ask.py`](../vestibule/ask.py)): a time
  must match the facts its own sentence cites. It catches the 8B and 2B slips. Every model answer
  now carries those findings as `warnings`, so the app can show the cited timeline next to the
  narrative or fall back.
- **Exact totals are computed, never generated.** Given the day's totals in its prompt, the 2B
  model re-attributed them ("2 arrivals in the living room at 8:20 am"). The recap now gives the
  model events only, and returns the totals separately in `stats`.

**Bugs in my own harness, found and fixed this round**
- **Citation tags:** they satisfied keyword checks, so "[E28]" counted as the "2" in "two people".
  The 2B model's earlier 12/12 included that false pass.
- **Rules too strict:** "slept"/"ate" weren't accepted for "sleep"/"eat", and "kitchen" was
  forbidden in a correct "nobody in the kitchen" answer.
- **Fallback too short:** the no-model fallback listed only the last 8 events, so it missed a
  delivery from the morning.

**Caveats**
- It's one scripted day, written by me, and the questions were refined while looking at answers.
  Real camera days will be messier (missed people, wrong rooms), and each widget needs its own
  held-out questions.
- There's no real VLM in this loop: Phase 1 covers frame → scene, and this covers scene → memory → answer.
  The end-to-end real-camera test runs on real hardware.

## Phase 3 sharing rules + MCP — 2026-11-22

**What's verified**
- **69 unit and end-to-end tests:**
  - Grant validation; hashed tokens; revoke and expiry.
  - Camera, kind, history and detail filtering.
  - Unshared rooms indistinguishable from rooms with no camera.
  - The local model's prompt containing only in-grant facts.
  - Summary detail never calling a model; every call audited.
  - Real MCP over Streamable HTTP (official client, bearer tokens, 401 at the door, revocation
    mid-session) and over stdio via the real command line.
- **Two agents over real MCP** ([`scripts/agent_transcript.py`](../scripts/agent_transcript.py),
  transcript in [`results/agents_transcript.md`](results/agents_transcript.md)), on the scripted day with
  Qwen3-VL-4B on Lemonade phrasing the full-detail answers:

| Agent | Access | What happened |
|---|---|---|
| Hermes | living room + porch; presence, activities, pets, objects; full; 24 h | Got who's home, keys on the bookshelf, and "a package appeared at 11:30 am … no longer there by 5:47 pm" (model-phrased, cited). Its recap mentions nothing from the kitchen (no breakfast, no pasta, no morning keys). "Is anyone in the kitchen?" got *"No shared camera covers 'kitchen'"*, the same reply as for a room with no camera. |
| Cloud assistant | presence only, aggregate | Got `anyone_home: true, as_of: 8pm`, and `what_can_i_see` shows "whole home", not the room list. `where_is` and `ask_home` were denied, with a reason and an audit entry. |

**Notes**
- **SDK:** MCP Python SDK 1.30.0 (the 1.x line; 2.x needs a newer pydantic and a different HTTP
  client). Bearer tokens use the SDK's token-verifier hook, re-checked on every tool call.
- **Harmless log noise:** the SDK logs an error when a client ends a session while its idle
  background stream is open. All calls had already completed, and the script silences that logger.
- **Not done yet:**
  - TLS for LAN exposure; serving beyond localhost prints a warning.
  - Event subscriptions (push rather than polling).
  - Connecting a real Hermes Agent on another computer, with the config in
    [`docs/AGENTS.md`](../docs/AGENTS.md).

## Phase 4 camera ingest — 2026-11-23

**Real-model end to end** ([`scripts/e2e_bridge.py`](../scripts/e2e_bridge.py), raw output in
[`results/bridge_e2e.json`](results/bridge_e2e.json)):
- **Setup:** two fake snapshot cameras on 127.0.0.1 serve public eval photos on a script. The
  living room goes empty → person reading → empty; the pet cam goes cat → dog. The real bridge polls
  both every 2 s for 90 s, with LFM3-VL-2B on Lemonade (M2) describing frames.

| Camera | Polled | Reused (no model call) | Described | Dropped (newer frame won) | Errors | Model p50 / p95 |
|---|---|---|---|---|---|---|
| living | 45 | 37 | 6 | 2 | 0 | 4.4 s / 4.7 s |
| petcam | 44 | 36 | 4 | 4 | 0 | 3.2 s / 3.2 s |

- **Model calls:** 89 frames needed only 10 model calls.
- **Detection delay:** the person was detected 5 s after the scene changed, and the room confirmed
  empty 5 s after they left; the cat left and the dog arrived within 5 s of the switch.
- **Timeline size:** 17 events in total.

**Phone path in a real browser:**
- **Setup:** the built-in browser opened `/cam?synthetic=1` (a drawn test scene, never the real
  camera), paired via the link, and was checked through page text and DOM only, no screenshots.
- **Result:** frames uploaded and described by the local model, unchanged frames sent only a ping,
  the token was removed from the address bar, and there were no console errors.

**Bugs the real model exposed, all fixed in the tracker** (none were visible with scripted scenes):
1. **Furniture as objects.** The model listed sofas, fridges, chairs and lamps despite the prompt,
   with names changing between calls ("chair" / "dining chair"). That produced ~20 fake
   appeared/gone events per scene. Now a head-noun fixture filter applies: "table lamp" is dropped,
   "TV remote" is kept.
2. **Duplicate entries in one frame.** The same dog was listed twice ("sleeping" and "resting"), so
   the dog flipped between the two every 4 s with no model call involved. Now there's one entry per
   pet kind and per object name in each frame.
3. **Messy locations.** "dining area and" and "floor edge, person's hands" now keep only the first
   clause.

**Tests:** 82 passing, adding bridge (gate, reuse, latest-frame-wins under a slow model, pause,
privacy stop, secret redaction, LAN-only URLs), ingest web app (per-camera tokens, local-only
status/pause) and tracker regressions for all three bugs.

**Not verified yet:**
- **Real hardware:** a real phone camera, the Reolink adapter on real Reolinks (mock-tested only),
  and TLS from a phone. The steps are in `docs/CAMERAS.md`.
- **Long runs:** nothing has run longer than 90 s.

## First live test + boundaries + resident app — 2026-11-23

**Live test on a real camera** (a laptop webcam, local LFM3-VL-2B; the feed was never viewed during development):
- **Volume:** 4 minutes, 33 frames, 31 model calls at a 3.3 s median (4.4 s at worst), 0 errors,
  16 events.
- **Accuracy:** the camera's user confirmed every event was real (a person, a dog, a mug on the coffee
  table, a remote on the sofa). The phone was never detected.
- **Problems this exposed, all fixed:** activity wording ("looking at"), posture flicker
  (standing on/off), objects dropped by the model counted as gone too quickly, and a stopped
  camera still reporting "1 person".

**Boundaries (the second protection)** — [`vestibule/boundaries.py`](../vestibule/boundaries.py):
- **What they are:** house rules that apply to every agent on top of each agent's access.
  - Scopes: *never share* or *never record*.
  - Guarantees, labelled honestly: *guaranteed* (rooms, cameras, quiet hours, whether anyone is
    home) or *best effort* (topics and words, which depend on the description mentioning them).
- **Default profile:** children and valuables never shared; bedroom, bathroom and nursery private.
  Health, quiet hours and "whether anyone is home" are available as suggestions.
- **Two leaks found by tests and fixed:**
  1. A follow-up event ("someone stopped holding") leaked after a baby moment. Sensitivity now
     sticks to facts until they end.
  2. Private rooms were revealed through room lookups and `what_can_i_see`.
- **One over-withholding bug found and fixed:** a later, unrelated arrival inherited
  the children tag.

**Resident app** — [`vestibule/static/app.html`](../vestibule/static/app.html), served only to this
machine:
- **Five screens:**
  - *Home:* rooms live or offline, today's timeline, ask, recap.
  - *Boundaries:* rules with scope and guarantee, add a rule, reset to recommended, and a live
    "what an agent would see" preview of shared versus held back.
  - *Agents:* connect (token and MCP config shown once), revoke, activity log including what was
    held back.
  - *Cameras:* status, pairing links, add, turn on or off.
  - *Modules:* built-in modules plus the store roadmap.
- **How it was checked:** in the built-in browser on a synthetic sample home
  ([`scripts/sample_home.py`](../scripts/sample_home.py)), never real household data. The ask box was
  answered by the local model with a citation; phone width has no horizontal scroll; there were no
  console errors.
- **Tests:** 100 passing.

## Rep coach on real footage — 2026-11-26

**Setup:**
- [`scripts/bench_reps.py`](../scripts/bench_reps.py) plays each clip through the real `/workout`
  page in headless Chrome. That's the same MediaPipe Pose Landmarker (full, 0.10.35) and the same
  [`static/repcore.mjs`](../vestibule/static/repcore.mjs) a live workout uses, at 1× speed.
- Reps were counted by hand from 2 fps contact sheets.
- The clips are public domain or Creative Commons. They're kept out of the repo (P6).

| Clip | Source, license | View | Hand count | Counted | Exercise detected |
|---|---|---|---|---|---|
| Body-weight squat | DVIDS 548443, USMC (public domain) | front | 5 | **5** | squat |
| Barbell back squat | Commons "Squat - exercise demonstration video" (CC BY 3.0) | from behind | 2 | **2** | squat |
| Push-ups, slow, with holds | Commons "Interval Push-ups" (CC BY-SA 4.0) | side, silhouette | 6 | **6** | push-up |
| Dumbbell lunges, alternating | DVIDS 549334, USMC (public domain) | three-quarter front, picks up dumbbells first | 6 | **6** | lunge |

**Results:**
- **4/4 exact,** both with the exercise detected automatically and with it chosen.
- Rep times are within about 1 s of the hand-counted bottoms.
- Pose coverage was 98–100%.
- No form flags on these instructional clips, which matches what's in them.

**Bugs found and fixed:**

The first run on these clips (before the fixes) got 4/4 counts with the exercise chosen, but auto mode was wrong:

| Clip | Counted | Labelled |
|---|---|---|
| Squat (front) | 5 | lunge |
| Squat (from behind) | 2 | lunge |
| Lunge | 7 | squat |

Three fixes:
- **Feet were measured by distance only.** From the front, a normal squat stance looked like a lunge split. Stance is now view-aware: side-on it's horizontal distance, front-on it's one ankle lower in the picture. A foot stepping during the rep also marks a lunge.
- **Detection decided too early.** Squat versus lunge is now decided from the first rep that passes the rep checks, judged at that rep's bottom.
- **The dumbbell pick-up was counted as a lunge.** From the front, bending forward makes the torso look shorter instead of tilted. A squat or lunge rep is now rejected when the torso drops below 62% of its standing length (side-on: when it tilts past 65°).

**Not covered yet:**
- **Curls.** The only public-domain curl clip found (CDC) has two people and camera cuts, so it isn't scored. (Covered in the next section.)
- **Form flags on real bad reps.** These are checked only on synthetic skeletons so far.
- **The resident's own sets** are the next test.

## Curls on real footage, and a leg-curl negative — 2026-11-26

**Setup:** same as above (`scripts/bench_reps.py`, real `/workout` page, headless Chrome, 1×).
- Clips: Western University Health Education Media Library, Schulich School of Medicine and
  Dentistry, CC BY-NC 4.0. Kept out of the repo.
- Hand counts from 4 fps contact sheets, checked against the per-frame elbow angles (`?trace`).

| Clip | View | Hand count | Before | After | Detected |
|---|---|---|---|---|---|
| Side bicep curl 1 | side | 5 (first rep starts on frame 1) | 4 | **4** | curl |
| Side bicep curl 2 | side | 5 (last rep ends on the final frame) | 5 | **5** | curl |
| Bicep curl, front | front, one arm, other hand on hip | 4 | 0 | **4** | curl |
| Hammer curl, front | front, one arm | 5 | 0 | **5** | curl |
| Hammer curl, side | side, partial range (arm never straightens) | 5 (first rep starts mid-curl) | 2 | **4**, all flagged "straighten your arm" | curl |
| Standing leg curl (labelled "hammer curl" in the library) | front, hands on hips | 0 | 3 counted as squats when squat was chosen | **0**, in auto, squat and lunge modes | none |

Counts are "Before" and "After" with curl chosen. Auto mode gives the same counts. A count one
short is accepted only where the clip starts in the middle of the first rep.

**Fixes:**
- **Front-on curls counted nothing.** The counter followed the arm that was easier to see, which was
  the arm resting on the hip. Each arm is now counted separately. Two arms moving together
  (overlapping in time by more than half) count once; alternating arms count once each.
- **Curls that don't straighten weren't counted.** The arm now only has to open past 120° (was
  140°) to finish a rep, and anything short of 150° is flagged.
- **A standing leg curl was counted as squats.** A squat or lunge rep now needs the hips to drop
  by at least 20% of the standing torso length. Bending one knee behind you doesn't move them.

**Regression:** the 4 squat, push-up and lunge clips above are still exact in both modes.
Synthetic tests: 14 (4 new: one arm from the front, alternating vs both arms, partial range, leg curl).

**Still not covered:** form flags on real bad reps (no freely licensed clips found), and the
resident's own sets.

## Two home videos: close-ups and counting any exercise — 2026-11-29

Two phone videos recorded at home, scored against what actually happened in them. Both were checked
frame by frame. The videos aren't in the repo.

### A wide kitchen camera: small items

**Setup:** one 2-minute video of an open kitchen and living room, filmed from across the room like a
fixed camera. Replayed into a throwaway home on the live settings: a frame every 30 s, every 3 s
for 18 s after a change, described by LFM3-VL-2B on Lemonade (M2, 16 GB). The answer key is 5 people
moments (arrive or leave) and 6 item changes: a bowl and a saucepan taken off the island, a small dark
item (a wallet) left on it, a laptop put on a dresser, something put away in a drawer, and a milk
carton moved along the island. Two of the people moments are a 6-second absence, which is ignored on
purpose (leaving takes 3 empty frames in a row), so 3 of 5 is the most the live settings should get.

| Version | Model calls | People moments | Item changes | Made-up items |
|---|---|---|---|---|
| Before | 4 | 1 of 5 | 0 of 6 | 0 |
| Patch-based change check only (2 runs) | 15–17 | 3 of 5 in both | 0 of 6 | 2–3, from the room-wide description |
| Change check + close-ups, 2B (2 runs) | 8–9 + close-ups | 1–3 of 5 | 2 of 6 in both runs: bowl gone, dark item on the island | 0 and 2 |
| Same, with Qwen3-VL-4B for close-ups (1 run) | 5 + close-ups | 2 of 5 | 2 of 6, plus the drawer opening noticed | 0 |

**What changed:**
- **The change check missed a person across the room.** It averaged the whole picture, and someone
  small in a wide view moved that average by 2–3 out of 6. It now also measures how much of the picture
  changed (0.25% or more counts; an empty room stays at 0.00–0.03%).
- **Small items were invisible at 768 px.** When the room empties, each spot that changed since
  before is cut out of the full-resolution frame and described on its own, before and after. The two
  lists are compared in code, and each difference has to hold up to a yes/no question ("is there a
  bowl in this close-up?") on both pictures. Asking the 2B model to compare the two pictures directly
  got the direction wrong (the removed bowl came back as "added").
- **Things put away** need a stronger model. A 2B model said "a drawer is open" next to the person
  in 9 of 11 close-ups; the 4B model said so for the real one and one other. So stops at drawers are
  only checked with `--closeup-model`.

**Limits:**
- The wallet is about 40 × 25 px in the original video. Both models call it a computer mouse
  ("is there a wallet?": no). Names now need a yes/no confidence of 0.8 on two crops, so instead of
  a wrong name the app asks the resident (see below).
- The laptop and the milk weren't caught. The laptop's spot wasn't reached in the close-up budget
  for that frame, and the milk moved while someone was still in the room at the end of the video.
- With one 2B model doing both jobs, close-ups take time from describing frames, which can cost a
  people moment (3 of 5 in both runs without close-ups, 1–3 of 5 with them). Lemonade here keeps one
  model loaded at a time, so a separate close-up model means swapping.
- An earlier version of the list prompt gave "black wallet" as an example, and the model then
  found black wallets. The prompts now give no example names.

### The same kitchen video, live — 2026-11-30

**Setup:** the video's frames posted to a demo home at 1 frame a second in real time (as a camera
would), on the live settings, 2B model only, while recording the app. Same answer key.

Before these fixes, a run described 13–19 of 118 frames at 6–8 s each, caught 3–5 of the 5 people
moments, and once wrote down something false ("cushion no longer seen": the person was standing in
front of it). The fixes:
- **Describing the room comes first.** Close-up checks wait between descriptions (at most 2 s), so a
  run describes 25–27 frames at 4.2–4.7 s.
- **Close-ups start only once the room is empty,** and nothing counts as gone while someone is in the
  room. A look started in an empty room still finishes between descriptions if they come back.
- **Edge spots and 3 × 3-pixel specks are skipped**, and the sharpest change is looked at first. A
  "person" the model also sees in the empty-room picture (a stool) is checked with a yes/no question.
- **Room-wide item guesses stay off the timeline and the room card;** only close-up findings show.
- Lemonade on the test machine was loading the model with a 128k context (11 GB); 16k is plenty and frees about 10 GB.

| Runs (final code) | People moments | Bowl taken away | Wallet | Laptop, drawer, milk | Wrong facts |
|---|---|---|---|---|---|
| 8 | 5 of 5 in 3 runs, 3 of 5 in 5 (the 6 s absence missed) | caught in 8 of 8 | asked in 8 of 8 (best guess remote control or mouse, shown at 0.34–0.68) | missed | 0 |

### The wallet, the laptop and a quieter timeline — 2026-11-30

Feedback on the demo: the wallet question sat in a separate card, the laptop was never noticed, and
the timeline filled with "someone started/stopped standing". **Setup:** the step-by-step replay (each
frame's close-ups finish before the next frame; measures the logic, not the test machine's speed), 2B model,
same answer key. The model answers the same way run to run, so each change was checked with a replay.

Why the laptop was missed (it was moved from the coffee table to the dresser during the second visit):
- **The dresser:** a laptop lying flat on light wood across the room changed the comparison picture by
  13 grey levels at 320 px wide; a change counts at 20. At 640 px (lighter blur) it is 24–25, a clear
  19 × 4 patch. Per-frame cost stayed small: the "did anything change" check runs at half size, the
  stay tracking is image arithmetic instead of a Python loop, and JPEGs are decoded at reduced scale.
- **The coffee table:** the empty spot was found, but only the first name the before-list dropped was
  checked, and the laptop was listed third. Now every missing name (up to 3) is checked and the clearest
  wins. "Was it there before" uses the better of two crops; the bar went from 0.75 to 0.85 after a
  "mouse" the model imagined there scored 0.76.
- **Pairing the two spots:** something that left one spot this recently is added to the guesses at a
  new spot. The model called the laptop on the dresser "a book" (0.41) until asked about a laptop.
  A pairing is recorded as a move only when the item surely left (≥ 0.85) and is likely on both crops
  at the new spot (≥ 0.45). Weaker pairings become a question with that item offered first: in one
  run two unsure "mouse" answers (the wallet and something on the coffee table) paired into "mouse moved
  from sofa to island", which is why weak pairings are never written down.
- **Places:** the furniture question now gets the close-up as well as the marked whole room, plus the
  resident's own description of the view. Couch → coffee table, cabinet → dresser.
- Furniture and fixtures (faucet, plant, lamp) are never guesses; a guess that was there all along on
  the tight crop (a paper towel roll at the edge of the saucepan's spot) is not asked about.

| Replay (final code) | Bowl taken away | Wallet | Laptop moved | Bowl put on the back counter | Saucepan, keys, milk | Wrong facts |
|---|---|---|---|---|---|---|
| kitchen, 2B | recorded | asked (remote control 0.57, mouse 0.26) | asked at the dresser, laptop offered first | asked, white bowl offered first | missed | 0 |

In the app, a question is now a timeline row where it happened ("Unknown item appeared at kitchen
island"), with a zoomed close-up that outlines the spot, the guesses as buttons and a box to type the
answer; the answer replaces the row with the event. With saved pictures off, the close-up is held in
memory only. Activities are limited to ones that say what someone is doing (cooking, reading, eating…):
postures and passing through ("standing", "walking", "waiting") are no longer recorded; this replay's
only activity event is "someone started cooking".

### A home gym: counting any exercise

**Setup:** one 3-minute video with five sets, cut into clips, run through the workout page in headless
Chrome (MediaPipe pose, same code as a live workout). Hand counts from 3 fps contact sheets and
motion traces.

The new counter has no list of exercises. It computes about 20 body-relative signals per frame (joint
angles, hands and feet relative to the torso, hand spread), lets them vote on how long one rep takes,
and counts the clearest signal's cycles within the stretch that repeats. When left and right take turns,
it counts each side. The local vision model names the exercise after the set. Squats, push-ups,
curls and lunges still get their detailed form checks when they're recognised and both counters agree.

| Set | Hand count | Old counter (auto) | New counter |
|---|---|---|---|
| Push-ups, filmed head-on | 10 | 10, called curls, with curl warnings | **10** |
| Pec-deck fly | 9 | 15 | **9** |
| Seated leg extension | 8 | 3 | **8** |
| Dumbbell curls, front | 5 | 5 | **5** |
| Standing cable pull-down | 7 | 1 | **7** |

The 10 public clips from earlier, including the standing leg curl (5 reps, now counted as an exercise
of its own): **10 of 10**. Synthetic tests: 16, including a machine fly with no rule of its own,
walking up before a set, and alternating curls and lunges.

**Robustness:** the numbers above come from one recording of each clip. The pose model gives slightly
different landmarks each run, and headless Chrome samples a different number of frames depending on
load. Across three recordings of the gym clips and the public clips at full and half the frame rate,
plus a stock leg-extension clip (12 reps, slowing from 2.9 to 3.8 s a rep): **31 of 40 exact**. On the
first recordings: 14 of 16 (the stock leg extension counts 11 of 12). The misses are the pec deck (7–8 in
two runs), the leg extension (1 in two runs, where the ankle's confidence drops below 0.5 at the top
of every rep), the cable pull-down (2 in one run) and the slow push-ups with long holds (7 and 4).
The set check accepts a rep length drifting from 0.75× to 1.5× the set's typical one when the signal
repeats very clearly, because people slow down as they tire.

**Naming:** each name the model suggests gets a yes/no confidence, averaged over three wordings. Held
poses are dropped once reps were counted, wordings of one exercise are merged under the plainest
("Goblet squat" and "Squatting down" → "Squat"), and the winner must lead the next name by 0.10 or
the app asks. On the stock clips: "Squat" named; push-ups (push-up 0.96, burpee 0.88) and the leg
extension (seated leg curl 0.98, leg extension 0.94) asked. Before this rule, the same pictures were
named "Plank" and "Seated leg curl".

**Stock footage note:** many stock workout clips are slow motion. A rep slower than 7 s isn't counted,
so those clips need to be sped back up to real time first.

## Redacted pictures — 2026-12-13

`python scripts/eval_redact.py` runs the redactor on the 21 labelled public images, after the same
768 px resize Vestibule uses for saved frames. Detectors: YuNet faces and NanoDet-Plus people from the
OpenCV model zoo, CPU only (Intel i7-6500U, 2 cores).

| | Result |
|---|---|
| Images with people where every person was located, blurred and shared | 7 of 9 |
| Images with people that were held back instead | 2 of 9 (a family of six where one person wasn't located; a child asleep under a blanket) |
| Images without people that were shared | 12 of 12 |
| Images without people where a person box was drawn anyway | 1 of 12 (a dog, so part of the dog is blurred) |
| Median time per picture | 83 ms |

Nothing with a person in it went out unblurred: when the detectors found fewer people than the scene
model counted, the picture was held back. A visual check of the shared pictures found no readable face.
Full rows: [results/redact_2026-12-13.json](results/redact_2026-12-13.json).

## The picture before the question — 2026-12-24

A request to a vision model has a picture and a text. Vestibule always sent the text first. The other way round,
the smallest model turns out to see far better.

**Setup:** Qwen3.5-0.8B (Q4), the smallest model the app offers, in Lemonade 2026.47.1 on a server without a
graphics card (Intel i7-6500U, 2 cores). The 21 labelled public photos and 6 of their night versions, each
described both ways, one after the other. Everything else is the same: prompt, settings and clean-up. Rows are in
[results/order_2026-12-24.json](results/order_2026-12-24.json).

| | Text first | Picture first |
|---|---|---|
| **Saw a person where there is none** | 10 of 16 | **1 of 16** |
| Number of people right | 15 of 27 | **24 of 27** |
| Pets | 23 of 25 | **25 of 25** |
| Objects named | 25 of 32 | 27 of 32 |
| Activity | 16 of 16 | 14 of 16 |
| Room | 16 of 17 | 12 of 17 |
| Median time | **25.6 s** | 29.5 s |

- **An empty living room had "1 person, sitting".** So did sleeping dogs and cats. A memory that says who's home
  can't have that, so every request with a picture now has it first.
- **The room gets worse, and it doesn't matter.** Vestibule takes the room from the camera, not from the model.
- **It takes 4 seconds longer,** partly because it names more things.
- **LFM3-VL-2B still gets the text first.** That's how it counted people right in 31 of 31 frames (above). I
  haven't measured it the other way round, because it isn't on this server.
- One clean-up rule is new, and applied to both columns: a nameless animal that does nothing, beside a dog or a cat,
  is a placeholder.

## A look right now — 2026-12-24

"Is the stove on?" takes a picture now and shows it. The model's reading comes second.
`python scripts/eval_look.py Qwen3.5-0.8B-GGUF` asks the questions in [look.json](look.json) about public photos.

A small model likes to say yes. So Vestibule asks both ways round ("Is it on?", "Is it off?"), or also about
something absurd ("Is there an elephant?"), and wants a clear difference. Without one, it says that it can't tell.

| | Right | Can't tell | Wrong | Median time |
|---|---|---|---|---|
| First version, text first (26 questions) | 7 | 17 | 2 | 11.6 s |
| Picture first, new limits (39 questions, which the limits were set with) | 37 | 2 | 0 | 15.4 s |
| **The same, on 18 new questions** about 5 photos that weren't used for that | **14** | **2** | **2** | 14.1 s |
| Those 18 simply asked once | 14 | 0 | 4 | |

- **The third row is the one to believe.** The questions were written, with their answers, before the model saw them.
- **Both wrong answers are about one dark TV,** which the model says is on. That's why the picture comes first.
- Asked plainly with the text first, it was 48% sure of a dog that isn't in the picture. With the picture first: 0.01%.

Rows: [first version](results/look_2026-12-24_question_first.json), [tuned](results/look_2026-12-24.json),
[new questions](results/look_2026-12-24_unseen.json).

## What a model holds in memory — 2026-12-24

On that server, where models may use 2 GB, describing pictures went from 18 tokens a second to less than 1 after a
while. llama.cpp keeps up to 8 GB of old requests in memory (`--cache-ram`), in case the same one comes again. With
pictures it never does.

| | Memory |
|---|---|
| llama.cpp on its own, 6 pictures, as Lemonade starts it | 551 to 786 MB, 47 MB more with every picture |
| The same with `--cache-ram 0` | 551 to 562 MB, then no more |
| Vestibule describing pictures, before | 636 to 1331 MB in 7 pictures |
| Vestibule now, 18 pictures | 705 MB from the 6th to the 18th |

Vestibule has Lemonade load the model once more, with the options it already has and `--cache-ram 0`. `cache_prompt:
false` in the requests doesn't help.

**Limits of all three:** a small set, labelled by me, one run each, one model on one computer. The night photos are
made from the daytime ones.
