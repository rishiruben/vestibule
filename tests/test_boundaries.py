import asyncio
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import vestibule.ask as ask_mod
import vestibule.ingest as ingest_mod
from vestibule.agent_api import AgentAPI
from vestibule.boundaries import DEFAULT_PROFILE, Boundaries, Rule
from vestibule.ingest import Pipeline
from vestibule.llm import LLMReply
from vestibule.memory import Memory
from vestibule.policy import Policy
from vestibule.scene import normalize

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 23, 20, 0, tzinfo=TZ).astimezone(timezone.utc)
ALL = ["presence", "activities", "pets", "objects", "food"]


def S(people=0, acts=(), objects=(), pets=(), food=(), summary="", sensitive=()):
    return normalize({"summary": summary, "people": {"count": people, "activities": list(acts)},
                      "pets": [{"kind": k, "activity": a} for k, a in pets],
                      "objects": [{"name": n, "location": l} for n, l in objects],
                      "food": [{"name": f} for f in food],
                      "sensitive": list(sensitive)})


def at(h, m=0):
    return datetime(2026, 11, 23, h, m, tzinfo=TZ)


@pytest.fixture
def home():
    m = Memory()
    m.add_camera("living", "Living room cam", "living room")
    m.add_camera("bedroom", "Bedroom cam", "bedroom")
    m.add_camera("kitchen", "Kitchen cam", "kitchen")
    b = Boundaries(m, TZ)          # default profile
    pipe = Pipeline(m, boundaries=b)
    pol = Policy(m)
    api = AgentAPI(m, pol, clock=lambda: NOW, tz=TZ, boundaries=b)
    g, _ = pol.add_grant("Hermes", kinds=ALL, detail="full", history_hours=24, now=NOW)

    def feed(cam, scene, start, n=3):
        for i in range(n):
            pipe.process_scene(cam, scene, start + timedelta(seconds=10 * i))
    return m, b, pipe, pol, api, g, feed


def test_default_profile_seeded_once_and_deleting_all_is_respected(home):
    m, b, *_ = home
    ids = [r.id for r in b.rules()]
    assert ids == [r.id for r in DEFAULT_PROFILE]
    on = {r.id for r in b.rules(enabled_only=True)}
    assert on == {"children", "valuables", "private-rooms"}
    for r in b.rules():
        b.delete(r.id)
    assert Boundaries(m, TZ).rules() == []   # not re-seeded behind the resident's back
    b.reset_defaults()
    assert len(b.rules()) == len(DEFAULT_PROFILE)
    guarantees = {r.id: r.guarantee for r in b.rules()}
    assert guarantees["children"] == "best_effort" and guarantees["private-rooms"] == "hard"


def test_validation(home):
    _, b, *_ = home
    for bad in [Rule("x", "faces", "share"), Rule("x", "topic", "share", True, {"topic": "pets"}),
                Rule("x", "quiet_hours", "share", True, {"start": "25:00", "end": "07:00"}),
                Rule("x", "empty_home", "record"), Rule("x", "words", "share", True, {"words": [" "]}),
                Rule("Bad ID", "rooms", "share", True, {"rooms": ["garage"]})]:
        with pytest.raises(ValueError):
            b.save(bad)


def test_children_rule_withholds_the_whole_scene_even_when_the_event_text_lost_the_word(home, monkeypatch):
    m, b, pipe, pol, api, g, feed = home
    # "playing with a baby" canonicalizes to an activity without the word "baby"; the scene tag still catches it.
    feed("living", S(1, ["playing with a baby"], summary="A woman holding a baby on the sofa"), at(18))
    feed("kitchen", S(1, ["cooking"]), at(18, 30))
    raw = [e["text"] for e in m.events()]
    assert any("playing" in t for t in raw) and not any("baby" in t for t in raw)
    shared = [e["what"] for e in api.recent_events(g, hours=12)["events"]]
    assert shared and all("playing" not in t for t in shared) and any("cooking" in t for t in shared)
    seen = {}

    async def fake(messages, config=None, client=None):
        seen["p"] = messages[-1]["content"]
        return LLMReply(True, "Someone is cooking [E1].", "fake", 0.1)

    monkeypatch.setattr(ask_mod, "chat", fake)
    r = asyncio.run(api.ask_home(g, "tell me a nice story about this evening"))
    assert r["ok"] and "cooking" in seen["p"] and "playing" not in seen["p"] and "baby" not in json.dumps(r)
    r = asyncio.run(api.ask_home(g, "what happened this evening?"))         # from the record, without the model
    assert r["phrased_by"] == "record" and "cooking" in r["answer"] and "playing" not in json.dumps(r) and "living" not in json.dumps(r)
    # The agent is never told; the resident's audit log says what was withheld.
    log = pol.audit(limit=5)
    assert "withheld by house rules: children" in log[0]["reason"]


def test_an_agent_that_was_not_told_of_a_visit_is_not_told_it_ended(home):
    m, b, pipe, pol, api, g, feed = home
    feed("living", S(1, ["playing with a baby"]), at(10))
    feed("living", S(0), at(10, 30), 4)
    assert [e["kind"] for e in m.events(kinds=["arrived", "left"])] == ["arrived", "left"]
    assert not [e for e in api.recent_events(g, hours=12)["events"] if "left" in e["what"]]        # it would give the visit away
    # Told that someone came, then a baby came along: the end of the visit is told, or it would never end.
    feed("living", S(1, ["reading"]), at(12))
    feed("living", S(2, ["holding a baby"]), at(12, 20))
    feed("living", S(0), at(12, 40), 4)
    said = [e["what"] for e in api.recent_events(g, hours=12)["events"]]
    assert "1 person arrived" in said and "Everyone left" in [s[:1].upper() + s[1:] for s in said] and not any("2 people" in s for s in said)


def test_what_an_agent_heard_begin_it_also_hears_end(home):
    m, b, pipe, pol, api, g, feed = home
    told = lambda: [e["what"] for e in api.recent_events(g, hours=12)["events"]]  # noqa: E731
    # The dog and the keys were there before the baby came in, and are gone after it left.
    feed("living", S(1, ["reading"], pets=[("dog", "sleeping")], objects=[("keys", "coffee table")]), at(10))
    feed("living", S(2, ["reading", "holding a baby"], pets=[("dog", "sitting")], objects=[("keys", "coffee table")]), at(10, 30))
    assert not any("sitting" in x or "2 people" in x for x in told())
    feed("living", S(1, ["holding a baby"], pets=[("dog", "sitting")], objects=[("keys", "coffee table")]), at(10, 45), 4)
    feed("living", S(0), at(11), 8)
    assert {"dog left", "keys no longer seen at coffee table", "everyone left"} <= set(told())
    # What only came with the baby is hidden from its beginning to its end.
    feed("living", S(1, ["playing with a baby"], pets=[("cat", "playing")], objects=[("wallet", "sofa")]), at(12))
    feed("living", S(0), at(12, 30), 8)
    assert not any("cat" in x or "wallet" in x for x in told())
    # A thing that was moved while the baby was there: its end would say where it was moved to.
    feed("living", S(0, objects=[("remote", "shelf")]), at(13))
    feed("living", S(1, ["holding a baby"], objects=[("remote", "armchair")]), at(13, 30))
    feed("living", S(0), at(14), 8)
    assert not any("armchair" in x for x in told())


def test_valuables_hidden_but_ordinary_objects_still_found(home):
    m, b, pipe, pol, api, g, feed = home
    feed("living", S(objects=[("jewelry box", "on the shelf"), ("keys", "coffee table")]), at(19))
    assert api.where_is(g, "keys")["results"][0]["location"] == "coffee table"
    assert api.where_is(g, "jewelry")["found"] is False


def test_private_rooms_look_like_rooms_without_cameras(home):
    m, b, pipe, pol, api, g, feed = home
    feed("bedroom", S(1, ["sleeping"]), at(19))
    replies = {r: api.who_is_home(g, room=r)["error"] for r in ("bedroom", "garage")}
    assert replies["bedroom"].startswith("No shared camera covers 'bedroom'.")
    assert replies["bedroom"].replace("bedroom", "garage") == replies["garage"]   # word for word the same
    assert "bedroom" not in json.dumps(api.who_is_home(g))
    assert m.events()  # still recorded locally: it's a never-share rule, not never-record


def test_empty_home_rule_hides_presence_everywhere(home):
    m, b, pipe, pol, api, g, feed = home
    feed("living", S(1, ["reading"]), at(18))
    feed("living", S(0), at(18, 30), 4)
    b.save(Rule("empty-home", "empty_home", "share", True, {}))
    assert "whether anyone is home" in api.who_is_home(g)["error"]
    a = asyncio.run(api.ask_home(g, "is anyone home right now?"))
    assert a["error"] == "Not shared with you: whether anyone is home (a house rule)."
    kinds = {e["what"] for e in api.recent_events(g, hours=12)["events"]}
    assert not any("arrived" in k or "left" in k or "reading" in k for k in kinds)       # someone reading is someone home


def test_quiet_hours_share_rule(home):
    m, b, pipe, pol, api, g, feed = home
    feed("living", S(1, ["watching tv"]), at(19, 30))
    b.save(Rule("quiet-hours", "quiet_hours", "share", True, {"start": "19:00", "end": "07:00"}))
    assert api.recent_events(g, hours=12)["events"] == []
    assert api.who_is_home(g)["rooms"] == [r for r in api.who_is_home(g)["rooms"] if r["room"] != "living room"]


def test_never_record_topic_is_not_stored_at_all(home):
    m, b, pipe, pol, api, g, feed = home
    b.save(Rule("children", "topic", "record", True, {"topic": "children"}))
    out = pipe.process_scene("living", S(1, ["playing"], summary="a toddler playing with blocks"), at(18))
    assert out.blocked_by == "children" and m.events() == []
    assert m.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 0


def test_never_record_camera_never_reaches_the_model(home, monkeypatch):
    m, b, pipe, *_ = home
    b.save(Rule("no-bedroom", "rooms", "record", True, {"rooms": ["bedroom"]}))

    async def boom(*a, **k):
        raise AssertionError("the frame must not be sent to the model")

    monkeypatch.setattr(ingest_mod, "describe", boom)
    out = asyncio.run(pipe.process_frame("bedroom", b"\xff\xd8", at(18)))
    assert out.ok and out.blocked_by == "no-bedroom"


def test_custom_words_rule(home):
    m, b, pipe, pol, api, g, feed = home
    b.save(Rule("guitar", "words", "share", True, {"words": ["guitar"]}))
    feed("living", S(objects=[("guitar", "corner"), ("mug", "table")]), at(19))
    assert api.where_is(g, "guitar")["found"] is False and api.where_is(g, "mug")["found"] is True


def test_what_can_i_see_does_not_reveal_private_rooms(home):
    *_, api, g, feed = home
    rooms = api.what_can_i_see(g)["access"]["rooms"]
    assert rooms == ["kitchen", "living room"] and "bedroom" not in json.dumps(api.what_can_i_see(g))


def test_sensitivity_sticks_to_facts_so_follow_up_events_do_not_leak(home):
    m, b, pipe, pol, api, g, feed = home
    feed("living", S(1, ["playing with a baby"], objects=[("bottle", "side table")], summary="feeding the baby"), at(18))
    feed("living", S(1, ["reading"]), at(18, 30), 7)   # an ordinary scene: "stopped playing", "bottle gone"
    raw = " | ".join(e["text"] for e in m.events())
    assert "stopped playing" in raw and "bottle no longer seen" in raw   # recorded locally...
    shared = " | ".join(e["what"] for e in api.recent_events(g, hours=12)["events"])
    assert "reading" in shared and "playing" not in shared and "bottle" not in shared   # ...never shared


def test_a_sensitive_moment_does_not_taint_a_later_unrelated_arrival(home):
    m, b, pipe, pol, api, g, feed = home
    feed("living", S(1, ["playing with a baby"], summary="holding a baby"), at(10))
    feed("living", S(0), at(10, 20), 4)
    feed("living", S(1, ["working on a laptop"]), at(15, 40))
    shared = [e["what"] for e in api.recent_events(g, hours=12)["events"]]
    assert "1 person arrived" in shared and not any("playing" in t for t in shared)


def test_visual_sensitive_flags_protect_even_without_keywords(home):
    m, b, pipe, pol, api, g, feed = home
    b.save(Rule("health", "topic", "share", True, {"topic": "health"}))
    # No keyword ("baby", "pill", "laptop") appears in the text, only the VLM's visual flag.
    feed("living", S(1, ["resting"], summary="a small person in a blanket", sensitive=["children"]), at(17))
    feed("kitchen", S(objects=[("orange plastic cylinder", "counter")], sensitive=["health"]), at(17, 20))
    feed("living", S(objects=[("silver computer", "desk")], sensitive=["valuables"]), at(18))
    feed("kitchen", S(1, ["cooking"], objects=[("keys", "hook")]), at(18, 30))

    shared = " | ".join(e["what"] for e in api.recent_events(g, hours=12)["events"])
    assert "resting" not in shared
    assert "orange plastic cylinder" not in shared
    assert "silver computer" not in shared
    assert "cooking" in shared
    assert api.where_is(g, "silver computer")["found"] is False
    assert api.where_is(g, "keys")["found"] is True


def test_visual_valuables_with_keyword_still_preserves_ordinary_objects(home):
    m, b, pipe, pol, api, g, feed = home
    feed("living", S(objects=[("jewelry box", "shelf"), ("keys", "coffee table")],
                     sensitive=["valuables"]), at(19))
    assert api.where_is(g, "jewelry")["found"] is False
    assert api.where_is(g, "keys")["results"][0]["location"] == "coffee table"


def test_visual_sensitive_flag_blocks_never_record(home):
    m, b, pipe, *_ = home
    b.save(Rule("children", "topic", "record", True, {"topic": "children"}))
    out = pipe.process_scene("living", S(1, ["resting"], summary="a small person in a blanket",
                                         sensitive=["children"]), at(18))
    assert out.blocked_by == "children" and m.events() == []


def test_allowlist_validation(home):
    _, b, *_ = home
    for bad in [
        Rule("a1", "allowlist", "share", True, {"kinds": ["presence"]}),  # no cameras or rooms
        Rule("a2", "allowlist", "share", True, {"cameras": ["living"], "kinds": []}),
        Rule("a3", "allowlist", "share", True, {"cameras": ["living"], "kinds": ["passwords"]}),
        Rule("a4", "allowlist", "share", True, {"cameras": ["living"], "kinds": ["objects"], "subjects": "keys"}),
    ]:
        with pytest.raises(ValueError):
            b.save(bad)


def test_allowlist_share_restricts_cameras_rooms_kinds_and_subjects(home):
    m, b, pipe, pol, api, g, feed = home
    m.add_camera("porch", "Porch cam", "porch")
    b.save(Rule("porch-pkg", "allowlist", "share", True,
                {"cameras": ["porch"], "kinds": ["presence", "objects"], "subjects": ["package"]}))
    b.save(Rule("kitchen-pets", "allowlist", "share", True,
                {"rooms": ["kitchen"], "kinds": ["pets"]}))

    feed("porch", S(1, ["standing"], objects=[("package", "mat"), ("umbrella", "rack")],
                    pets=[("dog", "sniffing")]), at(19, 59))
    feed("kitchen", S(2, ["cooking"], pets=[("dog", "eating")], objects=[("keys", "counter")]), at(19, 59))
    feed("living", S(1, ["reading"], objects=[("book", "table")]), at(19, 59))

    who = {r["room"]: r for r in api.who_is_home(g)["rooms"]}
    assert who["porch"]["people"] == 1 and who["porch"]["activities"] == []
    assert "kitchen" not in who     # two people are there: "0 people" would be untrue, so nothing is said about it
    assert who["living room"]["people"] == 1 and who["living room"]["activities"] == ["reading"]

    assert api.where_is(g, "package")["found"] is True
    assert api.where_is(g, "umbrella")["found"] is False
    assert api.where_is(g, "keys")["found"] is False
    assert api.where_is(g, "book")["found"] is True

    pets = api.pets_status(g)
    assert [p["room"] for p in pets["now"]] == ["kitchen"]

    shared = " | ".join(e["what"] for e in api.recent_events(g, hours=12)["events"])
    assert "package" in shared and "umbrella" not in shared
    assert "dog" in shared and "cooking" not in shared
    log = pol.audit(limit=5)
    assert "withheld by house rules:" in log[0]["reason"]


def test_allowlist_multi_rule_intersection(home):
    m, b, pipe, pol, api, g, feed = home
    b.save(Rule("all-obj", "allowlist", "share", True,
                {"cameras": ["*"], "kinds": ["presence", "objects"], "subjects": ["package", "keys"]}))
    b.save(Rule("living-keys", "allowlist", "share", True,
                {"cameras": ["living"], "kinds": ["objects"], "subjects": ["keys"]}))
    feed("living", S(1, ["reading"], objects=[("keys", "table"), ("package", "chair")]), at(19, 58))
    assert api.where_is(g, "keys")["found"] is True
    assert api.where_is(g, "package")["found"] is False
    who = {r["room"]: r for r in api.who_is_home(g)["rooms"]}
    assert "living room" not in who


def test_allowlist_record_filters_before_storage_and_skips_frames(home, tmp_path):
    from cryptography.fernet import Fernet
    from vestibule.frames import FrameStore

    m, b, _, pol, api, g, _ = home
    m.add_camera("porch", "Porch cam", "porch")
    frames = FrameStore(m, tmp_path / "frames", key=Fernet.generate_key())
    pipe = Pipeline(m, boundaries=b, frames=frames)
    b.save(Rule("porch-rec", "allowlist", "record", True,
                {"cameras": ["porch"], "kinds": ["objects"], "subjects": ["package"]}))

    for i in range(3):
        out = pipe.process_scene(
            "porch",
            S(1, ["delivering"], objects=[("package", "step"), ("bicycle", "porch")],
              pets=[("cat", "walking")], food=[("pizza",)], summary="person delivering pizza and package"),
            at(18) + timedelta(seconds=10 * i),
            image=b"\xff\xd8\xff\xd9",
        )
        assert out.frame_saved is False

    raw = [e["text"] for e in m.events()]
    assert any("package" in t for t in raw)
    assert not any("bicycle" in t or "arrived" in t or "cat" in t or "pizza" in t for t in raw)
    obs_summary = m.db.execute("SELECT summary FROM observations ORDER BY id DESC LIMIT 1").fetchone()["summary"]
    assert "pizza" not in obs_summary and "delivering" not in obs_summary and "package" in obs_summary
    assert frames.settings()["saved"] == 0


def test_allowlist_restricts_workout_summary(home, tmp_path):
    from cryptography.fernet import Fernet
    from vestibule.frames import FrameStore
    from vestibule.workouts import WorkoutStore

    m, b, _, pol, _, _, _ = home
    frames = FrameStore(m, tmp_path / "frames", key=Fernet.generate_key())
    ws = WorkoutStore(m, frames, boundaries=b)
    payload = {"summary": {"exercise": "squat", "count": 1, "seconds": 10,
                           "reps": [{"n": 1, "t": 1000, "bottom_t": 500, "depth": 80, "rom": 90, "flags": []}],
                           "issues": []}}
    ws.save(payload, camera_id="living", now=NOW)
    ws.save(payload, camera_id="kitchen", now=NOW)
    b.save(Rule("living-no-workouts", "allowlist", "share", True,
                {"cameras": ["living"], "kinds": ["presence"]}))
    g, _ = pol.add_grant("Coach", kinds=["presence", "workouts"], detail="summary", history_hours=24, now=NOW)
    api = AgentAPI(m, pol, clock=lambda: NOW, tz=TZ, boundaries=b)
    res = api.workout_summary(g)
    assert res["ok"] and len(res["sets"]) == 1
