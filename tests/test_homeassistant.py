"""Home Assistant link: sensors come in as events; what one agent access allows goes out."""
import asyncio
import json
import io
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest
from PIL import Image

from vestibule.agent_api import AgentAPI
from vestibule.boundaries import Boundaries, Rule
from vestibule.homeassistant import HomeAssistantLink
from vestibule.household import Household
from vestibule.ingest import Pipeline
from vestibule.memory import Memory
from vestibule.policy import Policy
from vestibule.privacy import PrivacyError
from vestibule.scene import normalize
from vestibule.watchers import Watcher, Watchers

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc)  # 10:00 at home


class FakeHA:
    """Home Assistant's REST API: GET /api/states/<id>, POST /api/states/<id>, POST /api/events/<type>."""

    def __init__(self):
        self.states = {}
        self.posted = []

    def __call__(self, req: httpx.Request):
        assert req.headers["authorization"] == "Bearer T"
        path = req.url.path
        if req.method == "GET" and path.startswith("/api/states/"):
            eid = path.rsplit("/", 1)[1]
            if eid not in self.states:
                return httpx.Response(404, json={"message": "Entity not found."})
            return httpx.Response(200, json=self.states[eid])
        if req.method == "POST":
            self.posted.append((path, json.loads(req.content)))
            return httpx.Response(200, json={})
        return httpx.Response(405)

    def set(self, eid, state, **attrs):
        self.states[eid] = {"entity_id": eid, "state": state, "attributes": attrs}

    def sent(self, prefix):
        return [b for p, b in self.posted if p.startswith(prefix)]


def jpeg():
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (120, 120, 120)).save(buf, "JPEG")
    return buf.getvalue()


@pytest.fixture
def home(monkeypatch):
    m = Memory()
    m.add_camera("living", "Living room cam", "living room")
    m.add_camera("front", "Front door cam", "entryway")
    m.add_camera("bedroom", "Bedroom cam", "bedroom")
    b = Boundaries(m, TZ)  # recommended rules on: bedrooms private
    ws = Watchers(m, boundaries=b)
    pipe = Pipeline(m, boundaries=b, household=Household(m), watchers=ws)
    from vestibule import ingest
    from vestibule.vlm import SceneResult
    clock = {"now": NOW}

    def people(cam, n):
        async def fake(image, *, provenance, config, prompt):
            return SceneResult(ok=True, scene=normalize({"summary": "", "people": {"count": n, "activities": []}}))
        monkeypatch.setattr(ingest, "describe", fake)
        for i in range(3):  # a few frames so the change is confirmed
            asyncio.run(pipe.process_frame(cam, jpeg(), clock["now"] - timedelta(seconds=90 - 30 * i)))

    pol = Policy(m)
    api = AgentAPI(m, pol, clock=lambda: clock["now"], tz=TZ, boundaries=b)
    ha = FakeHA()
    link = HomeAssistantLink(m, pol, api, boundaries=b, watchers=ws, token="T",
                             client=httpx.Client(transport=httpx.MockTransport(ha), base_url="http://ha.local"),
                             clock=lambda: clock["now"])
    link.configure(url="http://192.168.1.20:8123")
    return m, b, pol, api, ws, link, ha, people, clock


def test_only_a_home_network_address_and_the_token_from_the_environment(home):
    m, b, pol, api, ws, link, ha, people, clock = home
    with pytest.raises(PrivacyError):
        link.configure(url="https://abc123.ui.nabu.casa")
    link.token = ""
    assert link.run_once() == "nothing set up"
    link.configure(entities=[{"entity_id": "binary_sensor.front_door", "camera_id": "front"}])
    assert "VESTIBULE_HA_TOKEN" in link.run_once()
    with pytest.raises(ValueError):
        link.configure(entities=[{"entity_id": "not an id", "camera_id": "front"}])
    with pytest.raises(ValueError):
        link.configure(url="http://10.0.0.9:8123", entities=[{"entity_id": "lock.front", "camera_id": "nope"}])
    assert link.settings()["url"] == "http://192.168.1.20:8123"  # a failed change changes nothing


def test_sensor_changes_become_events_for_agents_with_sensors(home):
    m, b, pol, api, ws, link, ha, people, clock = home
    link.configure(entities=[{"entity_id": "binary_sensor.front_door", "camera_id": "front", "label": "front door"},
                             {"entity_id": "sensor.living_temp", "camera_id": "living", "label": "living room temperature"}])
    ha.set("binary_sensor.front_door", "off", device_class="door")
    ha.set("sensor.living_temp", "21.5", unit_of_measurement="°C")
    assert len(link.pull()) == 2
    assert link.pull() == []  # nothing changed, nothing new
    ha.set("binary_sensor.front_door", "on", device_class="door")
    ha.set("sensor.living_temp", "unavailable")
    assert [e["text"] for e in link.pull()] == ["front door opened"]
    clock["now"] += timedelta(minutes=1)

    with_s, _ = pol.add_grant("Helper", kinds=["presence", "sensors"], detail="summary", now=NOW)
    without, _ = pol.add_grant("Other", kinds=["presence"], detail="summary", now=NOW)
    texts = [e["what"] for e in api.recent_events(with_s, hours=1)["events"]]
    assert texts == ["front door closed", "living room temperature 21.5 °C", "front door opened"]
    assert api.recent_events(without, hours=1)["events"] == []


def test_house_rules_apply_to_sensors(home):
    m, b, pol, api, ws, link, ha, people, clock = home
    link.configure(entities=[{"entity_id": "binary_sensor.bed_motion", "camera_id": "bedroom", "label": "bedroom motion"},
                             {"entity_id": "lock.front", "camera_id": "front", "label": "front lock"}])
    b.save(Rule("w", "words", "share", True, {"words": ["lock"]}))
    ha.set("binary_sensor.bed_motion", "on", device_class="motion")
    ha.set("lock.front", "unlocked")
    link.pull()
    clock["now"] += timedelta(minutes=1)
    g, _ = pol.add_grant("Helper", kinds=["presence", "sensors"], detail="summary", now=NOW)
    # The bedroom is a private room and the lock event matches the resident's words: neither is shared
    assert m.db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 2
    assert api.recent_events(g, hours=1)["events"] == []
    b.delete("w")
    assert [e["what"] for e in api.recent_events(g, hours=1)["events"]] == ["front lock unlocked"]


def test_a_sensor_watcher_alerts(home):
    m, b, pol, api, ws, link, ha, people, clock = home
    ws.save(Watcher("leak", "Water leak", "sensor_change", params={"subjects": ["basement leak"], "states": ["on"]}, cooldown_s=0))
    link.configure(entities=[{"entity_id": "binary_sensor.leak", "camera_id": "living", "label": "basement leak"}])
    ha.set("binary_sensor.leak", "off", device_class="moisture")
    link.pull()
    assert ws.alerts() == []
    ha.set("binary_sensor.leak", "on", device_class="moisture")
    link.pull()
    assert [a["text"] for a in ws.alerts()] == ["Water leak: Basement leak detected water"]


def test_out_publishes_only_what_its_access_allows_and_logs_it(home):
    m, b, pol, api, ws, link, ha, people, clock = home
    people("living", 2)
    people("bedroom", 1)  # private room: never counted, never named
    g, _ = pol.add_grant("Home Assistant", kinds=["presence"], detail="summary", now=NOW)
    link.configure(grant_id=g.id)
    assert link.run_once() == "2 state(s) and 0 alert(s) out"
    states = {p.rsplit("/", 1)[1]: body for p, body in ha.posted if p.startswith("/api/states/")}
    assert states["binary_sensor.vestibule_anyone_home"]["state"] == "on"
    assert states["sensor.vestibule_living_room_people"]["state"] == "2"
    assert not any("bedroom" in k for k in states)
    n = len(ha.posted)
    link.run_once()
    assert len(ha.posted) == n  # unchanged states aren't re-sent
    log = pol.audit(g.id, limit=5)
    assert len(log) == 1 and log[0]["tool"] == "home_assistant" and "vestibule_anyone_home=on" in log[0]["reason"]


def test_yes_no_access_sends_no_rooms_and_revoking_stops_it(home):
    m, b, pol, api, ws, link, ha, people, clock = home
    people("living", 1)
    g, _ = pol.add_grant("Home Assistant", kinds=["presence"], detail="aggregate", now=NOW)
    link.configure(grant_id=g.id)
    link.run_once()
    assert {p for p, _ in ha.posted} == {"/api/states/binary_sensor.vestibule_anyone_home"}
    pol.revoke(g.id, now=NOW)
    link.run_once()
    assert ha.sent("/api/states/binary_sensor.vestibule_anyone_home")[-1]["state"] == "unavailable"


def test_alerts_go_out_once_and_only_if_allowed(home):
    m, b, pol, api, ws, link, ha, people, clock = home
    ws.save(Watcher("arr", "Arrival", "room_activity", cooldown_s=0))
    g, _ = pol.add_grant("Home Assistant", kinds=["presence"], detail="summary", now=NOW)
    link.configure(grant_id=g.id)
    people("front", 1)
    assert ws.alerts(), "the watcher should have fired"
    link.run_once()
    link.run_once()
    events = ha.sent("/api/events/vestibule_alert")
    assert len(events) == 1 and events[0]["what"] == "Arrival: 1 person in the entryway" and events[0]["room"] == "entryway"
    assert ha.sent("/api/states/sensor.vestibule_last_alert")[0]["state"] == events[0]["what"]
    # An access without presence gets no presence alerts
    g2, _ = pol.add_grant("Pets only", kinds=["pets"], detail="summary", now=NOW)
    link.configure(grant_id=g2.id)
    ha.posted.clear()
    link.run_once()
    assert ha.sent("/api/events/vestibule_alert") == []
    assert ha.sent("/api/states/binary_sensor.vestibule_anyone_home")[-1]["state"] == "unavailable"
