import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import vestibule.ask as ask_mod
from vestibule.agent_api import AgentAPI
from vestibule.boundaries import Boundaries
from vestibule.ingest import Pipeline
from vestibule.llm import LLMReply
from vestibule.memory import Memory
from vestibule.policy import Policy, PolicyView
from vestibule.scene import normalize

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 20, 21, 0, tzinfo=TZ).astimezone(timezone.utc)


def S(people=0, acts=(), pets=(), objects=()):
    return normalize({"people": {"count": people, "activities": list(acts)},
                      "pets": [{"kind": k, "activity": a} for k, a in pets],
                      "objects": [{"name": n, "location": l} for n, l in objects]})


def at(h, m=0, day=20):
    return datetime(2026, 11, day, h, m, tzinfo=TZ)


@pytest.fixture
def home():
    m = Memory()
    m.add_camera("kitchen", "Kitchen cam", "kitchen")
    m.add_camera("living", "Living room cam", "living room")
    m.add_camera("bedroom", "Bedroom cam", "bedroom")
    p = Pipeline(m)

    def feed(cam, scene, start, n=3):
        for i in range(n):
            p.process_scene(cam, scene, start + timedelta(seconds=10 * i))

    feed("kitchen", S(1, ["cooking"], objects=[("keys", "kitchen counter")]), at(8, day=19))  # yesterday
    feed("kitchen", S(0, objects=[("keys", "kitchen counter")]), at(9, day=19), 4)
    feed("bedroom", S(1, ["sleeping"], objects=[("wallet", "nightstand")]), at(14))
    feed("living", S(2, ["watching tv"], pets=[("dog", "lying on the rug")], objects=[("remote", "sofa")]), at(20, 58))  # recent: online at 9 pm
    pol = Policy(m)
    api = AgentAPI(m, pol, clock=lambda: NOW, tz=TZ, boundaries=Boundaries(m, TZ, seed_defaults=False))
    return m, pol, api


def grant(pol, name="Hermes", **kw):
    return pol.add_grant(name, now=NOW, **kw)


def test_tokens_are_hashed_and_checked(home):
    m, pol, _ = home
    g, token = grant(pol, kinds=["presence"])
    assert token.startswith("vst_") and len(token) > 40
    assert token not in str(m.db.execute("SELECT * FROM grants").fetchall()[0][:])
    assert pol.authenticate(token, NOW).id == g.id == "hermes"
    assert pol.authenticate("vst_wrong", NOW) is None
    g2, _ = grant(pol)  # same name -> unique id
    assert g2.id == "hermes-2"
    with pytest.raises(ValueError):
        grant(pol, kinds=["faces"])
    with pytest.raises(ValueError):
        grant(pol, cameras=["garage"])


def test_revoke_and_expiry(home):
    _, pol, api = home
    g, token = grant(pol, kinds=["presence"])
    assert api.who_is_home(pol.authenticate(token, NOW))["ok"]
    assert pol.revoke(g.id, NOW)
    assert pol.authenticate(token, NOW) is None
    assert api.who_is_home(pol.authenticate(token, NOW))["error"].startswith("Access denied")
    g3, t3 = grant(pol, "Temp", expires_at=NOW + timedelta(hours=1))
    assert pol.authenticate(t3, NOW) and pol.authenticate(t3, NOW + timedelta(hours=2)) is None


def test_aggregate_detail_hides_rooms_and_exact_times(home):
    _, pol, api = home
    g, _ = grant(pol, "Cloud assistant", kinds=["presence", "pets"], detail="aggregate")
    r = api.who_is_home(g)
    assert r == {"ok": True, "anyone_home": True, "as_of": "8pm"}
    assert "room" not in str(api.pets_status(g)) and api.pets_status(g)["pets_in_view"] == ["dog"]
    assert not api.who_is_home(g, room="living room")["ok"]
    assert "needs 'summary' detail" in api.recent_events(g)["error"]
    assert not asyncio.run(api.ask_home(g, "anything"))["ok"]


def test_cameras_kinds_and_unshared_rooms_do_not_leak(home):
    _, pol, api = home
    g, _ = grant(pol, cameras=["kitchen", "living"], kinds=["presence", "activities", "pets", "objects"])
    rooms = {r["room"] for r in api.who_is_home(g)["rooms"]}
    assert rooms == {"kitchen", "living room"}  # no bedroom
    # Bedroom exists but isn't shared: same reply as a room with no camera at all.
    assert api.who_is_home(g, room="bedroom")["error"].replace("bedroom", "attic") == api.who_is_home(g, room="attic")["error"]
    assert api.where_is(g, "wallet") == {"ok": True, "found": False,
                                         "answer": "Not seen on any camera shared with you: wallet.", }
    assert api.where_is(g, "remote")["results"][0]["room"] == "living room"
    g2, _ = grant(pol, "No objects", kinds=["presence"])
    assert "Not shared with you: object locations" in api.where_is(g2, "remote")["error"]


def test_history_window_limits_the_past(home):
    _, pol, api = home
    g24, _ = grant(pol, kinds=["presence", "objects"], history_hours=24)
    gall, _ = grant(pol, "All", kinds=["presence", "objects"], history_hours=None)
    glive, _ = grant(pol, "Live", kinds=["presence", "objects"], history_hours=0)
    assert all("yesterday" not in e["time"] for e in api.recent_events(g24, hours=48)["events"])
    assert "note" in api.recent_events(g24, hours=48)
    assert any("yesterday" in e["time"] for e in api.recent_events(gall, hours=48)["events"])
    assert api.recent_events(glive)["events"] == []
    # Yesterday's keys: invisible with a 24 h window, visible with full history (still on the counter).
    assert api.where_is(gall, "keys")["results"][0]["location"] == "kitchen counter"
    assert api.where_is(g24, "keys")["results"][0]["since"] is None  # seen now, but when they arrived is outside the window


def test_model_only_sees_facts_inside_the_grant(home, monkeypatch):
    _, pol, api = home
    seen = {}

    async def fake_chat(messages, config=None, client=None):
        seen["prompt"] = messages[-1]["content"]
        return LLMReply(True, "Two people are watching TV in the living room [N1].", "fake", 0.1)

    monkeypatch.setattr(ask_mod, "chat", fake_chat)
    g, _ = grant(pol, cameras=["living"], kinds=["presence", "activities"], detail="full")
    r = asyncio.run(api.ask_home(g, "What interesting things happened today?"))
    assert r["ok"] and r["phrased_by"] == "fake"
    p = seen["prompt"].lower()
    assert "living room" in p and "bedroom" not in p and "kitchen" not in p and "wallet" not in p and "dog" not in p


def test_summary_detail_never_calls_a_model(home, monkeypatch):
    _, pol, api = home

    async def boom(*a, **k):
        raise AssertionError("model must not be called at summary detail")

    monkeypatch.setattr(ask_mod, "chat", boom)
    g, _ = grant(pol, kinds=list(("presence", "activities", "pets", "objects")), detail="summary")
    a = asyncio.run(api.ask_home(g, "Where is the remote?"))
    assert a["ok"] and a["phrased_by"] == "record" and "sofa" in a["answer"]
    r = asyncio.run(api.daily_recap(g))
    assert r["ok"] and r["phrased_by"] == "record" and r["totals"]["pets_seen"] == ["dog"]


def test_every_call_is_audited(home):
    _, pol, api = home
    g, _ = grant(pol, kinds=["presence"])
    api.what_can_i_see(g)
    api.who_is_home(g)
    api.where_is(g, "keys")
    api.who_is_home(None)
    log = pol.audit()
    assert [(e["agent_id"], e["tool"], e["decision"]) for e in reversed(log)] == [
        ("hermes", "what_can_i_see", "allowed"), ("hermes", "who_is_home", "allowed"),
        ("hermes", "where_is", "denied"), ("unknown", "who_is_home", "denied")]
    assert log[1]["args"] == {"item": "keys"} and "object locations" in log[1]["reason"]
    desc = api.what_can_i_see(g)["access"]
    assert desc["rooms"] == ["bedroom", "kitchen", "living room"] and desc["history"] == "last 24 hours"


def test_policy_view_strips_ungranted_kinds(home):
    m, pol, _ = home
    g, _ = grant(pol, kinds=["pets"])
    v = PolicyView(m, g, NOW)
    living = next(s for s in v.now() if s["camera_id"] == "living")
    assert living["people"] == 0 and living["activities"] == [] and living["objects"] == []
    assert living["pets"] == [("dog", "lying")]
    assert {e["kind"] for e in v.events()} <= {"pet_appeared", "pet_left", "pet_activity"}


def test_aggregate_access_does_not_learn_the_layout_and_empty_answers_say_shared(home):
    _, pol, api = home
    g, _ = grant(pol, "Cloud", kinds=["presence"], detail="aggregate")
    d = api.what_can_i_see(g)["access"]
    assert d["rooms"] == ["whole home (no per-room detail)"] and d["cameras"] == ["3 camera(s)"]
    g2, _ = grant(pol, "Living only", cameras=["living"], kinds=["presence"], detail="summary")
    a = asyncio.run(api.ask_home(g2, "what happened yesterday?"))
    assert a["answer"] == "There’s nothing about that yesterday in what you’re allowed to see."


def test_a_stopped_camera_is_offline_not_an_unchanged_room(home):
    m, pol, _ = home
    later = NOW + timedelta(minutes=30)          # nothing has arrived for 30 minutes
    api = AgentAPI(m, pol, clock=lambda: later, tz=TZ, boundaries=Boundaries(m, TZ, seed_defaults=False))
    g, _ = grant(pol, kinds=["presence", "activities"])
    r = api.who_is_home(g)
    assert r["anyone_home"] is None
    living = next(x for x in r["rooms"] if x["room"] == "living room")
    assert living["camera_offline"] is True and "people" not in living
    a = asyncio.run(api.ask_home(g, "is anyone home right now?"))
    assert a["answer"] == "The cameras in the bedroom, kitchen and living room are off or offline, so there’s no telling."


def test_agent_hears_the_same_reply_whether_something_was_held_back_or_never_happened(home, monkeypatch):
    """The model has no facts about it either way; the agent must not get a false 'no', or a hint."""
    _, pol, api = home
    monkeypatch.setattr(ask_mod, "chat", lambda *a, **k: _reply("ANSWER: No, there was no baby today."))
    g, _ = grant(pol, cameras=["living"], kinds=["presence", "activities"], detail="full")
    a = asyncio.run(api.ask_home(g, "Was there a baby in the living room today?"))
    b = asyncio.run(api.ask_home(g, "Was there a giraffe in the living room today?"))
    assert a["answer"] == b["answer"] == "There’s nothing about that today in what you’re allowed to see."


async def _reply(text):
    return LLMReply(True, text, "fake", 0.1)
