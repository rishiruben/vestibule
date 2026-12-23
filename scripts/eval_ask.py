#!/usr/bin/env python3
"""Replay the scripted day in eval/ask_day.json through the real tracker + memory, then score
ask-your-memory answers and the daily recap for each text model (plus the no-model fallback).

The day is synthetic text (no images), so nothing private is involved.

  .venv/bin/python scripts/eval_ask.py LFM3-VL-2B-GGUF Qwen3-VL-4B-Instruct-GGUF
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vestibule.ask import ask, recap  # noqa: E402
from vestibule.ingest import Pipeline  # noqa: E402
from vestibule.llm import LLMConfig  # noqa: E402
from vestibule.memory import Memory  # noqa: E402
from vestibule.scene import normalize  # noqa: E402

REWORD_LOC = {"kitchen counter": ["on the kitchen counter", "counter", "the counter by the sink"],
              "coffee table": ["on the coffee table", "coffee table in front of the sofa"],
              "bookshelf": ["on the bookshelf", "bookshelf shelf"],
              "doorstep": ["on the doorstep", "at the front door step"],
              "sofa": ["on the sofa", "couch cushion sofa"]}


def noisy(scene: dict, rng: random.Random) -> dict:
    objects = []
    for name, loc in scene.get("objects", []):
        if rng.random() < 0.15:
            continue  # the model missed it this frame
        objects.append({"name": name, "location": rng.choice([loc] + REWORD_LOC.get(loc, []))})
    acts = [a if rng.random() < 0.7 else a.split()[0] for a in scene.get("activities", [])]
    return {"summary": "", "people": {"count": scene.get("people", 0), "activities": acts},
            "pets": [{"kind": k, "activity": a} for k, a in scene.get("pets", [])],
            "objects": objects, "food": [{"name": f} for f in scene.get("food", [])]}


def build_memory(day: dict) -> tuple[Memory, datetime, ZoneInfo, dict]:
    tz = ZoneInfo(day["tz"])
    mem = Memory()
    for c in day["cameras"]:
        mem.add_camera(c["id"], c["name"], c["room"])
    pipe = Pipeline(mem)
    rng = random.Random(7)
    frames = 0
    last: dict = {}
    for seg in day["segments"]:
        last[seg["camera"]] = seg["scene"]
        t0 = datetime.fromisoformat(f"{day['date']}T{seg['at']}").replace(tzinfo=tz)
        for i in range(seg["frames"]):
            pipe.process_scene(seg["camera"], normalize(noisy(seg["scene"], rng)), t0 + timedelta(seconds=10 * i))
            frames += 1
    now = datetime.fromisoformat(f"{day['date']}T{day['now']}").replace(tzinfo=tz)
    for i in range(6):                      # nothing changed since, and the cameras are still on
        for cam, scene in last.items():
            pipe.process_scene(cam, normalize(noisy(scene, rng)), now - timedelta(seconds=10 * (6 - i)))
            frames += 1
    n_obs = mem.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
    n_ev = mem.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    return mem, now, tz, {"frames": frames, "observations": n_obs, "events": n_ev}


def grade(text: str, expect, forbid) -> bool:
    # Grade the words, not the citation tags: "[E28]" must not satisfy "2".
    t = re.sub(r"\[[A-Z]\d+(?:\s*,\s*[A-Z]\d+)*\]", " ", text, flags=re.I).lower()
    def has(k: str) -> bool:  # "re:" keywords are regexes, e.g. a whole-word "ate"
        return bool(re.search(k[3:], t)) if k.startswith("re:") else k.lower() in t
    return all(any(has(k) for k in g) for g in expect) and not any(has(f) for f in forbid)


async def run(model: str | None, day: dict) -> dict:
    mem, now, tz, info = build_memory(day)
    cfg = LLMConfig(model=model or "", base_url="http://127.0.0.1:13305/v1" if model else "http://127.0.0.1:9/v1",
                    timeout=180)
    label = model or "fallback (no model)"
    if model:  # load the model before timing anything
        await ask("Is anyone home right now?", mem, llm=cfg, now=now, tz=tz)
    rows, ok = [], 0
    for item in day["questions"]:
        a = await ask(item["q"], mem, llm=cfg, now=now, tz=tz)
        good = grade(a.text, item["expect"], item["forbid"])
        ok += good
        rows.append({"q": item["q"], "ok": good, **a.to_dict()})
        print(f"  {'PASS' if good else 'FAIL'} [{a.source:8} {a.seconds:4.1f}s] {item['q']}\n        -> {a.text[:220]}")
    r = await recap(mem, llm=cfg, now=now, tz=tz)
    recap_ok = grade(r.text, day["recap_expect"], [])
    print(f"  RECAP {'PASS' if recap_ok else 'FAIL'} [{r.source} {r.seconds:.1f}s]: {r.text[:400]}")
    secs = [x["seconds"] for x in rows if x["source"] == "model"]
    return {"model": label, "memory": info, "score": f"{ok}/{len(rows)}", "recap_ok": recap_ok,
            "model_answers": sum(1 for x in rows if x["source"] == "model"),
            "avg_s": round(sum(secs) / len(secs), 1) if secs else None,
            "recap": r.to_dict(), "rows": rows}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="*")
    ap.add_argument("--tag", default="2026-11-20")
    args = ap.parse_args()
    day = json.loads((ROOT / "eval" / "ask_day.json").read_text())
    results = []
    for m in [None] + args.models:
        print(f"\n== {m or 'fallback (no model)'}")
        results.append(asyncio.run(run(m, day)))
    print(f"\nMemory: {results[0]['memory']}")
    print("| Answerer | Questions correct | Recap grounded | Avg s/answer |\n|---|---|---|---|")
    for r in results:
        print(f"| {r['model']} | {r['score']} | {'yes' if r['recap_ok'] else 'no'} | {r['avg_s'] or '-'} |")
    (ROOT / "eval" / "results" / f"ask_{args.tag}.json").write_text(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
