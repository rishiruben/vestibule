#!/usr/bin/env python3
"""How far can the model's reading of a picture be trusted? Asks the questions in eval/look.json about the public
pictures in eval/images, the way a look does (vestibule/look.py), and next to that the plain way: the question once,
and whatever is likelier.

  .venv/bin/python scripts/eval_look.py LFM3-VL-2B-GGUF [--unseen] [--tag 2026-12-24]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vestibule.look import read, understand  # noqa: E402
from vestibule.privacy import Provenance  # noqa: E402
from vestibule.vlm import VLMConfig, prepare_image, yes_prob  # noqa: E402


async def run(model: str, which: str) -> dict:
    cfg, rows = VLMConfig.from_env(), []
    cfg.model = model
    for name, question, right in json.loads((ROOT / "eval/look.json").read_text())[which]:
        jpeg, w = (ROOT / "eval/images" / name).read_bytes(), understand(question)
        t = time.monotonic()
        r = await read(w, jpeg, cfg)
        s = time.monotonic() - t
        once = await yes_prob([prepare_image(jpeg, cfg.max_side)], w.question, provenance=Provenance.HOME, config=cfg) if w.yes else None
        plain = "" if once is None else "yes" if once >= .5 else "no"
        ok = right in r["text"].lower() if r["says"] == "words" else r["says"] == right or {r["says"], right} == {"no", "missing"}
        rows.append({"picture": name, "question": question, "right": right, "says": r["says"], "text": r["text"], "p": r.get("p"), "ok": ok, "seconds": round(s, 1),
                     "plain": plain, "plain_ok": None if not w.yes else plain == ("no" if right == "missing" else right)})
        print(f"{'ok ' if ok else '?  ' if r['says'] == 'unsure' else 'BAD'} {question:42} {name:24} right: {right:8} look: {r['says']:8} {r['text'][:40]:40} plain: {plain:4} {s:5.1f} s", flush=True)
    yn = [r for r in rows if r["plain_ok"] is not None]
    unsure = sum(r["says"] == "unsure" for r in rows)
    out = {"model": model, "questions": len(rows), "right": sum(r["ok"] for r in rows), "cant_tell": unsure, "wrong": sum(not r["ok"] and r["says"] != "unsure" for r in rows),
           "plain_right": sum(r["plain_ok"] for r in yn), "plain_wrong": sum(not r["plain_ok"] for r in yn), "plain_questions": len(yn), "p50_s": sorted(r["seconds"] for r in rows)[len(rows) // 2], "rows": rows}
    print({k: v for k, v in out.items() if k != "rows"})
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("models", nargs="+")
    ap.add_argument("--unseen", action="store_true", help="the questions that the limits weren't set with")
    ap.add_argument("--tag", default=date.today().isoformat())
    a = ap.parse_args()
    out = [asyncio.run(run(m, "unseen" if a.unseen else "questions")) for m in a.models]
    (ROOT / f"eval/results/look_{a.tag}.json").write_text(json.dumps(out, indent=1) + "\n")
