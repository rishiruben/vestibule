"""What you missed: the few things that mattered, each told once.

The made-up week of test_answers.py, on Sunday December 20 at 8 pm: out from 8:30 to 5:30 every day."""
import json
from datetime import timedelta, timezone

import pytest

from test_answers import NAMES, NOW, TZ, Home, t

from vestibule.memory import utc_iso
from vestibule.missed import MOST, label, missed


@pytest.fixture
def home():
    h = Home()
    for d in range(-7, 1):
        h.day(d)
    h.live()
    return h


def told(h, start, alerts=(), now=NOW):
    return [(x.start.astimezone(TZ).strftime("%a %-H:%M") if x.timed else "", x.text, x.alert) for x in missed(h.m, list(alerts), start.astimezone(timezone.utc), now, TZ, NAMES)]


def alert(when, text, room, subject):
    return {"ts": utc_iso(when.astimezone(timezone.utc)), "text": text, "room": room, "subject": subject}


def parcel(h, d=0, gone=None):
    h.ev("porch", t(d, 11), "sound_detected", "doorbell")
    h.visit("porch", t(d, 11, 0), t(d, 11, 2))
    h.ev("porch", t(d, 11, 1), "object_appeared", "package", detail="doorstep", after="doorstep")
    if gone:
        h.ev("porch", gone, "object_gone", "package", before="doorstep")


ORDINARY = [("", "Nobody was home 8:30 am to 5:30 pm.", False), ("", "Biscuit ate at 7:30 am and 6:00 pm.", False)]


def test_an_ordinary_day_is_two_lines(home):
    assert told(home, t(0, 6)) == ORDINARY
    assert told(home, t(0, 19, 50)) == []                                                   # nothing since


def test_a_delivery_is_one_line_however_much_was_noticed(home):
    parcel(home, gone=t(0, 17, 31))
    said = "The doorbell rang, someone was on the porch for 2 minutes and a package turned up on the doorstep. It was gone at 5:31 pm."
    assert told(home, t(0, 6)) == [("Sun 11:00", said, False), *ORDINARY]
    # An alert about it marks the line. It doesn't add another.
    both = [alert(t(0, 11), "The doorbell rang, on the porch", "porch", "doorbell"), alert(t(0, 11, 1), "The package turned up on the doorstep, on the porch", "porch", "package"),
            alert(t(0, 13, 30), "Nobody has been in view for 5 hours, so Biscuit may be alone.", "", "people")]
    assert told(home, t(0, 6), both) == [("Sun 11:00", said, True), ("", ORDINARY[0][1], True), ORDINARY[1]]
    # Looked in between: what came before isn't news, what went since is.
    assert told(home, t(0, 12))[0] == ("Sun 17:31", "The package was gone from the doorstep.", False)


def test_a_parcel_that_goes_while_nobody_is_home_comes_first(home):
    parcel(home, gone=t(0, 14, 10))
    [first, *_] = told(home, t(0, 6))
    assert first[1].endswith("a package turned up on the doorstep. It was gone at 2:10 pm, while nobody was home.")
    assert told(home, t(0, 12))[0] == ("Sun 14:10", "The package was gone from the doorstep, while nobody was home.", False)
    for h in range(24):                                                                    # however much else there is
        home.ev("living", t(0, 12) + timedelta(minutes=20 * h), "sound_detected", ("baby_crying", "dog_bark", "smoke_alarm", "glass_breaking")[h % 4])
    lines = told(home, t(-1, 0))
    assert len(lines) == MOST and any("while nobody was home" in x[1] for x in lines) and any("smoke alarm" in x[1] for x in lines)


def test_whether_it_is_still_there(home):
    parcel(home)
    home.live(porch=[["people", "0"], ["object", "package", "doorstep"]])
    assert told(home, t(0, 6))[0][1].endswith("a package turned up on the doorstep. It’s still there.")
    home.m.db.execute("UPDATE state SET updated='2026-12-20T18:00:00Z' WHERE camera_id='porch'")        # the camera is off, so there's no telling
    assert told(home, t(0, 6))[0][1].endswith("a package turned up on the doorstep.")


def test_someone_at_night_stands_out(home):
    home.visit("porch", t(0, 2, 14), t(0, 2, 16))
    said = "1 person was on the porch 2:14 to 2:16 am, and nobody else was there at night in 7 days."
    assert told(home, t(0, 0), [alert(t(0, 2, 14), "1 person on the porch", "porch", "people")])[0] == ("Sun 2:14", said, True)
    # Coming home themselves isn't somebody at the door.
    assert not any("17:3" in x[0] for x in told(home, t(0, 0)))


def test_sounds_are_counted_and_an_alarm_comes_before_anything(home):
    for m in (0, 5, 60):
        home.ev("bedroom", t(0, 13, 8) + timedelta(minutes=m), "sound_detected", "baby_crying")
    home.ev("bedroom", t(-3, 13), "sound_detected", "baby_crying")                          # it's been heard before, so it isn't unusual
    home.ev("kitchen", t(-3, 13), "sound_detected", "smoke_alarm"); home.ev("kitchen", t(0, 18, 40), "sound_detected", "smoke_alarm")
    lines = told(home, t(0, 6))
    assert lines[0] == ("Sun 18:40", "The smoke alarm went off.", False) and lines[1] == ("Sun 14:08", "A baby was crying twice, the last time at 2:08 pm.", False)


def test_several_days_say_which(home):
    parcel(home, -1, gone=t(0, 9))
    lines = told(home, t(-1, 6))
    assert lines[0][0] == "Sat 11:00" and lines[0][1].endswith("It was gone today at 9:00 am, while nobody was home.")
    assert lines[1][1] == "Nobody was home yesterday 8:30 am to 5:30 pm and today 8:30 am to 5:30 pm."
    assert lines[2][1] == "Biscuit ate 4 times, the last time at 6:00 pm."
    week = told(home, t(-6, 6))
    assert ("", "Nobody was home 7 times, for about 63 hours. The longest was on Monday, 8:30 am to 5:30 pm.", False) in week
    assert told(home, t(-40, 0))                                                            # away for longer than it looks back


def test_nobody_home_yet(home):
    home.m.db.execute("DELETE FROM events WHERE ts > ?", (utc_iso(t(0, 12).astimezone(timezone.utc)),))
    assert ("", "Nobody has been home since 8:30 am.", False) in told(home, t(0, 6))


def test_when_you_last_looked_is_said_in_words():
    say = lambda when: label(when.astimezone(timezone.utc), NOW, TZ)  # noqa: E731
    assert [say(t(0, 7, 5)), say(t(-1, 22, 40)), say(t(-3, 8)), say(t(-12, 8))] == ["at 7:05 am", "yesterday at 10:40 pm", "on Thursday at 8 am", "on December 8"]


def test_it_stays_with_the_resident(tmp_path):
    """It's made from the full record, so it's only on the resident's own page, and never in an agent's view of it."""
    from test_app_api import App
    a = App(tmp_path)
    a.ev("living", 5, "sound_detected", "smoke_alarm")
    r = a.c.get("/api/home").json()["missed"]
    assert r["label"] is None and [x["text"] for x in r["lines"]] == ["The smoke alarm went off."]
    since = utc_iso(a.t - timedelta(hours=6))
    r = a.c.get(f"/api/home?since={since}").json()["missed"]
    assert (r["since"], len(r["lines"])) == (since, 1) and r["label"].startswith("at ") and r["lines"][0]["time"]
    assert a.c.get(f"/api/home?since={utc_iso(a.t - timedelta(hours=4))}").json()["missed"]["lines"] == []
    assert a.c.get("/api/home?since=yesterday").status_code == 400
    a.pol.add_grant("Claude", access={"living": ["pets"]}, now=a.t)
    assert a.c.get("/api/home?as=claude").json()["missed"] is None
    assert "missed" not in json.dumps(sorted(a.c.get("/api/state").json()))


def test_the_time_is_said_once(home):
    """It's beside the line already: "1:08 pm  A baby was crying in the bedroom, for the first time in 7 days"."""
    home.ev("bedroom", t(0, 13, 8), "sound_detected", "baby_crying")
    assert told(home, t(0, 6))[0] == ("Sun 13:08", "A baby was crying in the bedroom, for the first time in 7 days.", False)
