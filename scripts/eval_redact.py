"""Measure the image redactor on the labelled public test images.

For each image: how many people the detector located vs. the labelled count, whether the redactor
would share or hold back the picture, and the time taken. Writes eval/results/redact_<date>.json and
saves the redacted pictures to --out for a visual check.

    python scripts/eval_redact.py [--models DIR] [--out DIR]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vestibule.redact_image import Detector, redact  # noqa: E402
from vestibule.vlm import prepare_image  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args()
    det = Detector(a.models)
    if not det.available:
        print("detector unavailable:", det.error)
        return 2
    labels = json.loads((ROOT / "eval" / "labels.json").read_text())
    rows = []
    for name, lab in labels.items():
        if name.startswith("_"):
            continue
        img = prepare_image((ROOT / "eval" / name).read_bytes(), 768)  # what Vestibule keeps
        lo, hi = lab["people"]
        t = time.perf_counter()
        r = redact(img, det, expected_people=lo)
        ms = round((time.perf_counter() - t) * 1000)
        rows.append({"image": name, "people_labelled": [lo, hi], "people_located": r.people_found,
                     "faces": r.faces_found, "shared": r.ok, "reason": r.reason, "ms": ms})
        if a.out and r.ok:
            a.out.mkdir(parents=True, exist_ok=True)
            (a.out / (Path(name).stem + ".jpg")).write_bytes(r.jpeg)
        print(f"{name:34} people {lo}-{hi} located {r.people_found:2} faces {r.faces_found:2} "
              f"{'shared' if r.ok else 'held back'} {ms} ms {r.reason}")
    with_people = [r for r in rows if r["people_labelled"][0] > 0]
    no_people = [r for r in rows if r["people_labelled"][1] == 0]
    summary = {
        "images": len(rows),
        "with_people": len(with_people),
        "with_people_all_located_and_shared": sum(r["shared"] for r in with_people),
        "with_people_held_back": sum(not r["shared"] for r in with_people),
        "no_people_shared": sum(r["shared"] for r in no_people),
        "no_people_false_person_boxes": sum(r["people_located"] > 0 for r in no_people),
        "median_ms": sorted(r["ms"] for r in rows)[len(rows) // 2],
    }
    out = ROOT / "eval" / "results" / f"redact_{date.today().isoformat()}.json"
    out.write_text(json.dumps({"summary": summary, "rows": rows}, indent=2) + "\n")
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
