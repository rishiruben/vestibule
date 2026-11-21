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
