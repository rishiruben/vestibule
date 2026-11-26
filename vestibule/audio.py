"""On-device acoustic event layer: zero raw audio stored, text events filtered by Boundaries."""
from __future__ import annotations

import json
import math
import struct
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

from .boundaries import _subject_matches
from .changes import Change
from .memory import Memory, utc_iso
from .scene import Scene

SOUND_KINDS = ("doorbell", "dog_bark", "smoke_alarm", "baby_crying", "appliance_beep", "glass_break", "other")
SOUND_SENSITIVE = {"baby_crying": ["children"]}


@dataclass
class AudioEvent:
    kind: str
    confidence: float
    camera_id: str
    ts: Optional[datetime] = None
    detail: str = ""


def _goertzel_power(samples: list[float], sample_rate: int, freq_hz: float) -> float:
    k = int(0.5 + (len(samples) * freq_hz) / sample_rate)
    omega = (2.0 * math.pi * k) / len(samples)
    coeff = 2.0 * math.cos(omega)
    q1 = q2 = 0.0
    for s in samples:
        q0 = coeff * q1 - q2 + s
        q2 = q1
        q1 = q0
    return q1 * q1 + q2 * q2 - q1 * q2 * coeff


def classify_pcm(pcm16: bytes, sample_rate: int = 16000) -> Optional[tuple[str, float]]:
    """Lightweight pure-Python PCM-16 mono detector for sustained high-pitched alarm tones (~3.1 kHz).

    Raw audio bytes are processed strictly in memory and never written to disk.
    """
    n = len(pcm16) // 2
    if n < 64 or sample_rate < 8000:
        return None
    raw = struct.unpack(f"<{n}h", pcm16[: n * 2])
    samples = [x / 32768.0 for x in raw]
    energy = sum(s * s for s in samples)
    rms = math.sqrt(energy / n)
    if rms < 0.02 or energy <= 0:
        return None
    # Total DFT power scales as (N/2) * sum(s^2) for single-sided Goertzel magnitude squared
    best_band = max(_goertzel_power(samples, sample_rate, f) for f in (2900.0, 3100.0, 3300.0))
    ratio = (2.0 * best_band) / (n * energy)
    if ratio >= 0.6:
        return "smoke_alarm", min(0.99, round(ratio, 2))
    return None


class AudioIngest:
    """Turn classified sound events into policy-tagged Memory entries (no raw audio saved)."""

    def __init__(self, memory: Memory, boundaries=None, watchers=None,
                 classifier: Optional[Callable[[bytes, int], Optional[tuple[str, float]]]] = None):
        self.memory = memory
        self.boundaries = boundaries
        self.watchers = watchers
        self.classifier = classifier or classify_pcm

    def process_event(self, event: AudioEvent) -> Dict[str, Any]:
        if self.memory.camera(event.camera_id) is None:
            return {"ok": False, "error": f"unknown camera {event.camera_id}"}
        kind = event.kind if event.kind in SOUND_KINDS else "other"
        ts = event.ts or datetime.now(timezone.utc)
        text = f"{kind.replace('_', ' ')} detected" + (f" ({event.detail})" if event.detail else "")
        scene = Scene(summary=text, sensitive=list(SOUND_SENSITIVE.get(kind, ())))
        tags: list[str] = []

        if self.boundaries is not None:
            rid = self.boundaries.recording_blocked(event.camera_id, ts)
            if rid:
                return {"ok": True, "blocked_by": rid}
            tags = self.boundaries.scene_tags(scene)
            rid = self.boundaries.record_blocked_by_tags(tags)
            if rid:
                return {"ok": True, "blocked_by": rid}
            for r in self.boundaries.rules(enabled_only=True):
                if r.kind == "allowlist" and r.scope == "record" and self.boundaries._allowlist_matches_camera(r, event.camera_id):
                    allowed = {str(x).strip().lower() for x in (r.params.get("kinds") or [])}
                    if "audio" not in allowed:
                        return {"ok": True, "blocked_by": r.id}
                    subs = [str(x).strip() for x in (r.params.get("subjects") or []) if str(x).strip()]
                    if subs and not _subject_matches(kind, subs):
                        return {"ok": True, "blocked_by": r.id}

        t = utc_iso(ts)
        tag_list = sorted(set(tags))
        cur = self.memory.db.execute(
            "INSERT INTO observations(ts, camera_id, summary, scene) VALUES (?,?,?,?)",
            (t, event.camera_id, text, scene.model_dump_json()),
        )
        obs_id = cur.lastrowid
        self.memory.db.execute(
            "INSERT INTO events(ts, camera_id, observation_id, kind, subject, detail, before, after, text, tags) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (t, event.camera_id, obs_id, "sound_detected", kind, event.detail, None, None, text, json.dumps(tag_list)),
        )
        self.memory.db.commit()

        if self.watchers is not None:
            self.watchers.evaluate(event.camera_id, [Change("sound_detected", kind, detail=event.detail)], ts, tags=tag_list)
        return {"ok": True, "observation_id": obs_id, "kind": kind, "tags": tag_list, "text": text}

    def process_pcm(self, camera_id: str, pcm16: bytes, sample_rate: int = 16000,
                    ts: Optional[datetime] = None) -> Dict[str, Any]:
        hit = self.classifier(pcm16, sample_rate)
        if hit is None:
            return {"ok": True, "detected": False}
        kind, conf = hit
        res = self.process_event(AudioEvent(kind=kind, confidence=conf, camera_id=camera_id, ts=ts))
        return {**res, "detected": True, "confidence": conf}
