import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import vestibule.ask as ask_mod
from vestibule.ask import ask, gather, object_query, parse_window, recap
from vestibule.ingest import Pipeline
from vestibule.llm import LLMConfig, LLMReply
from vestibule.memory import Memory
from vestibule.privacy import PrivacyError
from vestibule.scene import normalize

TZ = ZoneInfo("America/Chicago")
NOW = datetime(2026, 11, 20, 20, 0, tzinfo=TZ).astimezone(timezone.utc)  # 8 pm local


def S(people=0, acts=(), pets=(), objects=(), food=()):
    return normalize({"people": {"count": people, "activities": list(acts)},
                      "pets": [{"kind": k, "activity": a} for k, a in pets],
                      "objects": [{"name": n, "location": l} for n, l in objects],
                      "food": [{"name": f} for f in food]})


def at(h, m=0):
    return datetime(2026, 11, 20, h, m, tzinfo=TZ)


@pytest.fixture
def mem():
    m = Memory()
    m.add_camera("kitchen", "Kitchen cam", "kitchen")
    m.add_camera("living", "Living room cam", "living room")
    p = Pipeline(m)

    def feed(cam, scene, start, n=3):
        for i in range(n):
            p.process_scene(cam, scene, start + timedelta(seconds=10 * i))

    feed("kitchen", S(1, ["making breakfast"], objects=[("keys", "kitchen counter")], food=["oatmeal"]), at(8))
    feed("kitchen", S(0, objects=[("keys", "kitchen counter")]), at(8, 30), 4)
    feed("living", S(pets=[("dog", "sleeping on the rug")]), at(13))
    feed("living", S(pets=[("dog", "eating from bowl")]), at(17), 4)
    feed("living", S(2, ["watching tv"], pets=[("dog", "eating")]), at(19, 58))  # recent: camera online at 8 pm
    return m


def test_parse_window_and_object_query():
    s, e, label = parse_window("what happened this morning?", NOW, TZ)
    assert label == "this morning" and s.astimezone(TZ).hour == 5 and e.astimezone(TZ).hour == 12
    s, e, label = parse_window("anything last night", NOW, TZ)
    assert label == "last night" and s.astimezone(TZ).day == 19 and s.astimezone(TZ).hour == 20
    assert parse_window("in the last 2 hours", NOW, TZ)[2] == "the last 2 hours"
    assert parse_window("hello", NOW, TZ) == (None, None, "")
    assert object_query("Where did I leave my keys?") == "keys"
    assert object_query("where are the car keys right now") == "car keys"
    assert object_query("where is everyone") is None
    assert object_query("what happened today") is None


def test_gather_intents(mem):
    intent, _, facts, det = gather("Where are my keys?", mem, NOW, TZ)
    assert intent == "where" and "kitchen counter" in det and "visible now" in det and "8:00 am" in det
    intent, _, facts, det = gather("Is anyone home right now?", mem, NOW, TZ)
    assert intent == "now" and det == "Right now: 2 in the living room (watching tv)."
    assert any("dog (eating)" in f.text for f in facts)
    intent, label, facts, det = gather("What did the dog do today?", mem, NOW, TZ)
    assert intent == "pets" and all("dog" in f.text for f in facts) and len(facts) == 2
    intent, label, facts, _ = gather("What happened in the kitchen this morning?", mem, NOW, TZ)
    assert label == "this morning" and facts and all("in the kitchen" in f.text for f in facts)
    det = gather("Did the plumber fix the sink today?", mem, NOW, TZ)[3]
    assert det.startswith("There’s no exact answer to that in the record. What was recorded today: Today at 8:00 am, in the kitchen: ")
    intent, _, facts, det = gather("what did we eat today", mem, NOW, TZ)
    assert intent == "food" and any("oatmeal" in f.text for f in facts)
    assert gather("Where is my umbrella?", mem, NOW, TZ)[3] == "No camera has seen an umbrella."
    assert gather("what happened yesterday", mem, NOW, TZ)[3] == "Nothing was recorded yesterday."


def test_named_subject_focus_with_context(mem):
    # "keys" is named: only keys events plus who arrived/left on that camera around then.
    intent, _, facts, det = gather("what happened with the oatmeal today", mem, NOW, TZ)
    texts = " | ".join(f.text for f in facts)
    assert "oatmeal" in texts and "1 person arrived" in texts and "dog" not in texts


ODD = "Where are my lucky keys?"        # "lucky" isn't something the record knows, so the model gets this one


def _fake(text=None, ok=True):
    async def chat(messages, config=None, client=None):
        if config is not None and not config.allow_remote and "cloud" in config.base_url:
            raise PrivacyError("no")
        return LLMReply(ok, text or "", "fake-model", 0.1, "" if ok else "down")
    return chat


def test_ask_model_answer_drops_invented_citations(mem, monkeypatch):
    intent, _, facts, _ = gather(ODD, mem, NOW, TZ)
    real = facts[0].id
    monkeypatch.setattr(ask_mod, "chat", _fake(f"Your keys are on the kitchen counter [{real}] since 8 am [E999]."))
    a = asyncio.run(ask(ODD, mem, now=NOW, tz=TZ))
    assert a.source == "model" and a.citations == [real] and "E999" not in a.text and a.text.endswith(".")


def test_ask_falls_back_when_model_down(mem, monkeypatch):
    monkeypatch.setattr(ask_mod, "chat", _fake(ok=False))
    a = asyncio.run(ask(ODD, mem, now=NOW, tz=TZ))
    assert a.source == "fallback" and "kitchen counter" in a.text
    a = asyncio.run(ask("Is anyone home?", mem, now=NOW, tz=TZ))           # worked out from the record: no model needed
    assert a.source == "record" and a.text.startswith("Two people are in the living room, watching TV.")


def test_memory_text_never_goes_to_remote_model(mem):
    with pytest.raises(PrivacyError):
        asyncio.run(ask(ODD, mem, llm=LLMConfig(base_url="https://cloud.example.com/v1"),
                        now=NOW, tz=TZ))


def test_recap_fallback_has_exact_totals(mem, monkeypatch):
    monkeypatch.setattr(ask_mod, "chat", _fake(ok=False))
    r = asyncio.run(recap(mem, now=NOW, tz=TZ))
    assert r.source == "fallback"
    assert "1 person in the kitchen, 8:00 to 8:30 am, cooking (there was oatmeal; the keys turned up on the kitchen counter)" in r.text
    assert "The dog in the living room, since 1:00 pm" in r.text and "2 people in the living room, since 7:58 pm, watching TV" in r.text
    assert r.stats["arrivals"] == 2 and r.stats["pets_seen"] == ["dog"]
    empty = asyncio.run(recap(mem, day=NOW - timedelta(days=3), now=NOW, tz=TZ))
    assert empty.text.startswith("Nothing was recorded")


def test_unsupported_times_flags_shifted_times():
    from vestibule.ask import Fact, unsupported_times
    facts = [Fact("E1", "today at 9:00 am, Living room cam: dog appeared"),
             Fact("E2", "today at 12:30 pm, Living room cam: dog went from sleeping to waiting")]
    assert unsupported_times("The dog appeared at 9 am and waited at 12:30 PM.", facts) == []
    assert unsupported_times("The dog appeared at 8:20 am and waited at 11:30 a.m.", facts) == ["8:20 am", "11:30 am"]


def test_grounding_issues_catches_time_moved_to_another_event():
    from vestibule.ask import Fact, grounding_issues
    facts = [Fact("E13", "today at 8:20 am, Kitchen cam: keys no longer seen"),
             Fact("E14", "today at 9:00 am, Living room cam: dog appeared, sleeping")]
    assert grounding_issues("The dog appeared at 9 am [E14].", facts) == []
    assert grounding_issues("The dog appeared at 8:20 am [E14].", facts) == ["8:20 am is when something else happened."]
    assert grounding_issues("The dog appeared at 8:20 am.", facts) == ["It doesn’t say what this rests on: “The dog appeared at 8:20 am.”"]
    assert grounding_issues("Lunch was at 2:15 pm [E14].", facts) == ["2:15 pm isn’t a time in the record."]


def test_what_the_record_cant_know(mem):
    """It may still have happened? Not the wifi password."""
    say = lambda q, m=mem: asyncio.run(ask(q, m, now=NOW, tz=TZ)).text  # noqa: E731
    assert say("What is the wifi password?") == say("Is dinner ready?") == "Nothing in the record is about that. Cameras don’t see everything."


def test_not_in_the_facts_is_never_turned_into_a_no(mem, monkeypatch):
    """'Was there a giraffe?' with no giraffe in the facts: the answer must not claim there wasn't one."""
    monkeypatch.setattr(ask_mod, "chat", _fake("NONE"))
    a = asyncio.run(ask("Was there a giraffe in the kitchen today?", mem, now=NOW, tz=TZ))
    assert a.text.startswith("Nothing in the record is about that today") and "may still have happened" in a.text
    monkeypatch.setattr(ask_mod, "chat", _fake("ANSWER: No, there was no giraffe in the kitchen today [E1]."))
    a = asyncio.run(ask("Was there a giraffe in the kitchen today?", mem, now=NOW, tz=TZ))
    assert "no giraffe" not in a.text and a.text.startswith("Nothing in the record is about that")
    assert any("didn’t happen" in w for w in a.warnings)
    monkeypatch.setattr(ask_mod, "chat", _fake("ANSWER: No, there was no giraffe today. [E1][E2][E3]"))
    a = asyncio.run(ask("Was there a giraffe in the kitchen today?", mem, now=NOW, tz=TZ))
    assert a.text.startswith("Nothing in the record is about that")  # leftover citations alone are not an answer


def test_absence_sentences_are_dropped_and_the_rest_kept(mem, monkeypatch):
    intent, _, facts, _ = gather(ODD, mem, NOW, TZ)
    real = facts[0].id
    monkeypatch.setattr(ask_mod, "chat", _fake(f"ANSWER: Your keys are on the kitchen counter [{real}]. Nobody moved them."))
    a = asyncio.run(ask(ODD, mem, now=NOW, tz=TZ))
    assert a.text == f"Your keys are on the kitchen counter [{real}]." and not a.text.startswith("ANSWER")
    # A bare "No." is such a claim too, and a small model likes to begin with one.
    monkeypatch.setattr(ask_mod, "chat", _fake("ANSWER: No."))
    a = asyncio.run(ask(ODD, mem, now=NOW, tz=TZ))
    assert a.text.startswith("Nothing in the record is about that") and len(a.warnings) == 1
    monkeypatch.setattr(ask_mod, "chat", _fake(f"ANSWER: No, your keys are on the kitchen counter [{real}]."))
    a = asyncio.run(ask(ODD, mem, now=NOW, tz=TZ))
    assert a.text == f"Your keys are on the kitchen counter [{real}]."
    # event wording like "no longer seen" is a fact, not a claim
    from vestibule.ask import absence_claims
    assert not absence_claims("Pasta no longer seen at 8 pm [E3].") and absence_claims("The dog didn't eat.")
