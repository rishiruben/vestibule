#!/usr/bin/env python3
"""Download the pose model and runtime the workout page uses, once, into vestibule/static/vendor/.

Pose tracking runs in the browser on the device filming you, so nothing about your workout
leaves it until the set summary is sent to Vestibule on your network. The page loads these files
from Vestibule itself, never from the internet.

  - MediaPipe Tasks Vision (Apache-2.0), the JS + WebAssembly runtime, from the npm registry
  - Pose Landmarker full (Apache-2.0), about 9 MB, from Google's MediaPipe model store

Every file is checked against a pinned hash. Standard library only.
"""
from __future__ import annotations

import base64
import hashlib
import io
import sys
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "vestibule" / "static" / "vendor"
NPM = ("https://registry.npmjs.org/@mediapipe/tasks-vision/-/tasks-vision-0.10.35.tgz",
       "sha512-HOvadwVRE6JC+45nyYhmnywnr5h/J8KZvOeUNVOG9q/0875pZgItznFB9bRTvLc264YSJqiZ1NsIpCStJw/egg==")
NPM_FILES = {"package/vision_bundle.mjs": "vision_bundle.mjs",
             "package/wasm/vision_wasm_internal.js": "wasm/vision_wasm_internal.js",
             "package/wasm/vision_wasm_internal.wasm": "wasm/vision_wasm_internal.wasm",
             "package/wasm/vision_wasm_nosimd_internal.js": "wasm/vision_wasm_nosimd_internal.js",
             "package/wasm/vision_wasm_nosimd_internal.wasm": "wasm/vision_wasm_nosimd_internal.wasm",
             "package/package.json": "mediapipe-package.json"}  # names the Apache-2.0 license
MODEL = ("https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_full/float16/1/pose_landmarker_full.task",
         "pose_landmarker_full.task")
MODEL_SHA256 = "5134a3aad27a58b93da0088d431f366da362b44e3ccfbe3462b3827a839011b1"


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "vestibule-setup"})
    with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310 - fixed, pinned URLs
        return r.read()


def main() -> int:
    VENDOR.mkdir(parents=True, exist_ok=True)
    want = [VENDOR / dst for dst in NPM_FILES.values()] + [VENDOR / MODEL[1]]
    if all(p.exists() for p in want) and "--force" not in sys.argv:
        print("pose model and runtime already downloaded")
        return 0
    print("downloading MediaPipe Tasks Vision 0.10.35 from npm...")
    tgz = get(NPM[0])
    algo, digest = NPM[1].split("-", 1)
    if base64.b64encode(hashlib.new(algo, tgz).digest()).decode() != digest:
        print("the MediaPipe package doesn't match its pinned hash; not using it", file=sys.stderr)
        return 1
    with tarfile.open(fileobj=io.BytesIO(tgz), mode="r:gz") as tar:
        for src, dst in NPM_FILES.items():
            data = tar.extractfile(src).read()
            out = VENDOR / dst
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
    print("downloading the pose model (about 9 MB)...")
    model = get(MODEL[0])
    sha = hashlib.sha256(model).hexdigest()
    if sha != MODEL_SHA256:
        print(f"the pose model doesn't match its pinned hash ({sha[:12]}...); not using it", file=sys.stderr)
        return 1
    (VENDOR / MODEL[1]).write_bytes(model)
    print(f"done: {VENDOR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
