"""Inputs beyond cameras: email (Gmail or any IMAP mailbox), Google Drive, and local folders.

Vestibule reads them on this computer, keeps a local copy, and lets an agent search and read them
only under the rule the resident picked for that agent and source:

  send    the text goes as it is (your house-rule words are still replaced with [removed])
  redact  the text goes word for word, with the details you chose replaced by [removed]; a document
          the local model couldn't fully check is held back
  block   the agent can't see the source at all (the default for every agent and source)

A blocked or held-back document looks exactly like one that doesn't exist, the same way a private
room looks like a room without a camera. Search runs on the text the agent would get, so searching
for a removed word finds nothing.

Reading is read-only everywhere: IMAP opens the mailbox read-only and fetches with BODY.PEEK (no
"read" flags change), Drive uses the drive.readonly scope, and folders are only listed and read.
Passwords and tokens come from environment variables, the private secrets file the app writes, or a
file path, never from the database.
"""
from __future__ import annotations

import email
import email.policy
import hashlib
import html
import imaplib
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

import httpx

from . import secrets as secrets_store
from .memory import parse_iso
from .memory import utc_iso as iso
from .text_redact import DETAILS, AskFn, redact

SOURCES: Dict[str, str] = {"gmail": "Email", "drive": "Google Drive", "files": "Local files"}
ACTIONS = ("send", "redact", "block")
TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".eml", ".html", ".htm", ".rtf", ".log"}
MAX_BODY = 200_000       # characters kept per document
MAX_FILE_BYTES = 2_000_000
READ_CHARS = 8_000       # characters an agent gets per read_document call

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
  uid TEXT PRIMARY KEY, source TEXT NOT NULL, ext_id TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
  author TEXT NOT NULL DEFAULT '', ts TEXT NOT NULL, body TEXT NOT NULL, sha TEXT NOT NULL,
  fetched_at TEXT NOT NULL, UNIQUE(source, ext_id)
);
CREATE INDEX IF NOT EXISTS documents_ts ON documents(source, ts);
CREATE TABLE IF NOT EXISTS document_redactions (
  uid TEXT NOT NULL, key TEXT NOT NULL, ok INTEGER NOT NULL, title TEXT, author TEXT, body TEXT,
  found TEXT NOT NULL DEFAULT '{}', error TEXT NOT NULL DEFAULT '', PRIMARY KEY(uid, key)
);
CREATE TABLE IF NOT EXISTS source_rules (
  grant_id TEXT NOT NULL, source TEXT NOT NULL, action TEXT NOT NULL, PRIMARY KEY(grant_id, source)
);
CREATE TABLE IF NOT EXISTS source_settings (
  source TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0, config TEXT NOT NULL DEFAULT '{}',
  last_sync TEXT, last_result TEXT NOT NULL DEFAULT ''
);
"""


@dataclass
class Doc:
    ext_id: str
    title: str
    author: str
    ts: datetime
    body: str


# ---------------------------------------------------------------------------- text helpers

_TAG = re.compile(r"(?is)<(script|style)\b.*?</\1>|<[^>]+>")


def html_to_text(s: str) -> str:
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</tr>|</h\d>", "\n", s)
    s = html.unescape(_TAG.sub(" ", s))
    return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\n\s*\n\s*\n+", "\n\n", s)).strip()


def parse_email(raw: bytes) -> Tuple[str, str, Optional[datetime], str]:
    """Subject, sender, date and plain text of an RFC 822 message (HTML-only mail is converted)."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    body = msg.get_body(preferencelist=("plain", "html"))
    text = ""
    if body is not None:
        try:
            text = body.get_content()
        except (LookupError, UnicodeDecodeError):
            text = body.get_payload(decode=True).decode("utf-8", "replace") if body.get_payload(decode=True) else ""
        if body.get_content_type() == "text/html":
            text = html_to_text(text)
    try:
        when = parsedate_to_datetime(msg["date"]) if msg["date"] else None
        if when is not None and when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        when = None
    return str(msg["subject"] or "(no subject)"), str(msg["from"] or ""), when, text.strip()


# ---------------------------------------------------------------------------- connectors

class FolderSource:
    """Text files in a folder (and its subfolders). Hidden files and folders are skipped."""

    def __init__(self, folder: str, *, suffixes: Iterable[str] = TEXT_SUFFIXES):
        self.folder = Path(folder).expanduser()
        self.suffixes = {s.lower() for s in suffixes}

    def fetch(self, since: Optional[datetime]) -> Iterator[Doc]:
        if not self.folder.is_dir():
            raise FileNotFoundError(f"folder not found: {self.folder}")
        for p in sorted(self.folder.rglob("*")):
            rel = p.relative_to(self.folder)
            if any(part.startswith(".") for part in rel.parts) or not p.is_file() or p.is_symlink():
                continue
            if p.suffix.lower() not in self.suffixes or p.stat().st_size > MAX_FILE_BYTES:
                continue
            mtime = datetime.fromtimestamp(p.stat().st_mtime, timezone.utc)
            if since and mtime < since:
                continue
            raw = p.read_bytes()
            if p.suffix.lower() == ".eml":
                subject, sender, when, text = parse_email(raw)
                yield Doc(str(rel), subject, sender, when or mtime, text)
                continue
            text = raw.decode("utf-8", "replace")
            if p.suffix.lower() in (".html", ".htm"):
                text = html_to_text(text)
            yield Doc(str(rel), p.name, "", mtime, text)


class ImapSource:
    """Recent mail from an IMAP mailbox. For Gmail: imap.gmail.com with an app password."""

    def __init__(self, host: str, user: str, password: str, *, mailbox: str = "INBOX", days: int = 14,
                 limit: int = 300, imap_factory: Callable[[str], Any] = imaplib.IMAP4_SSL):
        self.host, self.user, self.password = host, user, password
        self.mailbox, self.days, self.limit = mailbox, days, limit
        self.imap_factory = imap_factory

    def fetch(self, since: Optional[datetime]) -> Iterator[Doc]:
        start = max(since or datetime.min.replace(tzinfo=timezone.utc),
                    datetime.now(timezone.utc) - timedelta(days=self.days))
        m = self.imap_factory(self.host)
        try:
            m.login(self.user, self.password)
            typ, _ = m.select(self.mailbox, readonly=True)  # read-only: nothing is marked as read
            if typ != "OK":
                raise RuntimeError(f"can't open mailbox {self.mailbox}")
            typ, data = m.uid("SEARCH", None, "SINCE", start.strftime("%d-%b-%Y"))
            uids = (data[0] or b"").split()[-self.limit:] if typ == "OK" else []
            for uid in uids:
                typ, parts = m.uid("FETCH", uid, "(BODY.PEEK[])")
                raw = next((p[1] for p in parts or [] if isinstance(p, tuple) and len(p) > 1), None)
                if typ != "OK" or raw is None:
                    continue
                subject, sender, when, text = parse_email(raw)
                yield Doc(f"{self.mailbox}:{uid.decode()}", subject, sender, when or datetime.now(timezone.utc), text)
        finally:
            try:
                m.logout()
            except Exception:  # noqa: BLE001
                pass


class DriveSource:
    """Google Docs and text files from Google Drive, read with a drive.readonly OAuth token.

    The token file is JSON with client_id, client_secret and refresh_token (from any OAuth flow that
    asked for https://www.googleapis.com/auth/drive.readonly). Google Docs are exported as plain text."""

    API = "https://www.googleapis.com/drive/v3"
    TOKEN_URL = "https://oauth2.googleapis.com/token"
    GDOC = "application/vnd.google-apps.document"

    def __init__(self, token_file: str, *, days: int = 30, limit: int = 200, client: Optional[httpx.Client] = None):
        self.token_file, self.days, self.limit = Path(token_file).expanduser(), days, limit
        self.http = client or httpx.Client(timeout=30)

    def _access_token(self) -> str:
        t = json.loads(self.token_file.read_text())
        r = self.http.post(self.TOKEN_URL, data={"client_id": t["client_id"], "client_secret": t["client_secret"],
                                                 "refresh_token": t["refresh_token"], "grant_type": "refresh_token"})
        r.raise_for_status()
        return r.json()["access_token"]

    def fetch(self, since: Optional[datetime]) -> Iterator[Doc]:
        start = max(since or datetime.min.replace(tzinfo=timezone.utc),
                    datetime.now(timezone.utc) - timedelta(days=self.days))
        h = {"Authorization": f"Bearer {self._access_token()}"}
        q = (f"modifiedTime > '{start.strftime('%Y-%m-%dT%H:%M:%S')}' and trashed = false and "
             f"(mimeType = '{self.GDOC}' or mimeType contains 'text/')")
        token, seen = None, 0
        while seen < self.limit:
            params = {"q": q, "pageSize": 100, "orderBy": "modifiedTime desc",
                      "fields": "nextPageToken, files(id, name, mimeType, modifiedTime, size, owners(displayName))"}
            if token:
                params["pageToken"] = token
            r = self.http.get(f"{self.API}/files", params=params, headers=h)
            r.raise_for_status()
            page = r.json()
            for f in page.get("files", []):
                if seen >= self.limit:
                    break
                if int(f.get("size") or 0) > MAX_FILE_BYTES:
                    continue
                if f["mimeType"] == self.GDOC:
                    c = self.http.get(f"{self.API}/files/{f['id']}/export", params={"mimeType": "text/plain"}, headers=h)
                else:
                    c = self.http.get(f"{self.API}/files/{f['id']}", params={"alt": "media"}, headers=h)
                c.raise_for_status()
                text = c.text if "html" not in f["mimeType"] else html_to_text(c.text)
                owner = ", ".join(o.get("displayName", "") for o in f.get("owners", []))
                seen += 1
                yield Doc(f["id"], f["name"], owner, datetime.fromisoformat(f["modifiedTime"].replace("Z", "+00:00")), text)
            token = page.get("nextPageToken")
            if not token:
                break


def connector_for(source: str, config: Dict[str, Any], env: Optional[Dict[str, str]] = None):
    """Build the connector a source's settings describe. Secrets come from the environment only."""
    env = os.environ if env is None else env
    if config.get("folder"):  # any source can be a folder: an exported mailbox, the Drive desktop folder
        return FolderSource(config["folder"])
    if source == "gmail":
        pw = env.get("VESTIBULE_IMAP_PASSWORD", "") or secrets_store.get("VESTIBULE_IMAP")[1]
        if not (config.get("user") and pw):
            raise ValueError("email needs your address and an app password (in the app, or VESTIBULE_IMAP_PASSWORD)")
        return ImapSource(config.get("host") or "imap.gmail.com", config["user"], pw,
                          mailbox=config.get("mailbox") or "INBOX", days=int(config.get("days") or 14))
    if source == "drive":
        tf = config.get("token_file") or env.get("VESTIBULE_DRIVE_TOKEN_FILE", "")
        if not tf:
            raise ValueError("Drive needs a folder (the Drive desktop folder) or a token_file with a drive.readonly token")
        return DriveSource(tf, days=int(config.get("days") or 30))
    raise ValueError(f"{SOURCES.get(source, source)} needs a folder in settings")


# ---------------------------------------------------------------------------- the store

def _uid(source: str, ext_id: str) -> str:
    return "d_" + hashlib.sha256(f"{source}\0{ext_id}".encode()).hexdigest()[:16]


class Sources:
    def __init__(self, memory, boundaries=None, *, ask: Optional[AskFn] = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.db = memory.db
        self.db.executescript(SCHEMA)
        self.boundaries, self.ask, self.clock = boundaries, ask, clock

    # --- settings -------------------------------------------------------------------------------
    def settings(self) -> Dict[str, Dict[str, Any]]:
        rows = {r["source"]: r for r in self.db.execute("SELECT * FROM source_settings")}
        out = {}
        for s, label in SOURCES.items():
            r = rows.get(s)
            cfg = json.loads(r["config"]) if r else {}
            out[s] = {"label": label, "enabled": bool(r and r["enabled"]), "config": cfg,
                      "redact": cfg.get("redact", list(DETAILS)), "keep_days": int(cfg.get("keep_days", 30)),
                      "last_sync": r["last_sync"] if r else None, "last_result": r["last_result"] if r else "",
                      "documents": self.db.execute("SELECT COUNT(*) FROM documents WHERE source=?", (s,)).fetchone()[0]}
        return out

    def set_settings(self, source: str, *, enabled: Optional[bool] = None, config: Optional[Dict[str, Any]] = None):
        if source not in SOURCES:
            raise ValueError(f"unknown source: {source}")
        cur = self.settings()[source]
        cfg = dict(cur["config"])
        for k, v in (config or {}).items():
            if k in ("password", "refresh_token", "client_secret"):
                raise ValueError("secrets don't go in settings: use VESTIBULE_IMAP_PASSWORD or a token_file")
            if k == "redact":
                bad = [d for d in v if d not in DETAILS]
                if bad:
                    raise ValueError(f"unknown detail: {', '.join(bad)}")
            if k not in ("folder", "host", "user", "mailbox", "days", "token_file", "redact", "keep_days"):
                raise ValueError(f"unknown setting: {k}")
            cfg[k] = v
        on = cur["enabled"] if enabled is None else bool(enabled)
        self.db.execute("INSERT INTO source_settings(source, enabled, config) VALUES (?,?,?) ON CONFLICT(source) "
                        "DO UPDATE SET enabled=excluded.enabled, config=excluded.config", (source, int(on), json.dumps(cfg)))
        self.db.commit()
        return self.settings()[source]

    # --- per-agent rules ------------------------------------------------------------------------
    def rules_for(self, grant_id: str) -> Dict[str, str]:
        got = {r["source"]: r["action"] for r in
               self.db.execute("SELECT source, action FROM source_rules WHERE grant_id=?", (grant_id,))}
        return {s: got.get(s, "block") for s in SOURCES}

    def set_rules(self, grant_id: str, rules: Dict[str, str]) -> Dict[str, str]:
        self.check_rules(rules)
        for s, a in rules.items():
            self.db.execute("INSERT INTO source_rules(grant_id, source, action) VALUES (?,?,?) ON CONFLICT(grant_id, source) "
                            "DO UPDATE SET action=excluded.action", (grant_id, s, a))
        self.db.commit()
        return self.rules_for(grant_id)

    @staticmethod
    def check_rules(rules: Dict[str, str]) -> None:
        for s, a in rules.items():
            if s not in SOURCES:
                raise ValueError(f"unknown source: {s}")
            if a not in ACTIONS:
                raise ValueError(f"{s}: choose send, redact or block")

    # --- syncing --------------------------------------------------------------------------------
    def sync(self, only: Optional[str] = None, connectors: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
        """Fetch new documents from every enabled source, drop expired ones, then prepare redactions.
        Returns a one-line result per source (also kept for the settings page)."""
        results: Dict[str, str] = {}
        now = self.clock()
        for s, st in self.settings().items():
            if (only and s != only) or not st["enabled"]:
                continue
            try:
                conn = (connectors or {}).get(s) or connector_for(s, st["config"])
                since = parse_iso(st["last_sync"]) - timedelta(minutes=5) if st["last_sync"] else None
                n = sum(self._upsert(s, d, now) for d in conn.fetch(since))
                cutoff = now - timedelta(days=st["keep_days"])
                gone = self.db.execute("DELETE FROM documents WHERE source=? AND ts < ?", (s, iso(cutoff))).rowcount
                results[s] = f"{n} new or changed, {gone} expired"
                self.db.execute("UPDATE source_settings SET last_sync=?, last_result=? WHERE source=?", (iso(now), results[s], s))
            except Exception as e:  # noqa: BLE001 - one broken source doesn't stop the others
                results[s] = f"failed: {e}"
                self.db.execute("UPDATE source_settings SET last_result=? WHERE source=?", (results[s], s))
            self.db.commit()
        self.db.execute("DELETE FROM document_redactions WHERE uid NOT IN (SELECT uid FROM documents)")
        self.db.commit()
        self.prepare_redactions()
        return results

    def _upsert(self, source: str, d: Doc, now: datetime) -> int:
        body = (d.body or "")[:MAX_BODY]
        sha = hashlib.sha256(f"{d.title}\0{d.author}\0{body}".encode()).hexdigest()
        uid = _uid(source, d.ext_id)
        old = self.db.execute("SELECT sha FROM documents WHERE uid=?", (uid,)).fetchone()
        if old and old["sha"] == sha:
            return 0
        self.db.execute("INSERT INTO documents(uid, source, ext_id, title, author, ts, body, sha, fetched_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(uid) DO UPDATE SET title=excluded.title, "
                        "author=excluded.author, ts=excluded.ts, body=excluded.body, sha=excluded.sha, "
                        "fetched_at=excluded.fetched_at",
                        (uid, source, d.ext_id, d.title[:300], d.author[:300], iso(d.ts.astimezone(timezone.utc)), body, sha, iso(now)))
        return 1

    def delete_all(self, source: Optional[str] = None) -> int:
        q, args = ("DELETE FROM documents WHERE source=?", (source,)) if source else ("DELETE FROM documents", ())
        n = self.db.execute(q, args).rowcount
        self.db.execute("DELETE FROM document_redactions WHERE uid NOT IN (SELECT uid FROM documents)")
        self.db.commit()
        return n

    # --- what an agent gets ---------------------------------------------------------------------
    def house_words(self) -> List[str]:
        """The resident's own words from the house rules; replaced in every document, whatever the rule."""
        if self.boundaries is None:
            return []
        out: List[str] = []
        for r in self.boundaries.rules(enabled_only=True):
            if r.kind == "words" and r.scope == "share":  # topic rules are camera vocabulary ("pills", "child")
                out.extend(r.words())
        return out

    def _key(self, source: str, sha: str) -> str:
        details = sorted(self.settings()[source]["redact"])
        return hashlib.sha256(json.dumps([sha, details, sorted(self.house_words())]).encode()).hexdigest()[:24]

    def prepare_redactions(self, limit: int = 500) -> int:
        """Redact, ahead of time, documents from sources some agent has on 'redact'. A document is
        searchable under 'redact' only once this has succeeded for the current rules."""
        srcs = [r[0] for r in self.db.execute("SELECT DISTINCT source FROM source_rules WHERE action='redact'")]
        done = 0
        words = self.house_words()
        for s in srcs:
            details = self.settings()[s]["redact"]
            for d in self.db.execute("SELECT uid, title, author, body, sha FROM documents WHERE source=? ORDER BY ts DESC", (s,)).fetchall():
                key = self._key(s, d["sha"])
                if self.db.execute("SELECT 1 FROM document_redactions WHERE uid=? AND key=?", (d["uid"], key)).fetchone():
                    continue
                if done >= limit:
                    return done
                parts = [redact(t, details, words, self.ask) for t in (d["title"], d["author"], d["body"])]
                ok = all(p.complete for p in parts)
                found: Dict[str, int] = {}
                for p in parts:
                    for k, v in p.found.items():
                        found[k] = found.get(k, 0) + v
                err = next((p.error for p in parts if p.error), "")
                self.db.execute("DELETE FROM document_redactions WHERE uid=?", (d["uid"],))
                self.db.execute("INSERT INTO document_redactions(uid, key, ok, title, author, body, found, error) VALUES (?,?,?,?,?,?,?,?)",
                                (d["uid"], key, int(ok), parts[0].text if ok else None, parts[1].text if ok else None,
                                 parts[2].text if ok else None, json.dumps(found), err))
                done += 1
                self.db.commit()
        return done

    def view(self, d, action: str) -> Tuple[Optional[Dict[str, str]], str]:
        """The document as an agent under `action` would get it, or None and the reason it's held back."""
        if action == "block":
            return None, "blocked"
        if action == "send":
            words = self.house_words()
            parts = [redact(t, (), words) for t in (d["title"], d["author"], d["body"])]
            return {"title": parts[0].text, "author": parts[1].text, "body": parts[2].text}, ""
        r = self.db.execute("SELECT * FROM document_redactions WHERE uid=? AND key=?", (d["uid"], self._key(d["source"], d["sha"]))).fetchone()
        if r is None:
            return None, "not checked yet under the current rules"
        if not r["ok"]:
            return None, f"couldn't be fully redacted ({r['error'] or 'unknown'})"
        return {"title": r["title"], "author": r["author"], "body": r["body"]}, ""

    def search(self, grant_id: str, query: str, source: Optional[str] = None, limit: int = 5,
               since: Optional[datetime] = None) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
        """Matches in the text the agent would get. Returns the hits and, for the resident's log only,
        how many documents were held back."""
        rules = self.rules_for(grant_id)
        srcs = [s for s, a in rules.items() if a != "block" and (source is None or s == source)]
        terms = [t for t in re.findall(r"\w{2,}", (query or "").lower())][:8]
        held = {"held_back": 0}
        if not srcs:
            return [], held
        q = f"SELECT * FROM documents WHERE source IN ({','.join('?' * len(srcs))})" + (" AND ts >= ?" if since else "") + " ORDER BY ts DESC LIMIT 2000"
        hits = []
        for d in self.db.execute(q, [*srcs] + ([iso(since)] if since else [])):
            v, why = self.view(d, rules[d["source"]])
            if v is None:
                held["held_back"] += 1
                continue
            hay = f"{v['title']}\n{v['author']}\n{v['body']}".lower()
            score = sum(hay.count(t) for t in terms) if terms else 1
            if terms and not all(t in hay for t in terms):
                continue
            hits.append((score, d["ts"], d, v))
        hits.sort(key=lambda h: (h[0], h[1]), reverse=True)
        return [{"id": d["uid"], "source": SOURCES[d["source"]], "title": v["title"], "from": v["author"],
                 "ts": d["ts"], "snippet": snippet(v["body"], terms)} for _, _, d, v in hits[:max(1, min(limit, 20))]], held

    def read(self, grant_id: str, uid: str, since: Optional[datetime] = None) -> Tuple[Optional[Dict[str, Any]], str]:
        d = self.db.execute("SELECT * FROM documents WHERE uid=?", (uid,)).fetchone()
        if d is None:
            return None, "no such document"
        if since and parse_iso(d["ts"]) < since:
            return None, "older than this agent's history window"
        v, why = self.view(d, self.rules_for(grant_id)[d["source"]])
        if v is None:
            return None, why
        body = v["body"]
        return {"id": uid, "source": SOURCES[d["source"]], "title": v["title"], "from": v["author"], "ts": d["ts"],
                "text": body[:READ_CHARS], "truncated": len(body) > READ_CHARS}, ""


def snippet(text: str, terms: Sequence[str], width: int = 220) -> str:
    low = text.lower()
    at = min((low.find(t) for t in terms if t in low), default=0)
    start = max(0, at - width // 3)
    s = re.sub(r"\s+", " ", text[start:start + width]).strip()
    return ("…" if start else "") + s + ("…" if start + width < len(text) else "")
