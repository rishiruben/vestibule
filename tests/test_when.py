"""Time words in questions, asked on a Tuesday at 8:41 in the evening."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from vestibule.when import parse

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 22, 20, 41, tzinfo=TZ)


def w(q, now=NOW):
    r = parse(q, now.astimezone(timezone.utc), TZ)
    f = lambda t: t.astimezone(TZ).strftime("%m-%d %H:%M")  # noqa: E731
    return r and (f(r.start), f(r.end), r.label)


@pytest.mark.parametrize("q,start,end,label", [
    ("what happened today?", "12-22 00:00", "12-22 20:41", "today"),
    ("what happened yesterday", "12-21 00:00", "12-22 00:00", "yesterday"),
    ("the day before yesterday", "12-20 00:00", "12-21 00:00", "on Sunday"),
    ("anyone here this morning?", "12-22 05:00", "12-22 12:00", "this morning"),
    ("who was in the kitchen yesterday evening", "12-21 17:00", "12-22 00:00", "yesterday evening"),
    ("did anything happen last night?", "12-21 20:00", "12-22 07:00", "last night"),
    ("on Monday night", "12-21 20:00", "12-22 06:00", "yesterday night"),
    ("how often on Friday?", "12-18 00:00", "12-19 00:00", "on Friday"),
    ("last Tuesday", "12-15 00:00", "12-16 00:00", "on Tuesday, December 15"),
    ("Saturday afternoon", "12-19 12:00", "12-19 17:00", "on Saturday afternoon"),
    ("in the last 2 hours", "12-22 18:41", "12-22 20:41", "in the last 2 hours"),
    ("in the past hour", "12-22 19:41", "12-22 20:41", "in the last hour"),
    ("during the last half hour", "12-22 20:11", "12-22 20:41", "in the last half hour"),
    ("over the last couple of days", "12-21 00:00", "12-22 20:41", "in the last 2 days"),
    ("this week", "12-16 00:00", "12-22 20:41", "in the last 7 days"),
    ("in the last 3 days", "12-20 00:00", "12-22 20:41", "in the last 3 days"),
    ("last week", "12-14 00:00", "12-21 00:00", "last week (Dec 14 to Dec 20)"),
    ("over the weekend", "12-19 00:00", "12-21 00:00", "at the weekend"),
    ("since 3 pm", "12-22 15:00", "12-22 20:41", "since 3 pm"),
    ("since 3", "12-22 15:00", "12-22 20:41", "since 3 pm"),
    ("since yesterday", "12-21 00:00", "12-22 20:41", "since yesterday"),
    ("since monday morning", "12-21 05:00", "12-22 20:41", "since yesterday morning"),
    ("since friday", "12-18 00:00", "12-22 20:41", "since Friday"),
    ("between 2 and 4 pm", "12-22 14:00", "12-22 16:00", "between 2 pm and 4 pm"),
    ("between 11 am and 1 pm yesterday", "12-21 11:00", "12-21 13:00", "between 11 am and 1 pm yesterday"),
    ("from 9 to 5", "12-22 09:00", "12-22 17:00", "between 9 am and 5 pm"),
    ("before noon", "12-22 00:00", "12-22 12:00", "before noon"),
    ("after 6pm yesterday", "12-21 18:00", "12-22 00:00", "after 6 pm yesterday"),
    ("at 3:30 pm", "12-22 15:20", "12-22 15:40", "at 3:30 pm"),
    ("around 11 pm", "12-21 22:50", "12-21 23:10", "at 11 pm yesterday"),            # it isn't 11 yet
    ("two hours ago", "12-22 18:31", "12-22 18:51", "at 6:41 pm"),
    ("3 days ago", "12-19 00:00", "12-20 00:00", "on Saturday"),
    ("on December 20", "12-20 00:00", "12-21 00:00", "on December 20"),
    ("on the 20th", "12-20 00:00", "12-21 00:00", "on December 20"),
    ("dec 18th", "12-18 00:00", "12-19 00:00", "on December 18"),
    ("on 12/18 in the morning", "12-18 05:00", "12-18 12:00", "on December 18 morning"),
])
def test_what_the_words_mean(q, start, end, label):
    assert w(q) == (start, end, label)


@pytest.mark.parametrize("q", ["when did the dog last eat?", "where are my keys?", "who sat in the sun room", "is the cat home", "what's in the kitchen",
                               "how many times", "when was the last time someone cooked", "did anyone come to the 2nd floor"])
def test_no_time_is_made_up(q):
    assert parse(q, NOW, TZ) is None


def test_right_now_and_a_moment():
    r = parse("who's home right now?", NOW, TZ)
    assert r.now and r.rest == "who's home"
    r = parse("was anyone in the kitchen at 7 am?", NOW, TZ)
    assert r.point.astimezone(TZ).hour == 7 and r.rest == "was anyone in the kitchen"


def test_part_of_a_day_that_has_not_come_yet_is_yesterdays():
    noon = NOW.replace(hour=12, minute=0)
    assert w("this evening", noon) == ("12-21 17:00", "12-22 00:00", "yesterday evening")
    assert w("at 9 pm", noon)[2] == "at 9 pm yesterday"


def test_clock_changes_do_not_move_the_hour():
    sunday = datetime(2026, 11, 1, 22, 0, tzinfo=TZ)       # the clocks went back that night
    r = parse("after 5 pm", sunday, TZ)
    assert r.start.astimezone(TZ).hour == 17
    r = parse("today", sunday, TZ)
    assert r.end.astimezone(timezone.utc) - r.start.astimezone(timezone.utc) == timedelta(hours=23)      # 22 on the clock, plus the extra one
