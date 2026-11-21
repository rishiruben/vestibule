"""Ingest: camera frame -> local VLM scene -> change tracker -> memory."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional

from .changes import Change, Tracker
from .memory import Memory
from .privacy import Provenance
from .scene import Scene
from .vlm import SceneResult, VLMConfig, describe


@dataclass
class FrameOutcome:
    camera_id: str
    ok: bool
    changes: List[Change] = field(default_factory=list)
    observation_id: Optional[int] = None
    scene: Optional[Scene] = None
    seconds: float = 0.0
    error: str = ""


class Pipeline:
    def __init__(self, memory: Memory, vlm: Optional[VLMConfig] = None, *,
                 confirm_in: int = 2, confirm_out: int = 3):
        self.memory = memory
        self.vlm = vlm or VLMConfig.from_env()
        self.confirm_in, self.confirm_out = confirm_in, confirm_out
        self.trackers: Dict[str, Tracker] = {}

    def tracker(self, camera_id: str) -> Tracker:
        if camera_id not in self.trackers:
            t = Tracker(confirm_in=self.confirm_in, confirm_out=self.confirm_out)
            saved = self.memory.load_state(camera_id)
            if saved is not None:
                t.confirmed = saved  # resume after a restart without re-announcing everything
            self.trackers[camera_id] = t
        return self.trackers[camera_id]

    def process_scene(self, camera_id: str, scene: Scene, ts: Optional[datetime] = None) -> FrameOutcome:
        if self.memory.camera(camera_id) is None:
            return FrameOutcome(camera_id, ok=False, error=f"unknown camera {camera_id}")
        ts = ts or datetime.now(timezone.utc)
        t = self.tracker(camera_id)
        changes = t.update(scene)
        obs = self.memory.record(camera_id, ts, scene, changes, t.confirmed)
        return FrameOutcome(camera_id, ok=True, changes=changes, observation_id=obs, scene=scene)

    async def process_frame(self, camera_id: str, image: bytes, ts: Optional[datetime] = None) -> FrameOutcome:
        """A frame from a home camera. HOME provenance: the VLM must be local (enforced)."""
        res: SceneResult = await describe(image, provenance=Provenance.HOME, config=self.vlm)
        if not res.ok or res.scene is None:
            return FrameOutcome(camera_id, ok=False, seconds=res.seconds, error=res.error)
        out = self.process_scene(camera_id, res.scene, ts)
        out.seconds = res.seconds
        return out
