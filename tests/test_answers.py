"""Exact answers: right to the minute, never to a different question, and never more than an agent may know.

A made-up week in New York, asked on Sunday December 20 at 8 pm. Every weekday and weekend alike: up at 7,
out from 8:30 to 5:30, dinner at 6:30. The dog eats at 7:30 and 6 pm."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from vestibule.agent_api import AgentAPI
from vestibule.answers import answer
from vestibule.ask import exact, follow_ups
from vestibule.asking import read
from vestibule.boundaries import Boundaries, Rule
from vestibule.changes import Change
from vestibule.memory import Memory
from vestibule.policy import Policy

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 20, 20, 0, tzinfo=TZ).astimezone(timezone.utc)
NAMES = {"dog": "Biscuit"}


def t(day, h, m=0):
    return datetime(2026, 12, 20, h, m, tzinfo=TZ) + timedelta(days=day)


class Home:
    def __init__(self):
        self.m = Memory()
        for c, room in (("kitchen", "kitchen"), ("living", "living room"), ("porch", "porch"), ("bedroom", "bedroom")):
            self.m.add_camera(c, f"{room} cam", room)
        self.b = Boundaries(self.m, TZ)
        self.pol = Policy(self.m, lambda: NOW)
        self.api = AgentAPI(self.m, self.pol, clock=lambda: NOW, tz=TZ, boundaries=self.b)

    def ev(self, cam, when, kind, subject="people", tags=(), **kw):
        self.m.add_events(cam, when.astimezone(timezone.utc), [Change(kind, subject, kw.pop("detail", ""), **kw)], "", [tags])

    def visit(self, cam, a, b, n=1, doing="", tags=()):
        self.ev(cam, a, "arrived", before="0", after=str(n), tags=tags)
        if doing:
            self.ev(cam, a, "activity_started", doing, tags=tags)
            self.ev(cam, b, "activity_stopped", doing, tags=tags)
        self.ev(cam, b, "left", before=str(n), after="0", tags=tags)

    def dog(self, cam, a, b, doing):
        self.ev(cam, a, "pet_appeared", "dog", detail=doing)
        self.ev(cam, b, "pet_left", "dog")

    def day(self, d):
        self.visit("kitchen", t(d, 7), t(d, 8, 20), 2, "eating")
        self.dog("kitchen", t(d, 7, 30), t(d, 7, 40), "eating")
        self.visit("porch", t(d, 8, 28), t(d, 8, 30))
        self.dog("living", t(d, 9), t(d, 12), "sleeping")
        self.visit("porch", t(d, 17, 30), t(d, 17, 31))
        if t(d, 18) < NOW:
            self.dog("kitchen", t(d, 18), t(d, 18, 10), "eating")
            self.visit("kitchen", t(d, 18, 5), t(d, 19), 2, "cooking")
            self.visit("kitchen", t(d, 19, 5), t(d, 19, 30), 2, "eating dinner")

    def live(self, **facts):
        for c in ("kitchen", "living", "porch", "bedroom"):
            self.m.db.execute("INSERT OR REPLACE INTO state(camera_id, facts, updated, tags) VALUES (?,?,?,'[]')", (c, json.dumps(facts.get(c, [])), NOW.strftime("%Y-%m-%dT%H:%M:%SZ")))
        self.m.db.commit()

    def ask(self, q, after=()):
        c = answer(q, self.m, now=NOW, tz=TZ, names=NAMES, after=after)
        return c and c.text

    def agent(self, q, g):
        return asyncio.run(self.api.ask_home(g, q))


@pytest.fixture
def home():
    h = Home()
    for d in range(-7, 1):
        h.day(d)
    h.live()
    return h


@pytest.mark.parametrize("q,said", [
    ("How long was someone in the kitchen today?", "Someone was in the kitchen for about 2 hours 40 minutes today, in 3 stretches. The longest was 7:00 to 8:20 am."),
    ("How long did the dog sleep yesterday?", "Biscuit was sleeping for about 3 hours yesterday, 9:00 am to noon, in the living room."),
    ("How many times did the dog eat today?", "Biscuit ate twice today, at 7:30 am and 6:00 pm."),
    ("How often does the dog eat?", "Usually twice a day. It happened on 7 of the last 7 days."),
    ("When did the dog last eat?", "Biscuit last ate at 6:00 pm, in the kitchen, for 10 minutes. That’s 1 hour 50 minutes ago."),
    ("When do we usually eat dinner?", "Usually around 7:05 pm. It happened on 7 of the last 7 days."),
    ("What time did we eat dinner on Friday?", "Someone ate on Friday at 7:05 pm, in the kitchen, for 25 minutes, with 2 people there."),
    ("How long were we out today?", "Nobody was in view for about 9 hours today, 8:30 am to 5:30 pm."),
    ("How long was Biscuit alone today?", "Nobody was in view for about 9 hours today, 8:30 am to 5:30 pm. Biscuit was in the living room 9:00 am to noon (sleeping)."),
    ("How long was Biscuit alone this week?", "Nobody was in view for about 63 hours in the last 7 days. The longest stretch was on Monday 8:30 am to 5:30 pm. Biscuit was in the living room, sleeping."),
    ("When did everyone leave this morning?", "The last person was in view until 8:30 am, on the porch. Then nobody for 3 hours 30 minutes."),
    ("When did we get home yesterday?", "Someone was in view again yesterday at 5:30 pm, on the porch, after 9 hours with nobody."),
    ("Was anyone home at 3 pm?", "At 3 pm, no camera saw anyone."),
    ("Who was in the kitchen at 7:35 am?", "At 7:35 am, 2 people were in the kitchen, eating."),
    ("What was the dog doing at 10 am yesterday?", "At 10 am yesterday, Biscuit was in the living room, sleeping."),
    ("How many people were here today?", "At most 2 people at once today."),
    ("Is the dog eating more than usual?", "About as usual. Biscuit ate twice so far today. By this time of day it’s usually twice, going by the last 7 days."),
    ("Is anyone home?", "Nobody is in view right now. Someone was last seen at 7:30 pm, in the kitchen."),
    ("When did they finish cooking?", "Someone was cooking until 7:00 pm, in the kitchen."),
    ("Is anything unusual today?", "Nothing stands out today, compared with the last 7 days."),
    ("What's the dog's routine?", "On most days Biscuit eats around 7:30 am and 6 pm and sleeps from around 9 am. That’s from the last 7 days."),
    ("How long was someone in the garage?", "No camera covers the garage."),
    ("Was anyone in the wine cellar yesterday?", "No camera covers the wine cellar."),
    ("What happened in the guest room today?", "No camera covers the guest room."),
    ("Where is my blue umbrella?", "No camera has seen a blue umbrella."),
    ("What happened last month?", "There’s no telling: the record only starts on December 13 at 7:00 am."),
    ("Did anyone cook yesterday?", "Yes. Someone cooked yesterday at 6:05 pm, in the kitchen, for 55 minutes, with 2 people there."),
    ("What did the dog do while we were out yesterday?", "Nobody was in view yesterday, 8:30 am to 5:30 pm. Biscuit was seen 9:00 am to noon, in the living room, sleeping."),
    ("Did the dog eat while we were out this weekend?", "Nobody was in view twice at the weekend: yesterday 8:30 am to 5:30 pm and today 8:30 am to 5:30 pm. The cameras didn’t see that in that time."),
    ("Has nobody fed the dog today?", "Biscuit ate twice today, at 7:30 am and 6:00 pm."),                       # neither yes nor no would be clear
    ("Did my wife cook yesterday?", "Yes. Someone cooked yesterday at 6:05 pm, in the kitchen, for 55 minutes, with 2 people there. The cameras don’t know who’s who."),
    ("How long was the living room empty today?", "Nobody was in the living room for about 20 hours today, since midnight."),
])
def test_exact_to_the_minute(home, q, said):
    assert home.ask(q) == said


@pytest.mark.parametrize("q", [
    "Did the dog eat the pasta?", "Did the plumber fix the sink?", "Is the TV on?", "Will the dog eat tonight?", "Did the dog take the keys?", "What did the dog do while I was cooking?",
    "Were there 3 people in the kitchen?", "What time is it?", "Why did the dog bark?", "Should I feed the dog?", "Did the dog leave the house?", "Did the dog and the cat fight?",
    "Did the dog play outside?", "Who won the game?", "Is the baby asleep?"])
def test_a_question_it_only_half_understands_is_left_to_the_model(home, q):
    home.m.db.execute("UPDATE cameras SET room='hallway', name='Hall' WHERE id='porch'")            # no camera looks outside
    home.ev("kitchen", t(0, 18, 30), "food_appeared", "pasta")
    home.ev("kitchen", t(0, 18, 30), "object_appeared", "keys", detail="counter", after="counter")
    assert read(q, home.m, NOW, TZ, NAMES) is None and exact(q, home.m, NOW, TZ) is None


def test_things_come_and_go_and_moving_one_isnt_a_new_one(home):
    home.ev("porch", t(0, 11), "object_appeared", "package", detail="doorstep", after="doorstep")
    home.ev("porch", t(0, 17, 31), "object_gone", "package", before="doorstep")
    home.ev("kitchen", t(0, 17, 35), "object_appeared", "package", detail="table", after="table")
    assert home.ask("How many packages came today?") == "1 today, at 11:00 am."
    assert home.ask("When did the package arrive?") == "The package turned up on the doorstep, on the porch at 11:00 am."
    assert home.ask("Who took the package from the porch?") == "The package was gone from the doorstep, on the porch at 5:31 pm, with 1 person there. The cameras don’t know who’s who."
    assert home.ask("Was the package on the porch at noon?") == "Yes. At noon, the package was on the doorstep, on the porch, since 11:00 am."
    home.live(kitchen=[["object", "package", "table"]])
    assert home.ask("Did I leave the package on the porch?") == "No. The package is on the table, in the kitchen, since 5:35 pm."
    assert home.ask("Is anything unusual today?") == "A package turned up on the doorstep, on the porch at 11:00 am, for the first time in 7 days."


def test_what_stands_out_is_checked_against_this_home(home):
    home.visit("kitchen", t(0, 2, 10), t(0, 2, 20))
    home.m.db.execute("DELETE FROM events WHERE subject='dog' AND ts >= ?", (t(0, 17).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),))
    said = home.ask("anything unusual today?")
    assert "Biscuit hasn’t been seen eating around 6 pm, as on most days." in said
    assert "1 person was in the kitchen 2:10 to 2:20 am, and nobody else was there at night in 7 days." in said
    # A camera that's off can't have seen the dog eat, so that isn't called unusual.
    home.m.db.execute("UPDATE state SET updated='2026-12-20T10:00:00Z' WHERE camera_id='kitchen'")
    assert "eating" not in home.ask("anything unusual today?")
    assert "off or offline" in home.ask("Did the dog drink today?")


def test_what_stood_out_on_a_day_that_has_passed(home):
    home.visit("kitchen", t(-2, 3), t(-2, 3, 5))
    home.m.db.execute("DELETE FROM events WHERE subject='dog' AND ts BETWEEN ? AND ?", tuple(x.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") for x in (t(-2, 17), t(-2, 23))))
    assert home.ask("Was anything unusual yesterday?") == "Nothing stood out yesterday, compared with the 6 days before it."
    assert home.ask("Was anything strange on Friday?") == ("Biscuit wasn’t seen eating around 6 pm, as on most days. "
                                                          "1 person was in the kitchen 3:00 to 3:05 am, and nobody else was there at night in 5 days.")
    assert home.ask("Was anything unusual this week?") is None               # one day at a time


def test_follow_ups_are_only_offered_when_they_have_an_answer(home):
    nexts = lambda q: follow_ups(exact(q, home.m, NOW, TZ, NAMES), [q], home.m, NOW, TZ, NAMES)  # noqa: E731
    assert nexts("How long was someone in the kitchen today?") == ["And yesterday?", "And this week?"]
    assert nexts("How many times did the dog eat yesterday?") == ["And today?", "And this week?"]
    assert nexts("When did the dog last eat?") == nexts("Is anyone home?") == nexts("When do we usually eat dinner?") == []


def test_a_question_can_lean_on_the_one_before(home):
    q = "How long was someone in the kitchen today?"
    assert home.ask("And yesterday?", [q]).startswith("Someone was in the kitchen for about 2 hours 40 minutes yesterday")
    assert home.ask("And yesterday?").startswith("Yesterday: 2 people in the kitchen, 7:00 to 8:20 am")        # on its own, it's about the day
    assert home.ask("what about the porch?", [q]).startswith("Someone was on the porch for 3 minutes today")
    assert home.ask("and on Friday?", [q, "what about the porch?"]).startswith("Someone was on the porch for 3 minutes on Friday")
    a = exact("and yesterday?", home.m, NOW, TZ, NAMES, ["When did the dog eat today?"])
    assert a.text.startswith("Biscuit ate twice yesterday") and [r["day"] for r in a.strip] == ["Yesterday"] and a.strip[0]["bars"] == [[450, 460], [1080, 1090]]


def test_an_agent_hears_only_what_its_own_access_covers(home):
    kitchen, _ = home.pol.add_grant("Kitchen", access={"kitchen": ["presence", "pets"]}, detail="summary", now=NOW)
    a = home.agent("How long was someone in the kitchen today?", kitchen)
    assert a["phrased_by"] == "record" and "2 hours 40 minutes" in a["answer"] and a["data"]["minutes"] == 160
    assert a["data"]["when"][0] == {"from": "2026-12-20 07:00", "to": "2026-12-20 08:20", "room": "kitchen", "people": 2}
    assert home.agent("When did the dog last eat?", kitchen)["answer"].startswith("The dog last ate at 6:00 pm")          # the pets' names stay home
    # Not shared, private and not there: the same words.
    said = {r: home.agent(f"How long was someone in the {r} today?", kitchen)["error"].replace(r, "X") for r in ("living room", "bedroom", "garage", "wine cellar")}
    assert len(set(said.values())) == 1 and said["garage"].startswith("No shared camera covers 'X'.")
    assert home.agent("Did anyone cook today?", kitchen)["error"].startswith("Not shared with you: what people are doing.")
    pets, _ = home.pol.add_grant("Pets", kinds=["pets", "objects"], detail="summary", now=NOW)
    home.ev("porch", t(0, 11), "object_appeared", "package", detail="doorstep", after="doorstep"); home.ev("porch", t(0, 17, 31), "object_gone", "package", before="doorstep")
    for q in ("Is anyone home?", "How long were we out today?", "What did the dog do while we were out?", "How long was the dog alone today?", "When did we get home?"):
        assert home.agent(q, pets)["error"].startswith("Not shared with you: who is home."), q
    who = home.agent("Who took the package?", pets)["answer"]
    assert "person" not in who and "nobody" not in who.lower()                 # it may not know who's home, so not that somebody was there either


def test_what_a_house_rule_keeps_back_is_only_in_the_residents_receipt(home):
    home.visit("living", t(0, 13), t(0, 14), 1, "playing", tags=["children"])
    g, _ = home.pol.add_grant("Hermes", kinds=["presence", "activities", "pets"], detail="summary", now=NOW)
    a, b = home.agent("How long was someone in the living room today?", g), home.agent("How long was someone in the living room on Friday?", g)
    assert a["answer"].replace("today", "on Friday") == b["answer"] == "There’s nothing about that on Friday in what you’re allowed to see."
    [row] = [r for r in home.pol.audit(limit=9) if "today" in json.dumps(r["args"])]
    assert {h["rule"] for h in row["held"]} == {"children"} and "children" in row["reason"]
    out = home.agent("How long were we out today?", g)["answer"]
    assert out == "As far as you may see, nobody was in view for about 9 hours today, 8:30 am to 5:30 pm."          # the visit in between isn't given away
    assert home.ask("How long were we out today?") == "Nobody was in view for about 8 hours today, 8:30 am to 1:00 pm and 2:00 to 5:30 pm."
    home.b.save(Rule("empty-home", "empty_home", "share", True, {}))
    for q in ("Is anyone home?", "How long were we out today?", "How long was someone in the kitchen today?", "Did anyone cook today?"):
        assert home.agent(q, g)["error"] == "Not shared with you: whether anyone is home (a house rule).", q
    said = home.agent("What happened today?", g)["answer"]
    assert "person" not in said and "people" not in said and "The dog" in said


def test_an_agents_history_ends_where_its_access_does(home):
    g, _ = home.pol.add_grant("Day", kinds=["presence", "activities", "pets"], detail="summary", history_hours=24, now=NOW)
    assert home.agent("How many times did the dog eat this week?", g)["answer"] == "The dog ate twice in the last 24 hours, today at 7:30 am and today at 6:00 pm."
    assert home.agent("What happened on Friday?", g)["answer"] == "There’s nothing about that on Friday in what you’re allowed to see."
    assert home.agent("When do they usually eat dinner?", g)["answer"] == "There’s too little history in what you’re allowed to see to say what’s usual."
