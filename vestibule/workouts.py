"""Workout sets: rep counts and form checks from the workout page, reviewed by the local models.

Pose tracking and rep counting run in the browser on the device filming the workout
(static/repcore.mjs). When a set ends, the page sends its summary (exercise, reps, per-rep form
flags, landmarks) and up to MAX_FRAMES still frames: the deepest point of flagged reps, plus one
clean rep for comparison. Then, on this computer:

1. the local vision model looks at one frame and names the exercise, as a check on the pose-based
   guess, and
2. the local text model writes a few sentences of coaching from the measured numbers only.

Frames are re-encoded without metadata, encrypted with the saved-frames key, deleted on the same
schedule as saved frames (the numbers and coaching stay), and only the resident app can open them.
Agents with the "workouts" kind get text: exercise, reps, form issues and the coaching.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import secrets as pysecrets
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx
from PIL import Image, ImageOps

from .frames import FrameStore
from .llm import LLMConfig, chat
from .memory import Memory, parse_iso, utc_iso
from .privacy import Provenance, check_frame_destination
from .vlm import VLMConfig

SCHEMA = """
CREATE TABLE IF NOT EXISTS workout_sets (
  id INTEGER PRIMARY KEY AUTOINCREMENT, started TEXT NOT NULL, ended TEXT NOT NULL, camera_id TEXT,
  exercise TEXT NOT NULL, reps INTEGER NOT NULL, form INTEGER, seconds REAL NOT NULL, summary TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'saved', seen_as TEXT, seen_model TEXT, coach TEXT, coach_model TEXT
);
CREATE INDEX IF NOT EXISTS workout_sets_started ON workout_sets(started);
CREATE TABLE IF NOT EXISTS workout_frames (
  set_id INTEGER NOT NULL REFERENCES workout_sets(id) ON DELETE CASCADE, rep INTEGER NOT NULL,
  kind TEXT NOT NULL, file TEXT NOT NULL, landmarks TEXT NOT NULL, width INTEGER, height INTEGER,
  PRIMARY KEY (set_id, rep)
);
"""
EXERCISES = {"squat": "Squat", "pushup": "Push-up", "curl": "Bicep curl", "lunge": "Lunge"}
MAX_FRAMES = 6
MAX_FRAME_BYTES = 600_000
MAX_REPS = 300
EXT = ".hbw"  # not .hbf: the saved-frames purge removes .hbf files it doesn't know

SEEN_PROMPT = ("Look at the person in this picture. What exercise are they doing? Reply with only the exercise's usual "
               "name, in at most five words.")
NAME_SURE = 0.85
NAME_MARGIN = 0.10     # the winner must be clearly ahead of the next different name, or the resident is asked
_HELD = re.compile(r"\b(plank|hold|holding|stretch|stretching|wall sit|isometric|static)\b", re.I)
NAME_QUESTIONS = ("Is the person doing {}?", "Is the exercise in this picture {}?", "Would a trainer call this exercise {}?")
ALT_PROMPT = ("This picture shows two moments of one rep of an exercise, side by side. List 4 exercises it could be, "
              'most likely first. Reply only with JSON: {"items": [str]}')
PAIR_PROMPT = ("This picture shows two moments of one rep of an exercise, side by side. What exercise is the person doing? "
               "Reply with only the exercise's usual name, in at most five words.")
COACH_SYSTEM = ("You are a strength coach reviewing one set. Reply with exactly two sentences, using ONLY the "
                "measurements. Sentence 1: what went well, with the numbers given. Sentence 2: the main form problem and "
                "how to fix it, naming the reps; if there was no problem, a cue to keep doing. Never add plans, future "
                "sets, benefits, feelings or numbers that aren't in the measurements.")
COACH_EXAMPLE = [
    {"role": "user", "content": "Measurements:\n- Exercise: Push-up\n- Reps counted: 10\n- Reps with no form problem: 7 of 10\n"
                                "- Average time per rep: 1.6 seconds\n- Hips sagging: tighten your core: reps 4, 8, 9"},
    {"role": "assistant", "content": "Seven of your ten push-ups were clean, at a steady 1.6 seconds each. Your hips sagged on reps 4, 8 "
                                     "and 9, so brace your core and keep a straight line from shoulders to heels."},
]


def _jpeg(data: bytes, max_side: int = 640) -> tuple[bytes, int, int]:
    """Re-encode: drops metadata, caps the size, refuses anything that isn't an image."""
    with Image.open(io.BytesIO(data)) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        if im.width >= 2 * im.height:      # a rep's two ends side by side: keep each half as large as a single frame
            max_side *= 2
        im.thumbnail((max_side, max_side))
        out = io.BytesIO()
        im.save(out, format="JPEG", quality=82)
        return out.getvalue(), im.width, im.height


def _name(text: str) -> Optional[str]:
    """The vision model's name for an exercise, tidied: 'Seated leg extension.' -> 'Seated leg extension'."""
    t = re.sub(r"[*_`\"]", "", text or "").strip().splitlines()[0] if (text or "").strip() else ""
    prefix = re.compile(r"^(the person is|the person|they are|he is|she is|this is|it is|doing|performing|a|an)\s+", re.I)
    t = t.strip()
    while prefix.match(t):
        t = prefix.sub("", t, count=1)
    t = re.sub(r"\s+(exercises?|workout)$", "", t.strip(" .:!"), flags=re.I)
    if not t or len(t) > 60 or len(t.split()) > 6:
        return None
    return t[0].upper() + t[1:]


def _seen_as(text: str) -> str:
    t = text.lower()
    for key, words in (("pushup", ("push-up", "push up", "pushup", "press-up")), ("curl", ("curl",)),
                       ("lunge", ("lunge",)), ("squat", ("squat",))):
        if any(w in t for w in words):
            return key
    return "other"


class WorkoutStore:
    def __init__(self, memory: Memory, frames: FrameStore, boundaries=None, questions=None):
        self.memory = memory
        self.db = memory.db
        self.frames = frames
        self.boundaries = boundaries
        self.questions = questions      # an exercise it can't name with confidence becomes a question
        self.db.executescript(SCHEMA)
        self.db.commit()

    # ---------------------------------------------------------------- saving a set

    def save(self, payload: Dict[str, Any], camera_id: Optional[str] = None, now: Optional[datetime] = None) -> int:
        now = now or datetime.now(timezone.utc)
        s = payload.get("summary") or {}
        ex = s.get("exercise")
        if ex not in EXERCISES:
            ex = "other"    # counted by how the body repeats; the local vision model names it in review()
        reps = s.get("reps") or []
        if not isinstance(reps, list) or len(reps) > MAX_REPS or int(s.get("count", -1)) != len(reps):
            raise ValueError("the rep list doesn't match the count")
        if camera_id and self.boundaries is not None and self.boundaries.recording_blocked(camera_id, now):
            raise ValueError("a house rule says nothing from this camera is recorded right now")
        seconds = max(0.0, min(float(s.get("seconds") or 0), 4 * 3600))
        started = now.timestamp() - seconds
        clean = {"exercise": ex, "label": EXERCISES.get(ex, "Exercise"), "count": len(reps),
                 "counter": "known" if ex in EXERCISES else "any",
                 "form": None if s.get("form") is None else max(0, min(100, int(s["form"]))),
                 "seconds": seconds, "pose_coverage": float(s.get("pose_coverage") or 0),
                 "issues": [{"id": str(i.get("id"))[:20], "say": str(i.get("say"))[:120],
                             "reps": [int(n) for n in (i.get("reps") or [])][:MAX_REPS]} for i in (s.get("issues") or [])][:10],
                 "reps": [{"n": int(r.get("n")), "t": int(r.get("t", 0)), "bottom_t": int(r.get("bottom_t", 0)),
                           "depth": None if r.get("depth") is None else int(r["depth"]),   # none from the general counter
                           "rom": round(float(r.get("rom") or 0), 2),
                           "flags": [{"id": str(f.get("id"))[:20], "say": str(f.get("say"))[:120],
                                      "joints": [int(j) for j in (f.get("joints") or [])][:6],
                                      "value": f.get("value") if isinstance(f.get("value"), (int, float)) else None}
                                     for f in (r.get("flags") or [])][:6]} for r in reps],
                 "version": str(s.get("version") or "")[:12]}
        cur = self.db.execute(
            "INSERT INTO workout_sets(started, ended, camera_id, exercise, reps, form, seconds, summary) VALUES (?,?,?,?,?,?,?,?)",
            (utc_iso(datetime.fromtimestamp(started, timezone.utc)), utc_iso(now), camera_id, ex, len(reps), clean["form"],
             seconds, json.dumps(clean)))
        set_id = cur.lastrowid
        rep_numbers = {r["n"] for r in clean["reps"]}
        for f in (payload.get("frames") or [])[:MAX_FRAMES]:
            try:
                rep = int(f.get("rep"))
                raw = base64.b64decode(str(f.get("jpeg", "")).split(",")[-1], validate=False)
                if rep not in rep_numbers or not raw or len(raw) > MAX_FRAME_BYTES:
                    continue
                jpeg, w, h = _jpeg(raw)
                lm = [{"x": round(float(p["x"]), 4), "y": round(float(p["y"]), 4), "v": round(float(p.get("visibility", p.get("v", 1))), 2)}
                      for p in (f.get("landmarks") or [])][:33]
            except Exception:  # noqa: BLE001 - a bad frame is skipped, the set still counts
                continue
            self._write_frame(set_id, rep, "flag" if f.get("kind") == "flag" else "good", jpeg, lm, w, h)
        self.db.commit()
        return set_id

    def _write_frame(self, set_id: int, rep: int, kind: str, jpeg: bytes, lm: list, w: int, h: int) -> None:
        d = self.frames.dir
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
        name = pysecrets.token_hex(16) + EXT
        fd = os.open(d / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(self.frames.fernet.encrypt(jpeg))
        self.db.execute("INSERT OR REPLACE INTO workout_frames(set_id, rep, kind, file, landmarks, width, height) VALUES (?,?,?,?,?,?,?)",
                        (set_id, rep, kind, name, json.dumps(lm), w, h))

    # ---------------------------------------------------------------- reading

    def _row(self, r) -> Dict[str, Any]:
        d = dict(r)
        d["summary"] = json.loads(d["summary"])
        seen = d.get("seen_as")
        # Worth a note only when a known exercise was counted and the vision model saw a different one.
        d["seen_note"] = seen if (d["exercise"] in EXERCISES and seen and _seen_as(seen) not in ("other", d["exercise"])) else None
        return d

    def list(self, since: Optional[datetime] = None, limit: int = 50) -> List[Dict[str, Any]]:
        q, args = "SELECT * FROM workout_sets", []
        if since is not None:
            q += " WHERE started >= ?"
            args.append(utc_iso(since))
        q += " ORDER BY started DESC LIMIT ?"
        args.append(limit)
        return [self._row(r) for r in self.db.execute(q, args)]

    def get(self, set_id: int) -> Optional[Dict[str, Any]]:
        r = self.db.execute("SELECT * FROM workout_sets WHERE id=?", (set_id,)).fetchone()
        if r is None:
            return None
        out = self._row(r)
        cutoff = self.frames._cutoff()
        out["frames"] = [{"rep": f["rep"], "kind": f["kind"], "landmarks": json.loads(f["landmarks"]),
                          "width": f["width"], "height": f["height"]}
                         for f in self.db.execute("SELECT * FROM workout_frames WHERE set_id=? ORDER BY rep", (set_id,))
                         if out["ended"] >= cutoff]
        return out

    def frame(self, set_id: int, rep: int) -> Optional[bytes]:
        r = self.db.execute("SELECT f.file, s.ended FROM workout_frames f JOIN workout_sets s ON s.id=f.set_id "
                            "WHERE f.set_id=? AND f.rep=?", (set_id, rep)).fetchone()
        if r is None or r["ended"] < self.frames._cutoff():
            return None
        try:
            return self.frames.fernet.decrypt((self.frames.dir / r["file"]).read_bytes())
        except Exception:  # noqa: BLE001
            return None

    def delete(self, set_id: int) -> bool:
        files = [r["file"] for r in self.db.execute("SELECT file FROM workout_frames WHERE set_id=?", (set_id,))]
        cur = self.db.execute("DELETE FROM workout_sets WHERE id=?", (set_id,))
        self.db.commit()
        for f in files:
            (self.frames.dir / f).unlink(missing_ok=True)
        return cur.rowcount > 0

    def purge(self) -> int:
        """Delete workout frames past the saved-frames retention window (numbers and coaching stay)."""
        cutoff = self.frames._cutoff()
        old = self.db.execute("SELECT f.set_id, f.rep, f.file FROM workout_frames f JOIN workout_sets s ON s.id=f.set_id "
                              "WHERE s.ended < ?", (cutoff,)).fetchall()
        for r in old:
            (self.frames.dir / r["file"]).unlink(missing_ok=True)
            self.db.execute("DELETE FROM workout_frames WHERE set_id=? AND rep=?", (r["set_id"], r["rep"]))
        self.db.commit()
        return len(old)

    # ---------------------------------------------------------------- review by the local models

    async def review(self, set_id: int, vlm: Optional[VLMConfig] = None, llm: Optional[LLMConfig] = None) -> Dict[str, Any]:
        s = self.get(set_id)
        if s is None:
            raise ValueError("no such set")
        self.db.execute("UPDATE workout_sets SET status='reviewing' WHERE id=?", (set_id,))
        self.db.commit()
        summary = s["summary"]
        seen, seen_model = None, None
        pick = next((f for f in s["frames"] if f["kind"] == "good"), s["frames"][0] if s["frames"] else None)
        img = self.frame(set_id, pick["rep"]) if pick else None
        cfg = vlm or VLMConfig.from_env()
        if img is not None and summary.get("exercise") in EXERCISES:
            seen, seen_model = await self._ask_vision(img, cfg, SEEN_PROMPT)
        elif img is not None:
            # No list of exercises: the model's own name and its alternatives, each scored with a yes/no
            # confidence on the picture. A sure winner names the set; otherwise the resident is asked.
            scored, seen_model = await self._name_by_confidence(img, cfg)
            if scored and scored[0][1] >= NAME_SURE and (len(scored) < 2 or scored[0][1] - scored[1][1] >= NAME_MARGIN):
                seen = scored[0][0]
                summary["label"] = seen
            elif scored and self.questions is not None:
                from .questions import Question
                self.questions.ask(Question(s.get("camera_id") or "workout", parse_iso(s["started"]), "exercise",
                                            scored, image=img, ref=str(set_id)))
        coach, coach_model = await self._coach(summary, seen if summary.get("exercise") in EXERCISES else None,
                                               llm or LLMConfig.from_env())
        self.db.execute("UPDATE workout_sets SET status='done', seen_as=?, seen_model=?, coach=?, coach_model=?, summary=? "
                        "WHERE id=?", (seen, seen_model, coach, coach_model, json.dumps(summary), set_id))
        self.db.commit()
        return self.get(set_id)

    async def _name_by_confidence(self, jpeg: bytes, cfg: VLMConfig) -> tuple:
        """[(name, confidence)], best first, and the model used."""
        from .vlm import ask_images, yes_prob
        first, model = await self._ask_vision(jpeg, cfg, PAIR_PROMPT)
        alts = await ask_images([jpeg], ALT_PROMPT, provenance=Provenance.HOME, config=cfg)
        names, seen = [], set()
        for n in ([first] if first else []) + [str(x) for x in ((alts or {}).get("items") or []) if x]:
            t = _name(n)
            if t and t.lower() not in seen:
                seen.add(t.lower()); names.append(t)
        scored = []
        for n in names[:5]:
            # Three wordings, averaged: one wording's quirks don't decide the name.
            ps = [await yes_prob([jpeg], q.format(n.lower()), provenance=Provenance.HOME, config=cfg) for q in NAME_QUESTIONS]
            ps = [p for p in ps if p is not None]
            scored.append((n, round(sum(ps) / len(ps), 2) if ps else 0.0))
        scored.sort(key=lambda x: -x[1])
        return _distinct_names(scored), model

    def rename(self, set_id: int, name: str) -> None:
        """The resident named the exercise."""
        s = self.get(set_id)
        if s is None:
            return
        summary = s["summary"]
        summary["label"] = name
        self.db.execute("UPDATE workout_sets SET seen_as=?, summary=? WHERE id=?", (name, json.dumps(summary), set_id))
        self.db.commit()

    async def _ask_vision(self, jpeg: bytes, cfg: VLMConfig, prompt: str = SEEN_PROMPT) -> tuple[Optional[str], Optional[str]]:
        base = cfg.base_url.rstrip("/")
        check_frame_destination(Provenance.HOME, base)  # a workout frame is a home frame
        body = {"model": cfg.model, "temperature": 0, "max_tokens": 20, **cfg.extra_body,
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}}]}]}
        try:
            async with httpx.AsyncClient(timeout=cfg.timeout, follow_redirects=False) as http:
                r = await http.post(f"{base}/chat/completions", json=body, headers={"Authorization": f"Bearer {cfg.api_key}"})
                r.raise_for_status()
                data = r.json()
        except Exception:  # noqa: BLE001
            return None, None
        text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        return _name(text), (data.get("model") or cfg.model)

    async def _coach(self, summary: Dict[str, Any], seen: Optional[str], cfg: LLMConfig) -> tuple[str, Optional[str]]:
        facts = coach_facts(summary, seen)
        fallback = plain_summary(summary)
        if not cfg.model:
            return fallback, None
        cfg = LLMConfig(**{**cfg.__dict__, "temperature": 0.0, "max_tokens": 160})
        reply = await chat([{"role": "system", "content": COACH_SYSTEM}, *COACH_EXAMPLE,
                            {"role": "user", "content": "Measurements:\n" + "\n".join(f"- {f}" for f in facts)}], cfg)
        if not reply.ok or not reply.text.strip():
            return fallback, None
        text = re.sub(r"\s+", " ", reply.text).strip()
        sentences = re.split(r"(?<=[.!?])\s+", text)
        text = " ".join(sentences[:2])  # two sentences asked for; small models sometimes keep going with plans
        return text, reply.model


def coach_facts(summary: Dict[str, Any], seen: Optional[str] = None) -> List[str]:
    reps = summary.get("reps") or []
    out = [f"Exercise: {summary.get('label')}", f"Reps counted: {summary.get('count')}"]
    if reps:
        out.append(f"Reps with no form problem: {sum(1 for r in reps if not r['flags'])} of {len(reps)}")
        if len(reps) > 1:
            gaps = [b["t"] - a["t"] for a, b in zip(reps, reps[1:])]
            out.append(f"Average time per rep: {sum(gaps) / len(gaps) / 1000:.1f} seconds")
    for i in summary.get("issues") or []:
        out.append(f"{i['say']}: reps {', '.join(map(str, i['reps']))}")
    if not summary.get("issues"):
        out.append("No form problems were detected")
    if seen and _seen_as(seen) not in ("other", summary.get("exercise")):
        out.append(f"Note: from one still frame it looked more like {seen.lower()}")
    return out


def plain_summary(summary: Dict[str, Any]) -> str:
    """Deterministic text, used when no model is available and at 'summary' detail for agents."""
    n, label = summary.get("count", 0), (summary.get("label") or "rep").lower()
    if label == "exercise":
        label = "rep"
    s = f"{n} {label}{'' if n == 1 else 's'}"
    issues = summary.get("issues") or []
    if not issues:
        return s + ", no form problems detected."
    parts = [f"{i['say'].split(':')[0].lower()} on rep{'s' if len(i['reps']) > 1 else ''} {', '.join(map(str, i['reps']))}" for i in issues]
    return s + ". " + "; ".join(parts).capitalize() + "."


def _stems(name: str) -> set:
    out = set()
    for w in re.findall(r"[a-z]+", name.lower()):
        w = re.sub(r"ing$", "", w) if len(w) > 5 else w
        w = w[:-1] if len(w) > 3 and w[-1] == w[-2] else w          # squatting -> squat
        out.add(re.sub(r"e?s$", "", w) if len(w) > 3 else w)        # curls -> curl, ups -> up
    return out


def _distinct_names(scored: List[tuple]) -> List[tuple]:
    """Exercise names scored best first, minus held poses (reps were counted, so it moved: a push-up is
    not a plank). Wordings of one exercise are merged under the plainest of them with the best score:
    "Goblet squat" and "Squatting down" are both a squat, and "Squat" is right whichever it was."""
    out: List[list] = []
    for n, p in scored:
        if _HELD.search(n):
            continue
        m = re.match(r"^([a-z]+?)(\w)?\2?ing (up|down)$", n.strip().lower())
        if m:                                              # "Squatting down" -> "Squat"
            n = (m.group(1) + (m.group(2) or "")).capitalize()
        st = _stems(n)
        for e in out:
            if st <= _stems(e[0]) or _stems(e[0]) <= st:
                if len(st) < len(_stems(e[0])):
                    e[0] = n
                e[1] = max(e[1], p)
                break
        else:
            out.append([n, p])
    return sorted([(n, p) for n, p in out], key=lambda x: -x[1])
