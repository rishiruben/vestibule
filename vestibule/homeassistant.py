"""Home Assistant link, both ways, over HA's REST API.

In:  the HA entities you pick (doors, locks, motion, temperature...) become events in a room, under a
     new kind, "sensors". Agents see them only if their access includes "sensors", and the house rules
     apply as for anything else (quiet hours, private rooms, your words).
Out: Home Assistant is treated as one more agent. You give it a grant like any other, and Vestibule
     publishes only what that grant allows:
       binary_sensor.vestibule_anyone_home      on / off / unavailable
       sensor.vestibule_<room>_people           a count per room (summary or full detail only)
       event vestibule_alert                    one per new watcher alert, plus sensor.vestibule_last_alert
     Every publish that changes something is written to the activity log under that grant.

The HA address must be on this computer or your home network (a Nabu Casa or other public URL is
refused). The long-lived access token comes from VESTIBULE_HA_TOKEN or the private secrets file the
app writes, never the database.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

from .changes import Change
from . import secrets as secrets_store
from .memory import Memory, utc_iso
from .privacy import PrivacyError, is_local_url

SECRET = "VESTIBULE_HA"

SCHEMA = """
CREATE TABLE IF NOT EXISTS ha_link (
  id INTEGER PRIMARY KEY CHECK (id = 1), url TEXT NOT NULL DEFAULT '', grant_id TEXT NOT NULL DEFAULT '',
  entities TEXT NOT NULL DEFAULT '[]', published TEXT NOT NULL DEFAULT '{}', sent_alerts TEXT NOT NULL DEFAULT '[]',
  last_run TEXT, last_result TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS ha_states (
  entity_id TEXT PRIMARY KEY, state TEXT NOT NULL, ts TEXT NOT NULL
);
"""
SKIP_STATES = {"unknown", "unavailable", ""}
ENTITY_RE = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_") or "room"


def describe_state(entity: Dict[str, Any], label: str, state: str, unit: str = "") -> str:
    """'front door opened', 'living room temperature 21.5 °C'."""
    domain = entity["entity_id"].split(".")[0]
    dc = entity.get("device_class", "")
    if domain == "binary_sensor":
        on = state == "on"
        words = {"door": ("opened", "closed"), "window": ("opened", "closed"), "garage_door": ("opened", "closed"),
                 "opening": ("opened", "closed"), "motion": ("detected motion", "motion cleared"),
                 "occupancy": ("occupied", "clear"), "moisture": ("detected water", "dry"),
                 "smoke": ("detected smoke", "smoke cleared"), "lock": ("unlocked", "locked")}.get(dc, ("on", "off"))
        return f"{label} {words[0] if on else words[1]}"
    if domain == "lock":
        return f"{label} {state}"
    if domain == "cover":
        return f"{label} {state}"
    return f"{label} {state}{(' ' + unit) if unit else ''}"


class _QuietPolicy:
    """The real policy, except calls aren't logged one by one; the link logs what it actually sent."""

    def __init__(self, policy):
        self._p = policy
        self.notes: List[str] = []

    def log(self, agent, tool, args, decision, reason="", returned=None, now=None, reply=None, held=None):
        if reason:
            self.notes.append(reason)

    def __getattr__(self, name):
        return getattr(self._p, name)


class HomeAssistantLink:
    def __init__(self, memory: Memory, policy, api, *, boundaries=None, watchers=None,
                 token: Optional[str] = None, client: Optional[httpx.Client] = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.memory, self.db, self.policy, self.api = memory, memory.db, policy, api
        self.boundaries, self.watchers, self.clock = boundaries, watchers, clock
        self._token = token
        self.http = client or httpx.Client(timeout=15, follow_redirects=False)
        self.db.executescript(SCHEMA)
        self.db.execute("INSERT OR IGNORE INTO ha_link(id) VALUES (1)")
        self.db.commit()

    # --- the access token -----------------------------------------------------------------------
    @property
    def token(self) -> str:
        """VESTIBULE_HA_TOKEN, or the one saved from the app in the private secrets file."""
        if self._token is not None:
            return self._token
        return os.environ.get("VESTIBULE_HA_TOKEN", "") or secrets_store.get(SECRET)[1]

    @token.setter
    def token(self, value: Optional[str]) -> None:
        self._token = value

    def save_token(self, token: str) -> None:
        if len(token) < 20 or re.search(r"\s", token):
            raise ValueError("that doesn't look like a long-lived access token")
        secrets_store.put(SECRET, "token", token)

    def available(self) -> List[Dict[str, str]]:
        """What Home Assistant has that can become an event: doors, locks, motion, temperature..."""
        url, h = self._ready()
        r = self.http.get(f"{url}/api/states", headers=h)
        if r.status_code == 401:
            raise ValueError("Home Assistant refused the access token")
        r.raise_for_status()
        out = []
        for s in r.json():
            eid = str(s.get("entity_id", ""))
            attrs = s.get("attributes") or {}
            if eid.split(".")[0] in ("binary_sensor", "lock", "cover", "sensor", "switch", "light", "climate") and "vestibule" not in eid:
                out.append({"entity_id": eid, "name": str(attrs.get("friendly_name") or eid), "state": str(s.get("state", ""))[:40],
                            "kind": str(attrs.get("device_class") or eid.split(".")[0])})
        return sorted(out, key=lambda e: e["name"].lower())

    # --- settings -------------------------------------------------------------------------------
    def settings(self) -> Dict[str, Any]:
        r = self.db.execute("SELECT * FROM ha_link WHERE id=1").fetchone()
        return {"url": r["url"], "grant_id": r["grant_id"], "entities": json.loads(r["entities"]),
                "token_set": bool(self.token), "last_run": r["last_run"], "last_result": r["last_result"]}

    def configure(self, *, url: Optional[str] = None, grant_id: Optional[str] = None,
                  entities: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        try:
            self._configure(url, grant_id, entities)
        except Exception:
            self.db.rollback()  # all or nothing
            raise
        self.db.commit()
        return self.settings()

    def _configure(self, url, grant_id, entities) -> None:
        if url is not None:
            url = url.rstrip("/")
            if url and not is_local_url(url):
                raise PrivacyError("Home Assistant must be on this computer or your home network.")
            self.db.execute("UPDATE ha_link SET url=? WHERE id=1", (url,))
        if grant_id is not None:
            if grant_id and not any(g.id == grant_id for g in self.policy.grants()):
                raise ValueError(f"no such agent: {grant_id}")
            self.db.execute("UPDATE ha_link SET grant_id=?, published='{}', sent_alerts='[]' WHERE id=1", (grant_id,))
        if entities is not None:
            clean = []
            for e in entities:
                eid = str(e.get("entity_id", "")).strip()
                cam = str(e.get("camera_id", "")).strip()
                if not ENTITY_RE.match(eid):
                    raise ValueError(f"not an entity id: {eid!r}")
                if self.memory.camera(cam) is None:
                    raise ValueError(f"{eid}: pick a camera in the same room (unknown camera {cam!r})")
                clean.append({"entity_id": eid, "camera_id": cam,
                              "label": str(e.get("label") or eid.split(".", 1)[1].replace("_", " "))[:60]})
            self.db.execute("UPDATE ha_link SET entities=? WHERE id=1", (json.dumps(clean),))

    def _ready(self) -> Tuple[str, Dict[str, str]]:
        st = self.settings()
        if not st["url"]:
            raise ValueError("set the Home Assistant address first")
        if not is_local_url(st["url"]):
            raise PrivacyError("Home Assistant must be on this computer or your home network.")
        if not self.token:
            raise ValueError("Home Assistant needs a long-lived access token (in the app, or VESTIBULE_HA_TOKEN)")
        return st["url"], {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}

    # --- in: HA entities -> events --------------------------------------------------------------
    def pull(self) -> List[Dict[str, Any]]:
        """Read each chosen entity; record an event when its state changed. Returns the new events."""
        url, h = self._ready()
        now = self.clock()
        out = []
        for e in self.settings()["entities"]:
            r = self.http.get(f"{url}/api/states/{e['entity_id']}", headers=h)
            if r.status_code == 404:
                continue
            r.raise_for_status()
            s = r.json()
            state = str(s.get("state", ""))
            prev = self.db.execute("SELECT state FROM ha_states WHERE entity_id=?", (e["entity_id"],)).fetchone()
            self.db.execute("INSERT INTO ha_states(entity_id, state, ts) VALUES (?,?,?) ON CONFLICT(entity_id) "
                            "DO UPDATE SET state=excluded.state, ts=excluded.ts", (e["entity_id"], state, utc_iso(now)))
            if state in SKIP_STATES or (prev and prev["state"] == state):
                continue
            attrs = s.get("attributes") or {}
            ent = {"entity_id": e["entity_id"], "device_class": attrs.get("device_class", "")}
            text = describe_state(ent, e["label"], state, attrs.get("unit_of_measurement", ""))
            before = None
            if prev and prev["state"] not in SKIP_STATES:
                before = describe_state(ent, e["label"], prev["state"], attrs.get("unit_of_measurement", ""))
            ev = self._record(e["camera_id"], now, e["label"], before, text, state)
            if ev:
                out.append(ev)
        self.db.commit()
        return out

    def _record(self, camera_id: str, ts: datetime, label: str, before: Optional[str], text: str, state: str):
        tags: List[str] = []
        if self.boundaries is not None:
            if self.boundaries.recording_blocked(camera_id, ts):
                return None
            from .scene import Scene
            tags = self.boundaries.scene_tags(Scene(summary=text))
            if self.boundaries.record_blocked_by_tags(tags):
                return None
        t = utc_iso(ts)
        cur = self.db.execute("INSERT INTO observations(ts, camera_id, summary, scene) VALUES (?,?,?,?)",
                              (t, camera_id, text, json.dumps({"summary": text, "source": "home_assistant"})))
        self.db.execute("INSERT INTO events(ts, camera_id, observation_id, kind, subject, detail, before, after, text, tags) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (t, camera_id, cur.lastrowid, "sensor_changed", label, state, before, text, text, json.dumps(sorted(set(tags)))))
        if self.watchers is not None:
            self.watchers.evaluate(camera_id, [Change("sensor_changed", label, detail=state, before=before, after=text)],
                                   ts, tags=tags)
        return {"camera_id": camera_id, "text": text}

    # --- out: what HA's grant allows -> HA entities ---------------------------------------------
    def outgoing(self) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]], List[str]]:
        """The states and alerts HA's grant allows right now, computed through the normal agent path."""
        gid = self.settings()["grant_id"]
        grant = next((g for g in self.policy.grants() if g.id == gid), None)
        quiet = _QuietPolicy(self.policy)
        api = copy.copy(self.api)
        api.policy = quiet
        states: Dict[str, Dict[str, Any]] = {}
        home = api.who_is_home(grant)
        if not home.get("ok"):
            # Revoked, expired, or presence not shared: say nothing rather than something stale.
            states["binary_sensor.vestibule_anyone_home"] = {"state": "unavailable", "attributes": {}}
            return states, [], quiet.notes + [home.get("error", "")]
        anyone = home.get("anyone_home")
        states["binary_sensor.vestibule_anyone_home"] = {
            "state": {True: "on", False: "off"}.get(anyone, "unavailable"),
            "attributes": {"friendly_name": "Anyone home (Vestibule)", "device_class": "occupancy",
                           **({"as_of": home["as_of"]} if home.get("as_of") else {})}}
        for r in home.get("rooms", []):
            if r.get("camera_offline"):
                continue
            states[f"sensor.vestibule_{slug(r['room'])}_people"] = {
                "state": str(r["people"]), "attributes": {"friendly_name": f"People in {r['room']} (Vestibule)",
                                                          "unit_of_measurement": "people", "state_class": "measurement"}}
        alerts = api.recent_alerts(grant, hours=1)
        return states, (alerts.get("alerts", []) if alerts.get("ok") else []), quiet.notes

    def push(self) -> Dict[str, Any]:
        url, h = self._ready()
        st = self.db.execute("SELECT grant_id, published, sent_alerts FROM ha_link WHERE id=1").fetchone()
        if not st["grant_id"]:
            raise ValueError("pick which agent access Home Assistant uses (vestibule ha set --agent <id>)")
        published = json.loads(st["published"])
        sent = json.loads(st["sent_alerts"])
        states, alerts, notes = self.outgoing()
        changed = {k: v for k, v in states.items() if published.get(k) != v}
        for eid, body in changed.items():
            self.http.post(f"{url}/api/states/{eid}", headers=h, json=body).raise_for_status()
        new_alerts = []
        for a in reversed(alerts):  # oldest first
            key = hashlib.sha256(json.dumps(a, sort_keys=True).encode()).hexdigest()[:16]
            if key in sent:
                continue
            self.http.post(f"{url}/api/events/vestibule_alert", headers=h, json=a).raise_for_status()
            self.http.post(f"{url}/api/states/sensor.vestibule_last_alert", headers=h,
                           json={"state": a["what"][:250], "attributes": {"friendly_name": "Last alert (Vestibule)", **a}}).raise_for_status()
            sent.append(key)
            new_alerts.append(a)
        published.update(changed)
        self.db.execute("UPDATE ha_link SET published=?, sent_alerts=? WHERE id=1",
                        (json.dumps(published), json.dumps(sent[-200:])))
        if changed or new_alerts:
            what = [f"{k}={v['state']}" for k, v in changed.items()] + [f"alert: {a['what']}" for a in new_alerts]
            note = "; ".join(x for x in ["sent " + ", ".join(what)] + sorted(set(n for n in notes if n)) if x)
            self.policy.log(st["grant_id"], "home_assistant", {}, "allowed", note, len(changed) + len(new_alerts), now=self.clock(),
                            reply={"sent": what})
        self.db.commit()
        return {"states": len(changed), "alerts": len(new_alerts)}

    def run_once(self) -> str:
        parts = []
        try:
            if self.settings()["entities"]:
                parts.append(f"{len(self.pull())} sensor change(s) in")
            if self.settings()["grant_id"]:
                p = self.push()
                parts.append(f"{p['states']} state(s) and {p['alerts']} alert(s) out")
            result = ", ".join(parts) or "nothing set up"
        except Exception as e:  # noqa: BLE001 - one bad cycle is reported, the next one retries
            result = f"failed: {type(e).__name__}: {e}"
        self.db.execute("UPDATE ha_link SET last_run=?, last_result=? WHERE id=1", (utc_iso(self.clock()), result))
        self.db.commit()
        return result
