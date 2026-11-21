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
  frames (local only, via the owner's trial bench).
