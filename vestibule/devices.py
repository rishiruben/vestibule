"""Your other devices: use the app from a phone or laptop, not only on the computer Vestibule runs on.

By default the app answers only on this computer. A device is let in with a one-time code (ten
minutes, single use), shown in the app as a QR code or printed by `vestibule device add`. The device
gets a cookie that only this app's pages can use, and stays signed in until you remove it here.

Only over HTTPS: what the app shows shouldn't cross the home network in the clear. `vestibule start
--phone` serves it with a certificate made on this computer.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .connect import ALPHABET
from .memory import Memory, parse_iso, utc_iso

COOKIE = "__Host-vestibule"
CODE_LIFE = timedelta(minutes=10)
IDLE = timedelta(days=90)          # a device not used for this long has to sign in again

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
  created TEXT NOT NULL, last_seen TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS device_codes (code_hash TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', expires TEXT NOT NULL);
"""


def _h(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _code(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(s).upper())


def device_name(user_agent: str) -> str:
    """'iPhone', 'Mac, Safari'... from what the browser says about itself."""
    ua = user_agent or ""
    what = next((n for k, n in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android phone"), ("Macintosh", "Mac"),
                                ("Windows", "Windows PC"), ("CrOS", "Chromebook"), ("Linux", "Linux computer")) if k in ua), "Device")
    browser = next((n for k, n in (("Edg/", "Edge"), ("Firefox/", "Firefox"), ("Chrome/", "Chrome"), ("Safari/", "Safari")) if k in ua), "")
    return f"{what}, {browser}" if browser else what


class Devices:
    def __init__(self, memory: Memory):
        self.db = memory.db
        self.db.executescript(SCHEMA)
        self.db.commit()
        self._misses: List[datetime] = []

    def new_code(self, name: str = "", now: Optional[datetime] = None) -> str:
        now = now or datetime.now(timezone.utc)
        self.db.execute("DELETE FROM device_codes WHERE expires < ?", (utc_iso(now),))
        code = "".join(secrets.choice(ALPHABET) for _ in range(10))
        self.db.execute("INSERT INTO device_codes(code_hash, name, expires) VALUES (?,?,?)",
                        (_h(code), str(name).strip()[:40], utc_iso(now + CODE_LIFE)))
        self.db.commit()
        return f"{code[:5]}-{code[5:]}"

    def sign_in(self, code: str, user_agent: str = "", now: Optional[datetime] = None) -> Optional[str]:
        """Use up a code. Returns the device's token once, or None. Slows down after ten wrong codes."""
        now = now or datetime.now(timezone.utc)
        self._misses = [m for m in self._misses if now - m < timedelta(minutes=10)]
        if len(self._misses) >= 10:
            raise ValueError("too many wrong codes. Wait ten minutes and try again")
        h = _h(_code(code))
        r = self.db.execute("SELECT * FROM device_codes WHERE code_hash=?", (h,)).fetchone()
        self.db.execute("DELETE FROM device_codes WHERE code_hash=? OR expires < ?", (h, utc_iso(now)))
        if r is None or parse_iso(r["expires"]) < now:
            self.db.commit()
            self._misses.append(now)
            return None
        token = secrets.token_urlsafe(32)
        t = utc_iso(now)
        self.db.execute("INSERT INTO devices(name, token_hash, created, last_seen) VALUES (?,?,?,?)",
                        (r["name"] or device_name(user_agent), _h(token), t, t))
        self.db.commit()
        return token

    def check(self, token: str, now: Optional[datetime] = None) -> Optional[int]:
        """The signed-in device behind a cookie, or None."""
        if not token:
            return None
        now = now or datetime.now(timezone.utc)
        r = self.db.execute("SELECT id, last_seen FROM devices WHERE token_hash=?", (_h(token),)).fetchone()
        if r is None:
            return None
        seen = parse_iso(r["last_seen"])
        if now - seen > IDLE:
            self.remove(r["id"])
            return None
        if now - seen > timedelta(minutes=5):      # not a write for every request
            self.db.execute("UPDATE devices SET last_seen=? WHERE id=?", (utc_iso(now), r["id"]))
            self.db.commit()
        return int(r["id"])

    def list(self) -> List[Dict[str, Any]]:
        return [dict(r) for r in self.db.execute("SELECT id, name, created, last_seen FROM devices ORDER BY last_seen DESC, id DESC")]

    def rename(self, device_id: int, name: str) -> bool:
        cur = self.db.execute("UPDATE devices SET name=? WHERE id=?", (str(name).strip()[:40] or "Device", device_id))
        self.db.commit()
        return cur.rowcount > 0

    def remove(self, device_id: int) -> bool:
        cur = self.db.execute("DELETE FROM devices WHERE id=?", (device_id,))
        self.db.commit()
        return cur.rowcount > 0
