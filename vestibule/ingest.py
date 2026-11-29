"""Ingest: camera frame -> local VLM scene -> change tracker -> memory."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .changes import Change, Tracker, facts
from .memory import Memory
from .privacy import PrivacyError, Provenance
from .scene import Scene, Thing
from .vlm import SCENE_PROMPT, SceneResult, VLMConfig, describe, describe_tiered, prepare_image


@dataclass
class FrameOutcome:
    camera_id: str
    ok: bool
    changes: List[Change] = field(default_factory=list)
    observation_id: Optional[int] = None
    scene: Optional[Scene] = None
    seconds: float = 0.0
    error: str = ""
    blocked_by: str = ""      # a never-record house rule stopped this frame
    frame_saved: bool = False
    alerts: List[Dict[str, Any]] = field(default_factory=list)


_KIND_FACT = {"activity_started": "activity", "activity_stopped": "activity", "object_appeared": "object",
              "object_moved": "object", "object_gone": "object", "pet_appeared": "pet", "pet_left": "pet",
              "pet_activity": "pet", "food_appeared": "food", "food_gone": "food",
              "arrived": "people", "left": "people", "people_count": "people"}


def _key(c: Change) -> tuple:
    """The fact a change is about, as (kind, subject): matches facts(scene)[:2]."""
    kind = _KIND_FACT.get(c.kind, c.kind)
    return (kind, c.after) if kind == "people" else (kind, c.subject)


class Pipeline:
    def __init__(self, memory: Memory, vlm: Optional[VLMConfig] = None, *,
                 confirm_in: int = 2, confirm_out: int = 3, boundaries=None, household=None,
                 frames=None, watchers=None, closeups=None):
        self.memory = memory
        self.closeups = closeups      # close-ups of small changes in a wide view (closeup.py)
        self.boundaries = boundaries
        self.household = household    # the resident's profile + corrections (household.py)
        self.frames = frames          # encrypted key frames for the resident (frames.py)
        self.watchers = watchers      # local event-driven watchers + alerts (watchers.py)
        self._image: Dict[str, bytes] = {}  # last frame the model described per camera (for unchanged views)
        self.vlm = vlm or VLMConfig.from_env()
        self.confirm_in, self.confirm_out = confirm_in, confirm_out
        self.trackers: Dict[str, Tracker] = {}
        # Sensitivity sticks to facts: anything seen in a moment a content rule withheld keeps that
        # rule's tag, so a later "stopped holding" or "keys moved" about it is withheld too.
        self.sticky: Dict[str, Dict[tuple, set]] = {}

    def tracker(self, camera_id: str) -> Tracker:
        if camera_id not in self.trackers:
            t = Tracker(confirm_in=self.confirm_in, confirm_out=self.confirm_out)
            saved = self.memory.load_state(camera_id)
            if saved is not None:
                t.confirmed = saved  # resume after a restart without re-announcing everything
            self.trackers[camera_id] = t
        return self.trackers[camera_id]

    def process_scene(self, camera_id: str, scene: Scene, ts: Optional[datetime] = None,
                      image: Optional[bytes] = None, extra: Optional[List[Change]] = None) -> FrameOutcome:
        if self.memory.camera(camera_id) is None:
            return FrameOutcome(camera_id, ok=False, error=f"unknown camera {camera_id}")
        ts = ts or datetime.now(timezone.utc)
        if self.household is not None:
            scene = self.household.apply(camera_id, scene)
        tags: list = []
        if self.boundaries is not None:
            rid = self.boundaries.recording_blocked(camera_id, ts)
            if rid:
                return FrameOutcome(camera_id, ok=True, blocked_by=rid)
            tags = self.boundaries.scene_tags(scene)
            rid = self.boundaries.record_blocked_by_tags(tags)
            if rid:  # never recorded: not stored, and the tracker doesn't see it either
                return FrameOutcome(camera_id, ok=True, blocked_by=rid)
            scene, _ = self.boundaries.filter_scene_for_record(camera_id, scene)
        t = self.tracker(camera_id)
        changes = t.update(scene)
        sticky = self.sticky.setdefault(camera_id, {})
        if tags:
            for f in facts(scene):
                sticky.setdefault(f[:2], set()).update(tags)
        change_tags = [sorted(sticky.get(_key(c), set())) for c in changes]
        for c in extra or ():
            kept = self._closeup_change(camera_id, c)
            if kept is not None:
                changes.append(kept[0])
                change_tags.append(kept[1])
        obs = self.memory.record(camera_id, ts, scene, changes, t.confirmed, tags, change_tags)
        if image is not None:
            self._image[camera_id] = image
        saved = False
        if obs is not None and self._may_keep_frame(camera_id, tags, sticky, changes):
            saved = self.frames.save(obs, camera_id, ts, self._image.get(camera_id, b""))
        # Once a fact is no longer confirmed, its tag has done its job (its "stopped"/"gone" event above
        # was still tagged). Otherwise a later, unrelated "1 person arrived" would inherit it.
        live = {f[:2] for f in t.confirmed}
        for k in [k for k in sticky if k not in live]:
            del sticky[k]
        alerts = (
            self.watchers.evaluate(camera_id, changes, ts, tags=tags, change_tags=change_tags,
                                   household=self.household)
            if self.watchers is not None and changes else []
        )
        return FrameOutcome(camera_id, ok=True, changes=changes, observation_id=obs,
                            scene=scene, frame_saved=saved, alerts=alerts)

    def _closeup_change(self, camera_id: str, c: Change) -> Optional[tuple]:
        """A close-up finding, after the resident's corrections and the house rules: (change, tags) or None."""
        mini = Scene(summary=c.detail, objects=[Thing(name=c.subject, location=c.after or c.before or "")])
        if self.household is not None:
            mini = self.household.apply(camera_id, mini)
            if not mini.objects:      # the resident said this thing isn't real
                return None
            if mini.objects[0].name != c.subject:
                c = Change(c.kind, mini.objects[0].name, c.detail, before=c.before, after=c.after)
        tags: list = []
        if self.boundaries is not None:
            tags = self.boundaries.scene_tags(mini)
            if self.boundaries.record_blocked_by_tags(tags):
                return None
            kept, _ = self.boundaries.filter_scene_for_record(camera_id, mini)
            if not kept.objects:
                return None
        return c, sorted(tags)

    def _may_keep_frame(self, camera_id: str, tags: list, sticky: dict, changes: List[Change]) -> bool:
        """Fail closed: no frame if a house rule touched this moment or covers this camera/room."""
        if self.frames is None or tags or any(sticky.get(_key(c)) for c in changes):
            return False
        if self.boundaries is not None and (
            self.boundaries._camera_blocked(camera_id, "share", None)
            or self.boundaries.has_record_allowlist(camera_id)
        ):
            return False
        return True

    def relabel(self, camera_id: str, category: str, wrong: str, fixed: str) -> None:
        """Apply a resident's correction to the live tracker, so it doesn't announce "cat left"."""
        from .household import relabel_facts
        t = self.tracker(camera_id)
        t.confirmed = relabel_facts(t.confirmed, category, wrong, fixed)
        for d in (t._seen, t._missed):
            for f in [f for f in d if f[0] == category and f[1] == wrong]:
                d.pop(f)

    async def process_frame(self, camera_id: str, image: bytes, ts: Optional[datetime] = None) -> FrameOutcome:
        """A frame from a home camera. HOME provenance: the VLM must be local (enforced)."""
        if self.boundaries is not None:
            rid = self.boundaries.recording_blocked(camera_id, ts or datetime.now(timezone.utc))
            if rid:  # camera/room/hours never-record rule: the frame never reaches the model
                return FrameOutcome(camera_id, ok=True, blocked_by=rid)
        prompt = SCENE_PROMPT + (self.household.prompt_context(camera_id) if self.household is not None else "")
        if self.vlm.escalation_model:
            watch = self.household.profile().get("watch", []) if self.household is not None else ()
            res: SceneResult = await describe_tiered(image, provenance=Provenance.HOME, config=self.vlm,
                                                     prompt=prompt, watch_items=watch)
        else:
            res = await describe(image, provenance=Provenance.HOME, config=self.vlm, prompt=prompt)
        if not res.ok or res.scene is None:
            return FrameOutcome(camera_id, ok=False, seconds=res.seconds, error=res.error)
        keep = None
        if self.frames is not None:
            try:
                keep = prepare_image(image, self.vlm.max_side)  # what the model saw: downscaled, no EXIF
            except Exception:  # noqa: BLE001
                keep = None
        extra: List[Change] = []
        if self.closeups is not None:
            try:
                extra = await self.closeups.observe(camera_id, image, res.scene, ts or datetime.now(timezone.utc))
            except PrivacyError:
                raise
            except Exception:  # noqa: BLE001  (a failed close-up never loses the frame)
                extra = []
        out = self.process_scene(camera_id, res.scene, ts, image=keep, extra=extra)
        out.seconds = res.seconds
        return out
