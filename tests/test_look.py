"""A look, right now: for what the record can't answer and a camera can."""
import asyncio
import json
import math
from datetime import timedelta

import httpx
import pytest

from test_app_api import NOW, App, S, picture

from vestibule import look as looking
from vestibule.look import read, understand
from vestibule.vlm import VLMConfig


@pytest.fixture
def a(tmp_path, monkeypatch):
    monkeypatch.setenv("VESTIBULE_SECRETS", str(tmp_path / "secrets.json"))
    return App(tmp_path)


def asked(a, q, **more):
    return a.c.post("/api/ask", json={"question": q, **more}).json()


@pytest.mark.parametrize("q,question,thing,state", [
    ("Is the stove on?", "Is the stove on?", "stove", "on"),
    ("Did I leave the stove on?", "Is the stove on?", "stove", "on"),
    ("did i turn the oven off", "Is the oven off?", "oven", "off"),
    ("Can you check if the living room window is still open?", "Is the living room window open?", "living room window", "open"),
    ("Did we close the blinds?", "Are the blinds closed?", "blinds", "closed"),
    ("Is there milk on the kitchen counter right now?", "Is there milk on the kitchen counter?", "milk on the kitchen counter", ""),
    ("What color is the couch?", "What color is the couch?", "couch", ""),
    ("What does the porch look like?", "What does the porch look like?", "porch", ""),
    ("Show me the kitchen", "", "kitchen", ""),
    ("Did I lock the front door?", "", "front door", "locked"),                    # no picture can show that
])
def test_what_a_question_wants_to_see(q, question, thing, state):
    w = understand(q)
    assert (w.question, w.thing, w.state) == (question, thing, state)


@pytest.mark.parametrize("q", ["Was the stove on this morning?", "When did the dog eat?", "Is my mom coming tomorrow?", "Are you there?", "How often is the window open?", "Did the dog eat today?",
                               "Is it cold?", "Show me what happened yesterday", "Should I turn off the oven?", ""])
def test_and_what_isnt_about_right_now(q):
    assert understand(q) is None


def test_it_looks_where_the_thing_is(a):
    at = lambda q: (lambda x: (x["camera"], x["nowhere"]))(asked(a, q)["look"])  # noqa: E731
    assert at("Is the stove on?") == ("kitchen", "") and at("What color is the couch?") == ("living", "") and at("Is the baby asleep?") == ("bed", "")
    assert at("Is the bedroom window open?") == ("bed", "") and at("Is the garage light on?") == (None, "No camera covers the garage.")
    assert at("Is the fish tank clean?") == (None, "")                              # no idea where: the page asks which room
    assert [r["room"] for r in asked(a, "Is the stove on?")["look"]["rooms"]][0] == "kitchen"
    # What the resident wrote is always in view says more than where such a thing usually is.
    a.c.put("/api/household", json={"cameras": {"living": {"in_view": "a wood stove, sofa"}}})
    assert at("Is the stove on?")[0] == "living" and at("Is the oven on?")[0] == "living"
    a.feed("bed", S(0, objects=[("fish tank", "dresser")]))
    assert at("Is the fish tank clean?")[0] == "bed"                                 # a camera sees one now


def test_what_the_record_knows_is_still_answered_from_the_record(a):
    a.feed("kitchen", S(1, ["cooking"], [("dog", "eating")], [("keys", "counter")]))
    assert asked(a, "Where are the keys?")["source"] == asked(a, "Is anyone in the kitchen?")["source"] == asked(a, "Did the dog eat today?")["source"] == "record"
    assert "Show me the kitchen" in asked(a, "Is anyone in the kitchen?")["next"]    # and seeing it is one tap away
    assert asked(a, "Show me the kitchen")["look"]["camera"] == "kitchen" and asked(a, "What was the stove like yesterday?").get("look") is None
    assert "Show me the kitchen" in a.c.get("/api/home").json()["tries"]


def test_the_picture_comes_at_once_and_isnt_kept(a):
    a.bridge.submit("kitchen", picture(90))
    counts = lambda: [a.m.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("events", "observations", "audit", "alerts")]  # noqa: E731
    before = counts()
    x = a.c.post("/api/look", json={"camera": "kitchen", "question": "Is the stove on?"}).json()
    assert (x["room"], x["taken"], x["reading"]) == ("kitchen", "", False)           # this home has no model, so there's only the picture
    r = a.c.get(f"/api/look/{x['id']}/picture")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.headers["cache-control"] == "no-store"
    assert a.c.get(f"/api/look/{x['id']}").json() == {"said": None, "done": True} and counts() == before
    a.t = NOW + timedelta(minutes=4)
    assert a.c.post("/api/look", json={"camera": "kitchen"}).json()["taken"].startswith("today at ")
    a.t = NOW + timedelta(minutes=11)
    assert a.c.get(f"/api/look/{x['id']}/picture").status_code == 400                # over
    old = a.c.post("/api/look", json={"camera": "kitchen"})
    assert old.status_code == 400 and old.json()["error"].startswith("Kitchen cam hasn’t sent a picture since ")


def test_no_looking_where_nothing_may_be_recorded_or_when_watching_is_off(a):
    from vestibule.boundaries import Rule
    for cam in ("kitchen", "living"):
        a.bridge.submit(cam, picture())
    a.b.save(Rule("off-record", "rooms", "record", True, {"rooms": ["living room"]}))
    assert "living room" not in [r["room"] for r in asked(a, "Is the stove on?")["look"]["rooms"]]
    r = a.c.post("/api/look", json={"camera": "living"})
    assert r.status_code == 400 and r.json()["error"] == "A house rule says that nothing is recorded in the living room, so there’s no looking there either."
    a.c.post("/api/watching", json={"on": False})
    assert a.c.post("/api/look", json={"camera": "kitchen"}).json()["error"] == "The cameras are switched off, so there’s nothing to see."
    a.c.post("/api/watching", json={"on": True})
    assert a.c.post("/api/look", json={"camera": "kitchen"}).json()["error"] == "Kitchen cam hasn’t sent a picture yet."       # what it held went when watching stopped


def test_a_camera_on_the_network_gives_a_fresh_picture(a):
    a.m.set_source("kitchen", "snapshot", url="http://192.168.1.31/shot.jpg")
    shots = []

    async def fetch(src):
        shots.append(src.camera_id)
        if len(shots) > 1:
            raise ValueError("couldn't reach the camera: no answer (timed out)")
        return picture(60)
    a.bridge.fetch_snapshot = fetch
    assert a.c.post("/api/look", json={"camera": "kitchen"}).json()["room"] == "kitchen" and shots == ["kitchen"]
    assert "couldn't reach the camera" in a.c.post("/api/look", json={"camera": "kitchen"}).json()["error"]


def test_its_never_for_an_agent(a):
    a.bridge.submit("kitchen", picture())
    a.feed("kitchen", S(1))
    g, _ = a.pol.add_grant("Claude", cameras=["*"], kinds=["presence", "activities", "pets", "objects"], detail="full", now=NOW)
    for q in ("Is the stove on?", "Show me the kitchen"):
        r = asyncio.run(a.house.api.ask_home(g, q))
        assert "picture" not in json.dumps(r) and "look" not in r
    assert "nothing about that" in asyncio.run(a.house.api.ask_home(g, "Is the stove on?"))["answer"]
    assert "look" not in asked(a, "Is the stove on?", **{"as": "claude"})
    from starlette.testclient import TestClient
    away = TestClient(a.app, client=("192.168.1.77", 5000))                          # a device that isn't signed in
    assert away.post("/api/look", json={"camera": "kitchen"}).status_code == 403


# ------------------------------------------------------------------ what the model makes of it

def model(answers, words="can't tell"):
    """Stands in for the vision model: how sure it is of a yes, per question."""
    seen = []

    def reply(request):
        body = json.loads(request.content)
        parts = body["messages"][0]["content"]
        assert [p["type"] for p in parts] == ["image_url", "text"]          # the picture before the question
        q = parts[1]["text"].removesuffix(" Answer yes or no.")
        seen.append(q)
        if not body.get("logprobs"):
            return httpx.Response(200, json={"choices": [{"message": {"content": words}}]})
        p = answers.get(q, .5)
        top = [{"token": t, "logprob": math.log(max(x, 1e-6))} for t, x in (("yes", p), ("no", 1 - p))]
        return httpx.Response(200, json={"choices": [{"logprobs": {"content": [{"top_logprobs": top}]}}]})
    return httpx.AsyncClient(transport=httpx.MockTransport(reply)), seen


ON, OFF, THERE = "Is the stove on?", "Is the stove off?", "Is there a stove in this picture?"


@pytest.mark.parametrize("answers,says,asked", [
    ({ON: .96, OFF: .2}, "yes", [ON, OFF]),
    ({ON: .1, OFF: .9}, "no", [ON, OFF]),
    ({ON: .33, OFF: .06, THERE: .97}, "yes", [ON, OFF, THERE]),                # hardly sure of either, but clear about which
    ({ON: .9, OFF: .9, THERE: .99}, "unsure", [ON, OFF, THERE]),               # it says yes to everything
    ({ON: .03, OFF: .13, THERE: .001}, "missing", [ON, OFF, THERE]),
])
def test_a_model_that_says_yes_to_everything_is_one_that_cant_tell(answers, says, asked):
    client, seen = model(answers)
    r = asyncio.run(read(understand("Did I leave the stove on?"), picture(), VLMConfig(model="m"), client))
    assert (r["says"], seen) == (says, asked) and (says != "missing" or r["text"] == "stove")


@pytest.mark.parametrize("parcel,elephant,says", [(.99, .001, "yes"), (.89, .7, "unsure"), (.5, None, "unsure"), (.02, None, "no")])
def test_a_yes_has_to_beat_an_elephant(parcel, elephant, says):
    """Asked for what isn't there, a small model can still be 70% sure. Then 89% for a parcel means nothing."""
    client, seen = model({"Is there a parcel on the doorstep?": parcel, "Is there an elephant on the doorstep?": elephant or 0})
    assert asyncio.run(read(understand("Is there a parcel on the doorstep?"), picture(), VLMConfig(model="m"), client))["says"] == says
    assert len(seen) == (2 if elephant else 1)


def test_other_questions_get_a_sentence():
    for words, said in (("It is grey.", {"says": "words", "text": "It is grey."}), ("I can't tell.", {"says": "unsure", "text": ""}), ("", {"says": "nothing", "text": ""})):
        client, seen = model({}, words)
        assert asyncio.run(read(understand("What color is the couch?"), picture(), VLMConfig(model="m"), client)) == said
    assert seen[0].startswith("What color is the couch? Answer in one short sentence, only from what this picture shows.")


def test_the_picture_goes_before_the_question():
    """The other way round, Qwen3.5-0.8B was 48% sure of a dog that isn't there, instead of 0.01%. LFM3-VL keeps the order it was measured in."""
    from vestibule.vlm import _message
    order = lambda m: [p["type"] for p in _message("What is this?", [b"a", b"b"], m)[0]["content"]]  # noqa: E731
    assert order("Qwen3.5-0.8B-GGUF") == ["image_url", "image_url", "text"] and order("LFM3-VL-2B-GGUF") == ["text", "image_url", "image_url"]


def test_the_reading_follows_the_picture(a, monkeypatch):
    client, _ = model({ON: .95, OFF: .05})
    monkeypatch.setattr(looking, "read", lambda w, jpeg, cfg: read(w, jpeg, cfg, client))
    a.pipe.vlm.model = "m"
    a.bridge.submit("kitchen", picture())

    async def go():
        x = await a.house.looks.take("kitchen", "Is the stove on?", NOW)
        assert x.reading is not None and x.said is None
        await x.reading
        return x.said["says"]
    assert asyncio.run(go()) == "yes"


def test_an_answer_of_none_is_not_an_answer(a):
    """"What color is the couch?" used to be answered with "NONE."."""
    from vestibule import ask as asking
    from vestibule.llm import LLMReply

    async def chat(messages, cfg):
        return LLMReply(True, "ANSWER: NONE.", "m", 1.0)
    a.feed("kitchen", S(1, ["cooking"]))
    old, asking.chat = asking.chat, chat
    try:
        assert asyncio.run(asking.ask("Who won the game?", a.m, now=NOW)).text.startswith("Nothing in the record is about that")
    finally:
        asking.chat = old


def test_a_look_waits_for_a_check_thats_under_way(a):
    """Two logins at the same moment, and a Reolink drops both."""
    from vestibule import secrets as store
    a.m.set_source("kitchen", "reolink", url="http://192.168.1.50", secret_env="CAM_K")
    store.put("CAM_K", "viewer", "x")
    busy, most = 0, 0

    async def snap(host, user, pwd, cid):
        nonlocal busy, most
        busy += 1; most = max(most, busy)
        await asyncio.sleep(.02)
        busy -= 1
        return picture()
    a.bridge.reolink_snapshot = snap

    async def both():
        src = a.m.source("kitchen")
        await asyncio.gather(a.bridge.poll_once(src), a.bridge.view("kitchen"), a.bridge.view("kitchen"))
    asyncio.run(both())
    assert most == 1
