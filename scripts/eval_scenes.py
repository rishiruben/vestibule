#!/usr/bin/env python3
"""Model ladder: score one or more vision models on the labelled public eval set (eval/labels.json).

Every image is public (CC0 / public domain / CC BY), so frames are sent with PUBLIC provenance
and may go to a cloud host of an open-weights model as well as to local Lemonade. Home footage
is never part of this set.

  .venv/bin/python scripts/eval_scenes.py LFM3-VL-2B-GGUF Qwen3-VL-4B-Instruct-GGUF
  VLM_BASE_URL=https://<cloud>/v1 VLM_API_KEY=... .venv/bin/python scripts/eval_scenes.py <model>
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vestibule.evaluate import degrade, score, summarize  # noqa: E402
from vestibule.privacy import Provenance  # noqa: E402
from vestibule.vlm import VLMConfig, describe  # noqa: E402

EVAL = ROOT / "eval"


def frames(labels: dict, variants: bool):
    for rel, lab in labels.items():
        if rel.startswith("_"):
            continue
        data = (EVAL / rel).read_bytes()
        yield rel, "original", data, lab
        if variants:
            for v in lab.get("variants", []):
                yield rel, v, degrade(data, v), lab


async def run_model(model: str, base_url: str, api_key: str, labels: dict, variants: bool) -> dict:
    cfg = VLMConfig(base_url=base_url, model=model, api_key=api_key)
    first = next(iter(frames(labels, False)))
    t0 = time.monotonic()
    await describe(first[2], provenance=Provenance.PUBLIC, config=cfg)  # load the model
    warmup = round(time.monotonic() - t0, 1)
    print(f"\n{model}  (load + first call {warmup}s)")
    rows = []
    for rel, variant, data, lab in frames(labels, variants):
        res = await describe(data, provenance=Provenance.PUBLIC, config=cfg)
        row = {"image": rel, "variant": variant, "seconds": res.seconds, "error": res.error or None,
               **score(res.scene, lab),
               "scene": res.scene.model_dump() if res.scene else None,
               "raw": None if res.ok else res.raw_text[:500]}
        rows.append(row)
        flags = " ".join(f"{k[:-3]}={'Y' if row[k] else 'N'}" for k in
                         ("people_ok", "pets_ok", "room_ok", "activity_ok") if row.get(k) is not None)
        objs = f" obj={row['objects_hit']}/{row['objects_total']}" if "objects_total" in row else ""
        print(f"  {rel:30} {variant:8} {res.seconds:5.1f}s n={row.get('people_count', '-')} {flags}{objs}"
              + (f"  ERROR {res.error}" if res.error else ""))
    by_variant = {v: summarize([r for r in rows if r["variant"] == v])
                  for v in sorted({r["variant"] for r in rows})}
    return {"model": model, "base_url": base_url, "warmup_s": warmup,
            "summary": summarize(rows), "by_variant": by_variant, "rows": rows}


def write_markdown(results: list, path: Path) -> None:
    cols = ["frames", "json_ok", "people_ok", "presence_ok", "pets_ok", "room_ok", "activity_ok",
            "objects", "p50_s", "p95_s"]
    lines = ["| Model | Load s | " + " | ".join(cols) + " |", "|" + "---|" * (len(cols) + 2)]
    for r in results:
        s = r["summary"]
        lines.append(f"| {r['model']} | {r['warmup_s']} | " + " | ".join(str(s[c]) for c in cols) + " |")
    lines += ["", "By condition (people_ok / pets_ok / objects):", ""]
    for r in results:
        parts = [f"{v}: {s['people_ok']} / {s['pets_ok']} / {s['objects']}" for v, s in r["by_variant"].items()]
        lines.append(f"- {r['model']}: " + "; ".join(parts))
    path.write_text("\n".join(lines) + "\n")


def rescore(path: Path) -> int:
    """Re-apply the current normalizer and scorer to saved answers, without calling any model."""
    from vestibule.scene import normalize
    labels = json.loads((EVAL / "labels.json").read_text())
    results = json.loads(path.read_text())
    for r in results:
        for row in r["rows"]:
            if row.get("scene") is None:
                continue
            scene = normalize(row["scene"])
            keep = {k: row[k] for k in ("image", "variant", "seconds", "error", "raw")}
            row.clear()
            row.update(keep, **score(scene, labels[keep["image"]]), scene=scene.model_dump())
        r["summary"] = summarize(r["rows"])
        r["by_variant"] = {v: summarize([x for x in r["rows"] if x["variant"] == v])
                           for v in sorted({x["variant"] for x in r["rows"]})}
    path.write_text(json.dumps(results, indent=2))
    write_markdown(results, path.with_suffix(".md"))
    print(path.with_suffix(".md").read_text())
    return 0


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--rescore":
        return rescore(Path(sys.argv[2]))
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="+")
    ap.add_argument("--base-url", default=os.environ.get("VLM_BASE_URL", "http://127.0.0.1:13305/v1"))
    ap.add_argument("--api-key", default=os.environ.get("VLM_API_KEY", "local"))
    ap.add_argument("--no-variants", action="store_true")
    ap.add_argument("--tag", default=date.today().isoformat())
    args = ap.parse_args()
    labels = json.loads((EVAL / "labels.json").read_text())
    results = [asyncio.run(run_model(m, args.base_url, args.api_key, labels, not args.no_variants))
               for m in args.models]
    out = EVAL / "results"
    out.mkdir(exist_ok=True)
    (out / f"ladder_{args.tag}.json").write_text(json.dumps(results, indent=2))
    write_markdown(results, out / f"ladder_{args.tag}.md")
    print("\n" + (out / f"ladder_{args.tag}.md").read_text())
    return 0


if __name__ == "__main__":
    sys.exit(main())
