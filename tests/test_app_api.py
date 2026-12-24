"""The API behind the app's pages: home, day, door, receipts, settings, cameras and signed-in devices."""
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from vestibule.boundaries import Boundaries, Rule
from vestibule.bridge import Bridge
from vestibule.changes import Change
from vestibule.ingest import Pipeline
from vestibule.memory import Memory, utc_iso
from vestibule.policy import Policy
from vestibule.scene import normalize
from vestibule.web import build_app

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 20, 20, 0, tzinfo=timezone.utc)     # 3 pm on a Sunday


def S(people=0, acts=(), pets=(), objects=()):
    return normalize({"people": {"count": people, "activities": list(acts)},
                      "pets": [{"kind": k, "activity": a} for k, a in pets],
                      "objects": [{"name": n, "location": l} for n, l in objects]})


class App:
    def __init__(self, tmp_path):
        self.t = NOW
        self.m = m = Memory(tmp_path / "v.db")
        for cid, name, room in (("kitchen", "Kitchen cam", "kitchen"), ("living", "Living room cam", "living room"), ("bed", "Bedroom cam", "bedroom")):
            m.add_camera(cid, name, room)
        self.b, self.pol = Boundaries(m, TZ), Policy(m)
        self.pipe = Pipeline(m, boundaries=self.b)
        self.bridge = Bridge(self.pipe, clock=lambda: self.t)
        self.app = build_app(self.bridge, start_bridge=False, policy=self.pol, boundaries=self.b, clock=lambda: self.t)
        self.house = self.app.state.house
        self.c = TestClient(self.app)

    def feed(self, cam, scene, n=3):
        for i in range(n):
            self.pipe.process_scene(cam, scene, self.t + timedelta(seconds=10 * (i - n)))

    def ev(self, cam, hours_ago, kind, subject="people", detail="", **kw):
        self.m.add_events(cam, NOW - timedelta(hours=hours_ago), [Change(kind, subject, detail, **kw)], "")


@pytest.fixture
def a(tmp_path, monkeypatch):
    monkeypatch.setenv("VESTIBULE_SECRETS", str(tmp_path / "secrets.json"))
    return App(tmp_path)


def test_home_shows_rooms_moments_and_who_can_see_what(a):
    a.ev("kitchen", 7, "arrived", before="0", after="1")
    a.ev("kitchen", 6.9, "activity_started", "cooking")
    a.ev("kitchen", 6.5, "left", before="1", after="0")
    a.feed("living", S(1, ["reading"], [("cat", "sleeping")], [("remote", "sofa")]))
    a.feed("bed", S(1))
    g, _ = a.pol.add_grant("Hermes", access={"living": ["presence", "pets"], "kitchen": ["presence"], "bed": ["presence"]}, now=NOW)
    d = a.c.get("/api/home").json()
    rooms = {r["room"]: r for r in d["rooms"]}
    assert rooms["living room"]["people"] == 1 and rooms["living room"]["doing"] == ["reading"]
    assert rooms["living room"]["seen_by"] == [{"id": "hermes", "name": "Hermes", "paused": False}]
    assert rooms["bedroom"]["private"].startswith("Rooms: bedroom") and rooms["bedroom"]["seen_by"] == []
    assert not rooms["kitchen"]["online"] and set(d["plan"]["rooms"]) == set(rooms) and d["as"] is None
    visit = next(m for m in d["moments"] if m["room"] == "kitchen")
    assert visit["text"] == "1 person cooking" and (visit["time"], visit["until"]) == ("8:00 am", "8:30 am")
    assert d["watching"]["on"] and d["door"]["open"] and [x["id"] for x in d["agents"]] == ["hermes"]
    assert any("Kitchen cam" in x["text"] for x in d["attention"])

    d = a.c.get("/api/home?as=hermes").json()
    rooms = {r["room"]: r for r in d["rooms"]}
    facts = {f["text"]: f for f in rooms["living room"]["facts"]}
    assert facts["1 person"]["sees"] and facts["cat, sleeping"]["sees"] and rooms["living room"]["sees"]
    assert not facts["reading"]["sees"] and facts["reading"]["why"] == "Not shared" and not facts["remote, sofa"]["sees"]
    assert not rooms["bedroom"]["sees"] and rooms["bedroom"]["why"] == "House rule: private rooms"
    visit = next(m for m in d["moments"] if m["room"] == "kitchen")
    assert (visit["sees"], visit["as_text"], visit["why"]) == ("some", "1 person", ["Not shared"])
    assert next(m for m in d["moments"] if m["room"] == "bedroom")["sees"] == "none"
    assert rooms["living room"]["quiet"] is None and rooms["bedroom"]["quiet"] is None
    assert a.c.get("/api/home?as=nobody").status_code == 400
    assert d["headline"] == {"head": "Someone is in the living room.", "rest": "The cat is there too, sleeping."}      # no "reading": not shared
    a.pol.close_door(None, NOW)
    assert a.c.get("/api/home?as=hermes").json()["headline"]["head"] == "It can’t tell anything right now."


def test_the_headline_uses_the_pets_name_and_never_guesses(a):
    a.c.put("/api/household", json={"pets": [{"kind": "cat", "count": 1, "name": "Miso"}]})
    a.feed("living", S(1, ["reading"], [("cat", "sleeping")]))
    a.pol.add_grant("Pets", access={"living": ["pets"]}, now=NOW)
    a.pol.add_grant("Yes or no", kinds=["presence"], detail="aggregate", now=NOW)
    say = lambda q="": a.c.get("/api/home" + q).json()["headline"]  # noqa: E731
    assert say() == {"head": "Someone is in the living room, reading.", "rest": "Miso is there too, sleeping."}
    assert say("?as=pets") == {"head": "The cat is in the living room, sleeping.", "rest": ""}      # no name, and no "nobody"
    assert say("?as=yes-or-no")["head"] == "Someone is home."


def test_a_moment_opens_into_its_changes(a):
    a.ev("kitchen", 7, "arrived", before="0", after="1")
    a.ev("kitchen", 6.9, "activity_started", "watching tv")
    a.pol.add_grant("Hermes", access={"kitchen": ["presence"]}, now=NOW)
    ids = a.c.get("/api/home").json()["moments"][0]["events"]
    q = ",".join(map(str, ids))
    [one, two] = a.c.get(f"/api/changes?ids={q}&as=hermes").json()["changes"]
    assert (one["text"], one["time"], one["sees"]) == ("1 person arrived", "8:00 am", True)
    assert (two["text"], two["sees"], two["why"]) == ("Someone started watching TV", False, "Not shared")
    assert a.c.get("/api/changes?ids=1;DROP").status_code == 400 and a.c.get("/api/changes").json() == {"changes": []}


def test_day_has_lanes_in_local_time_and_the_agents_version(a):
    a.ev("kitchen", 7, "arrived", before="0", after="2")
    a.ev("kitchen", 6.5, "left", before="2", after="0")
    a.ev("living", 3, "object_appeared", "package", "table", after="table")
    a.ev("living", 30, "arrived", before="0", after="1")
    a.ev("living", 29, "left", before="1", after="0")
    a.pol.add_grant("Hermes", access={"kitchen": ["presence"]}, now=NOW)
    d = a.c.get("/api/day?as=hermes").json()
    k = next(x for x in d["lanes"] if x["room"] == "kitchen")
    assert (k["people"][0]["a"], k["people"][0]["b"], k["people"][0]["count"]) == (480, 510, 2)
    assert (d["label"], d["weekday"], d["upto"], d["next"], d["prev"]) == ("Today", "Sunday, December 20", 900, None, "2026-12-19")
    assert [x["room"] for x in d["agent_lanes"]] == ["kitchen"] and d["hours"][3] == {"a": 540, "label": "9 am"}
    y = a.c.get("/api/day?date=2026-12-19").json()
    assert y["label"] == "Yesterday" and y["next"] == "2026-12-20" and y["prev"] is None and y["agent_lanes"] is None
    assert next(x for x in y["lanes"] if x["room"] == "living room")["people"][0]["a"] == 540
    assert a.c.get("/api/day?date=tomorrow").status_code == 400


def test_answering_the_door_from_the_app(a):
    g, tok = a.pol.add_grant("Hermes", access={"kitchen": ["presence"]}, now=NOW)
    a.house.api.request_access(g, ["pets"], "Is the <b>cat</b> in?", rooms=["living room"], hours=1)
    a.house.api.request_access(g, ["presence"], "bedtime", rooms=["bedroom"])
    q, bed = a.c.get("/api/home").json()["requests"]
    assert q["words"] == "the pets in the living room, for 1 hour" and q["reason"] == "Is the <b>cat</b> in?"
    assert q["cameras"] == [{"id": "living", "name": "Living room cam", "room": "living room"}] and q["hidden_by_rule"] == []
    assert bed["hidden_by_rule"] == [{"room": "bedroom", "rule": "Rooms: bedroom, bathroom, nursery"}]
    assert a.c.post(f"/api/requests/{q['id']}/yes", json={"for": "today"}).json()["until"] == "Mon Dec 21 at 12:00 am"
    x = a.c.get("/api/agents/hermes").json()["extras"][0]
    assert (x["what"], x["where"]) == ("the pets", "living room")
    assert a.c.post(f"/api/requests/{q['id']}/yes", json={}).status_code == 400            # answered already
    assert a.c.post(f"/api/requests/{bed['id']}/no").json()["status"] == "denied"
    assert a.c.delete(f"/api/extras/{x['id']}").json()["ended"] and a.c.get("/api/agents/hermes").json()["extras"] == []
    assert [r["status"] for r in a.c.get("/api/requests").json()["answered"]].count("approved") == 1
    a.c.post("/api/door", json={"open": False, "for": 2})
    assert not a.house.api.who_is_home(a.pol.grant("hermes"))["ok"] and not a.c.get("/api/home").json()["door"]["open"]
    a.c.post("/api/door", json={"open": True})
    assert a.house.api.who_is_home(a.pol.grant("hermes"))["ok"]


def test_editing_an_agent_is_all_or_nothing(a):
    a.pol.add_grant("Hermes", kinds=["presence"], now=NOW)
    ok = a.c.put("/api/agents/hermes", json={"name": "Hermes", "access": {"*": ["pets"], "bed": []}, "detail": "full",
                                              "history_hours": "all", "expires": "week", "pictures": ["living"], "sources": {"files": "send"}})
    assert ok.status_code == 200, ok.text
    g = ok.json()
    assert g["access"] == {"*": ["pets"], "bed": []} and g["history_hours"] is None and g["picture_cameras"] == ["living"]
    assert g["sources"]["files"] == "send" and g["expires_label"] == "Sun Dec 27 at 3:00 pm"
    for bad in ({"detail": "aggregate", "sources": {"files": "send"}}, {"access": {"attic": []}, "name": "X"}, {"pictures": ["attic"]},
                {"detail": "summary", "pictures": ["living"]}, {"expires": "soon", "name": "X"}):
        assert a.c.put("/api/agents/hermes", json=bad).status_code == 400, bad
    assert a.c.get("/api/agents/hermes").json() == g
    down = a.c.put("/api/agents/hermes", json={"detail": "summary"}).json()
    assert down["picture_cameras"] == []                          # less detail takes the pictures away too
    assert a.c.post("/api/agents/hermes/pause").json()["paused"] and not a.c.post("/api/agents/hermes/resume").json()["paused"]
    no = a.c.delete("/api/agents/hermes")                                  # only once it's revoked, and it says so
    assert no.status_code == 400 and "still has access" in no.json()["error"] and a.c.delete("/api/agents/nobody").json()["error"] == "no such agent"
    a.c.post("/api/agents/hermes/revoke")
    assert a.c.delete("/api/agents/hermes").json()["forgotten"] and a.c.get("/api/agents/hermes").status_code == 400


def test_receipts_read_like_a_conversation(a):
    a.feed("living", S(1, ["reading"], [("cat", "sleeping")], [("remote", "sofa")]))
    a.t += timedelta(minutes=1)
    a.feed("kitchen", S(2, ["playing with a baby"]))
    g, _ = a.pol.add_grant("Hermes", kinds=["presence", "activities", "pets", "objects"], now=NOW)
    api = a.house.api
    for i in range(3):
        a.t += timedelta(seconds=20)
        api.pets_status(g)
    api.who_is_home(g, "kitchen"); api.where_is(g, "remote"); api.recent_events(g); api.plants_status(g); api.who_is_home(g, "attic")
    api.request_access(g, ["plants"], "to remind you about water")
    a.pol.pause_grant(g.id, True); api.pets_status(a.pol.grant(g.id))
    got = a.c.get("/api/receipts").json()["receipts"]
    by = [(r["asked"], r["told"] or r["refused"]) for r in got]
    assert by[0] == ("What are the pets doing?", "You paused it")
    assert by[1][0] == "May I know the plants?"
    assert by[2] == ("Is anyone in the attic?", "You don’t share the attic with it, or no camera covers it")
    assert by[3] == ("How are the plants?", "You don’t share this with it: plants")
    assert by[4][0] == "What happened in the last 6 hours?" and any("cat appeared" in x for x in by[4][1])
    held = got[4]["held"][0]
    assert held["label"] == "Children and babies" and {"text": "2 people arrived", "room": "kitchen", "when": "today at 3:00 pm"} in held["items"]
    assert by[5] == ("Where is the remote?", ["Remote: on the sofa, in the living room (in view now)"])
    assert by[6] == ("Is anyone in the kitchen?", ["2 people in the kitchen"]) and got[6]["held"][0]["items"][0]["text"] == "Someone playing"
    assert by[7][0] == "What are the pets doing?" and got[7]["times"] == 3 and got[7]["since"] == "today at 3:01 pm"
    assert "baby" not in json.dumps([r["told"] for r in got])
    first = a.c.get("/api/receipts?limit=2").json()
    assert len(first["receipts"]) == 2 and first["more"]
    assert a.c.get(f"/api/receipts?limit=2&before={first['more']}").json()["receipts"][0]["asked"] == by[2][0]


def test_asking_as_an_agent_shows_what_it_would_say_and_leaves_no_trace(a):
    a.feed("living", S(1, ["playing with a baby"]))
    a.t += timedelta(minutes=2)
    a.feed("kitchen", S(1, ["cooking"]))
    a.pol.add_grant("Hermes", kinds=["presence", "activities"], detail="summary", now=NOW)
    a.pol.add_grant("Yes or no", kinds=["presence"], detail="aggregate", now=NOW)
    r = a.c.post("/api/ask", json={"question": "what happened today?", "as": "hermes"}).json()
    assert "cooking" in json.dumps(r["sources"]) and "playing" not in json.dumps([r["answer"], r["sources"]])
    assert r["held"][0]["label"] == "Children and babies" and any("playing" in i["text"] for i in r["held"][0]["items"])
    assert a.c.post("/api/ask", json={"question": "who was here?", "as": "yes-or-no"}).json()["refused"].startswith("You don’t share this")
    assert a.pol.audit() == [] and a.c.post("/api/ask", json={"question": "x", "as": "nobody"}).status_code == 400


def test_things_once_each_with_where_they_were_last(a):
    a.c.put("/api/household", json={"watch": ["keys"]})
    a.ev("living", 5, "object_appeared", "keys", "table", after="table")
    a.ev("living", 2, "object_gone", "keys", before="table")
    a.feed("kitchen", S(0, objects=[("laptop", "counter")]))
    laptop, keys = a.c.get("/api/things").json()["things"]
    assert laptop["now"] and laptop["where"] == "counter" and laptop["room"] == "kitchen"
    assert not keys["now"] and keys["gone"] and keys["where"] == "table" and keys["wanted"] and keys["when"] == "today at 1:00 pm"
    assert [t["text"] for t in keys["trail"]] == ["Keys no longer seen at table", "Keys appeared at table"]


def test_the_plan_can_be_drawn_and_reset(a):
    auto = a.c.get("/api/home").json()["plan"]
    assert not auto["custom"]
    mine = {"rooms": {"kitchen": {"x": 0, "y": 0, "w": 5, "h": 4}, "living room": {"x": 5, "y": 0, "w": 7, "h": 4}, "bedroom": {"x": 0, "y": 4, "w": 5, "h": 3}},
            "door": {"room": "living room", "side": "right"}}
    assert a.c.put("/api/plan", json=mine).json()["custom"] and a.c.get("/api/home").json()["plan"]["rooms"]["kitchen"]["w"] == 5
    assert a.c.put("/api/plan", json={"rooms": {"kitchen": {"x": 0, "y": 0, "w": 50, "h": 4}}}).status_code == 400
    assert a.c.put("/api/plan", json={}).json() == auto


def test_settings_history_and_forgetting(a):
    a.ev("kitchen", 24 * 20, "arrived", before="0", after="1")
    a.ev("kitchen", 1, "arrived", before="0", after="1")
    assert a.c.put("/api/settings", json={"history_days": 7, "receipt_days": 14}).json()["history_days"] == 7
    assert a.house.forget_old(NOW)["history"] == 1 and len(a.m.events()) == 1
    assert a.c.put("/api/settings", json={"history_days": "forever"}).json()["history_days"] is None
    for bad in ({"history_days": 0}, {"receipt_days": "x"}, {"notify_url": "https://example.com"}):
        assert a.c.put("/api/settings", json=bad).status_code == 400
    assert a.c.post("/api/history/forget", json={}).status_code == 400 and len(a.m.events()) == 1
    assert a.c.post("/api/history/forget", json={"everything": True}).json()["deleted"] == 1 and a.m.events() == []
    assert a.c.post("/api/settings/notify-test").status_code == 400


def test_cameras_are_added_changed_and_removed_with_their_history(a):
    r = a.c.post("/api/cameras", json={"name": "Porch cam", "room": "Porch", "source": "snapshot", "url": "192.168.1.50/snap.jpg"})
    assert r.json()["id"] == "porch-cam" and a.m.source("porch-cam").url == "http://192.168.1.50/snap.jpg" and a.m.camera("porch-cam").room == "porch"
    assert a.c.post("/api/cameras", json={"name": "Porch cam", "room": "porch"}).json()["id"] == "porch-cam-2"   # never overwritten
    assert a.c.post("/api/cameras", json={"id": "kitchen", "name": "Oops"}).status_code == 400 and a.m.camera("kitchen").name == "Kitchen cam"
    assert a.c.post("/api/cameras", json={"name": "Cloud", "source": "snapshot", "url": "https://example.com/a.jpg"}).status_code == 400
    assert a.m.camera("cloud") is None
    assert a.c.patch("/api/cameras/porch-cam", json={"room": "Front Porch", "poll_s": 10}).json()["room"] == "front porch"
    assert a.c.put("/api/cameras/porch-cam/password", json={"user": "viewer", "password": "s3cret"}).json() == {"saved": True}
    cams = a.c.get("/api/cameras")
    assert next(c for c in cams.json()["cameras"] if c["camera"] == "porch-cam")["password_set"] and "s3cret" not in cams.text
    a.ev("porch-cam", 1, "arrived", before="0", after="1")
    assert a.c.delete("/api/cameras/porch-cam").json() == {"removed": "porch-cam"} and a.m.events() == []
    assert a.c.delete("/api/cameras/porch-cam").status_code == 400
    assert a.c.get("/api/cameras/kitchen/picture").status_code == 404
    a.b.save(Rule("no-bed", "rooms", "record", True, {"rooms": ["bedroom"]}))
    assert a.c.get("/api/cameras/bed/picture").status_code == 409


def test_stop_watching_for_a_while(a):
    assert a.c.post("/api/watching", json={"on": False, "for": "hour"}).json() == {"on": False, "until": "today at 4:00 pm"}
    assert a.bridge.submit("kitchen", b"x")["paused"] and not a.c.get("/api/home").json()["watching"]["on"]
    a.t = NOW + timedelta(minutes=61)
    assert a.c.get("/api/home").json()["watching"]["on"]


# ------------------------------------------------------------------ other devices

def test_another_device_signs_in_with_a_code_over_https(a, monkeypatch):
    monkeypatch.setenv("VESTIBULE_PHONE_URL", "https://192.168.1.20:8443")
    phone = TestClient(a.app, base_url="https://192.168.1.20:8443", client=("192.168.1.9", 5000))
    page = phone.get("/")
    assert page.status_code == 403 and "api/home" not in page.text and phone.get("/api/home").status_code == 403
    d = a.c.post("/api/devices", json={"name": "My phone"}).json()
    assert d["link"] == f"https://192.168.1.20:8443/signin#{d['code']}" and d["qr"].startswith("<svg")
    assert phone.post("/api/sign-in", json={"code": "NOPE"}).status_code == 403
    r = phone.post("/api/sign-in", json={"code": d["code"]}, headers={"origin": "https://192.168.1.20:8443"})
    cookie = r.headers["set-cookie"]
    assert r.status_code == 200 and all(x in cookie for x in ("__Host-", "HttpOnly", "Secure", "SameSite=strict"))
    assert phone.get("/api/home").status_code == 200 and phone.get("/").status_code == 200
    assert phone.post("/api/watching", json={"on": True}, headers={"origin": "https://evil.example"}).status_code == 403
    [dev] = phone.get("/api/settings").json()["devices"]
    assert dev["name"] == "My phone" and phone.get("/api/settings").json()["this_device"] == dev["id"]
    a.c.delete(f"/api/devices/{dev['id']}")
    assert phone.get("/api/home").status_code == 403                       # removed: signed out at once
    plain = TestClient(a.app, base_url="http://192.168.1.20:8080", client=("192.168.1.9", 5000))
    code = a.c.post("/api/devices", json={}).json()["code"]
    assert "https" in plain.post("/api/sign-in", json={"code": code}).json()["error"]


def test_the_app_page_only_runs_its_own_scripts(a):
    r = a.c.get("/")
    assert "script-src 'self'" in r.headers["content-security-policy"] and "'unsafe-inline'" not in r.headers["content-security-policy"].split("style-src")[0]


def test_versions_change_with_what_they_cover(a):
    v = a.house.version()
    a.pol.add_grant("Hermes", now=NOW)
    w = a.house.version()
    assert {k for k in v if v[k] != w[k]} == {"agents"}
    a.house.api.request_access(a.pol.grant("hermes"), ["pets"], "x")
    x = a.house.version()
    assert {k for k in v if x[k] != w[k]} == {"requests", "receipts"}
    a.feed("kitchen", S(1))
    assert {"events", "now"} <= {k for k in v if a.house.version()[k] != x[k]}


def out_every_day(a):
    """A week of being out from 9 to 5. Things only move while somebody is there."""
    for d in range(1, 8):
        for start, end in ((31 + 24 * (d - 1), 30 + 24 * (d - 1)), (22 + 24 * (d - 1), 18 + 24 * (d - 1))):       # 8 to 9 am, and 5 to 9 pm
            a.ev("kitchen", start, "arrived", before="0", after="1"); a.ev("kitchen", end, "left", before="1", after="0")
            a.ev("kitchen", start - .1, "object_moved", "keys", before="counter", after="table"); a.ev("kitchen", end + .1, "object_moved", "keys", before="table", after="counter")


def test_what_an_agent_could_work_out_shows_up_where_you_decide(a):
    out_every_day(a)
    tell = lambda access, **k: a.c.post("/api/could-tell", json={"access": access, "detail": "summary", **k}).json()  # noqa: E731
    r = tell({"kitchen": ["objects"]})
    assert (r["state"], r["stop"], r["answer"]) == ("yes", ["objects"], "Yes, mostly") and r["told"] == r["out"] and r["rows"][-3]["bars"] == [[540, 1020]]
    assert r["rows"][-2]["bars"] == [[540, 1020], [1260, 1440]]            # and nobody was seen from then until 3 pm today, so they weren't asleep
    assert tell({"kitchen": ["pets"]})["state"] == "no" and tell({"living": ["objects"]})["state"] == "no"
    assert a.c.post("/api/could-tell", json={"access": {"attic": ["objects"]}}).status_code == 400
    # On the agent's own page, and in the list.
    a.pol.add_grant("Claude", access={"living": ["pets"]}, now=NOW)
    a.pol.add_grant("Things", access={"kitchen": ["objects"]}, now=NOW)
    assert a.c.get("/api/agents/things").json()["could_tell"] == {"state": "yes", "from": ["things"]}
    assert a.c.get("/api/agents/claude").json()["could_tell"] == {"state": "no", "from": []}
    # At the door: Claude can't tell now, and with this it could.
    ask = lambda kinds: a.house.api.request_access(a.pol.grant("claude"), kinds=kinds, rooms=["kitchen"], reason="to help")  # noqa: E731
    ask(["objects"]); ask(["pets"])
    waiting = {tuple(q["kinds"]): q["also_tells"] for q in a.c.get("/api/requests").json()["waiting"]}
    assert waiting == {("objects",): True, ("pets",): False}
    # With the house rule on, who could still work it out.
    assert a.c.get("/api/boundaries").json()["still_tell"] == []
    a.b.save(Rule("empty-home", "empty_home", "share", True, {}))
    assert a.c.get("/api/boundaries").json()["still_tell"] == [{"id": "things", "name": "Things"}]
    # Forgetting the old days leaves nothing to measure.
    a.m.db.execute("DELETE FROM events WHERE ts < ?", ((NOW - timedelta(hours=20)).strftime("%Y-%m-%dT%H:%M:%SZ"),))
    assert tell({"kitchen": ["objects"]})["state"] == "early"


def test_alerts_are_written_the_way_you_would_say_them(a):
    """Typed in the Alert box, added, read back, and saved. Unclear words say so, and nothing is saved."""
    a.ev("living", 9, "sound_detected", "doorbell"); a.ev("living", 33, "sound_detected", "doorbell")
    a.ev("living", 8.5, "object_appeared", "package", detail="mat", after="mat")
    read = lambda text: a.c.post("/api/alerts/read", json={"text": text}).json()  # noqa: E731
    r = read("let me know when the doorbell rings")
    assert (r["words"], r["tried"]["times"], r["note"]) == ("When the doorbell rings", 2, "")
    assert read("when it rains") == {"sentence": "when it rains", "unclear": "Vestibule doesn’t know “rains”. An alert can be about people, a pet, a thing, a room, a sound or a plant."}
    assert read("if a package has been in the living room for 2 hours")["words"] == "When the package has been in the living room for 2 hours"
    # Adding it is the sentence, not a form: what it was read as is what's kept.
    w = a.c.put("/api/watchers/alerts-bell", json={"kind": "told", "sentence": "let me know when the doorbell rings"}).json()
    assert (w["name"], w["words"], w["params"]["sentence"]) == ("When the doorbell rings", "When the doorbell rings", "when the doorbell rings")
    assert w["params"]["since"] == utc_iso(NOW) and w["params"]["about"] == "sound"
    assert read("when the doorbell rings")["have"] == "alerts-bell"          # the same thing again, said another way
    # It went off, and the page says what it was and when.
    a.ev("living", 1, "sound_detected", "doorbell")
    a.house.watchers.evaluate("living", [Change("sound_detected", "doorbell")], NOW - timedelta(hours=1))
    one = a.c.get("/api/watchers").json()
    [bell] = [x for x in one["watchers"] if x["id"] == "alerts-bell"]
    assert (bell["words"], bell["went"], bell["last"]) == ("When the doorbell rings", 1, "today at 2:00 pm")
    assert all(isinstance(x, str) for x in one["ideas"]) and "when the smoke alarm goes off" in one["ideas"]
    # Changed, and switched off, in your own words.
    off = a.c.put("/api/watchers/alerts-bell", json={"enabled": False}).json()
    assert off["enabled"] is False and off["params"]["sentence"] == "when the doorbell rings"
    # Changing its words doesn't switch it on again. Switching it on does, and it isn't about what came before.
    changed = a.c.put("/api/watchers/alerts-bell", json={"sentence": "when someone is in the living room at night"}).json()
    assert (changed["name"], changed["enabled"]) == ("When someone is in the living room, between 10 pm and 6 am", False)
    a.t = NOW + timedelta(hours=1)
    on = a.c.put("/api/watchers/alerts-bell", json={"enabled": True}).json()
    assert on["enabled"] and on["name"] == changed["name"] and on["params"]["since"] == utc_iso(a.t)
    assert a.c.put("/api/watchers/new-alert", json={"kind": "told", "sentence": "when it rains"}).status_code == 400
    assert a.c.put("/api/watchers/new-alert", json={"kind": "told"}).status_code == 400


def test_a_question_offers_the_alert_that_goes_with_it(a):
    for hours in (8, 32, 56, 80):                                        # 7 am, four days running
        a.ev("kitchen", hours, "food_appeared", "dog food"); a.ev("kitchen", hours, "pet_appeared", "dog", detail="eating")
    a.m.db.execute("UPDATE state SET updated=?", (utc_iso(NOW),))
    r = a.c.post("/api/ask", json={"question": "When did the dog last eat?"}).json()
    assert r["answer"].startswith("The dog last ate at 7:00 am"), r["answer"]
    assert r["next"] == ["Tell me if the dog hasn’t eaten by 8 am"], r["next"]
    assert a.c.post("/api/ask", json={"question": "When did the doorbell ring?"}).json()["next"] == ["Tell me when the doorbell rings"]
    asked = a.c.post("/api/ask", json={"question": "let me know when the doorbell rings"}).json()
    assert asked["alert"]["words"] == "When the doorbell rings" and "answer" not in asked
    assert a.c.post("/api/ask", json={"question": "alert me when it rains"}).json()["alert"]["unclear"].startswith("Vestibule doesn’t know")


# ------------------------------------------------------------------ a new camera

def picture(shade=120):
    from io import BytesIO
    from PIL import Image
    out = BytesIO(); Image.new("RGB", (320, 240), (shade, shade, shade)).save(out, format="JPEG")
    return out.getvalue()


def test_while_the_model_is_on_the_first_picture_home_says_so(tmp_path):
    """The phone was sending pictures, and Home said that no camera was, for as long as the model took."""
    import asyncio
    a = App(tmp_path)
    kitchen = lambda: next(r for r in a.c.get("/api/home").json()["rooms"] if r["room"] == "kitchen")  # noqa: E731
    home = lambda: a.c.get("/api/home").json()  # noqa: E731
    assert home()["headline"]["head"] == "No camera is sending pictures." and "Nothing from Kitchen cam yet." in [x["text"] for x in home()["attention"]]
    before = a.house.version()["now"]
    a.bridge.submit("kitchen", picture())
    assert a.house.version()["now"] != before                       # so an open page shows it by itself
    assert home()["headline"] == {"head": "The first picture is in.", "rest": "Your model is looking at it. That can take a minute."}
    assert kitchen()["looking"] and not any("Kitchen cam" in x["text"] for x in home()["attention"])
    assert next(c for c in a.c.get("/api/cameras").json()["cameras"] if c["camera"] == "kitchen")["looking"]
    # No model is chosen in this home, so that look comes to nothing. It says why, in words.
    asyncio.run(a.bridge.process_next())
    assert not kitchen()["looking"] and "Nothing from Kitchen cam yet: no model is chosen yet." in [x["text"] for x in home()["attention"]]

    async def sees(cid, data, ts):
        return a.pipe.process_scene(cid, S(1, ["cooking"]), ts)
    a.bridge.analyze = sees
    a.bridge.submit("kitchen", picture(200))
    asyncio.run(a.bridge.process_next())
    assert kitchen()["online"] and not any("Kitchen cam" in x["text"] for x in home()["attention"])


def test_without_a_model_nothing_is_asked():
    """It asked the server for a model without a name, at every question and every picture."""
    import asyncio

    import httpx

    from vestibule import llm, vlm
    from vestibule.privacy import Provenance

    def never(request):
        raise AssertionError(f"asked {request.url}")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(never)) as c:
            assert (await llm.chat([{"role": "user", "content": "hi"}], llm.LLMConfig(), c)).error == "no model chosen"
            assert (await vlm.describe(picture(), provenance=Provenance.HOME, config=vlm.VLMConfig(), client=c)).error == "no model chosen"
            assert await vlm.ask_images([picture()], "what is it?", provenance=Provenance.HOME, config=vlm.VLMConfig(), client=c) is None
    asyncio.run(go())


def test_the_day_says_who_asked_and_where_each_moment_is(a):
    a.ev("kitchen", 7, "arrived", before="0", after="2")
    a.ev("kitchen", 6.5, "people_count", before="2", after="1")
    a.ev("kitchen", 6, "left", before="1", after="0")
    g, _ = a.pol.add_grant("Hermes", access={"kitchen": ["presence"]}, now=NOW)
    c, _ = a.pol.add_grant("Claude", access={"living": ["presence"]}, now=NOW)
    a.t = NOW - timedelta(hours=2)
    a.house.api.who_is_home(g); a.house.api.who_is_home(c, "kitchen")
    a.t = NOW
    d = a.c.get("/api/day").json()
    assert [(x["name"], x["asked"], x["a"], x["time"], x["ok"]) for x in d["asked"]] == [("Hermes", "Is anyone home?", 780, "1:00 pm", True), ("Claude", "Is anyone in the kitchen?", 780, "1:00 pm", False)]
    assert [x["name"] for x in a.c.get("/api/day?as=claude").json()["asked"]] == ["Claude"] and not a.c.get("/api/day?date=2026-12-19").json()["asked"]
    k = next(x for x in d["lanes"] if x["room"] == "kitchen")["people"][0]
    assert k["steps"] == [[480, 2], [510, 1]] and d["shift"] is None and set(d["plan"]["rooms"]) >= {"kitchen", "living room"}
    m = next(x for x in d["moments"] if x["room"] == "kitchen")
    assert (m["a"], m["b"], m["at"]) == (480, 540, "2026-12-20/08:00:00")


def test_a_day_when_the_clock_jumps(a):
    a.t = datetime(2027, 3, 14, 20, tzinfo=timezone.utc)
    d = a.c.get("/api/day").json()
    assert (d["length"], d["shift"], d["hours"][1]) == (1380, [120, 60], {"a": 180, "label": "4 am"})
    a.t = datetime(2026, 11, 1, 20, tzinfo=timezone.utc)
    d = a.c.get("/api/day").json()
    assert (d["length"], d["shift"], d["hours"][1]) == (1500, [120, -60], {"a": 180, "label": "2 am"})


@pytest.mark.parametrize("item,said", [("keys", "Where are the keys?"), ("my wallet", "Where is the wallet?"), ("glasses", "Where are the glasses?"), ("the glass", "Where is the glass?"),
                                       ("Sam's phone", "Where is Sam's phone?"), ("", "Where is something?")])
def test_what_an_agent_was_looking_for(item, said):
    from vestibule.receipts import asked
    assert asked("where_is", {"item": item}) == said
