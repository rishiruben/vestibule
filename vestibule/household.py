"""What the resident tells Vestibule about the home, and the label fixes they make.

A small model looking at a dark 640x360 frame can't tell a dog from a cat. The resident can. Two
kinds of knowledge go in here, and both make labels better without changing what's private:

- The household profile: which pets live here (or none), how many people, what each camera
  usually shows, and what the resident wants Vestibule to keep an eye on. It is used twice:
    1. as a few lines of context in the local model's prompt, and
    2. after the model answers: an animal kind that doesn't live here becomes the one that does
       (one kind of pet), or is dropped (no pets).
- Corrections: "that wasn't a cat, it was the dog" or "there was no phone there". Each one fixes
  the past timeline for that camera, and becomes a rule applied to every future frame from it.

None of this ever goes to an agent. It only shapes the home's own records.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .changes import Change, canon_name
from .memory import Memory, utc_iso
from .scene import Pet, Scene, _pet_kind

SCHEMA = """
CREATE TABLE IF NOT EXISTS household (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS corrections (
  id INTEGER PRIMARY KEY AUTOINCREMENT, camera_id TEXT NOT NULL, category TEXT NOT NULL,
  wrong TEXT NOT NULL, right TEXT NOT NULL, created TEXT NOT NULL,
  UNIQUE(camera_id, category, wrong)
);
"""
PET_KINDS = ("dog", "cat", "other")
CATEGORIES = {"pet": ("pet_appeared", "pet_left", "pet_activity"),
              "object": ("object_appeared", "object_moved", "object_gone")}
MAX_TEXT = 200


def _clean(s: Any, n: int = MAX_TEXT) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()[:n]


def _count(v: Any, hi: int = 20) -> Optional[int]:
    if v in (None, ""):
        return None
    try:
        return max(0, min(hi, int(v)))
    except (TypeError, ValueError):
        raise ValueError("counts must be whole numbers")


def event_text(kind: str, subject: str, detail: Optional[str], before: Optional[str], after: Optional[str]) -> str:
    return Change(kind, subject, detail=detail or "", before=before or "", after=after or "").text()


class Household:
    def __init__(self, memory: Memory):
        self.memory = memory
        self.db = memory.db
        self.db.executescript(SCHEMA)
        self.db.commit()

    # ---------------------------------------------------------------- profile

    def profile(self) -> Dict[str, Any]:
        r = self.db.execute("SELECT value FROM household WHERE key='profile'").fetchone()
        p = json.loads(r["value"]) if r else {}
        return {"set": bool(r), "people": p.get("people"), "pets": p.get("pets", []),
                "no_pets": bool(p.get("no_pets", False)), "cameras": p.get("cameras", {}),
                "watch": p.get("watch", [])}

    def save_profile(self, d: Dict[str, Any]) -> Dict[str, Any]:
        pets = []
        for p in (d.get("pets") or [])[:10]:
            kind = _pet_kind(p.get("kind"))
            n = _count(p.get("count"), 10)
            pets.append({"kind": kind, "count": 1 if n is None else max(1, n), "name": _clean(p.get("name"), 40)})
        no_pets = bool(d.get("no_pets")) and not pets
        known = {c.id for c in self.memory.cameras()}
        cams = {cid: {"in_view": _clean(v.get("in_view"))}
                for cid, v in (d.get("cameras") or {}).items() if cid in known and isinstance(v, dict)}
        watch = [w for w in (_clean(x, 80) for x in (d.get("watch") or [])[:10]) if w]
        value = {"people": _count(d.get("people")), "pets": pets, "no_pets": no_pets, "cameras": cams, "watch": watch}
        self.db.execute("INSERT INTO household(key, value) VALUES ('profile', ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(value),))
        self.db.commit()
        return self.profile()

    def pet_kinds(self) -> Optional[List[str]]:
        """Kinds of animal that live here, [] for none, or None if the resident hasn't said."""
        p = self.profile()
        if p["pets"]:
            return sorted({x["kind"] for x in p["pets"]})
        return [] if p["no_pets"] else None

    def prompt_context(self, camera_id: str) -> str:
        """A few lines for the local vision model. Nothing here leaves the house."""
        p = self.profile()
        lines = []
        if p["pets"]:
            desc = ", ".join(f"{x['count']} {x['kind']}{'s' if x['count'] > 1 else ''}" for x in p["pets"])
            lines.append(f"The only animals living here: {desc}.")
            missing = [k for k in ("dog", "cat") if k not in {x['kind'] for x in p['pets']}]
            if missing:
                lines.append(f"There are no {' or '.join(m + 's' for m in missing)} here; in dim light or night "
                             f"vision an animal here is one of the animals above.")
        elif p["no_pets"]:
            lines.append("No animals live here. Leave pets empty unless an animal is unmistakable.")
        view = p["cameras"].get(camera_id, {}).get("in_view")
        if view:
            lines.append(f"This camera usually shows: {view}. These are part of the room, not new objects.")
        if p["watch"]:
            lines.append("The resident wants to know about: " + "; ".join(p["watch"]) + ". Mention them in objects if visible.")
        return ("\nAbout this home (from the resident; trust it over your guess): " + " ".join(lines)) if lines else ""

    # ---------------------------------------------------------------- applying to a scene

    def apply(self, camera_id: str, scene: Scene) -> Scene:
        """Fix a scene with the resident's corrections and the household profile."""
        rules = self.rules(camera_id)
        pets: List[Pet] = []
        for pet in scene.pets:
            right = rules.get(("pet", pet.kind))
            if right == "":
                continue
            if right:
                pet = pet.model_copy(update={"kind": right})
            pets.append(pet)
        kinds = self.pet_kinds()
        if kinds == []:
            pets = []
        elif kinds and len(kinds) == 1:
            pets = [p.model_copy(update={"kind": kinds[0]}) if p.kind not in kinds else p for p in pets]
        objects = []
        for o in scene.objects:
            right = rules.get(("object", canon_name(o.name)))
            if right == "":
                continue
            objects.append(o.model_copy(update={"name": right}) if right else o)
        if pets == scene.pets and objects == scene.objects:
            return scene
        return scene.model_copy(update={"pets": pets, "objects": objects})

    # ---------------------------------------------------------------- corrections

    def rules(self, camera_id: str) -> Dict[tuple, str]:
        return {(r["category"], r["wrong"]): r["right"] for r in
                self.db.execute("SELECT * FROM corrections WHERE camera_id=?", (camera_id,))}

    def corrections(self) -> List[Dict[str, Any]]:
        q = ("SELECT k.*, c.name AS camera FROM corrections k LEFT JOIN cameras c ON c.id=k.camera_id "
             "ORDER BY k.created DESC")
        return [dict(r) for r in self.db.execute(q)]

    def delete_correction(self, cid: int) -> bool:
        cur = self.db.execute("DELETE FROM corrections WHERE id=?", (cid,))
        self.db.commit()
        return cur.rowcount > 0

    def correct_event(self, event_id: int, right: Optional[str], pipeline=None,
                      now: Optional[datetime] = None) -> Dict[str, Any]:
        """The resident says event `event_id` named the wrong thing.

        right = "dog"  -> it was really a dog: every "cat" on that camera becomes "dog", now and later.
        right = None   -> nothing was there: every "cat" event on that camera is removed and
                          "cat" is ignored on that camera from now on.
        """
        e = self.db.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if e is None:
            raise ValueError("that event no longer exists")
        category = next((c for c, kinds in CATEGORIES.items() if e["kind"] in kinds), None)
        if category is None:
            raise ValueError("only pet and object events can be relabelled; remove this one instead")
        wrong = e["subject"]
        if right is None:
            fixed = ""
        elif category == "pet":
            fixed = _pet_kind(right)
            if not _clean(right):
                raise ValueError("say what it really was")
        else:
            fixed = canon_name(_clean(right, 60))
            if not fixed:
                raise ValueError("say what it really was")
        if fixed == wrong:
            raise ValueError(f"it's already called {wrong}")
        cam = e["camera_id"]
        self.db.execute("INSERT INTO corrections(camera_id, category, wrong, right, created) VALUES (?,?,?,?,?) "
                        "ON CONFLICT(camera_id, category, wrong) DO UPDATE SET right=excluded.right, "
                        "created=excluded.created",
                        (cam, category, wrong, fixed, utc_iso(now or datetime.now(timezone.utc))))
        kinds = CATEGORIES[category]
        marks = ",".join("?" * len(kinds))
        rows = self.db.execute(f"SELECT * FROM events WHERE camera_id=? AND subject=? AND kind IN ({marks})",
                               (cam, wrong, *kinds)).fetchall()
        if not fixed:
            self.db.execute(f"DELETE FROM events WHERE camera_id=? AND subject=? AND kind IN ({marks})",
                            (cam, wrong, *kinds))
        else:
            for r in rows:
                self.db.execute("UPDATE events SET subject=?, text=? WHERE id=?",
                                (fixed, event_text(r["kind"], fixed, r["detail"], r["before"], r["after"]), r["id"]))
            if category == "pet":
                self._tidy_pet(cam, fixed)
        self._fix_state(cam, category, wrong, fixed)
        self.db.commit()
        if pipeline is not None:
            pipeline.relabel(cam, category, wrong, fixed)
        return {"camera_id": cam, "category": category, "wrong": wrong, "right": fixed, "events": len(rows)}

    def _tidy_pet(self, cam: str, kind: str) -> None:
        """After a relabel, one animal's flip-flopping (cat appeared, cat left, dog appeared...) leaves
        duplicate arrivals. Keep a consistent appeared/left sequence."""
        present = False
        for r in self.db.execute("SELECT id, kind FROM events WHERE camera_id=? AND subject=? AND kind IN "
                                 "('pet_appeared','pet_left') ORDER BY ts, id", (cam, kind)).fetchall():
            if (r["kind"] == "pet_appeared") == present:
                self.db.execute("DELETE FROM events WHERE id=?", (r["id"],))
            else:
                present = r["kind"] == "pet_appeared"

    def _fix_state(self, cam: str, category: str, wrong: str, fixed: str) -> None:
        r = self.db.execute("SELECT facts FROM state WHERE camera_id=?", (cam,)).fetchone()
        if r is None:
            return
        facts = relabel_facts({tuple(f) for f in json.loads(r["facts"])}, category, wrong, fixed)
        self.db.execute("UPDATE state SET facts=? WHERE camera_id=?", (json.dumps(sorted(map(list, facts))), cam))


def relabel_facts(facts: set, category: str, wrong: str, fixed: str) -> set:
    """Rename (or drop, if fixed == "") one subject in a set of facts, keeping one fact per subject."""
    out, seen = set(), set()
    for f in sorted(facts, key=lambda f: (f[1] != fixed,) + tuple(f)):  # keep an existing fact for the new name
        if f[0] == category and f[1] == wrong:
            if not fixed:
                continue
            f = (f[0], fixed) + tuple(f[2:])
        if f[0] == category:
            if f[1] in seen:
                continue
            seen.add(f[1])
        out.add(f)
    return out
