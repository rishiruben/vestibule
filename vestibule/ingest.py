"""Ingest: camera frame -> local VLM scene -> change tracker -> memory."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .changes import Change, Tracker, facts
from .memory import BY_CLOSEUPS, Memory
from .privacy import PrivacyError, Provenance
from .scene import Scene, Thing
from .vlm import SCENE_PROMPT, TURNS, SceneResult, VLMConfig, describe, describe_tiered, prepare_image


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


# What ends each kind of thing, and the changes that say it began or went on.
BEGAN = {"left": ("arrived", "people_count"), "pet_left": ("pet_appeared", "pet_activity"), "activity_stopped": ("activity_started",),
         "object_gone": ("object_appeared", "object_moved"), "food_gone": ("food_appeared",)}


def _key(c: Change) -> tuple:
    """The fact a change is about, as (kind, subject): matches facts(scene)[:2]."""
    kind = _KIND_FACT.get(c.kind, c.kind)
    return (kind, c.after) if kind == "people" else (kind, c.subject)


class Pipeline:
    def __init__(self, memory: Memory, vlm: Optional[VLMConfig] = None, *,
                 confirm_in: int = 2, confirm_out: int = 3, boundaries=None, household=None,
                 frames=None, watchers=None, closeups=None, questions=None, verify_objects: bool = False,
                 plants=None):
        self.memory = memory
        self.closeups = closeups      # close-ups of small changes in a wide view (closeup.py)
        if closeups is not None and household is not None and getattr(closeups, "places", 0) is None:
            closeups.places = lambda cam: household.profile()["cameras"].get(cam, {}).get("in_view", "")
        self.questions = questions    # what to ask the resident instead of guessing (questions.py)
        self.plants = plants          # houseplant checks when the room is empty and lit (plants.py)
        self.verify_objects = verify_objects
        self._cl_tasks: Dict[str, Any] = {}
        self._verified: Dict[str, Dict[str, tuple]] = {}   # camera -> {object name: (really there?, when checked)}
        self.boundaries = boundaries
        self.household = household    # the resident's profile + corrections (household.py)
        self.frames = frames          # encrypted key frames for the resident (frames.py)
        self.watchers = watchers      # local event-driven watchers + alerts (watchers.py)
        self._image: Dict[str, bytes] = {}  # last frame the model described per camera (for unchanged views)
        self._last_ts: Dict[str, datetime] = {}   # a camera's timeline only moves forward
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
                t.confirmed = saved - {BY_CLOSEUPS}  # resume after a restart without re-announcing everything
            self.trackers[camera_id] = t
        return self.trackers[camera_id]

    def process_scene(self, camera_id: str, scene: Scene, ts: Optional[datetime] = None,
                      image: Optional[bytes] = None, extra: Optional[List[Change]] = None) -> FrameOutcome:
        if self.memory.camera(camera_id) is None:
            return FrameOutcome(camera_id, ok=False, error=f"unknown camera {camera_id}")
        ts = ts or datetime.now(timezone.utc)
        # A described frame comes back seconds after it was taken; a quiet frame processed meanwhile may
        # already have moved this camera's story on. Keep events in the order they were found.
        last = self._last_ts.get(camera_id)
        if last is not None and ts < last:
            ts = last
        self._last_ts[camera_id] = ts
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
        if self.closeups is not None:
            # Items come from close-ups (before and after, confidence-checked). The room-wide description
            # still keeps track of what's in view, but its sightings of items aren't timeline events:
            # a small model notices things that were always there, and loses and re-finds them.
            changes = [c for c in changes if not c.kind.startswith(("object_", "food_"))]
        sticky = self.sticky.setdefault(camera_id, {})
        if tags:
            for f in facts(scene):
                sticky.setdefault(f[:2], set()).update(tags)
        change_tags = [sorted(self._end_tags(camera_id, c, sticky.get(_key(c), set())) if c.kind in BEGAN else sticky.get(_key(c), set())) for c in changes]
        for c in extra or ():
            kept = self._closeup_change(camera_id, c)
            if kept is not None:
                changes.append(kept[0])
                change_tags.append(kept[1])
        shown = t.confirmed
        if self.closeups is not None:
            # Nor are they what the app and agents are told is in view now: only close-up findings are (memory.py).
            shown = {f for f in t.confirmed if f[0] not in ("object", "food")} | {BY_CLOSEUPS}
        obs = self.memory.record(camera_id, ts, scene, changes, shown, tags, change_tags)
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

    def _end_tags(self, camera_id: str, c: Change, sticky: set) -> set:
        """The rules that hide the end of something: the ones that hid its beginning. An agent that was never
        told anyone came isn't told they left either, because "everyone left" would give the visit away. What
        it did hear the beginning of, it also hears the end of, or it would believe it's still going on."""
        rows = self.memory.db.execute(f"SELECT kind, tags FROM events WHERE camera_id=? AND subject=? AND kind IN ({','.join('?' * (len(BEGAN[c.kind]) + 1))}) "
                                      "ORDER BY id DESC LIMIT 50", (camera_id, c.subject, c.kind, *BEGAN[c.kind])).fetchall()
        tags: set = set()
        for e in rows:
            if e["kind"] == c.kind:
                break
            t = set(json.loads(e["tags"] or "[]"))
            if not t:
                return set()
            tags |= t
            if c.kind == "object_gone":       # it says where the thing last was, and that move was hidden
                break
        return tags or sticky

    # Things the room-wide description names that are part of the room, not items that come and go.
    FURNITURE = {"island", "kitchen island", "counter", "countertop", "table", "coffee table", "dining table", "sofa",
                 "couch", "chair", "stool", "bar stool", "cabinet", "cupboard", "shelf", "bookshelf", "dresser",
                 "sideboard", "fridge", "refrigerator", "oven", "stove", "sink", "rug", "carpet", "plant", "window",
                 "door", "wall", "floor", "ceiling", "lamp", "light", "pendant light", "tv", "television", "bed", "desk",
                 "staircase", "stairs", "railing", "curtain", "picture frame", "frame", "mirror", "fireplace",
                 "radiator", "cushion", "pillow", "blanket", "chandelier", "faucet", "tap", "range hood", "artwork"}
    VERIFY_FOR = 600     # seconds a check of "is that object really there?" is trusted
    VERIFY_SURE = 0.6

    async def _check_objects(self, camera_id: str, image: bytes, scene: Scene, ts: datetime) -> Scene:
        """Keep only objects that are items and really there. A small model's description of a whole room
        lists furniture and things it half-sees; each new name gets a yes/no confidence check on the frame
        (remembered for a while), and furniture is never an item."""
        from .changes import canon_name as _canon
        from .vlm import yes_prob
        fixed = set(self.FURNITURE)
        if self.household is not None:
            view = (self.household.profile().get("cameras") or {}).get(camera_id, {}).get("in_view", "")
            for part in view.replace(" and ", ",").replace(":", ",").split(","):
                words = [w for w in _canon(part).split() if w not in ("a", "an", "the", "with", "three", "two", "open")]
                if words:
                    fixed.add(" ".join(words)); fixed.add(words[-1])
        t = self.tracker(camera_id)
        known = {f[1] for f in t.confirmed if f[0] == "object"}
        # Only an object about to be confirmed (seen in the frames before this one) can become an event,
        # so only those are checked: a few checks per visit, not several per frame.
        due = {f[1] for f, n in t._seen.items() if f[0] == "object" and n >= t.confirm_in - 1}
        cache = self._verified.setdefault(camera_id, {})
        small = None
        keep, checks = [], 0
        for o in scene.objects:
            name = _canon(o.name)
            head = name.split()[-1] if name else ""
            if not name or name in fixed or head in fixed:
                continue
            if name in known:
                keep.append(o); continue
            hit = cache.get(name)
            if hit is not None and (ts - hit[1]).total_seconds() <= self.VERIFY_FOR:
                if hit[0]:
                    keep.append(o)
                continue
            if name not in due:
                keep.append(o); continue        # not confirmed this frame whatever happens; checked when it is
            if checks >= 2:
                continue                        # at most two checks a frame; the rest wait a frame
            checks += 1
            small = small or prepare_image(image, self.vlm.max_side)
            p = await yes_prob([small], f"Is there a {name} in this picture?", provenance=Provenance.HOME, config=self.vlm)
            cache[name] = ((p or 0.0) >= self.VERIFY_SURE, ts)
            if cache[name][0]:
                keep.append(o)
        update = {"objects": keep}
        people_now = next((int(f[1]) for f in t.confirmed if f[0] == "people"), 0)
        if scene.people.count >= 2 and scene.people.count > people_now:
            # A small model sometimes counts one person twice. More people than before is checked with a
            # one-digit count and its confidence; a different, sure answer replaces the description's.
            from .vlm import count_prob
            small = small or prepare_image(image, self.vlm.max_side)
            got = await count_prob([small], "people", provenance=Provenance.HOME, config=self.vlm)
            if got is not None and got[1] >= self.VERIFY_SURE and got[0] != scene.people.count:
                update["people"] = scene.people.model_copy(update={"count": got[0]})
        return scene.model_copy(update=update)

    async def _run_closeups(self, camera_id: str, image: bytes, scene: Scene, ts: datetime) -> None:
        """Close-ups in the background, so describing frames never waits for them. Findings become
        events (after corrections and house rules); uncertain ones become questions."""
        try:
            changes = await self.closeups.observe(camera_id, image, scene, ts)
            kept = [k for k in (self._closeup_change(camera_id, c) for c in changes) if k is not None]
            if kept:
                self.memory.add_events(camera_id, ts, [k[0] for k in kept], "close-up", [k[1] for k in kept])
                if self.watchers is not None:   # items come from close-ups, so item alerts have to start here
                    self.watchers.evaluate(camera_id, [k[0] for k in kept], ts, change_tags=[k[1] for k in kept],
                                           household=self.household)
            while self.closeups.questions:
                q = self.closeups.questions.pop(0)
                if self.questions is not None:
                    self.questions.ask(q)
        except PrivacyError:
            raise
        except Exception:  # noqa: BLE001  (a failed close-up never loses anything else)
            import os, sys, traceback
            if os.environ.get("VESTIBULE_TRACE_CLOSEUPS") == "1":
                print("closeup: failed\n" + traceback.format_exc(), file=sys.stderr, flush=True)

    def closeup_tick(self, camera_id: str, image: bytes, scene: Scene, ts: datetime) -> None:
        """Every frame, described or not: close-ups carry on in the background (one spot at a time), so a
        quiet, empty room still gets its changed spots looked at. Plants are checked from here too."""
        if self.plants is not None:
            self.plants.tick(camera_id, image, scene, ts)
        if self.closeups is None:
            return
        busy = self._cl_tasks.get(camera_id)
        # Small items are looked for once the room is empty: nothing is hidden behind anyone, and while
        # someone is here the model's time goes to keeping up with them. (Stops at drawers need the
        # capable model and are judged after the person moves on, so those can run any time.)
        wait = scene.people.count > 0 and getattr(self.closeups, "strong_prob", None) is None
        if not wait and (busy is None or busy.done()):
            import asyncio
            try:
                self._cl_tasks[camera_id] = asyncio.get_running_loop().create_task(
                    self._run_closeups(camera_id, image, scene, ts))
            except RuntimeError:            # no event loop (a synchronous caller): just keep the picture
                self.closeups.see(camera_id, image, ts)
        else:
            self.closeups.see(camera_id, image, ts)   # still keep its picture of the room up to date

    async def drain_closeups(self) -> None:
        """Wait for close-ups still running (tests, replays, shutdown)."""
        import asyncio
        tasks = [t for t in self._cl_tasks.values() if not t.done()]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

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
        with TURNS:        # close-ups running in the background wait while the room is being described
            return await self._describe_frame(camera_id, image, ts)

    async def _describe_frame(self, camera_id: str, image: bytes, ts: Optional[datetime]) -> FrameOutcome:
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
        when = ts or datetime.now(timezone.utc)
        scene = res.scene
        if self.verify_objects:
            try:
                scene = await self._check_objects(camera_id, image, scene, when)
            except PrivacyError:
                raise
            except Exception:  # noqa: BLE001
                pass
        self.closeup_tick(camera_id, image, scene, when)
        out = self.process_scene(camera_id, scene, ts, image=keep)
        out.seconds = res.seconds
        return out
