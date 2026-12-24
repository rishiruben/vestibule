"""Changes become visits: the same facts, told the way a person would."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from vestibule.changes import Change
from vestibule.memory import Memory, parse_iso
from vestibule.policy import Policy, PolicyView
from vestibule.story import event_words, in_the, lanes, listed, moments, now_words, pet_doing, spans, spot, subtract, total_minutes

DAY = datetime(2026, 12, 20, 5, 0, tzinfo=timezone.utc)      # midnight in New York
NOW = DAY + timedelta(hours=20)


@pytest.fixture
def m():
    m = Memory()
    m.add_camera("kitchen", "Kitchen cam", "kitchen")
    m.add_camera("living", "Living cam", "living room")
    return m


def ev(m, cam, hours, kind, subject="people", **kw):
    c = Change(kind, subject, kw.pop("detail", ""), **kw)
    m.add_events(cam, DAY + timedelta(hours=hours), [c], "")


def arrive(m, cam, h, n=1):
    ev(m, cam, h, "arrived", before="0", after=str(n))


def leave(m, cam, h):
    ev(m, cam, h, "left", before="1", after="0")


def test_a_visit_is_one_line_not_five(m):
    arrive(m, "kitchen", 7)
    ev(m, "kitchen", 7.1, "activity_started", "cooking")
    ev(m, "kitchen", 7.2, "people_count", before="1", after="2")
    ev(m, "kitchen", 7.4, "activity_stopped", "cooking")
    ev(m, "kitchen", 7.4, "activity_started", "eating")
    leave(m, "kitchen", 7.75)
    ev(m, "living", 9, "object_appeared", "package", detail="table", after="table")
    [obj, visit] = moments(m, DAY, NOW, now=NOW)
    assert visit["text"] == "2 people cooking and eating" and visit["room"] == "kitchen" and len(visit["events"]) == 6
    assert (visit["start"], visit["end"]) == ("2026-12-20T12:00:00Z", "2026-12-20T12:45:00Z")
    assert obj["type"] == "event" and obj["text"] == "The package turned up on the table"
    [people] = [s for s in spans(m, DAY, NOW, now=NOW) if s.kind == "people"]
    assert people.minutes(NOW) == 45 and people.count == 2


def test_out_of_view_for_a_moment_is_the_same_visit(m):
    arrive(m, "kitchen", 7); leave(m, "kitchen", 7.5)
    arrive(m, "kitchen", 7.53); leave(m, "kitchen", 8)      # 2 minutes later
    arrive(m, "kitchen", 9); leave(m, "kitchen", 9.1)
    assert [(s.start.hour - 5, round(s.minutes(NOW))) for s in spans(m, DAY, NOW, now=NOW)] == [(7, 60), (9, 6)]


def test_what_was_already_going_on_at_midnight_and_what_still_is(m):
    arrive(m, "living", -2)
    ev(m, "living", -1.5, "pet_appeared", "dog", detail="sleeping")
    leave(m, "living", 1)
    m.db.execute("INSERT INTO state(camera_id, facts, updated) VALUES ('living',?,?)", (json.dumps([["pet", "dog", "sleeping"]]), NOW.strftime("%Y-%m-%dT%H:%M:%SZ")))
    people, dog = sorted(spans(m, DAY, NOW, now=NOW), key=lambda s: s.kind)
    assert people.began_before and people.start == DAY and people.minutes(NOW) == 60
    assert dog.end is None and dog.doing == ["sleeping"] and dog.minutes(NOW) == 20 * 60
    yesterday = spans(m, DAY - timedelta(days=1), DAY, now=NOW)      # a past day ends at midnight, not now
    assert {s.end for s in yesterday} == {DAY}


def test_a_camera_that_went_quiet_does_not_keep_someone_there(m):
    arrive(m, "kitchen", 8)
    m.db.execute("INSERT INTO state(camera_id, facts, updated) VALUES ('kitchen','[]',?)", ((DAY + timedelta(hours=9)).strftime("%Y-%m-%dT%H:%M:%SZ"),))
    [s] = spans(m, DAY, NOW, now=NOW)
    assert s.end == DAY + timedelta(hours=9)


def test_two_cameras_in_one_room_are_one_visit(m):
    m.add_camera("kitchen2", "Kitchen window cam", "kitchen")
    arrive(m, "kitchen", 7); arrive(m, "kitchen2", 7.05, 2); leave(m, "kitchen", 7.5); leave(m, "kitchen2", 7.6)
    [s] = spans(m, DAY, NOW, now=NOW)
    assert s.count == 2 and round(s.minutes(NOW)) == 36 and s.cameras == ["kitchen", "kitchen2"]


def test_time_alone_and_overlaps(m):
    ev(m, "living", 8, "pet_appeared", "dog"); ev(m, "living", 14, "pet_left", "dog")
    arrive(m, "living", 9); leave(m, "living", 10)
    arrive(m, "kitchen", 9.5); leave(m, "kitchen", 11)
    ss = spans(m, DAY, NOW, now=NOW)
    dog, people = [s for s in ss if s.kind == "pet"], [s for s in ss if s.kind == "people"]
    alone = subtract(dog, people, NOW)
    assert [(a.hour - 5, b.hour - 5) for a, b in alone] == [(8, 9), (11, 14)]
    assert total_minutes(people, NOW) == 120          # 9 to 11: the overlap counts once


def test_an_agent_can_only_tell_the_story_it_was_given(m):
    arrive(m, "kitchen", 7); ev(m, "kitchen", 7.1, "activity_started", "cooking"); leave(m, "kitchen", 8)
    ev(m, "living", 7, "pet_appeared", "dog"); ev(m, "living", 9, "pet_left", "dog")
    g, _ = Policy(m).add_grant("Hermes", access={"kitchen": ["presence"]}, now=NOW)
    v = PolicyView(m, g, NOW)
    assert [x["text"] for x in moments(v, DAY, NOW, now=NOW)] == ["1 person"]
    ls = lanes(v, DAY, NOW, now=NOW)
    assert [x["room"] for x in ls] == ["kitchen"] and ls[0]["activities"] == [] and len(ls[0]["people"]) == 1


def test_right_now_in_a_sentence_or_two():
    r = lambda room, people=0, doing=(), pets=(), online=True: {"room": room, "online": online, "people": people, "doing": list(doing),  # noqa: E731
                                                                 "pets": [{"pet": k, "doing": a} for k, a in pets]}
    assert now_words([r("kitchen"), r("porch")]) == {"head": "Nobody’s in view.", "rest": ""}
    assert now_words([r("living room", 2, ["watching tv"], [("dog", "lying on the rug")]), r("porch")], {"dog": "Biscuit"}) == {
        "head": "Two people are in the living room, watching TV.", "rest": "Biscuit is with them, lying on the rug."}
    assert now_words([r("kitchen", 1, ["cooking"]), r("office", pets=[("cat", "")])]) == {
        "head": "Someone is in the kitchen, cooking.", "rest": "The cat is in the office."}
    assert now_words([r("kitchen", 2, ["cooking"]), r("office", 1), r("porch", 1, ["standing"])]) == {
        "head": "Two people are in the kitchen, one in the office and one on the porch.",
        "rest": "In the kitchen: cooking. On the porch: standing."}
    assert now_words([r("kitchen", 3, online=False)])["head"] == "No camera is sending pictures."
    assert listed(["a", "b", "c", "d", "e", "f"]) == "a, b, c and 3 more things" and listed([]) == "" and listed(["a"]) == "a"


def test_what_a_camera_no_longer_sees_is_not_still_going_on(m):
    """The end of something can be missing: the camera was off for it, or a house rule keeps it from this agent."""
    ev(m, "living", 8, "pet_appeared", "dog", detail="sleeping")
    ev(m, "living", 9, "pet_activity", "dog", before="sleeping", after="sitting")
    m.db.execute("INSERT INTO state(camera_id, facts, updated) VALUES ('living','[]',?)", (NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),))
    (dog,) = spans(m, DAY, NOW, now=NOW)
    assert dog.end == DAY + timedelta(hours=9)          # known up to the last word about it, not "since 8 am"


def test_what_begins_again_had_ended(m):
    """The dog left unseen at some point and came back: two stays, not one long one."""
    ev(m, "living", 8, "pet_appeared", "dog", detail="sleeping")
    ev(m, "living", 15, "pet_appeared", "dog", detail="lying"); ev(m, "living", 16, "pet_left", "dog")
    arrive(m, "living", 9); arrive(m, "living", 14); leave(m, "living", 14.5)
    dog, people = ([(s.start.hour - 5, round(s.minutes(NOW))) for s in spans(m, DAY, NOW, now=NOW) if s.kind == k] for k in ("pet", "people"))
    assert dog == [(8, 0), (15, 60)] and people == [(9, 0), (14, 30)]


def test_what_each_pet_did_and_for_how_long(m):
    ev(m, "living", 8, "pet_appeared", "dog", detail="sleeping")
    ev(m, "living", 10, "pet_activity", "dog", before="sleeping", after="sitting")
    ev(m, "living", 10.5, "pet_activity", "dog", before="sitting", after="sleeping")
    ev(m, "living", 12, "pet_left", "dog")
    ev(m, "kitchen", 12.1, "pet_appeared", "dog", detail="eating"); ev(m, "kitchen", 12.4, "pet_left", "dog")
    did = [(s.room, s.doing[0], round(s.minutes(NOW))) for s in sorted(pet_doing(m, DAY, NOW, now=NOW), key=lambda s: s.start)]
    assert did == [("living room", "sleeping", 120), ("living room", "sitting", 30), ("living room", "sleeping", 90), ("kitchen", "eating", 18)]


def test_changes_in_a_persons_words():
    e = lambda kind, what, **k: {"kind": kind, "subject": what, "text": "", "detail": "", "before": "", "after": "", **k}  # noqa: E731
    assert event_words(e("object_appeared", "keys", detail="counter", after="counter")) == "The keys turned up on the counter"
    assert event_words(e("object_moved", "keys", before="counter", after="top drawer of the dresser")) == "The keys moved from the counter to the top drawer of the dresser"
    assert event_words(e("object_gone", "package", before="doorstep")) == "The package was gone from the doorstep"
    assert event_words(e("sound_detected", "doorbell")) == "The doorbell rang" and in_the("porch") == "on the porch" and spot("kitchen sink") == "in the kitchen sink"


def test_what_happened_during_a_visit_belongs_to_it(m):
    arrive(m, "kitchen", 18, 2)
    ev(m, "kitchen", 18.01, "pet_appeared", "dog", detail="sitting by the stove")
    ev(m, "kitchen", 18.2, "object_appeared", "keys", detail="counter", after="counter")
    ev(m, "kitchen", 18.9, "pet_left", "dog")
    leave(m, "kitchen", 18.9)
    ev(m, "kitchen", 18.92, "object_gone", "keys", before="counter")
    ev(m, "living", 18.2, "pet_appeared", "cat"); ev(m, "living", 18.4, "pet_left", "cat")
    ev(m, "kitchen", 19.5, "object_appeared", "letter", detail="table", after="table")
    letter, cat, visit = moments(m, DAY, NOW, now=NOW)
    assert (visit["text"], visit["with"], len(visit["events"])) == ("2 people", ["dog"], 6)
    assert cat["type"] == "pet" and cat["room"] == "living room" and letter["text"] == "The letter turned up on the table"


def test_how_many_there_were_in_the_course_of_a_visit(m):
    """The day on the floor plan shows a minute, so it can't make do with the most there were."""
    from vestibule.story import head_counts
    m.add_camera("kitchen2", "Kitchen window cam", "kitchen")
    arrive(m, "kitchen", 7); ev(m, "kitchen", 7.2, "people_count", before="1", after="3"); ev(m, "kitchen", 7.4, "people_count", before="3", after="2")
    arrive(m, "kitchen2", 7.3, 1); leave(m, "kitchen", 7.5); leave(m, "kitchen2", 7.6)
    [s] = spans(m, DAY, NOW, now=NOW)
    [steps] = head_counts(m, [s], DAY, NOW)
    # The second camera sees one of them, which isn't one person in all; and it's the one that still sees someone at the end.
    assert [((parse_iso(t) - DAY).total_seconds() / 3600, n) for t, n in steps] == [(7, 1), (7.2, 3), (7.4, 2), (7.5, 1)]


def test_the_lanes_say_how_it_went(m):
    arrive(m, "living", -1, 2)                                            # already there at midnight
    ev(m, "living", 2, "people_count", before="2", after="1"); leave(m, "living", 3)
    ev(m, "living", 1, "pet_appeared", "dog", detail="sleeping"); ev(m, "living", 4, "pet_activity", "dog", before="sleeping", after="sitting"); ev(m, "living", 5, "pet_left", "dog")
    lane = next(x for x in lanes(m, DAY, NOW, now=NOW) if x["room"] == "living room")
    hour = lambda steps: [((parse_iso(t) - DAY).total_seconds() / 3600, v) for t, v in steps]  # noqa: E731
    assert hour(lane["people"][0]["steps"]) == [(0, 2), (2, 1)] and hour(lane["pets"][0]["steps"]) == [(1, "sleeping"), (4, "sitting")]


def test_what_there_was_to_eat():
    food = lambda x: event_words({"kind": "food_appeared", "subject": x, "after": "", "before": "", "detail": "", "text": ""})  # noqa: E731
    assert [food(x) for x in ("pasta", "sandwich", "apple", "fried egg", "tomato soup")] == ["There was pasta", "There was a sandwich", "There was an apple", "There was a fried egg", "There was tomato soup"]
