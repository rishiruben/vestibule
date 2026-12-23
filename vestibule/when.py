"""Time in plain questions: "yesterday evening", "since Monday", "between 2 and 4 pm", "in the last 3 days".

`parse` finds the time words in a question and returns the stretch of time they mean, how to say it
back, and the question without them. Everything is in the home's own time zone. Dates without a year
and weekdays mean the most recent ones: the record only looks back.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta, tzinfo
from typing import List, Optional, Tuple

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
         "couple": 2, "couple of": 2, "few": 3, "half": 0.5, "half an": 0.5}
PARTS = {"morning": (5, 12), "afternoon": (12, 17), "evening": (17, 24), "night": (20, 30)}        # hours after midnight
MEALS = {"breakfast": (5, 11), "lunch": (11, 15), "dinner": (16, 22), "supper": (16, 22)}

_T = r"(?:(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.?|p\.m\.?|o\W?clock)?|(noon|midday|midnight))(?![\w:/])"
_N = r"(\d+|" + "|".join(sorted(WORDS, key=len, reverse=True)) + r")"
_DAY = r"(" + "|".join(DAYS) + r"|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)"
_MONTH = r"(" + "|".join(MONTHS) + r"|jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec)\.?"


@dataclass
class When:
    start: datetime
    end: datetime
    label: str                          # reads after a sentence: "yesterday evening", "in the last 3 days"
    rest: str = ""                      # the question without its time words
    point: Optional[datetime] = None    # "at 3 pm": one moment
    now: bool = False                   # "right now"
    ever: bool = False                  # the whole record

    @property
    def days(self) -> int:
        return max(1, round((self.end - self.start).total_seconds() / 86400 + 0.49))


def clock(t: datetime) -> str:
    """"3 pm", "3:15 pm", "noon"."""
    if t.minute == 0 and t.hour in (0, 12):
        return "noon" if t.hour else "midnight"
    return t.strftime("%-I:%M %p" if t.minute else "%-I %p").lower()


def _midnight(d: date, tz: tzinfo) -> datetime:
    return datetime.combine(d, dtime(0), tz)


def _at(d: date, hour: float, tz: tzinfo) -> datetime:
    """An hour of a day on the clock ("5 pm" stays 5 pm when the clocks change that night)."""
    d += timedelta(days=int(hour // 24))
    h = hour % 24
    return datetime.combine(d, dtime(int(h), int(round((h % 1) * 60))), tz)


def _hour(m: Tuple[str, ...], pm: Optional[bool] = None) -> Tuple[float, bool]:
    """(hours after midnight, whether am or pm was said)."""
    h, mi, half, word = m
    if word:
        return (0.0 if word == "midnight" else 12.0), True
    v = int(h) % 24 + int(mi or 0) / 60
    half = (half or "").replace(".", "").replace("clock", "")
    if half.startswith("p") or (not half.startswith("a") and pm):
        return (v + 12 if v < 12 else v), True
    if half.startswith("a"):
        return (v - 12 if 12 <= v < 13 else v), True
    return v, int(h) > 12


def _guess(h: float) -> float:
    """"at 3" is the afternoon, "at 8" the morning."""
    return h + 12 if 1 <= h < 7 else h


def _which_day(q: str, today: date) -> Optional[Tuple[date, str, str]]:
    """(the day, how to say it, the words it was)."""
    m = re.search(r"\b(?:the )?day before yesterday\b", q)
    if m:
        return today - timedelta(days=2), (today - timedelta(days=2)).strftime("on %A"), m.group(0)
    m = re.search(r"\byesterday'?s?\b", q)
    if m:
        return today - timedelta(days=1), "yesterday", m.group(0)
    m = re.search(r"\b(?:so far |earlier |already )?today'?s?\b(?: so far)?", q)
    if m:
        return today, "today", m.group(0)
    m = re.search(rf"\b{_N} days? ago\b", q)
    if m:
        n = int(float(WORDS.get(m.group(1), 0) or m.group(1)))
        d = today - timedelta(days=n)
        return d, "yesterday" if n == 1 else d.strftime("on %A") if n < 7 else d.strftime("on %B %-d"), m.group(0)
    m = re.search(rf"\b(?:on )?{_MONTH} (\d{{1,2}})(?:st|nd|rd|th)?\b", q) or re.search(rf"\b(?:on )?(?:the )?(\d{{1,2}})(?:st|nd|rd|th)?(?: of)? {_MONTH}\b", q)
    if m:
        a, b = m.groups()
        mon, dom = (a, b) if not a.isdigit() else (b, a)
        i = next(k for k, name in enumerate(MONTHS, 1) if name.startswith(mon[:3]))
        d = _recent(lambda y: date(y, i, int(dom)), today)
        return (d, d.strftime("on %B %-d"), m.group(0)) if d else None
    m = re.search(r"\b(?:on )?(\d{1,2})/(\d{1,2})\b", q)
    if m:
        d = _recent(lambda y: date(y, int(m.group(1)), int(m.group(2))), today)
        return (d, d.strftime("on %B %-d"), m.group(0)) if d else None
    m = re.search(r"\bon the (\d{1,2})(?:st|nd|rd|th)\b", q)
    if m:
        first = today.replace(day=1)
        for _ in range(3):
            try:
                d = first.replace(day=int(m.group(1)))
                if d <= today:
                    return d, d.strftime("on %B %-d"), m.group(0)
            except ValueError:
                pass
            first = (first - timedelta(days=1)).replace(day=1)
        return None
    m = re.search(rf"\b(?:on |this |past )?(last )?{_DAY}\b(?!s)", q)
    if m and not (m.group(2) in ("sat", "sun", "wed", "mon", "fri") and not m.group(0).startswith(("on", "last", "this", "past"))):
        want = next(k for k, name in enumerate(DAYS) if name.startswith(m.group(2)[:3]))
        back = (today.weekday() - want) % 7
        if back == 0 and m.group(1):
            back = 7
        d = today - timedelta(days=back)
        return d, "today" if back == 0 else "yesterday" if back == 1 else d.strftime("on %A") if back < 7 else d.strftime("on %A, %B %-d"), m.group(0)
    return None


def _recent(make, today: date) -> Optional[date]:
    for y in (today.year, today.year - 1):
        try:
            d = make(y)
        except ValueError:
            continue
        if d <= today:
            return d
    return None


def _cut(q: str, *bits: str) -> str:
    for b in bits:
        q = q.replace(b, " ", 1)
    return re.sub(r"\s+", " ", q).strip()


def parse(question: str, now: datetime, tz: tzinfo) -> Optional[When]:
    """The time a question is about, or None when it names none."""
    q = re.sub(r"[\u2018\u2019]", "'", question.lower())
    q = re.sub(r"[?!,;]|\.(?!\d|m)", " ", q)
    q = re.sub(r"\s+", " ", q).strip()
    local = now.astimezone(tz)
    today = local.date()
    midnight = _midnight(today, tz)

    m = re.search(r"\b(?:right now|just now|at the moment|at this moment|currently|at present|now)\b", q)
    if m and not re.search(r"\b(?:until|up to|till|by|before) now\b", q):
        return When(now, now, "right now", _cut(q, m.group(0)), point=now, now=True)

    # --- a length of time up to now
    m = re.search(rf"\b(?:(?:in|over|during|within|for) )?(?:the )?(?:last|past|previous) (?:{_N} )?(minute|min|hour|hr|day|week|month)(s?)\b", q)
    if m and not (m.group(2) in ("week", "month") and not m.group(1) and " last " in f" {m.group(0)} "):
        n = float(WORDS.get(m.group(1) or "one", 0) or m.group(1) or 1)
        unit = {"min": "minute", "hr": "hour"}.get(m.group(2), m.group(2))
        rest = _cut(q, m.group(0))
        if unit in ("minute", "hour"):
            n_ = f"{n:g} " if n != 1 else ""
            label = "in the last half hour" if (n, unit) == (0.5, "hour") else f"in the last {n_}{unit}{'s' if n != 1 else ''}"
            return When(now - timedelta(**{unit + "s": n}), now, label, rest)
        days = int(n * {"day": 1, "week": 7, "month": 30}[unit])
        if days <= 1:
            return When(now - timedelta(hours=24), now, "in the last 24 hours", rest)
        return When(_midnight(today - timedelta(days=days - 1), tz), now, f"in the last {days} days", rest)
    m = re.search(rf"\b{_N} (minute|min|hour|hr)s? ago\b", q)
    if m and not re.search(r"\bhow (?:long|many)\b", q):
        n = float(WORDS.get(m.group(1), 0) or m.group(1))
        t = now - (timedelta(minutes=n) if m.group(2).startswith("m") else timedelta(hours=n))
        return When(t - timedelta(minutes=10), min(now, t + timedelta(minutes=10)), f"at {clock(t.astimezone(tz))}", _cut(q, m.group(0)), point=t)
    m = re.search(r"\b(?:over |at |on |during |in )?(?:the |this |last |past )?weekend\b", q)
    if m:
        sat = today - timedelta(days=(today.weekday() - 5) % 7)
        if "last" in m.group(0) and today.weekday() >= 5:
            sat -= timedelta(days=7)
        return When(_midnight(sat, tz), min(now, _midnight(sat + timedelta(days=2), tz)), "at the weekend", _cut(q, m.group(0)))
    m = re.search(r"\blast week\b", q)
    if m:
        mon = today - timedelta(days=today.weekday() + 7)
        return When(_midnight(mon, tz), _midnight(mon + timedelta(days=7), tz), f"last week ({mon.strftime('%b %-d')} to {(mon + timedelta(days=6)).strftime('%b %-d')})", _cut(q, m.group(0)))
    m = re.search(r"\blast month\b", q)
    if m:
        end = today.replace(day=1)
        start = (end - timedelta(days=1)).replace(day=1)
        return When(_midnight(start, tz), _midnight(end, tz), start.strftime("in %B"), _cut(q, m.group(0)))
    m = re.search(r"\b(?:(?:in |during |over |for )?(?:all |the whole |the )?this week|all week|the week|lately|recently|these days)\b", q)
    if m:
        return When(_midnight(today - timedelta(days=6), tz), now, "in the last 7 days", _cut(q, m.group(0)))
    m = re.search(r"\bthis month\b", q)
    if m:
        return When(_midnight(today - timedelta(days=29), tz), now, "in the last 30 days", _cut(q, m.group(0)))

    # --- a day, and perhaps a part of it
    named = _which_day(q, today)
    day, day_label, words = named or (today, "today", "")
    base = _cut(q, words) if words else q
    after = " " + day_label if day_label != "today" else ""

    def span(a: float, b: float, label: str, *cut: str) -> When:
        s, e = _at(day, a, tz), _at(day, b, tz)
        if s >= now:                      # "at 9 pm", asked at 8: yesterday's
            s, e = _at(day - timedelta(days=1), a, tz), _at(day - timedelta(days=1), b, tz)
            label = label if named else f"{label} yesterday"
        return When(s, min(e, now), label, _cut(base, *cut))

    m = re.search(rf"\b(?:between|from) {_T} (?:and|to|until|till|-|\u2013) {_T}", base) or re.search(rf"\b{_T} ?(?:-|\u2013|to) ?{_T}", base)
    if m:
        b, said_b = _hour(m.groups()[4:8])
        a, said_a = _hour(m.groups()[:4], pm=b >= 12 and int(m.group(1) or 12) <= (b - 12 or 12) if said_b and not m.group(3) else None)
        if not said_b:
            b = _guess(b) if not said_a else b + 12 if a >= 12 and b < 12 else b
        if not said_a and not said_b:
            a = _guess(a)
        if b <= a:
            b += 12 if b + 12 > a and b < 12 else 24
        return span(a, b, f"between {clock(_at(day, a, tz))} and {clock(_at(day, b, tz))}{after}", m.group(0))
    m = re.search(rf"\bsince (?:about |around )?{_T}", base)
    if m:
        h, said = _hour(m.groups())
        s = _at(day, h if said else _guess(h), tz)
        s = s if s < now else _at(day - timedelta(days=1), h if said else _guess(h), tz)
        return When(s, now, f"since {clock(s)}{after or (' yesterday' if s.date() != today else '')}", _cut(base, m.group(0)))
    m = re.search(rf"\b(?:after|from) (?:about |around )?{_T}", base)
    if m:
        h, said = _hour(m.groups())
        h = h if said else _guess(h)
        return span(h, 24, f"after {clock(_at(day, h, tz))}{after}", m.group(0))
    m = re.search(rf"\b(?:before|until|till|by) (?:about |around )?{_T}", base)
    if m:
        h, said = _hour(m.groups())
        h = h if said else _guess(h)
        return span(0, h, f"before {clock(_at(day, h, tz))}{after}", m.group(0))
    m = re.search(rf"\b(?:at|around|about|near|by) (?:about |around )?{_T}", base)
    if m and (m.group(1) or m.group(4)):
        h, said = _hour(m.groups())
        h = h if said else _guess(h)
        t = _at(day, h, tz)
        label = f"at {clock(t)}{after}"
        if t > now:
            t, label = _at(day - timedelta(days=1), h, tz), f"at {clock(t)} yesterday"
        return When(t - timedelta(minutes=10), min(now, t + timedelta(minutes=10)), label, _cut(base, m.group(0)), point=t)

    m = re.search(r"\b(?:last night|overnight|during the night)\b", base)
    if m:
        return When(_at(today - timedelta(days=1), 20, tz), min(now, _at(today, 7, tz)), "last night", _cut(base, m.group(0)))
    m = re.search(r"\btonight\b", base)
    if m:
        return When(_at(today, 17, tz) if local.hour >= 17 else midnight, now, "this evening" if local.hour >= 17 else "today", _cut(base, m.group(0)))
    m = re.search(r"\b(since )?(?:in the |this |on )?(morning|afternoon|evening|night)\b", base)
    if m and (named or re.search(r"\b(?:this|in the|since)\b", m.group(0))):
        a, b = PARTS[m.group(2)]
        this = not named or day == today
        if m.group(1):
            return When(_at(day, a, tz), now, f"since {'this' if this else day_label.replace('on ', '')} {m.group(2)}", _cut(base, m.group(0)))
        label = f"this {m.group(2)}" if this else f"{day_label} {m.group(2)}"
        s, e = _at(day, a, tz), min(now, _at(day, b, tz))
        if s >= now:                      # "this evening", asked at noon
            return When(s - timedelta(days=1), e if e > s else _at(day, b, tz) - timedelta(days=1), f"yesterday {m.group(2)}", _cut(base, m.group(0)))
        return When(s, e, label, _cut(base, m.group(0)))
    if named:
        m = re.search(rf"\bsince {re.escape(words.removeprefix('on '))}", q)
        if m:
            return When(_midnight(day, tz), now, f"since {day_label.removeprefix('on ')}", _cut(q, m.group(0)))
        return When(_midnight(day, tz), min(now, _midnight(day + timedelta(days=1), tz)), day_label, base)
    m = re.search(r"\b(?:ever|so far|in total|all time|of all time)\b", q)
    if m:
        return When(datetime(2000, 1, 1, tzinfo=tz), now, "so far", _cut(q, m.group(0)), ever=True)
    return None


__all__ = ["When", "parse", "clock", "PARTS", "MEALS"]
