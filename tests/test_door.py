"""Access per room, access for a while, agents asking at the door, and what the log keeps."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest

from vestibule.agent_api import AgentAPI
from vestibule.boundaries import Boundaries, Rule
from vestibule.changes import Change
from vestibule.door import Door
from vestibule.ingest import Pipeline
from vestibule.memory import Memory
from vestibule.policy import NOT_SHARED, TOO_OLD, Policy
from vestibule.redact_image import ImageSharing
from vestibule.scene import normalize

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 20, 20, 0, tzinfo=timezone.utc)     # 3 pm


def S(people=0, acts=(), pets=(), objects=()):
    return normalize({"people": {"count": people, "activities": list(acts)},
                      "pets": [{"kind": k, "activity": a} for k, a in pets],
                      "objects": [{"name": n, "location": l} for n, l in objects]})


class Home:
    def __init__(self):
        self.t = NOW
        self.m = m = Memory()
        for cid, room in (("kitchen", "kitchen"), ("living", "living room"), ("bed", "bedroom")):
            m.add_camera(cid, f"{room.capitalize()} cam", room)
        self.b = Boundaries(m, TZ)
        self.pol, self.pics = Policy(m), ImageSharing(m)
        self.door = Door(m, self.pol, self.pics, clock=lambda: self.t)
        self.api = AgentAPI(m, self.pol, boundaries=self.b, pictures=self.pics, door=self.door, tz=TZ, clock=lambda: self.t)
        self.pipe = Pipeline(m, boundaries=self.b)

    def feed(self, cam, scene, minutes_ago=0, n=3):
        for i in range(n):
            self.pipe.process_scene(cam, scene, self.t - timedelta(minutes=minutes_ago) + timedelta(seconds=10 * (i - n)))


@pytest.fixture
def home():
    h = Home()
    h.feed("kitchen", S(2, ["cooking"], [("dog", "eating")], [("keys", "counter")]))
    h.feed("living", S(1, ["reading"], [("cat", "sleeping")], [("remote", "sofa")]))
    h.feed("bed", S(1, ["reading"], [("dog", "sleeping")]))
    return h


def test_each_room_shares_only_its_own_kinds(home):
    g, _ = home.pol.add_grant("Hermes", access={"kitchen": ["presence", "activities"], "living": ["pets", "objects"]}, now=NOW)
    who = {r["room"]: r for r in home.api.who_is_home(g)["rooms"]}
    assert set(who) == {"kitchen"} and who["kitchen"]["people"] == 2 and who["kitchen"]["activities"] == ["cooking"]
    assert home.api.who_is_home(g, "living room")["error"].startswith("No shared camera covers 'living room'.")
    assert [p["room"] for p in home.api.pets_status(g)["now"]] == ["living room"]
    assert home.api.where_is(g, "remote")["found"] and not home.api.where_is(g, "keys")["found"]
    said = " | ".join(e["what"] for e in home.api.recent_events(g)["events"])
    assert "started cooking" in said and "cat appeared" in said
    assert "reading" not in said and "dog" not in said and "keys" not in said
    a = home.api.what_can_i_see(g)["access"]
    assert a["kinds_by_room"] == {"kitchen": ["activities", "presence"], "living room": ["objects", "pets"]}
    # a camera with an empty row shares nothing, even when every other one does
    g2, _ = home.pol.add_grant("Most", access={"*": ["presence"], "living": []}, now=NOW)
    assert [r["room"] for r in home.api.who_is_home(g2)["rooms"]] == ["kitchen"]


def test_changing_access_keeps_the_token_and_counts_at_once(home):
    g, tok = home.pol.add_grant("Hermes", cameras=["kitchen"], kinds=["presence"], now=NOW)
    assert not home.api.pets_status(home.pol.authenticate(tok, NOW))["ok"]
    home.pol.update_grant(g.id, access={"kitchen": ["pets"]}, history_hours=2, detail="full", name="Hermes at home")
    g = home.pol.authenticate(tok, NOW)
    assert g.name == "Hermes at home" and g.kinds == {"pets"} and g.cameras == ["kitchen"] and g.detail == "full"
    assert home.api.pets_status(g)["ok"] and not home.api.who_is_home(g)["ok"]
    for bad in ({"access": {"attic": ["pets"]}}, {"access": {"kitchen": ["secrets"]}}, {"detail": "all"}, {"name": " "},
                {"history_hours": -1}):
        with pytest.raises(ValueError):
            home.pol.update_grant(g.id, **bad)
    assert home.pol.grant(g.id).kinds == {"pets"}


def test_a_paused_agent_and_a_closed_door_say_nothing(home):
    g, tok = home.pol.add_grant("Hermes", kinds=["presence"], now=NOW)
    home.pol.pause_grant(g.id, True, NOW)
    r = home.api.who_is_home(home.pol.authenticate(tok, NOW))
    assert not r["ok"] and "paused your access" in r["error"]
    home.pol.pause_grant(g.id, False)
    assert home.api.who_is_home(home.pol.authenticate(tok, NOW))["ok"]
    home.pol.close_door(until=NOW + timedelta(hours=1), now=NOW)
    r = home.api.what_can_i_see(g)
    assert not r["ok"] and r["error"] == "The resident isn't sharing anything right now."
    assert not home.api.request_access(g, ["pets"], "please")["ok"]
    home.t = NOW + timedelta(minutes=61)
    assert home.api.what_can_i_see(g)["ok"] and not home.pol.door(home.t)["closed"]


def test_asking_and_a_yes_for_an_hour(home):
    g, tok = home.pol.add_grant("Hermes", cameras=["kitchen"], kinds=["presence"], now=NOW)
    refused = home.api.pets_status(g)
    assert "request_access(kinds=['pets']" in refused["error"]
    r = home.api.request_access(g, ["pets"], "to tell you whether the cat came in", rooms=["Living Room"], hours=1)
    assert r["ok"] and r["request"]["status"] == "waiting" and r["request"]["asked_for"] == "the pets in the living room, for 1 hour"
    assert home.api.request_access(g, "pets", rooms="living room")["request"]["id"] == r["request"]["id"]   # not asked twice
    [q] = home.door.waiting()
    assert q.reason == "to tell you whether the cat came in" and home.door.cameras_for(q) == ["living"]

    home.door.approve(q.id, until=NOW + timedelta(hours=1))
    g = home.pol.authenticate(tok, NOW)
    now = home.api.access_request(g, q.id)
    assert now["request"]["status"] == "approved" and "until today at 4:00 pm" in now["message"]
    assert [p["pet"] for p in home.api.pets_status(g)["now"]] == ["cat"]                # only that room
    assert {r["room"] for r in home.api.who_is_home(g)["rooms"]} == {"kitchen"}        # presence there didn't come along
    home.t = NOW + timedelta(minutes=61)
    assert not home.api.pets_status(home.pol.authenticate(tok, home.t))["ok"]           # ended by itself
    assert home.pol.grant(g.id).kinds == {"presence"}


def test_a_yes_for_good_and_taking_a_loan_back(home):
    g, tok = home.pol.add_grant("Hermes", cameras=["kitchen"], kinds=["presence"], detail="aggregate", now=NOW)
    home.api.request_access(g, ["pets", "objects"], rooms=["living room"])
    [q] = home.door.waiting()
    home.door.approve(q.id, kinds=["pets"])                              # less than was asked
    g = home.pol.grant(g.id)
    assert g.access == {"kitchen": {"presence"}, "living": {"pets"}}
    assert g.detail == "summary"       # "which room" can't be answered at home-level detail
    x = home.pol.add_extra(g.id, {"living": ["presence"]}, NOW + timedelta(hours=1), now=NOW)
    assert len(home.api.who_is_home(home.pol.grant(g.id))["rooms"]) == 2
    assert home.pol.end_extra(x) and len(home.api.who_is_home(home.pol.grant(g.id))["rooms"]) == 1


def test_an_extra_never_widens_the_rest(home):
    home.m.add_events("kitchen", NOW - timedelta(hours=30), [Change("arrived", "people", before="0", after="1")], "")
    g, _ = home.pol.add_grant("Hermes", access={"kitchen": ["presence"]}, history_hours=2, now=NOW)
    home.pol.add_extra(g.id, {"living": ["pets"]}, NOW + timedelta(hours=1), history_hours=72, now=NOW)
    g = home.pol.grant(g.id)
    v = home.api.view(g, NOW)
    assert v.grant.window("kitchen", "presence") == 2 and v.grant.window("living", "pets") == 72
    assert v.grant.window("living", "presence") is False
    assert all(e["ts"] >= "2026-12-20T18" for e in v.events() if e["camera_id"] == "kitchen")


def test_asking_gives_nothing_away_and_cannot_nag(home):
    g, _ = home.pol.add_grant("Hermes", kinds=["presence", "pets"], now=NOW)
    # bedroom: a camera, but private. attic: no camera. Same words, and the resident is asked both times.
    a = home.api.request_access(g, ["pets"], rooms=["bedroom"])
    b = home.api.request_access(g, ["pets"], rooms=["attic"])
    assert json.dumps(a).replace("bedroom", "attic").replace(f'"id": {a["request"]["id"]}', "") == \
        json.dumps(b).replace(f'"id": {b["request"]["id"]}', "")
    assert "already have this" in home.api.request_access(g, ["pets"])["error"]
    assert "already have this" in home.api.request_access(g, ["pets"], rooms=["kitchen"])["error"]
    assert "unknown kind: money" in home.api.request_access(g, ["money"])["error"]
    assert home.api.request_access(g, ["objects"])["ok"]
    assert "still waiting" in home.api.request_access(g, ["sensors"])["error"]
    q = next(q for q in home.door.waiting() if q.rooms == ["bedroom"])
    home.door.approve(q.id, until=NOW + timedelta(hours=1))        # a yes doesn't open a private room
    assert "bedroom" not in json.dumps(home.api.pets_status(home.pol.grant(g.id)))
    with pytest.raises(ValueError, match="no camera"):
        home.door.approve(next(q for q in home.door.waiting() if q.rooms == ["attic"]).id)
    home.door.deny(home.door.waiting()[0].id)
    assert "already said no" in home.api.request_access(g, ["pets"], rooms=["attic"])["error"]
    home.t = NOW + timedelta(hours=7)
    assert home.api.request_access(g, ["pets"], rooms=["attic"])["ok"]
    other, _ = home.pol.add_grant("Other", now=NOW)
    assert not home.api.access_request(other, q.id)["ok"]          # one agent can't look at another's requests


def test_unanswered_requests_end_and_revoked_agents_leave_the_door(home):
    g, _ = home.pol.add_grant("Hermes", kinds=["presence"], now=NOW)
    r = home.api.request_access(g, ["pets"])
    home.t = NOW + timedelta(hours=25)
    assert home.door.waiting() == [] and home.api.access_request(g, r["request"]["id"])["request"]["status"] == "expired"
    home.api.request_access(g, ["pets"])
    home.pol.revoke(g.id, home.t)
    assert home.door.waiting() == []


def test_the_resident_is_told_once_at_their_own_address(home):
    g, _ = home.pol.add_grant("Hermes", kinds=["presence"], now=NOW)
    home.api.request_access(g, ["pets"], "is the dog fed?")
    with pytest.raises(ValueError):
        home.door.set_notify_url("https://example.com/hook")
    sent, status = [], {"code": 500}

    def handler(req):
        sent.append(json.loads(req.read()))
        return httpx.Response(status["code"])

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            assert await home.door.deliver(c) == 0 and not sent       # no address set
            home.door.set_notify_url("http://192.168.1.10:8123/api/webhook/door")
            assert await home.door.deliver(c) == 0                    # it didn't answer: tried again
            status["code"] = 200
            return await home.door.deliver(c), await home.door.deliver(c)
    assert asyncio.run(go()) == (1, 0)
    assert sent[-1]["text"] == "Hermes asks to see the pets" and sent[-1]["reason"] == "is the dog fed?"


def test_the_log_keeps_exactly_what_was_said_and_what_was_held_back(home):
    home.feed("living", S(1, ["playing with a baby"]), n=3)
    g, _ = home.pol.add_grant("Hermes", kinds=["presence", "activities"], now=NOW)
    r = home.api.recent_events(g)
    row = home.pol.audit()[0]
    assert {"ok": True, **row["reply"]} == r
    held = {(h["rule"], home.m.db.execute("SELECT text FROM events WHERE id=?", (h["event"],)).fetchone()[0]) for h in row["held"]}
    assert ("children", "someone started playing") in held and "baby" not in json.dumps(r)
    home.api.pets_status(g)
    assert home.pol.audit()[0]["reply"]["error"].startswith("Not shared with you: pets")
    # contents go after a while; the line itself stays
    home.pol.forget_replies(NOW + timedelta(days=1))
    assert [x["reply"] for x in home.pol.audit()] == [None, None] and len(home.pol.audit()) == 2


def test_a_huge_reply_is_shortened_not_broken(home):
    home.pol.log("x", "recent_events", {}, "allowed", reply={"events": [{"what": "y" * 500}] * 300})
    r = home.pol.audit()[0]["reply"]
    assert r["_shortened"] and len(r["events"]) == 40


def test_why_not_agrees_with_what_the_agent_gets(home):
    home.b.save(Rule("quiet-hours", "quiet_hours", "share", True, {"start": "13:00", "end": "14:00"}))
    for hours in (1.5, 5):                       # 1:30 pm: quiet hours; 10 am: too long ago
        home.m.add_events("kitchen", NOW - timedelta(hours=hours), [Change("arrived", "people", before="0", after="1")], "")
    g, _ = home.pol.add_grant("Hermes", access={"kitchen": ["presence"], "living": ["presence", "pets"], "bed": ["pets"]},
                              history_hours=3, now=NOW)
    v = home.api.view(g, NOW)
    got = {e["id"] for e in v.events(limit=1000)}
    why = {e["id"]: v.why_not(e) for e in home.m.events(limit=1000)}
    assert got == {i for i, w in why.items() if not w}
    assert {NOT_SHARED, TOO_OLD, "rule:private-rooms", "rule:quiet-hours"} <= set(why.values())
    raw = {s["camera_id"]: s for s in home.m.now()}
    assert v.why_not_now(raw["bed"], "pet", "dog") == "rule:private-rooms" and v.why_not_now(raw["kitchen"], "pet", "dog") == NOT_SHARED
    assert v.why_not_now(raw["living"], "pet", "cat") == ""


def test_busy_homes_get_the_newest_events_even_when_most_are_held_back(home):
    g, _ = home.pol.add_grant("Hermes", kinds=["presence"], history_hours=None, now=NOW)
    db = home.m.db
    obs = db.execute("INSERT INTO observations(ts, camera_id, summary, scene) VALUES ('2026-12-19T10:00:00Z','kitchen','','{}')").lastrowid
    for i in range(900):    # 899 in a row touch a content rule, then one that doesn't
        db.execute("INSERT INTO events(ts, camera_id, observation_id, kind, subject, text, tags) VALUES (?,?,?,?,?,?,?)",
                   (f"2026-12-19T1{i // 600}:{(i // 10) % 60:02d}:{(i % 10) * 5:02d}Z", "kitchen", obs, "arrived", "people",
                    f"arrival {i}", json.dumps([] if i == 0 else ["children"])))
    db.commit()
    evs = home.api.view(g, NOW).events(datetime(2026, 12, 19, tzinfo=timezone.utc), datetime(2026, 12, 20, tzinfo=timezone.utc),
                                       limit=5, newest_first=True)
    assert [e["text"] for e in evs] == ["arrival 0"]


def test_older_databases_are_upgraded_in_place(tmp_path):
    import sqlite3
    p = tmp_path / "old.db"
    m = Memory(p)
    m.add_camera("kitchen", "Kitchen cam", "kitchen")
    m.db.executescript("""CREATE TABLE grants (id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
      cameras TEXT NOT NULL, kinds TEXT NOT NULL, detail TEXT NOT NULL, history_hours REAL, created_at TEXT NOT NULL,
      expires_at TEXT, revoked_at TEXT);
      CREATE TABLE audit (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, agent_id TEXT NOT NULL, tool TEXT NOT NULL,
      args TEXT NOT NULL, decision TEXT NOT NULL, reason TEXT, returned INTEGER);
      INSERT INTO grants VALUES ('hermes','Hermes','x','["kitchen"]','["presence","pets"]','summary',24,'2026-12-01T00:00:00Z',NULL,NULL);
      INSERT INTO audit(ts, agent_id, tool, args, decision, reason, returned) VALUES ('2026-12-01T00:00:00Z','hermes','who_is_home','{}','allowed','withheld by house rules: children×1',1);""")
    m.db.commit(); m.db.close()
    m = Memory(p)
    pol = Policy(m)
    g = pol.grant("hermes")
    assert g.access == {"kitchen": {"presence", "pets"}} and g.allows("kitchen", "pets") and not g.allows("other", "pets")
    assert pol.audit()[0]["reply"] is None and pol.counts()["hermes"]["withheld"] == 1
    assert Policy(Memory(p)).grant("hermes").detail == "summary"     # opening it twice changes nothing
    assert isinstance(m.db, sqlite3.Connection)
