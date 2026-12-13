"""Redacted images: a picture an agent may see, with people blurred out on this computer first.

Off unless the resident turns it on for an agent (and only for that agent's cameras). The picture
is the frame Vestibule already kept for the latest change on that camera, so nothing new is
captured for an agent.

What gets blurred:
- every person a local detector finds (NanoDet, COCO "person"), padded generously
- every face a local face detector finds (YuNet), so a half-hidden face is still covered
- the camera's privacy masks: rectangles the resident drew that are always blurred

It fails closed. No picture leaves when:
- the detectors aren't installed or fail to load
- the local scene model counted more people than the detector found boxes for (someone may be
  unblurred), or the frame is too dark to trust either
- any house rule touched that moment, or the camera/room/time is under a house rule
- the frame is older than the agent's history window

Both detector models come from OpenCV's model zoo: YuNet (MIT) and NanoDet-Plus (Apache-2.0).
They run on the CPU in about 50 ms each at 416 px.
"""
from __future__ import annotations

import hashlib
import io
import json
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageFilter, ImageStat

Box = Tuple[int, int, int, int]  # x1, y1, x2, y2 in pixels

MODELS: Dict[str, Dict[str, str]] = {
    "face": {
        "file": "face_detection_yunet_2023mar.onnx",
        "url": "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
        "sha256": "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
        "license": "MIT",
    },
    "person": {
        "file": "object_detection_nanodet_2022nov.onnx",
        "url": "https://github.com/opencv/opencv_zoo/raw/main/models/object_detection_nanodet/object_detection_nanodet_2022nov.onnx",
        "sha256": "4b82da9944b88577175ee23a459dce2e26e6e4be573def65b1055dc2d9720186",
        "license": "Apache-2.0",
    },
}
OUT_MAX_SIDE = 640
MIN_BRIGHTNESS = 18.0  # mean luma below this: too dark to trust a detector, hold the picture back


def models_dir() -> Path:
    return Path.home() / ".vestibule" / "models"


def download_models(directory: Optional[Path] = None) -> List[Path]:
    """Fetch both detector models (about 4 MB) and check their hashes."""
    d = directory or models_dir()
    d.mkdir(parents=True, exist_ok=True)
    out = []
    for m in MODELS.values():
        p = d / m["file"]
        if not p.exists() or _sha256(p) != m["sha256"]:
            with urllib.request.urlopen(m["url"], timeout=60) as r:  # noqa: S310 - fixed https URL
                data = r.read()
            if hashlib.sha256(data).hexdigest() != m["sha256"]:
                raise RuntimeError(f"{m['file']}: checksum mismatch, not saved")
            p.write_bytes(data)
        out.append(p)
    return out


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------- detection

class Detector:
    """People and faces, found locally. `available` is False when OpenCV or a model is missing."""

    def __init__(self, directory: Optional[Path] = None, *, person_threshold: float = 0.3,
                 face_threshold: float = 0.6):
        self.directory = directory or models_dir()
        self.person_threshold = person_threshold
        self.face_threshold = face_threshold
        self.error = ""
        self._cv2: Any = None
        self._np: Any = None
        self._net: Any = None
        self._face: Any = None
        try:
            import cv2  # type: ignore
            import numpy as np  # type: ignore
        except ImportError:
            self.error = "OpenCV isn't installed (pip install 'vestibule[redact]')"
            return
        face, person = (self.directory / MODELS[k]["file"] for k in ("face", "person"))
        missing = [p.name for p in (face, person) if not p.exists()]
        if missing:
            self.error = f"detector models missing: {', '.join(missing)} (run: vestibule models)"
            return
        try:
            self._net = cv2.dnn.readNet(str(person))
            self._face = cv2.FaceDetectorYN.create(str(face), "", (320, 320), face_threshold, 0.3, 5000)
        except Exception as e:  # noqa: BLE001
            self.error = f"detector failed to load: {e}"
            self._net = None
            return
        self._cv2, self._np = cv2, np
        self._anchors = self._make_anchors()

    @property
    def available(self) -> bool:
        return self._net is not None

    # NanoDet-Plus 416 post-processing, after opencv_zoo/models/object_detection_nanodet (Apache-2.0)
    _STRIDES = (8, 16, 32)  # the 2022nov export has three output levels (52, 26 and 13 cells)
    _SIZE = 416
    _REG_MAX = 7

    def _make_anchors(self):
        np = self._np
        out = []
        for s in self._STRIDES:
            n = self._SIZE // s
            xv, yv = np.meshgrid(np.arange(n) * s, np.arange(n) * s)
            out.append(np.column_stack((xv.flatten() + 0.5 * (s - 1), yv.flatten() + 0.5 * (s - 1))))
        return out

    def people(self, im: Image.Image) -> List[Tuple[Box, float]]:
        cv2, np = self._cv2, self._np
        w, h = im.size
        scale = self._SIZE / max(w, h)
        nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
        canvas = np.zeros((self._SIZE, self._SIZE, 3), dtype=np.float32)
        bgr = np.asarray(im.convert("RGB").resize((nw, nh)), dtype=np.float32)[:, :, ::-1]
        canvas[:nh, :nw] = bgr
        mean = np.array([103.53, 116.28, 123.675], dtype=np.float32)
        std = np.array([57.375, 57.12, 58.395], dtype=np.float32)
        self._net.setInput(cv2.dnn.blobFromImage((canvas - mean) / std))
        outs = [o.reshape(-1, o.shape[-1]) for o in self._net.forward(self._net.getUnconnectedOutLayersNames())]
        by_n: Dict[int, Dict[str, Any]] = {}
        for o in outs:  # output order isn't fixed: pair class scores (80 wide) and box offsets (32 wide) by size
            by_n.setdefault(o.shape[0], {})["reg" if o.shape[1] == 4 * (self._REG_MAX + 1) else "cls"] = o
        boxes, scores = [], []
        project = np.arange(self._REG_MAX + 1)
        for stride, anchors in zip(self._STRIDES, self._anchors):
            pair = by_n.get(len(anchors), {})
            if "cls" not in pair or "reg" not in pair:
                raise RuntimeError(f"unexpected detector output for stride {stride}")
            cls = pair["cls"]
            reg = np.exp(pair["reg"].reshape(-1, self._REG_MAX + 1))
            dist = (reg / reg.sum(axis=1, keepdims=True)) @ project
            dist = dist.reshape(-1, 4) * stride
            person = cls[:, 0]  # COCO class 0
            keep = person >= self.person_threshold * 0.5
            if not keep.any():
                continue
            a, d = anchors[keep], dist[keep]
            boxes.append(np.column_stack([a[:, 0] - d[:, 0], a[:, 1] - d[:, 1], a[:, 0] + d[:, 2], a[:, 1] + d[:, 3]]))
            scores.append(person[keep])
        if not boxes:
            return []
        b, s = np.concatenate(boxes), np.concatenate(scores)
        wh = b.copy(); wh[:, 2:] -= wh[:, :2]
        idx = cv2.dnn.NMSBoxes(wh.tolist(), s.tolist(), self.person_threshold, 0.5)
        out = []
        for i in np.array(idx).flatten():
            x1, y1, x2, y2 = (b[i] / scale).tolist()
            out.append(((max(0, int(x1)), max(0, int(y1)), min(w, int(x2)), min(h, int(y2))), float(s[i])))
        return out

    def faces(self, im: Image.Image) -> List[Tuple[Box, float]]:
        np = self._np
        w, h = im.size
        self._face.setInputSize((w, h))
        bgr = np.ascontiguousarray(np.asarray(im.convert("RGB"))[:, :, ::-1])
        _, faces = self._face.detect(bgr)
        out = []
        for f in (faces if faces is not None else []):
            x, y, fw, fh = (int(v) for v in f[:4])
            out.append(((max(0, x), max(0, y), min(w, x + fw), min(h, y + fh)), float(f[-1])))
        return out


# ---------------------------------------------------------------------------- masks and blur

def valid_masks(masks: Any) -> List[List[float]]:
    """Privacy masks as [x1, y1, x2, y2] fractions of the frame (0..1). Invalid entries are dropped."""
    out = []
    for m in masks or []:
        try:
            x1, y1, x2, y2 = (min(1.0, max(0.0, float(v))) for v in m)
        except (TypeError, ValueError):
            continue
        if x2 - x1 > 0.005 and y2 - y1 > 0.005:
            out.append([round(x1, 4), round(y1, 4), round(x2, 4), round(y2, 4)])
    return out[:20]


def pad(box: Box, size: Tuple[int, int], frac: float = 0.15) -> Box:
    x1, y1, x2, y2 = box
    w, h = size
    px, py = int((x2 - x1) * frac) + 4, int((y2 - y1) * frac) + 4
    return max(0, x1 - px), max(0, y1 - py), min(w, x2 + px), min(h, y2 + py)


def blur_regions(im: Image.Image, boxes: Sequence[Box]) -> Image.Image:
    """Pixelate then blur each box: unreadable, and nothing a sharpening filter can bring back."""
    out = im.convert("RGB").copy()
    for x1, y1, x2, y2 in boxes:
        if x2 - x1 < 2 or y2 - y1 < 2:
            continue
        region = out.crop((x1, y1, x2, y2))
        tiny = region.resize((max(1, region.width // 16), max(1, region.height // 16)), Image.BILINEAR)
        region = tiny.resize(region.size, Image.NEAREST).filter(ImageFilter.GaussianBlur(max(4, min(region.size) // 10)))
        out.paste(region, (x1, y1))
    return out


@dataclass
class Redaction:
    ok: bool
    reason: str = ""
    jpeg: bytes = b""
    people_found: int = 0
    faces_found: int = 0
    masks: int = 0
    boxes: List[Box] = field(default_factory=list)

    def summary(self) -> Dict[str, Any]:
        return {"ok": self.ok, "reason": self.reason, "people_blurred": self.people_found,
                "faces_blurred": self.faces_found, "privacy_masks": self.masks}


def redact(jpeg: bytes, detector: Optional[Detector], *, expected_people: int = 0,
           masks: Any = (), out_max: int = OUT_MAX_SIDE) -> Redaction:
    """Blur people, faces and privacy masks. Refuses (ok=False) whenever it can't be sure."""
    if detector is None or not detector.available:
        return Redaction(False, (detector.error if detector else "") or "no detector")
    try:
        im = Image.open(io.BytesIO(jpeg))
        im.load()
        im = im.convert("RGB")
    except Exception:  # noqa: BLE001
        return Redaction(False, "unreadable frame")
    if ImageStat.Stat(im.convert("L")).mean[0] < MIN_BRIGHTNESS:
        return Redaction(False, "too dark to check for people")
    try:
        people = [b for b, _ in detector.people(im)]
        faces = [b for b, _ in detector.faces(im)]
    except Exception as e:  # noqa: BLE001
        return Redaction(False, f"detector error: {e}")
    if expected_people > len(people):
        return Redaction(False, f"the scene model saw {expected_people} people but only {len(people)} "
                                f"could be located", people_found=len(people), faces_found=len(faces))
    w, h = im.size
    mask_boxes = [(int(x1 * w), int(y1 * h), int(x2 * w), int(y2 * h)) for x1, y1, x2, y2 in valid_masks(masks)]
    boxes = [pad(b, (w, h), 0.15) for b in people] + [pad(b, (w, h), 0.35) for b in faces] + mask_boxes
    out = blur_regions(im, boxes)
    out.thumbnail((out_max, out_max))
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=80)  # a fresh JPEG: no EXIF or other metadata survives
    return Redaction(True, "", buf.getvalue(), len(people), len(faces), len(mask_boxes), boxes)


# ---------------------------------------------------------------------------- settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS image_sharing (
  grant_id TEXT PRIMARY KEY, cameras TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS privacy_masks (
  camera_id TEXT PRIMARY KEY, masks TEXT NOT NULL DEFAULT '[]'
);
"""


class ImageSharing:
    """Which agents may get redacted pictures from which cameras, and each camera's privacy masks."""

    def __init__(self, memory):
        self.db = memory.db
        self.db.executescript(SCHEMA)

    def cameras_for(self, grant_id: str) -> List[str]:
        r = self.db.execute("SELECT cameras FROM image_sharing WHERE grant_id=?", (grant_id,)).fetchone()
        return json.loads(r["cameras"]) if r else []

    def set_cameras(self, grant_id: str, cameras: Sequence[str]) -> List[str]:
        cams = sorted({str(c) for c in cameras if str(c)})
        self.db.execute("INSERT INTO image_sharing(grant_id, cameras) VALUES (?,?) ON CONFLICT(grant_id) "
                        "DO UPDATE SET cameras=excluded.cameras", (grant_id, json.dumps(cams)))
        self.db.commit()
        return cams

    def masks(self, camera_id: str) -> List[List[float]]:
        r = self.db.execute("SELECT masks FROM privacy_masks WHERE camera_id=?", (camera_id,)).fetchone()
        return json.loads(r["masks"]) if r else []

    def set_masks(self, camera_id: str, masks: Any) -> List[List[float]]:
        ms = valid_masks(masks)
        self.db.execute("INSERT INTO privacy_masks(camera_id, masks) VALUES (?,?) ON CONFLICT(camera_id) "
                        "DO UPDATE SET masks=excluded.masks", (camera_id, json.dumps(ms)))
        self.db.commit()
        return ms
