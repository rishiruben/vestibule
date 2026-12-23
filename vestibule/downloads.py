"""The two things Vestibule can fetch from the internet, once, and only when the resident asks.

- pose: what the workout page needs to follow a body and count reps. MediaPipe Tasks Vision
  (Apache-2.0) from the npm registry and Google's Pose Landmarker model (Apache-2.0). Both run in the
  browser of the device filming you, and that browser gets them from Vestibule, never from the internet.
- blur: the two small detectors that find people in a picture before an agent may see it
  (redact_image.py). They run on this computer.

Every file is checked against a pinned hash. The app has a button for each; `vestibule models` and
scripts/fetch_pose.py do the same from a terminal.
"""
from __future__ import annotations

import base64
import hashlib
import io
import tarfile
import threading
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Optional

VENDOR = Path(__file__).parent / "static" / "vendor"
NPM_URL = "https://registry.npmjs.org/@mediapipe/tasks-vision/-/tasks-vision-0.10.35.tgz"
NPM_SHA512 = "HOvadwVRE6JC+45nyYhmnywnr5h/J8KZvOeUNVOG9q/0875pZgItznFB9bRTvLc264YSJqiZ1NsIpCStJw/egg=="
NPM_FILES = {"package/vision_bundle.mjs": "vision_bundle.mjs",
             "package/wasm/vision_wasm_internal.js": "wasm/vision_wasm_internal.js",
             "package/wasm/vision_wasm_internal.wasm": "wasm/vision_wasm_internal.wasm",
             "package/wasm/vision_wasm_nosimd_internal.js": "wasm/vision_wasm_nosimd_internal.js",
             "package/wasm/vision_wasm_nosimd_internal.wasm": "wasm/vision_wasm_nosimd_internal.wasm",
             "package/package.json": "mediapipe-package.json"}  # names the Apache-2.0 license
MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_full/float16/1/"
             "pose_landmarker_full.task")
MODEL_FILE = "pose_landmarker_full.task"
MODEL_SHA256 = "5134a3aad27a58b93da0088d431f366da362b44e3ccfbe3462b3827a839011b1"

Report = Callable[[int], None]


def fetch(url: str, report: Optional[Report] = None, timeout: float = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "vestibule-setup"})
    out = io.BytesIO()
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - fixed, pinned URLs
        while chunk := r.read(1 << 17):
            out.write(chunk)
            if report:
                report(len(chunk))
    return out.getvalue()


def pose_ready() -> bool:
    return all((VENDOR / f).exists() for f in [*NPM_FILES.values(), MODEL_FILE])


def get_pose(report: Optional[Report] = None) -> None:
    tgz = fetch(NPM_URL, report)
    if base64.b64encode(hashlib.sha512(tgz).digest()).decode() != NPM_SHA512:
        raise RuntimeError("the MediaPipe package isn't the one Vestibule expects, so it wasn't used")
    model = fetch(MODEL_URL, report)
    if hashlib.sha256(model).hexdigest() != MODEL_SHA256:
        raise RuntimeError("the pose model isn't the one Vestibule expects, so it wasn't used")
    with tarfile.open(fileobj=io.BytesIO(tgz), mode="r:gz") as tar:
        for src, dst in NPM_FILES.items():
            _write(VENDOR / dst, tar.extractfile(src).read())
    _write(VENDOR / MODEL_FILE, model)       # last: pose_ready() is true only when everything is there


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(path.suffix + ".part")
    part.write_bytes(data)
    part.replace(path)


def blur_ready() -> bool:
    from .redact_image import MODELS, models_dir
    return all((models_dir() / m["file"]).exists() for m in MODELS.values())


def can_blur() -> bool:
    """Whether OpenCV is installed (an optional part of Vestibule)."""
    from importlib.util import find_spec
    return find_spec("cv2") is not None


def get_blur(report: Optional[Report] = None) -> None:
    from .redact_image import download_models
    download_models(fetcher=lambda url: fetch(url, report))


WHAT: Dict[str, Dict[str, Any]] = {
    "pose": {"ready": lambda: pose_ready(), "get": lambda report: get_pose(report), "mb": 30},
    "blur": {"ready": lambda: blur_ready(), "get": lambda report: get_blur(report), "mb": 4},
}


class Downloads:
    """Runs one download at a time per item, in the background, and says how far it is."""

    def __init__(self) -> None:
        self._state: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    def start(self, what: str) -> None:
        if what not in WHAT:
            raise ValueError("no such download")
        with self._lock:
            if self._state.get(what, {}).get("busy") or WHAT[what]["ready"]():
                return
            self._state[what] = {"busy": True, "bytes": 0, "error": ""}
        threading.Thread(target=self._run, args=(what,), daemon=True, name=f"download-{what}").start()

    def _run(self, what: str) -> None:
        st = self._state[what]

        def report(n: int) -> None:
            st["bytes"] += n
        try:
            WHAT[what]["get"](report)
        except RuntimeError as e:
            st["error"] = str(e)
        except Exception as e:  # noqa: BLE001 - no internet, a full disk: say so and let them try again
            st["error"] = f"the download didn't finish ({type(e).__name__}). Is this computer online?"
        finally:
            st["busy"] = False

    def state(self) -> Dict[str, Dict[str, Any]]:
        out = {}
        for k, w in WHAT.items():
            st = self._state.get(k, {})
            out[k] = {"ready": bool(w["ready"]()), "busy": bool(st.get("busy")), "error": st.get("error", ""), "mb": w["mb"],
                      "done_mb": round(st.get("bytes", 0) / 1e6, 1)}
        out["blur"]["possible"] = can_blur()
        return out
