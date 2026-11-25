"""Scoring a Scene against a label, plus synthetic degradations for night and dim conditions."""
from __future__ import annotations

import io
from typing import Any, Dict, List, Optional

from PIL import Image, ImageEnhance, ImageFilter, ImageOps

from .scene import Scene


def degrade(data: bytes, variant: str) -> bytes:
    """dim: a lamp-lit evening. night: an infrared camera (grayscale, flat contrast, soft, noisy)."""
    with Image.open(io.BytesIO(data)) as im:
        im = im.convert("RGB")
        if variant == "dim":
            im = ImageEnhance.Brightness(im).enhance(0.35)
            im = ImageEnhance.Color(im).enhance(0.7)
        elif variant == "night":
            g = ImageOps.grayscale(im)
            g = ImageEnhance.Contrast(g).enhance(0.6)
            g = ImageEnhance.Brightness(g).enhance(0.85).filter(ImageFilter.GaussianBlur(1.2))
            noise = Image.effect_noise(g.size, 40).convert("L")
            im = Image.blend(g, noise, 0.12).convert("RGB")
        else:
            raise ValueError(f"unknown variant {variant}")
        out = io.BytesIO()
        im.save(out, format="JPEG", quality=85)
        return out.getvalue()


def _hay(scene: Scene) -> str:
    parts: List[str] = [scene.summary]
    parts += [f"{o.name} {o.location}" for o in scene.objects]
    parts += [f.name for f in scene.food]
    return " ".join(parts).lower()


def score(scene: Optional[Scene], label: Dict[str, Any]) -> Dict[str, Any]:
    """Per-check booleans (None = not scored for this label)."""
    if scene is None:
        return {"json_ok": False}
    lo, hi = label["people"]
    n = scene.people.count
    out: Dict[str, Any] = {
        "json_ok": True,
        "people_ok": lo <= n <= hi,
        "presence_ok": (n > 0) == (lo > 0),
        "people_count": n,
    }
    if label.get("pets") is not None:
        out["pets_ok"] = sorted({p.kind for p in scene.pets}) == sorted(set(label["pets"]))
    if label.get("rooms"):
        out["room_ok"] = scene.room in label["rooms"]
    groups = label.get("objects") or []
    if groups:
        hay = _hay(scene)
        hits = sum(1 for g in groups if any(k in hay for k in g))
        out["objects_hit"], out["objects_total"] = hits, len(groups)
    if label.get("activity"):
        acts = " ".join(scene.people.activities + [p.activity for p in scene.pets] + [scene.summary]).lower()
        out["activity_ok"] = any(k in acts for k in label["activity"])
    return out


def summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Aggregate per-image scores for one model."""
    def rate(key: str) -> Optional[str]:
        vals = [r[key] for r in rows if r.get(key) is not None]
        return f"{sum(vals)}/{len(vals)}" if vals else None

    secs = sorted(r["seconds"] for r in rows if r.get("seconds") is not None)
    hit = sum(r.get("objects_hit", 0) for r in rows)
    tot = sum(r.get("objects_total", 0) for r in rows)

    def pct(p: float) -> Optional[float]:
        return secs[min(len(secs) - 1, int(p * len(secs)))] if secs else None

    return {
        "frames": len(rows),
        "json_ok": rate("json_ok"),
        "people_ok": rate("people_ok"),
        "presence_ok": rate("presence_ok"),
        "pets_ok": rate("pets_ok"),
        "room_ok": rate("room_ok"),
        "activity_ok": rate("activity_ok"),
        "objects": f"{hit}/{tot}",
        "p50_s": pct(0.5),
        "p95_s": pct(0.95),
    }


# ---------------------------------------------------------------- the home test set (checked frames)

def is_night(data: bytes) -> bool:
    """Infrared night vision is grayscale: almost no colour saturation anywhere in the frame."""
    with Image.open(io.BytesIO(data)) as im:
        sat = im.convert("RGB").convert("HSV").getchannel("S").resize((64, 36))
        return sum(sat.getdata()) / (64 * 36) < 12


def score_check(scene: Optional[Scene], category: str, said: str, truth: str) -> bool:
    """Does this scene agree with the resident's answer for one checked frame?

    truth == said: it was right, so the model should report it again.
    truth != said: the model should report the real thing (if any) and not the wrong one.
    """
    if scene is None:
        return False
    from .changes import canon_name
    if category == "pet":
        seen = {p.kind for p in scene.pets}
        found = lambda name: name in seen  # noqa: E731
    else:
        seen = {canon_name(o.name) for o in scene.objects}
        found = lambda name: any(name == n or name in n or n in name for n in seen if n)  # noqa: E731
    if truth and not found(truth):
        return False
    return truth == said or not found(said)
