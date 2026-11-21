#!/usr/bin/env python3
"""Phase 0 smoke test: does a local Lemonade VLM turn a frame into a usable scene description?

For each model and each labelled CC0 sample in eval/samples/, sends ONE scene-understanding
request to a local OpenAI-compatible endpoint and records latency, whether the answer is
valid JSON in the scene schema, and how many expected objects it mentions.

Standard library only. The endpoint must be loopback/LAN: frames never leave the machine.

  python3 scripts/vlm_smoke.py LFM3-VL-2B-GGUF Qwen3-VL-4B-Instruct-GGUF
  python3 scripts/vlm_smoke.py --base-url http://127.0.0.1:13305/v1 --out eval/results/smoke.json MODEL
"""
from __future__ import annotations

import argparse
import base64
import ipaddress
import json
import re
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "eval" / "samples"

SCENE_PROMPT = (
    "You are the vision core of a private, on-device home camera system. Describe this camera "
    "frame as structured data. Only report what is actually visible; never guess. "
    "Respond with ONLY strict JSON, no markdown, matching this schema: "
    '{"summary": "<one sentence>", '
    '"people": {"count": <int>, "activities": ["<short phrase per person>"]}, '
    '"pets": [{"kind": "dog|cat|other", "activity": "<phrase>", "location": "<phrase>"}], '
    '"objects": [{"name": "<portable object or food item>", "location": "<surface/place>"}], '
    '"food": [{"name": "<dish or food item>", "kcal": <int or null>}], '
    '"room": "<kitchen|living room|bedroom|office|porch|other|unknown>"}'
)


def is_local_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower().strip("[]")
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


def parse_json(text: str):
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                return None
    return None


def schema_ok(obj) -> bool:
    return (isinstance(obj, dict) and isinstance(obj.get("summary"), str)
            and isinstance(obj.get("people"), dict) and isinstance(obj.get("objects"), list))


def recall(obj, raw: str, expect) -> tuple[int, int]:
    hay = (json.dumps(obj) if obj is not None else raw).lower()
    hit = sum(1 for group in expect if any(k in hay for k in group))
    return hit, len(expect)


def call(base_url: str, model: str, img: Path, timeout: float) -> dict:
    b64 = base64.b64encode(img.read_bytes()).decode()
    body = {
        "model": model,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": SCENE_PROMPT},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
        ]}],
        "temperature": 0.1,
        "max_tokens": 600,
        # Reasoning VLMs (e.g. LFM3-VL) otherwise spend the whole budget thinking and return no
        # answer. llama.cpp passes this to the chat template; models without thinking ignore it.
        "chat_template_kwargs": {"enable_thinking": False},
    }
    req = urllib.request.Request(f"{base_url}/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read())
    dt = time.monotonic() - t0
    return {"seconds": round(dt, 2), "text": data["choices"][0]["message"].get("content") or "",
            "usage": data.get("usage", {})}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="+")
    ap.add_argument("--base-url", default="http://127.0.0.1:13305/v1")
    ap.add_argument("--timeout", type=float, default=300)
    ap.add_argument("--out", default=str(ROOT / "eval" / "results" / "smoke.json"))
    args = ap.parse_args()
    base = args.base_url.rstrip("/")
    if not is_local_url(base):
        print("Refusing: the VLM endpoint must be loopback/LAN (frames never leave the house).")
        return 2
    labels = json.loads((SAMPLES / "labels.json").read_text())
    results = []
    for model in args.models:
        # Warm-up: the first request loads the model; time it separately so it doesn't skew latency.
        first = next(n for n in labels if not n.startswith("_"))
        try:
            w = call(base, model, SAMPLES / first, args.timeout)
            print(f"{model:28} load+first call {w['seconds']:.1f}s")
            results.append({"model": model, "warmup_seconds": w["seconds"]})
        except Exception as exc:  # noqa: BLE001
            print(f"{model:28} warm-up ERROR {exc}")
        for name, lab in labels.items():
            if name.startswith("_"):
                continue
            try:
                r = call(base, model, SAMPLES / name, args.timeout)
            except Exception as exc:  # noqa: BLE001
                results.append({"model": model, "image": name, "error": str(exc)})
                print(f"{model:28} {name:16} ERROR {exc}")
                continue
            obj = parse_json(r["text"])
            hit, tot = recall(obj, r["text"], lab["expect"])
            people = (obj or {}).get("people", {}).get("count") if isinstance((obj or {}).get("people"), dict) else None
            row = {"model": model, "image": name, "seconds": r["seconds"],
                   "valid_json": obj is not None, "schema_ok": schema_ok(obj),
                   "recall": f"{hit}/{tot}", "people_ok": people == lab["people"],
                   "usage": r["usage"], "answer": obj if obj is not None else r["text"]}
            results.append(row)
            print(f"{model:28} {name:16} {r['seconds']:6.1f}s json={row['valid_json']!s:5} "
                  f"schema={row['schema_ok']!s:5} recall={hit}/{tot} people_ok={row['people_ok']}")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=2))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
