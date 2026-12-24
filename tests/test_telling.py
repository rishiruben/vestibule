"""Alerts in plain words: read back as what they'll do, tried on the past, and going off just as they were tried.

The same made-up week as in test_answers.py, with a package on the porch on Saturday from 11 am to 2 pm."""
import asyncio
import json
from datetime import timedelta, timezone

import pytest
from test_answers import NAMES, NOW, TZ, Home, t

from vestibule.answers import Occasion
from vestibule.boundaries import Rule
from vestibule.changes import Change
from vestibule.memory import parse_iso, utc_iso
from vestibule.telling import Tell, Unclear, goes_off, places, plainly, rehearse, understand, wanted
from vestibule.watchers import Watcher, Watchers


@pytest.fixture
def home():
    h = Home()
    for d in range(-7, 1):
        h.day(d)
        h.ev("kitchen", t(d, 7, 5), "object_appeared", "keys", detail="counter", after="counter")
        h.ev("kitchen", t(d, 8, 15), "object_gone", "keys", before="counter")
    h.ev("porch", t(-1, 11), "object_appeared", "package", detail="mat", after="mat")
    h.ev("porch", t(-1, 14), "object_gone", "package", before="mat")
    h.ev("porch", t(-1, 11), "sound_detected", "doorbell")
    h.live()
    return h


def read(h, text):
    return understand(text, h.m, NOW, TZ, NAMES)


@pytest.mark.parametrize("text,words,times", [
    ("Tell me if Biscuit hasn't eaten by 9 am", "If Biscuit hasn’t been seen eating by 9 am", 0),
    ("if the dog has not been fed by 7", "If Biscuit hasn’t been seen eating by 7 am", 7),               # he eats at 7:30. The first day began at 7
    ("Let me know when the doorbell rings", "When the doorbell rings", 1),
    ("if there's a package on the porch", "When a package turns up on the porch", 1),
    ("if a package has been on the porch for more than an hour and a half", "When the package has been on the porch for 1 hour 30 minutes", 1),
    ("when a package has been on the porch for 4 hours", "When the package has been on the porch for 4 hours", 0),
    ("if there's still a package on the porch at 1 pm", "If the package is still on the porch at 1 pm", 1),
    ("if the package hasn't been picked up by 3 pm", "If the package is still in view at 3 pm", 0),
    ("if my keys aren't in the kitchen at 8 am on weekdays", "If the keys aren’t in the kitchen at 8 am, on weekdays", 0),
    ("if my keys aren't in the kitchen by 9 pm on weekends", "If the keys aren’t in the kitchen at 9 pm, at the weekend", 2),
    ("when Biscuit is alone for more than 5 hours", "When Biscuit has been alone for 5 hours", 8),
    ("when everyone leaves", "When nobody has been in view for half an hour", 16),        # 9:00 and 8 pm: it can't know yet that they've gone to bed
    ("when nobody has been in the kitchen for 9 hours", "When nobody has been in the kitchen for 9 hours", 15),    # the working day and the night
    ("if nobody is in the kitchen by 6:30 am", "If nobody has been in the kitchen by 6:30 am", 7),
    ("when we get back between 5 and 7 pm", "When someone comes home, between 5 and 7 pm", 8),           # on the porch at 5:30, which could be anyone. In the kitchen at 6:05
    ("if my son isn't home by 5 pm", "If nobody has come home by 5 pm", 7),
    ("when someone is on the porch after 5 pm", "When someone is on the porch, between 5 pm and 5 am", 8),
    ("when someone has been cooking for 45 minutes", "When someone has been cooking for 45 minutes", 8),
    ("when the dog eats while nobody is home", "When Biscuit eats while nobody is home", 8),          # at 6 pm, five minutes before anyone is seen indoors
    ("when the dog is in the living room and we're out", "When Biscuit is in the living room while nobody is home", 8),
    ("when Biscuit is in the living room while everyone is away", "When Biscuit is in the living room while nobody is home", 8),
    ("if nobody is home and the dog is in the living room", "When Biscuit is in the living room while nobody is home", 8),
    ("if someone has been home for an hour", "When someone has been in view for an hour", 16),
    ("if nobody has been in the kitchen for 3 hours between 8 am and 8 pm", "When nobody has been in the kitchen for 3 hours, between 8 am and 8 pm", 8),
    ("if my keys haven't been in the kitchen for 2 hours", "When the keys haven’t been in the kitchen for 2 hours", 8),    # gone at 8:15 every morning
    ("when a raccoon is on the porch at night", "When a raccoon turns up on the porch, between 10 pm and 6 am", 0),
])
def test_a_sentence_is_read_back_and_tried(home, text, words, times):
    a = read(home, text)
    assert a.words(NAMES) == words and Tell.load(json.loads(json.dumps(a.params()))).words(NAMES) == words
    assert rehearse(a, home.m, NOW, TZ, NAMES)["times"] == times


@pytest.mark.parametrize("text,why", [
    ("when it rains", "Vestibule doesn’t know “rains”."), ("remind me to buy milk", "Vestibule doesn’t know “buy” and “milk”."), ("when someone is in the garage", "No camera covers the garage."),
    ("if the dog doesn't eat", "By when?"), ("when the oven is on", "A camera can’t tell whether something is on"), ("when the washing machine is done", "A camera can’t tell whether something is on"),
    ("when the dog wakes up", "An alert can go by something beginning"), ("when the dog is gone", "A camera can’t tell leaving from being out of view."), ("when the baby is here", "An alert can go by a sound"),
    ("how long was the dog asleep", "That sounds like a question."), ("when the doorbell rings for an hour", "That happens in a moment"), ("if the dog hasn't eaten by 9 am for 3 hours", "Say either by what time"),
    ("when someone leaves the kitchen", "An alert can go by something beginning"),
    ("when the doorbell rings while we're home", "An alert can wait for nobody to be home, but not for somebody to be."), ("when a package turns up and someone is home", "An alert can wait for nobody"),
    ("when everyone is home", "The cameras don’t know who’s who"), ("when we're both back", "The cameras don’t know who’s who"), ("", "That isn’t clear yet."), ("when the dog and the cat play", "That isn’t clear yet."),
])
def test_what_it_cannot_tell_it_says(home, text, why):
    with pytest.raises(Unclear) as e:
        read(home, text)
    assert str(e.value).startswith(why)


def test_the_ask_box_tells_an_alert_from_a_question(home):
    alert = lambda q: (lambda a: a and a.words(NAMES))(wanted(q, home.m, NOW, TZ, NAMES))  # noqa: E731
    assert alert("Let me know when the doorbell rings") == "When the doorbell rings"
    assert alert("Could you tell me if Biscuit hasn't eaten by 9?") == "If Biscuit hasn’t been seen eating by 9 am"
    assert alert("Warn me if someone is on the porch at night") == "When someone is on the porch, between 10 pm and 6 am"
    for q in ("Tell me when the dog wakes up", "Tell me when the dog last ate", "Tell me if anyone is home", "tell me when we ate dinner yesterday", "When did the doorbell ring?", "Tell me what happened today"):
        assert alert(q) is None
    for q in ("Alert me when it rains", "Let me know when the dog wakes up"):             # it can't, and says so
        with pytest.raises(Unclear):
            alert(q)


def test_what_is_left_out_or_works_differently_is_said_before_saving(home):
    note = lambda text: read(home, text).note  # noqa: E731
    door, who = "A few minutes on the porch don’t count as being home: that could be a delivery.", "The cameras don’t know who’s who."
    asleep, out = "After a night it waits for 5 daytime hours, because people sleep where no camera looks.", "“Nobody home” means nobody in view for 45 minutes, or for 5 daytime hours after a night."
    back = "“Coming home” means someone in view after 45 minutes without anyone, or after 5 daytime hours when there was a night in between."
    assert note("if my keys aren't on the counter by 9 pm") == "Alerts go by the room, so “counter” is left out."
    assert note("when Biscuit has been alone for 5 hours") == f"This goes by whether anyone is in view. {asleep} {door}"
    assert note("when Biscuit has been alone for 2 days") == note("if nobody is home by 4 pm") == f"This goes by whether anyone is in view. {door}"
    assert note("when my wife comes home") == f"{who} It goes off for anyone. {back} {door}"
    # For a parent it's the other way around: somebody else at home keeps it quiet.
    assert note("if my daughter isn't home by 4 pm") == f"{who} If someone else is home, it stays quiet. This goes by whether anyone is in view. {door}"
    assert note("if grandma hasn't been in the kitchen by 9 am") == f"{who} If someone else is there, it stays quiet."
    assert note("when the doorbell rings while nobody is home") == f"{out} {door}"
    assert note("if a package has been on the porch for 2 hours") == note("if nobody has been in the kitchen by 9") == ""
    home.m.db.execute("DELETE FROM cameras WHERE id='porch'")
    assert note("when the doorbell rings while nobody is home") == out


def live(home, said, start, step):
    """The same days again, as they happen, with these alerts on. When each went off."""
    again = Home()
    ws = Watchers(again.m, boundaries=again.b)
    for i, text in enumerate(said):
        ws.save(Watcher(f"a{i}", text, "told", params=read(home, text).params()))
    rows = [dict(r) for r in home.m.db.execute("SELECT * FROM events ORDER BY ts, id")]
    now, seen = start.astimezone(timezone.utc), {}

    def happen(upto, tell):
        while rows and parse_iso(rows[0]["ts"]) <= upto:
            r = rows.pop(0)
            c = Change(r["kind"], r["subject"], r["detail"], r["before"], r["after"])
            again.m.add_events(r["camera_id"], parse_iso(r["ts"]), [c], "", [[]])
            facts = seen.setdefault(r["camera_id"], {})                    # what the camera sees after this
            facts["people"] = c.after if c.kind in ("arrived", "left") else facts.get("people", "0")
            again.m.db.execute("INSERT OR REPLACE INTO state(camera_id, facts, updated, tags) VALUES (?,?,?,'[]')", (r["camera_id"], json.dumps([["people", facts["people"]]]), r["ts"]))
            if tell:
                ws.evaluate(r["camera_id"], [c], parse_iso(r["ts"]))
    happen(now, False)
    while now + step <= NOW:
        now += step
        happen(now, True)
        for cam in ("kitchen", "living", "porch", "bedroom"):              # the cameras are on
            again.m.db.execute("INSERT OR IGNORE INTO state(camera_id, facts, updated, tags) VALUES (?,'[]',?,'[]')", (cam, utc_iso(now)))
        again.m.db.execute("UPDATE state SET updated=?", (utc_iso(now),))
        ws.check(now)
        ws.check(now + timedelta(seconds=30))                              # asked twice, told once
    return now, {text: [r["ts"] for r in again.m.db.execute("SELECT ts FROM alerts WHERE watcher_id=? AND ts >= ? ORDER BY ts, id", (f"a{i}", utc_iso(start)))] for i, text in enumerate(said)}


def test_it_goes_off_just_as_it_was_tried(home):
    said = ["when Biscuit eats", "if Biscuit hasn't eaten by 7 am", "when Biscuit has been alone for 5 hours", "when someone comes home", "when someone is on the porch between 5 and 6 pm", "when everyone leaves",
            "if a package has been on the porch for 2 hours", "if a package is still on the porch at 1 pm", "if my keys aren't in the kitchen by 9 am", "when the doorbell rings", "when a package turns up"]
    start = t(-3, 0)
    upto, went = live(home, said, start, timedelta(minutes=10))
    for text in said:
        assert went[text] == [utc_iso(o.start) for o in goes_off(read(home, text), home.m, start.astimezone(timezone.utc), upto - timedelta(minutes=2), NOW, TZ)], text
        assert went[text], text


def test_unusual_goes_off_just_as_it_was_tried(home):
    """Late counts when it's late, even if it comes after all: breakfast at 9:20 instead of 7:30, up at noon instead of 7."""
    ev, at = home.m.db.execute, lambda d, h, m=0: utc_iso(t(d, h, m).astimezone(timezone.utc))
    ev("DELETE FROM events WHERE subject='dog' AND ts BETWEEN ? AND ?", (at(-1, 7), at(-1, 8)))
    home.dog("kitchen", t(-1, 9, 20), t(-1, 9, 30), "eating")
    ev("DELETE FROM events WHERE ts BETWEEN ? AND ?", (at(0, 6), at(0, 11, 59)))
    home.visit("kitchen", t(0, 12), t(0, 12, 30))
    text, start = "when something unusual happens", t(-1, 0)
    a, moments = read(home, text), []
    tried = rehearse(a, home.m, NOW, TZ, NAMES)
    for day in tried["strip"]:
        moments += [f"{day['date']} {m // 60}:{m % 60:02d}" for m in day["points"]]
    #        breakfast is late,   a package and the doorbell,                    nobody is up,        and breakfast again
    assert moments == ["2026-12-19 9:00", "2026-12-19 11:00", "2026-12-19 11:00", "2026-12-20 8:30", "2026-12-20 9:00"] and tried["times"] == 5
    went = [parse_iso(x).astimezone(TZ) for x in live(home, [text], start, timedelta(minutes=10))[1][text]]
    assert [f"{x:%Y-%m-%d} {x.hour}:{x:%M}" for x in went] == moments


def on(h, text, wid="x", now=None, **kw):
    ws = Watchers(h.m, boundaries=h.b)
    ws.save(Watcher(wid, text, "told", params={**read(h, text).params(), "since": utc_iso(now or NOW - timedelta(days=2))}, **kw))
    return ws


def test_an_alert_is_not_about_what_came_before_it(home):
    ws = on(home, "if Biscuit hasn't eaten by 7 am", now=t(0, 7, 2))
    assert ws.check(t(0, 7, 10)) == 0
    ws = on(home, "if Biscuit hasn't eaten by 7 am", now=t(0, 6))
    assert ws.check(t(0, 7, 1)) == 0                                      # what happened just before 7 may still be on its way
    assert ws.check(t(0, 7, 10)) == 1 and ws.check(t(0, 7, 11)) == 0


def test_a_camera_that_is_off_is_mentioned(home):
    ws = on(home, "if a package hasn't turned up on the porch by 5 pm", "p")
    home.m.db.execute("UPDATE state SET updated='2026-12-20T12:00:00Z' WHERE camera_id='porch'")
    ws.check(t(0, 17, 5))
    assert [a["text"] for a in ws.alerts()] == ["No package has turned up on the porch by 5 pm. The porch camera is off or offline, so it may have been missed."]


def test_something_unusual_is_told_once(home):
    ws = on(home, "when something unusual happens")
    home.visit("porch", t(0, 3), t(0, 3, 4))
    assert ws.check(t(0, 3, 2)) == 1
    ws._looked.clear()
    assert ws.check(t(0, 3, 30)) == 0                                     # the visit has ended since, so its words changed
    assert ws.alerts()[0]["text"].startswith("1 person was on the porch")


def test_agents_hear_an_alert_only_with_access_to_all_it_is_about(home):
    ws = on(home, "when Biscuit has been alone for 5 hours")
    assert ws.check(t(0, 13, 40)) == 1
    [a] = ws.alerts()
    assert (a["camera_id"], a["text"]) == ("*", "Nobody has been in view for 5 hours, so the dog may be alone.")        # his name is only for the people who live here
    every, _ = home.pol.add_grant("Every", kinds=["presence", "pets"], detail="full", now=NOW)
    some, _ = home.pol.add_grant("Some", access={"kitchen": ["presence", "pets"], "living": ["presence", "pets"], "porch": ["presence", "pets"]}, detail="full", now=NOW)
    pets, _ = home.pol.add_grant("Pets", kinds=["pets"], detail="full", now=NOW)
    heard = lambda g: [x["what"] for x in home.api.recent_alerts(g)["alerts"]]  # noqa: E731
    assert heard(every) == [] and heard(some) == [] and heard(pets) == []      # the bedroom is private by default, so nobody has all of it
    home.b.delete("private-rooms")
    assert heard(every) == ["Nobody has been in view for 5 hours, so the dog may be alone."] and heard(some) == [] and heard(pets) == []
    home.b.save(Rule("private-rooms", "rooms", "share", True, {"rooms": ["bedroom"]}))
    assert heard(every) == []                                             # it would say that nobody was in the bedroom
    home.b.delete("private-rooms")
    home.b.save(Rule("empty-home", "empty_home", "share", True, {}))
    assert heard(every) == []


def test_a_webhook_gets_the_same_and_no_more(home):
    import httpx
    ws = on(home, "when Biscuit has been alone for 5 hours", webhook_url="http://127.0.0.1:9/x")
    ws.check(t(0, 13, 40))
    got = []

    def send():
        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: (got.append(json.loads(r.content)), httpx.Response(200))[1])) as c:
                return await ws.deliver_pending(client=c, now=t(0, 13, 45))
        return asyncio.run(go())
    home.b.delete("private-rooms")
    home.b.save(Rule("private-rooms", "rooms", "share", True, {"rooms": ["bedroom"]}))
    assert send() == 0 and ws.alerts()[0]["outcome"] == "withheld"
    home.m.db.execute("UPDATE alerts SET outcome=''")
    home.b.delete("private-rooms")
    assert send() == 1 and got[0]["text"] == "Nobody has been in view for 5 hours, so the dog may be alone."


def test_a_short_visit_is_company_too(home):
    home.visit("kitchen", t(0, 12), t(0, 12, 1))                          # someone looks in on him at noon
    a = read(home, "when Biscuit has been alone for 5 hours")
    assert [o.start for o in goes_off(a, home.m, t(0, 0), NOW, NOW, TZ)] == [t(0, 17, 1)]


def test_one_homecoming_is_one_alert(home):
    ws, back = on(home, "when someone comes home"), t(0, 17, 30)
    came = Change("arrived", "people", before="0", after="1")
    assert ws.evaluate("porch", [came], back) == []                       # on the porch: that could be a delivery
    for cam, wait in (("living", 40), ("bedroom", 90)):
        at = back + timedelta(seconds=wait)
        home.ev(cam, at, "arrived", before="0", after="1")
        assert len(ws.evaluate(cam, [came], at)) == (cam == "living")


when = lambda xs: [f"{o.start.astimezone(TZ):%a %H:%M}" for o in xs]  # noqa: E731


def moments(home, text, start=None):
    return when(goes_off(read(home, text), home.m, (start or t(0, 0)).astimezone(timezone.utc), NOW, NOW, TZ))


def test_a_delivery_is_not_company(home):
    """The mail at 11 and a parcel at 3 used to begin the dog's five hours alone again, so it was never told."""
    home.visit("porch", t(0, 11), t(0, 11, 1)); home.visit("porch", t(0, 15), t(0, 15, 1))
    home.ev("porch", t(0, 11), "sound_detected", "doorbell")
    [alone] = goes_off(read(home, "when Biscuit has been alone for 5 hours"), home.m, t(0, 0).astimezone(timezone.utc), NOW, NOW, TZ)
    assert when([alone]) == ["Sun 13:30"] and alone.words == "Nobody has been in view for 5 hours, so the dog may be alone. Someone was on the porch at 11 am"
    assert moments(home, "when the doorbell rings while nobody is home") == ["Sun 11:00"]         # even though whoever rings is in view
    assert moments(home, "when someone is on the porch while nobody is home") == ["Sun 11:00", "Sun 15:00", "Sun 17:30"]
    assert moments(home, "when someone comes home") == ["Sun 18:05"]
    assert moments(home, "if nobody is home by 3:10 pm") == ["Sun 15:10"]                          # the parcel isn't her
    said = home.ask("How long was Biscuit alone today?")
    assert said.startswith("Nobody was in view for about 9 hours today, 8:30 am to 5:30 pm, apart from someone on the porch at 11:00 am and 3:00 pm. ")
    assert home.ask("When was nobody home today?") == "Nobody was in view for about 9 hours today, 8:30 am to 5:30 pm, apart from someone on the porch at 11:00 am and 3:00 pm."
    assert home.ask("When did we get home today?") == "Someone was in view again at 5:30 pm, on the porch, after 9 hours with nobody indoors."
    # A while in the garden is someone who's home, and so is looking in on him for a minute.
    home.visit("porch", t(0, 14), t(0, 14, 40)); home.visit("living", t(0, 9, 30), t(0, 9, 31))
    assert moments(home, "when Biscuit has been alone for 3 hours") == ["Sun 12:31", "Sun 17:40"] and home.ask("When did we leave today?").startswith("3 times today: ")


def test_a_home_with_only_a_doorbell_camera_goes_by_the_door():
    h = Home()
    h.m.db.execute("DELETE FROM cameras WHERE id != 'porch'")
    for d in (-1, 0):
        h.visit("porch", t(d, 8), t(d, 8, 1)); h.visit("porch", t(d, 17), t(d, 17, 1))
    assert moments(h, "when someone comes home") == ["Sun 17:00"] and moments(h, "when the dog has been alone for 5 hours") == ["Sun 13:01"]


def test_after_a_holiday_it_still_knows_that_nobody_is_home():
    """Looking back a day or two, there was nobody to have left. So neither was ever told, just when it matters most."""
    for days in (1, 2, 5, 12):
        h = Home()
        for d in range(-days - 3, -days):
            h.day(d)
        ws = on(h, "when the doorbell rings while nobody is home", "bell"); on(h, "when someone comes home", "back")
        h.ev("living", t(0, 3), "sound_detected", "doorbell")
        assert len(ws.evaluate("living", [Change("sound_detected", "doorbell")], t(0, 3))) == 1, days
        assert h.ask("How long was the dog alone today?").startswith("Nobody was in view for about 20 hours today, since midnight")
        h.ev("living", t(0, 19), "arrived", before="0", after="1")
        assert [a["watcher_id"] for a in ws.evaluate("living", [Change("arrived", "people", before="0", after="1")], t(0, 19))] == ["back"], days


def test_people_asleep_are_home(home):
    assert moments(home, "when Biscuit has been alone for 10 hours", t(-6, 0)) == []                    # from half past 7 until 7 every night
    home.m.db.execute("DELETE FROM events WHERE ts > ?", (utc_iso(t(-1, 19, 30).astimezone(timezone.utc)),))       # nobody comes down the next day
    [a] = goes_off(read(home, "when Biscuit has been alone for 5 hours"), home.m, t(-1, 18).astimezone(timezone.utc), NOW, NOW, TZ)
    assert when([a]) == ["Sun 11:30"] and a.words == "Nobody has been in view for 16 hours, so the dog may be alone"
    assert moments(home, "if nobody has been in the kitchen for 3 hours between 8 am and 8 pm") == ["Sun 11:00"]      # and not at half past 10 at night
    late = Home()                                                       # out from 8:30 in the morning until half past midnight
    late.day(-2)
    late.visit("kitchen", t(-1, 7), t(-1, 8, 30)); late.visit("living", t(0, 0, 30), t(0, 1))
    assert late.ask("How long was the dog alone yesterday?") == "Nobody was in view for about 15 hours 30 minutes yesterday, 8:30 am to midnight. No camera saw Biscuit in that time."
    assert moments(late, "if my daughter isn't home by 11 pm", t(-1, 9)) == ["Sat 23:00"] and moments(late, "if my daughter isn't home by 1 am", t(-1, 9)) == []


def test_what_happens_just_after_they_leave_is_told_once_it_is_clear(home):
    """Five minutes after the last person was seen, there's no telling that they're out. Three quarters of an hour later there is."""
    ws = on(home, "when the doorbell rings while nobody is home", "bell"); on(home, "when Biscuit is in the living room while nobody is home", "sofa")
    ring = Change("sound_detected", "doorbell")
    home.m.db.execute("DELETE FROM events WHERE ts > ?", (utc_iso(t(0, 9, 30).astimezone(timezone.utc)),))
    home.ev("living", t(0, 8, 35), "sound_detected", "doorbell")
    assert ws.evaluate("living", [ring], t(0, 8, 35)) == [] and ws.check(t(0, 9, 10)) == 0
    assert ws.check(t(0, 9, 18)) == 2 and ws.check(t(0, 9, 19)) == 0
    assert {a["watcher_id"]: (a["text"], a["home"]) for a in ws.alerts()} == {
        "bell": ("The doorbell rang, in the living room at 8:35 am, while nobody was home.", 1), "sofa": ("The dog was sleeping, in the living room at 9 am, while nobody was home.", 1)}


def test_a_state_is_about_the_state(home):
    """"Hasn't been closed for 30 minutes" used to be half an hour after it closed: the very opposite."""
    say = lambda state: home.ev("porch", state[0], "sensor_changed", "Garage door", detail=state[1], after=state[1])  # noqa: E731
    for x in ((t(0, 10), "open"), (t(0, 10, 10), "closed"), (t(0, 14), "open"), (t(0, 16), "closed")):
        say(x)
    same = [moments(home, f"if the garage door {x} for 30 minutes") for x in ("hasn't been closed", "has been open", "is not closed", "is open")]
    assert same == [["Sun 14:30"]] * 4
    assert moments(home, "if the garage door hasn't been opened for 3 hours") == ["Sun 13:10", "Sun 19:00"]
    assert moments(home, "if the garage door isn't closed by 3 pm") == moments(home, "if the garage door is open at 3 pm") == ["Sun 15:00"]
    assert moments(home, "if the garage door isn't closed by 5 pm") == moments(home, "if the garage door hasn't been opened by 11 am") == []
    assert read(home, "if the garage door isn't closed by 10 pm").words() == "If the garage door isn’t closed at 10 pm"
    for x in ("appeared", "gone"):
        home.ev("kitchen", t(0, 9 if x == "appeared" else 17), f"object_{x}", "keys", detail="counter", after="counter")
    assert moments(home, "if my keys haven't been in the kitchen for 2 hours") == ["Sun 19:00"]           # not at 11, while they're lying there


def test_a_camera_that_goes_off_has_not_seen_them_leave(home):
    """Whoever was in view when the kitchen camera went off used to be there for good, so nobody was ever out."""
    db = home.m.db.execute
    db("DELETE FROM events WHERE ts > ?", (utc_iso(t(0, 8).astimezone(timezone.utc)),))               # two people in the kitchen since 7
    db("UPDATE state SET updated=? WHERE camera_id='kitchen'", (utc_iso(t(0, 8).astimezone(timezone.utc)),))
    ws = on(home, "when Biscuit has been alone for 5 hours")
    assert ws.check(t(0, 13, 5)) == 1
    assert ws.alerts()[0]["text"] == "Nobody has been in view for 5 hours, so the dog may be alone. The kitchen camera is off or offline, so it may have been missed."


def test_an_alert_for_when_nobody_is_home_says_that_nobody_is(home):
    ws = on(home, "when a dog barks while nobody is home", webhook_url="http://127.0.0.1:9/x")
    home.ev("living", t(0, 13), "sound_detected", "dog_bark")
    assert len(ws.evaluate("living", [Change("sound_detected", "dog_bark")], t(0, 13))) == 1
    home.b.delete("private-rooms")
    sounds, _ = home.pol.add_grant("Sounds", kinds=["audio"], detail="full", now=NOW)
    both, _ = home.pol.add_grant("Both", kinds=["audio", "presence"], detail="full", now=NOW)
    heard = lambda g: len(home.api.recent_alerts(g)["alerts"])  # noqa: E731
    assert heard(sounds) == 0 and heard(both) == 1                        # "sounds" hears every bark, so only this one being an alert gives it away
    [a] = ws.alerts()
    assert ws._shareable(home.b.share_filter(), a)
    home.b.save(Rule("empty-home", "empty_home", "share", True, {}))
    assert heard(both) == 0 and not ws._shareable(home.b.share_filter(), a)


def test_saying_that_something_was_not_seen_is_about_every_room(home):
    where = lambda text: (lambda a: places(a, home.m, Occasion(NOW, NOW, "kitchen")))(read(home, text))  # noqa: E731
    assert where("if Biscuit hasn't eaten by 7 am") == where("if my keys aren't in view by 9 pm") == where("when someone has been home for 3 hours") == ("*", "")
    assert where("if nobody has been in the kitchen by 6 am") == where("if a package has been in the kitchen for 2 hours") == ("kitchen", "kitchen")
    home.m.add_camera("kitchen2", "The other kitchen cam", "kitchen")     # it takes both to say so
    assert where("if nobody has been in the kitchen by 6 am") == ("*", "") and where("if a package has been in the kitchen for 2 hours") == ("kitchen", "kitchen")


def test_nothing_goes_out_when_there_is_no_telling_what_it_is_about(home):
    ws = on(home, "when Biscuit has been alone for 5 hours")
    ws.check(t(0, 13, 40))
    [a] = ws.alerts()
    home.m.db.execute("PRAGMA foreign_keys=OFF"); home.m.db.execute("DELETE FROM cameras")
    assert ws.gives_away(a) == [] and not ws._shareable(home.b.share_filter(), a)


def test_what_someone_does_is_kept_in_the_house_too_when_being_home_is(home):
    """The rule keeps "someone is home" from everyone outside. "Someone is cooking" says the same thing."""
    ws = on(home, "when someone is cooking")
    home.ev("kitchen", t(0, 19, 40), "activity_started", "cooking")
    ws.evaluate("kitchen", [Change("activity_started", "cooking")], t(0, 19, 40))
    [a] = ws.alerts()
    assert ws._shareable(home.b.share_filter(), a)
    home.b.save(Rule("empty-home", "empty_home", "share", True, {}))
    assert not ws._shareable(home.b.share_filter(), a)


def test_a_saved_alert_leaves_out_the_asking():
    for said, kept in (("Let me know when the doorbell rings", "when the doorbell rings"), ("Hey, can you please tell me if Biscuit hasn't eaten by 9 am", "if Biscuit hasn't eaten by 9 am"),
                       ("when a package turns up", "when a package turns up"), ("Tell me a story", "Tell me a story")):
        assert plainly(said) == kept
