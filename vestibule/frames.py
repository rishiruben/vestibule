"""Saved key frames: the picture behind an event, for the resident's eyes only.

When something changes (the dog appeared, the keys moved), Vestibule keeps that one frame so the
resident can check what the model saw and fix a wrong label. It is not a video recorder:

- One frame per change, the same downscaled, metadata-free JPEG the local model saw.
- Encrypted on disk (Fernet: AES-128-CBC + HMAC). The key lives in the private secrets file
  (~/.vestibule/secrets.json, mode 600), not next to the frames or in the database.
- Deleted after `retention_days` (default 3), or all at once from the app.
- A frames folder belongs to one database. Its `.owner` file holds that database's store id, and
  only the owning database sweeps files it doesn't know. Another database pointed at the same
  folder (a test, a script, the sample home) deletes only its own frames, never the home's.
- Never saved when a house rule touched the moment, or for a camera or room under a house rule
  (private rooms included). If in doubt, no frame.
- Only the resident app on this machine can open them. Agents can't: no MCP tool, grant or
  setting reaches this store.

Checked frames: when the resident marks what a frame really showed ("Looks right", "it was the
dog", "nothing was there"), that answer is stored as a label. If they turn on `keep_checked`, the
checked frames are kept past the retention window as a private test set, so accuracy can be
measured on this home's own cameras (scripts/eval_home.py). Turning it off lets them expire again.
"""
from __future__ import annotations

import json
import os
import secrets as pysecrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from cryptography.fernet import Fernet, InvalidToken

from . import secrets as secret_store
from .memory import Memory, parse_iso, utc_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS frames (
  observation_id INTEGER PRIMARY KEY REFERENCES observations(id) ON DELETE CASCADE,
  camera_id TEXT NOT NULL, ts TEXT NOT NULL, file TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS frames_ts ON frames(ts);
CREATE TABLE IF NOT EXISTS frame_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS frame_labels (
  observation_id INTEGER NOT NULL REFERENCES observations(id) ON DELETE CASCADE,
  camera_id TEXT NOT NULL, category TEXT NOT NULL, said TEXT NOT NULL, truth TEXT NOT NULL,
  created TEXT NOT NULL, PRIMARY KEY (observation_id, category, said)
);
"""
KEY_NAME = "VESTIBULE_FRAME_KEY"
DEFAULTS = {"enabled": True, "retention_days": 3, "keep_checked": False}
MAX_RETENTION = 30


def _default_dir() -> Path:
    return secret_store.path().parent / "frames"


def _load_or_make_key() -> bytes:
    _, key = secret_store.get(KEY_NAME)
    if not key:
        key = Fernet.generate_key().decode()
        secret_store.put(KEY_NAME, "", key)
    return key.encode()


class FrameStore:
    def __init__(self, memory: Memory, directory: Optional[Path] = None, key: Optional[bytes] = None):
        self.memory = memory
        self.db = memory.db
        self.db.executescript(SCHEMA)
        self.db.commit()
        self.dir = Path(directory) if directory else _default_dir()
        self._key = key
        self._fernet: Optional[Fernet] = None
        self._purged_at: Optional[datetime] = None
        self.purge()

    @property
    def fernet(self) -> Fernet:
        if self._fernet is None:  # the key is only read (or created) once a frame is saved or opened
            self._fernet = Fernet(self._key or _load_or_make_key())
        return self._fernet

    # ---------------------------------------------------------------- settings

    def settings(self) -> Dict[str, Any]:
        s = dict(DEFAULTS)
        for r in self.db.execute("SELECT key, value FROM frame_settings"):
            if not r["key"].startswith("_"):   # internal keys (the store id) aren't settings
                s[r["key"]] = json.loads(r["value"])
        s["saved"] = self.db.execute("SELECT COUNT(*) FROM frames").fetchone()[0]
        s["checked"] = self.db.execute(f"SELECT COUNT(*) FROM frames WHERE {self._CHECKED}").fetchone()[0]
        return s

    def set_settings(self, enabled: Optional[bool] = None, retention_days: Optional[int] = None,
                     keep_checked: Optional[bool] = None) -> Dict[str, Any]:
        if enabled is not None:
            self._set("enabled", bool(enabled))
        if keep_checked is not None:
            self._set("keep_checked", bool(keep_checked))
        if retention_days is not None:
            try:
                days = int(retention_days)
            except (TypeError, ValueError):
                raise ValueError("keep frames for a whole number of days")
            if not 1 <= days <= MAX_RETENTION:
                raise ValueError(f"keep frames for 1 to {MAX_RETENTION} days")
            self._set("retention_days", days)
        return self.settings()

    def _set(self, key: str, value: Any) -> None:
        self.db.execute("INSERT INTO frame_settings(key, value) VALUES (?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))
        self.db.commit()

    @property
    def enabled(self) -> bool:
        return bool(self.settings()["enabled"])

    # ---------------------------------------------------------------- frames

    def save(self, observation_id: int, camera_id: str, ts: datetime, jpeg: bytes) -> bool:
        if not jpeg or not self.enabled:
            return False
        if self._purged_at is None or datetime.now(timezone.utc) - self._purged_at > timedelta(hours=1):
            self.purge()
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        self._claim_dir()
        name = pysecrets.token_hex(16) + ".vbf"  # random name: the file says nothing about when or where
        fd = os.open(self.dir / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(self.fernet.encrypt(jpeg))
        self.db.execute("INSERT OR REPLACE INTO frames(observation_id, camera_id, ts, file) VALUES (?,?,?,?)",
                        (observation_id, camera_id, utc_iso(ts), name))
        self.db.commit()
        return True

    def has(self, observation_id: int) -> bool:
        """Whether load() would find a picture: saved, inside the retention window (or kept), file present."""
        r = self.db.execute("SELECT file, ts FROM frames WHERE observation_id=?", (observation_id,)).fetchone()
        if r is None or (r["ts"] < self._cutoff() and not self._kept(observation_id)):
            return False
        return (self.dir / r["file"]).is_file()

    def load(self, observation_id: int) -> Optional[bytes]:
        r = self.db.execute("SELECT file, ts FROM frames WHERE observation_id=?", (observation_id,)).fetchone()
        if r is None or (r["ts"] < self._cutoff() and not self._kept(observation_id)):
            return None  # past retention: treat as gone even if the hourly purge hasn't run yet
        try:
            return self.fernet.decrypt((self.dir / r["file"]).read_bytes())
        except (OSError, InvalidToken):
            return None

    def purge(self, now: Optional[datetime] = None) -> int:
        """Delete frames past the retention window, and files whose event was deleted."""
        now = now or datetime.now(timezone.utc)
        self._purged_at = now
        cutoff = self._cutoff(now)
        spare = f" AND NOT ({self._CHECKED})" if self.settings()["keep_checked"] else ""
        old = [r["file"] for r in self.db.execute(f"SELECT file FROM frames WHERE ts < ?{spare}", (cutoff,))]
        self.db.execute(f"DELETE FROM frames WHERE ts < ?{spare}", (cutoff,))
        for name in old:                       # expired: these files are ours, delete them by name
            (self.dir / name).unlink(missing_ok=True)
        # a row whose file is gone can never be shown: drop it so the app doesn't offer a broken picture
        gone = [r["observation_id"] for r in self.db.execute("SELECT observation_id, file FROM frames")
                if not (self.dir / r["file"]).is_file()]
        self.db.executemany("DELETE FROM frames WHERE observation_id=?", [(o,) for o in gone])
        self.db.commit()
        n = 0
        if self._owns_dir():                   # files whose event was deleted: only in our own folder
            keep = {r["file"] for r in self.db.execute("SELECT file FROM frames")}
            for p in self.dir.glob("*.vbf"):
                if p.name not in keep:
                    p.unlink(missing_ok=True)
                    n += 1
        return max(n, len(old))

    # A frames folder belongs to the database that first saved into it (see the module docstring).

    @property
    def store_id(self) -> str:
        r = self.db.execute("SELECT value FROM frame_settings WHERE key='_store_id'").fetchone()
        if r:
            return json.loads(r["value"])
        sid = pysecrets.token_hex(16)
        self._set("_store_id", sid)
        return sid

    def _owns_dir(self) -> bool:
        try:
            return (self.dir / ".owner").read_text().strip() == self.store_id
        except OSError:
            return False

    def _claim_dir(self) -> None:
        owner = self.dir / ".owner"
        if owner.exists():
            return
        try:
            fd = os.open(owner, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:   # another process claimed it first
            return
        with os.fdopen(fd, "w") as f:
            f.write(self.store_id)

    def _cutoff(self, now: Optional[datetime] = None) -> str:
        now = now or datetime.now(timezone.utc)
        return utc_iso(now - timedelta(days=int(self.settings()["retention_days"])))

    def delete_all(self) -> int:
        files = [r["file"] for r in self.db.execute("SELECT file FROM frames")]
        self.db.execute("DELETE FROM frames")
        self.db.commit()
        for name in files:
            (self.dir / name).unlink(missing_ok=True)
        if self._owns_dir():
            for p in self.dir.glob("*.vbf"):
                p.unlink(missing_ok=True)
        return len(files)

    def delete_camera(self, camera_id: str) -> int:
        """Every saved frame of one camera (it's being removed)."""
        files = [r["file"] for r in self.db.execute("SELECT file FROM frames WHERE camera_id=?", (camera_id,))]
        self.db.execute("DELETE FROM frames WHERE camera_id=?", (camera_id,))
        self.db.commit()
        for name in files:
            (self.dir / name).unlink(missing_ok=True)
        return len(files)

    # ---------------------------------------------------------------- checked frames (labels)

    _CHECKED = "observation_id IN (SELECT observation_id FROM frame_labels)"

    def _kept(self, observation_id: int) -> bool:
        return bool(self.settings()["keep_checked"]) and self.db.execute(
            "SELECT 1 FROM frame_labels WHERE observation_id=?", (observation_id,)).fetchone() is not None

    def label(self, observation_id: int, camera_id: str, category: str, said: str, truth: str,
              now: Optional[datetime] = None) -> None:
        """The resident's answer for what this frame really showed (truth "" = nothing was there)."""
        self.db.execute("INSERT INTO frame_labels(observation_id, camera_id, category, said, truth, created) "
                        "VALUES (?,?,?,?,?,?) ON CONFLICT(observation_id, category, said) DO UPDATE SET "
                        "truth=excluded.truth, created=excluded.created",
                        (observation_id, camera_id, category, said, truth, utc_iso(now or datetime.now(timezone.utc))))
        self.db.commit()

    def is_checked(self, observation_id: int, category: str) -> bool:
        """Any answer for this frame and category (a fix renames the entry, so match the frame, not the label)."""
        return self.db.execute("SELECT 1 FROM frame_labels WHERE observation_id=? AND category=?",
                               (observation_id, category)).fetchone() is not None

    def labels(self) -> List[Dict[str, Any]]:
        """Checked frames whose picture is still here: the home test set."""
        q = ("SELECT l.*, f.ts FROM frame_labels l JOIN frames f ON f.observation_id = l.observation_id "
             "ORDER BY f.ts")
        return [dict(r) for r in self.db.execute(q)]

    def label_stats(self) -> Dict[str, Any]:
        """How often what was logged matched what the resident says was there."""
        out: Dict[str, Any] = {"checked": 0, "right": 0, "by_category": {}}
        for r in self.db.execute("SELECT category, COUNT(*) n, SUM(said = truth) ok FROM frame_labels GROUP BY category"):
            out["by_category"][r["category"]] = {"checked": r["n"], "right": r["ok"] or 0}
            out["checked"] += r["n"]
            out["right"] += r["ok"] or 0
        return out

    def oldest(self) -> Optional[datetime]:
        r = self.db.execute("SELECT MIN(ts) FROM frames").fetchone()[0]
        return parse_iso(r) if r else None
