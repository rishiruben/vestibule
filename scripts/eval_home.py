#!/usr/bin/env python3
"""Score local vision models on this home's own checked frames (the private home test set).

Each checked frame is one the resident looked at in the app and marked "Right", fixed ("it was the
dog") or "Nothing there". This script re-runs a model on those frames and reports how often it
agrees with the resident.

Privacy: the frames are decrypted in memory and sent only to a local model (the HOME provenance
check refuses any non-local address). Nothing is written to this repo. Only totals are printed;
per-frame results go to ~/.vestibule/eval/ (mode 600) for the resident's own use.

  .venv/bin/python scripts/eval_home.py                                  # the live model, with and without household context
  .venv/bin/python scripts/eval_home.py --model LFM3-VL-2B-GGUF --model Qwen3-VL-4B-Instruct-GGUF
  .venv/bin/python scripts/eval_home.py --night-only
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vestibule.evaluate import is_night, score_check  # noqa: E402
from vestibule.frames import FrameStore  # noqa: E402
from vestibule.household import Household  # noqa: E402
from vestibule.memory import Memory  # noqa: E402
from vestibule.names import default_db, env, home_dir  # noqa: E402
from vestibule.privacy import Provenance  # noqa: E402
from vestibule.vlm import SCENE_PROMPT, VLMConfig, describe  # noqa: E402

DEFAULT_MODEL = "LFM3-VL-2B-GGUF"


def rate(rows, key="ok"):
    vals = [r[key] for r in rows]
    return f"{sum(vals)}/{len(vals)} ({round(100 * sum(vals) / len(vals))}%)" if vals else "–"


async def run(args) -> int:
    mem = Memory(args.db)
    frames = FrameStore(mem)
    household = Household(mem)
    checks = frames.labels()
    if args.camera:
        checks = [c for c in checks if c["camera_id"] in args.camera]
    if not checks:
        print("No checked frames yet. In the app: Settings, Your household, \"Was it right?\". Under Settings,\n"
              "Pictures and history, keep the ones you've checked, so they're still here later.")
        return 1
    images, night = {}, {}
    for c in checks:
        oid = c["observation_id"]
        if oid not in images:
            img = frames.load(oid)
            if img is None:
                continue
            images[oid], night[oid] = img, is_night(img)
    checks = [c for c in checks if c["observation_id"] in images]
    if args.night_only:
        checks = [c for c in checks if night[c["observation_id"]]]
    n_frames = len({c["observation_id"] for c in checks})
    print(f"{len(checks)} checks on {n_frames} frames "
          f"({sum(night[o] for o in {c['observation_id'] for c in checks})} night-vision)\n")

    # Baseline: what was logged at the time (no model call).
    logged = [{"ok": c["said"] == c["truth"], "cat": c["category"], "night": night[c["observation_id"]]} for c in checks]
    results = {"logged at the time": logged}

    base = os.environ.get("VLM_BASE_URL") or VLMConfig().base_url
    for model in args.model or [DEFAULT_MODEL]:
        cfg = VLMConfig(base_url=base, model=model, max_side=args.max_side)
        for ctx in (["with", "without"] if args.context == "both" else [args.context]):
            name = f"{model} · {ctx} household context"
            rows, secs = [], []
            scenes = {}
            for oid in sorted({c["observation_id"] for c in checks}):
                cam = next(c["camera_id"] for c in checks if c["observation_id"] == oid)
                prompt = SCENE_PROMPT + (household.prompt_context(cam) if ctx == "with" else "")
                t = time.monotonic()
                res = await describe(images[oid], provenance=Provenance.HOME, config=cfg, prompt=prompt)
                secs.append(time.monotonic() - t)
                scenes[oid] = (cam, res.scene if res.ok else None)
            for c in checks:
                cam, scene = scenes[c["observation_id"]]
                fixed = household.apply(cam, scene) if (scene is not None and ctx == "with") else scene
                rows.append({"oid": c["observation_id"], "cat": c["category"], "night": night[c["observation_id"]],
                             "ok": score_check(scene, c["category"], c["said"], c["truth"]),
                             "ok_rules": score_check(fixed, c["category"], c["said"], c["truth"])})
            secs.sort()
            results[name] = rows
            results[name + " · p50 s"] = secs[len(secs) // 2] if secs else None

    print(f"{'':52} {'all':>14} {'pets':>14} {'objects':>14} {'night':>14}")
    for name, rows in results.items():
        if name.endswith("p50 s"):
            continue
        cols = [rows, [r for r in rows if r["cat"] == "pet"], [r for r in rows if r["cat"] == "object"],
                [r for r in rows if r["night"]]]
        print(f"{name[:52]:52} " + " ".join(f"{rate(c):>14}" for c in cols))
        if rows and "ok_rules" in rows[0]:
            print(f"{'  + your fixes and pet rules':52} " + " ".join(f"{rate(c, 'ok_rules'):>14}" for c in cols)
                  + f"   p50 {results[name + ' · p50 s']:.1f}s")
    print("\n\"+ your fixes\" includes rules learned from these same frames, so it flatters; the model line\n"
          "is the fair comparison between models and prompts.")

    out = home_dir() / "eval"
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    f = out / f"home-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}.json"
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(results, fh, indent=1)
    print(f"\nPer-frame results: {f}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default=env("DB") or default_db())
    ap.add_argument("--model", action="append", help="local model name (repeat to compare)")
    ap.add_argument("--context", choices=["with", "without", "both"], default="both")
    ap.add_argument("--max-side", type=int, default=768)
    ap.add_argument("--camera", action="append", help="only this camera id (repeatable)")
    ap.add_argument("--night-only", action="store_true")
    return asyncio.run(run(ap.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
