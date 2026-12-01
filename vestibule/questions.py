"""Questions for the resident: when Vestibule isn't sure, it asks instead of guessing.

A close-up the model can't name with confidence ("something small and dark appeared on the island:
a wallet? a mouse? a phone?") or an exercise it can't name becomes a question in the app. Nothing
is recorded until the resident answers; agents never see a question or a guess. The answer becomes
an ordinary event, and a correction for that camera when the model's best guess was wrong.

The close-up is what the resident needs to answer, so every question keeps one, visible only in the
resident app and deleted once the question is answered or expires. With saved pictures on it's kept
on disk, encrypted with the saved-frames key; with saving off it's kept in memory only (nothing is
written, and a restart forgets it).
"""
from __future__ import annotations

import json
import os
import secrets as pysecrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .memory import Memory, parse_iso, utc_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS questions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, camera_id TEXT NOT NULL, kind TEXT NOT NULL,
  place TEXT, candidates TEXT NOT NULL, file TEXT, ref TEXT, status TEXT NOT NULL DEFAULT 'open',
  answer TEXT, answered TEXT
);
CREATE INDEX IF NOT EXISTS questions_status ON questions(status);
"""
EXT = ".vbq"            # not .vbf: the saved-frames sweep only removes .vbf files it doesn't know
EXPIRE = timedelta(days=3)
REPEAT = timedelta(minutes=30)   # don't ask the same thing about the same spot twice in this long


@dataclass
class Question:
    camera_id: str
    ts: datetime
    kind: str                                   # "object" or "exercise"
    candidates: List[tuple]                     # [(name, confidence 0..1)], best first
    place: str = ""
    image: Optional[bytes] = None               # the close-up (JPEG); on disk only if saved pictures are on
    ref: str = ""                               # what it's about, e.g. a workout set id
    meta: Dict[str, Any] = field(default_factory=dict)


class QuestionStore:
    def __init__(self, memory: Memory, frames=None):
        self.memory, self.db, self.frames = memory, memory.db, frames
        self.db.executescript(SCHEMA)
        try:                                   # a line of context shown with the question (added later)
            self.db.execute("ALTER TABLE questions ADD COLUMN note TEXT")
        except Exception:  # noqa: BLE001  (already there)
            pass
        self._held: Dict[int, bytes] = {}      # close-ups kept in memory while saved pictures are off

    # ------------------------------------------------------------ asking
    def ask(self, q: Question) -> Optional[int]:
        """Store a question unless the same one is already waiting. Returns its id."""
        best = q.candidates[0][0] if q.candidates else ""
        since = utc_iso(q.ts - REPEAT)
        for r in self.db.execute("SELECT id, place, candidates FROM questions WHERE camera_id=? AND kind=? AND ts>=? "
                                 "AND status='open'", (q.camera_id, q.kind, since)):
            prev = json.loads(r["candidates"])
            if r["place"] == q.place and prev and prev[0][0] == best:
                return None
        file = None
        if q.image and self.frames is not None and self.frames.enabled:
            file = pysecrets.token_hex(16) + EXT
            self.frames.dir.mkdir(parents=True, exist_ok=True)
            os.chmod(self.frames.dir, 0o700)
            fd = os.open(self.frames.dir / file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(self.frames.fernet.encrypt(q.image))
        cur = self.db.execute(
            "INSERT INTO questions(ts, camera_id, kind, place, candidates, file, ref, note) VALUES (?,?,?,?,?,?,?,?)",
            (utc_iso(q.ts), q.camera_id, q.kind, q.place,
             json.dumps([[n, round(float(c), 2)] for n, c in q.candidates][:5]), file, q.ref,
             str(q.meta.get("note") or "")[:160]))
        self.db.commit()
        if q.image and file is None:
            self._held[cur.lastrowid] = q.image
        return cur.lastrowid

    # ------------------------------------------------------------ reading
    def open(self) -> List[Dict[str, Any]]:
        self.expire()
        rows = self.db.execute("SELECT q.*, c.name AS camera, c.room AS room FROM questions q "
                               "LEFT JOIN cameras c ON c.id=q.camera_id WHERE q.status='open' ORDER BY q.ts DESC").fetchall()
        return [self._row(r) for r in rows]

    def get(self, qid: int) -> Optional[Dict[str, Any]]:
        r = self.db.execute("SELECT q.*, c.name AS camera, c.room AS room FROM questions q "
                            "LEFT JOIN cameras c ON c.id=q.camera_id WHERE q.id=?", (qid,)).fetchone()
        return self._row(r) if r else None

    def image(self, qid: int) -> Optional[bytes]:
        r = self.db.execute("SELECT file FROM questions WHERE id=? AND status='open'", (qid,)).fetchone()
        if r and not r["file"]:
            return self._held.get(qid)
        if not r or self.frames is None:
            return None
        try:
            return self.frames.fernet.decrypt((self.frames.dir / r["file"]).read_bytes())
        except Exception:  # noqa: BLE001
            return None

    def _row(self, r) -> Dict[str, Any]:
        d = dict(r)
        d["candidates"] = [{"name": n, "confidence": c} for n, c in json.loads(d["candidates"])]
        d["has_image"] = bool(d.pop("file", None)) or (d["status"] == "open" and d["id"] in self._held)
        return d

    # ------------------------------------------------------------ answering
    def close(self, qid: int, answer: Optional[str], status: str = "answered") -> Optional[Dict[str, Any]]:
        q = self.get(qid)
        if q is None or q["status"] != "open":
            return None
        self._drop_file(qid)
        self.db.execute("UPDATE questions SET status=?, answer=?, answered=?, file=NULL WHERE id=?",
                        (status, answer, utc_iso(datetime.now(timezone.utc)), qid))
        self.db.commit()
        return self.get(qid)

    def expire(self, now: Optional[datetime] = None) -> int:
        now = now or datetime.now(timezone.utc)
        old = [r["id"] for r in self.db.execute("SELECT id FROM questions WHERE status='open' AND ts<?",
                                                (utc_iso(now - EXPIRE),))]
        for qid in old:
            self._drop_file(qid)
            self.db.execute("UPDATE questions SET status='expired', file=NULL WHERE id=?", (qid,))
        if old:
            self.db.commit()
        return len(old)

    def _drop_file(self, qid: int) -> None:
        self._held.pop(qid, None)
        r = self.db.execute("SELECT file FROM questions WHERE id=?", (qid,)).fetchone()
        if r and r["file"] and self.frames is not None:
            try:
                (self.frames.dir / r["file"]).unlink()
            except FileNotFoundError:
                pass

    def count_open(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM questions WHERE status='open'").fetchone()[0]
