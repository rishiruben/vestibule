"""Ask your memory, and the daily recap.

Questions with an exact answer (how long, how often, when last, what's usual) are worked out from the
record in answers.py, without a model. The rest goes this way. Retrieval is deterministic: the question is matched to an intent (where is X, who's home, pets,
what happened), a time window ("this morning", "last night") and optionally a room. The facts
come straight from `Memory`, numbered as citations. The local model only turns those facts into a
sentence or two, and any citation it invents is removed. If the model is down, the same facts
become a plain deterministic answer, so the answer is never made up and never missing.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timedelta, timezone, tzinfo
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from .llm import LLMConfig, chat
from .memory import Memory, parse_iso
from .story import event_words, in_the, one
from .names import env

PET_WORDS = ("dog", "cat", "pet", "puppy", "kitten")
NOW_WORDS = ("right now", "anyone home", "anybody home", "who is home", "who's home", "is anyone",
             "is anybody", "is someone", "currently", "at the moment", "is the house empty", "home now")
ROOM_ALIASES = {"lounge": "living room", "family room": "living room", "den": "living room",
                "study": "office", "porch": "porch", "front door": "porch", "doorstep": "porch"}


def home_tz() -> tzinfo:
    name = env("TZ")
    if name:
        return ZoneInfo(name)
    return datetime.now().astimezone().tzinfo or timezone.utc


def local_time(ts: str, tz: tzinfo) -> str:
    dt = parse_iso(ts).astimezone(tz)
    return dt.strftime("%-I:%M %p").lower()


def local_when(ts: str, tz: tzinfo, now: datetime) -> str:
    dt = parse_iso(ts).astimezone(tz)
    today = now.astimezone(tz).date()
    if dt.date() == today:
        day = "today"
    elif dt.date() == today - timedelta(days=1):
        day = "yesterday"
    else:
        day = dt.strftime("%a %b %-d")
    return f"{day} at {local_time(ts, tz)}"


def parse_window(q: str, now: datetime, tz: tzinfo) -> Tuple[Optional[datetime], Optional[datetime], str]:
    q = q.lower()
    local = now.astimezone(tz)
    day0 = datetime.combine(local.date(), dtime(0), tz)

    def at(d: datetime, h: int) -> datetime:
        return d + timedelta(hours=h)

    m = re.search(r"(?:last|past)\s+(\d+)\s*(hour|hr|minute|min)", q)
    if m:
        n = int(m.group(1))
        delta = timedelta(hours=n) if m.group(2).startswith("h") else timedelta(minutes=n)
        return now - delta, now, f"the last {n} {m.group(2)}{'s' if n != 1 else ''}"
    if "last night" in q or "overnight" in q:
        return at(day0, -4), at(day0, 7), "last night"
    if "yesterday" in q:
        return day0 - timedelta(days=1), day0, "yesterday"
    if "this morning" in q:
        return at(day0, 5), min(at(day0, 12), now), "this morning"
    if "this afternoon" in q:
        return at(day0, 12), min(at(day0, 17), now), "this afternoon"
    if "this evening" in q or "tonight" in q:
        return at(day0, 17), now, "this evening"
    if "this week" in q or "past week" in q or "last 7 days" in q:
        return day0 - timedelta(days=6), now, "this week"
    if "today" in q:
        return day0, now, "today"
    return None, None, ""


def detect_rooms(q: str, mem: Memory) -> List[str]:
    """Camera ids whose room or name the question mentions."""
    ql = q.lower()
    for alias, room in ROOM_ALIASES.items():
        ql = ql.replace(alias, room)
    ids = [c.id for c in mem.cameras()
           if (c.room != "unknown" and c.room in ql) or c.name.lower() in ql]
    return ids


def object_query(q: str) -> Optional[str]:
    m = re.search(r"where(?:'s| is| are| did i (?:leave|put)| was| were| have i left)?\s+(?:my|the|our)?\s*([a-z][a-z \-]{1,40}?)(?:\?|$| now| last| today| right| in the| at)",
                  q.lower())
    if m:
        name = m.group(1).strip()
        return name if name not in ("i", "everyone", "everybody", "the dog", "the cat") else None
    return None


@dataclass
class Fact:
    id: str           # citation tag, e.g. "E12" (event) or "N1" (current state)
    text: str


@dataclass
class Answer:
    text: str
    source: str                         # "model" or "fallback"
    intent: str
    window: str = ""
    facts: List[Fact] = field(default_factory=list)
    citations: List[str] = field(default_factory=list)
    model: str = ""
    seconds: float = 0.0
    stats: Dict[str, Any] = field(default_factory=dict)  # exact numbers, computed, never from the model
    warnings: List[str] = field(default_factory=list)     # e.g. times the model stated that no fact supports
    strip: List[Dict[str, Any]] = field(default_factory=list)    # when it happened, a row per day, for drawing
    head: str = ""                                        # an answer that's a list: its heading and its lines
    lines: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"answer": self.text, "source": self.source, "intent": self.intent, "window": self.window,
                "citations": self.citations, "facts": [f.__dict__ for f in self.facts],
                "model": self.model, "seconds": self.seconds, "stats": self.stats, "warnings": self.warnings,
                "strip": self.strip, "head": self.head, "lines": self.lines}


def _event_fact(e: Dict[str, Any], tz, now) -> Fact:
    words = event_words(e)
    return Fact(f"E{e['id']}", f"{local_when(e['ts'], tz, now)}, {in_the(e['room'])}: {words[:1].lower() + words[1:]}")


def closest(facts: List[Fact], label: str, agent: bool) -> Tuple[str, List[str]]:
    """For a question the record can't answer exactly, when no model can word an answer: say so, then what
    was recorded that comes nearest."""
    return (f"There’s no exact answer to that in {'what you’re allowed to see' if agent else 'the record'}. What was recorded {label}",
            [f.text[:1].upper() + f.text[1:] for f in facts[-8:]])


def _with_context(focus: List[Dict[str, Any]], pool: List[Dict[str, Any]],
                  minutes: int = 5) -> List[Dict[str, Any]]:
    """Add what happened on the same camera within a few minutes of each focus event (who was
    there when the package vanished, how many people were cooking)."""
    keep = {e["id"] for e in focus}
    for f in focus:
        t = parse_iso(f["ts"])
        for e in pool:
            if e["camera_id"] == f["camera_id"] and e["kind"] in ("arrived", "left", "people_count") \
                    and abs((parse_iso(e["ts"]) - t).total_seconds()) <= minutes * 60:
                keep.add(e["id"])
    return [e for e in pool if e["id"] in keep]


def gather(question: str, mem: Memory, now: Optional[datetime] = None, tz: Optional[tzinfo] = None) -> Tuple[str, str, List[Fact], str]:
    """Return (intent, window label, facts, deterministic answer)."""
    now = now or datetime.now(timezone.utc)
    tz = tz or home_tz()
    q = question.lower()
    cams = detect_rooms(q, mem) or None
    start, end, label = parse_window(q, now, tz)

    obj = object_query(q)
    if obj and not any(w in obj for w in PET_WORDS):
        hits = mem.where_is(obj)
        if not hits:
            return "where", label, [], f"There’s nothing about {obj} in what you’re allowed to see." if hasattr(mem, "grant") else f"No camera has seen {one(obj)}."
        facts, lines = [], []
        for i, h in enumerate(hits, 1):
            when = local_when(h["since"], tz, now) if h.get("since") else "earlier"
            tag = f"E{h['event_id']}" if h.get("event_id") else f"N{i}"
            if h["seen_now"]:
                t = f"{h['object']} is visible now at {h['location'] or 'an unclear spot'} ({h['camera']}, {h['room']}); there since {when}"
            else:
                verb = "last seen" if h.get("last_event") == "object_gone" else "seen"
                t = f"{h['object']} was {verb} at {h['location'] or 'an unclear spot'} ({h['camera']}, {h['room']}) {when}; not currently in view"
            facts.append(Fact(tag, t))
            lines.append(t[0].upper() + t[1:] + ".")
        return "where", label, facts, " ".join(lines)

    if any(w in q for w in NOW_WORDS) or (not label and re.search(r"\b(who|anyone|anybody)\b.*\b(home|here|there)\b", q)):
        if getattr(mem, "presence_hidden", False):
            return "now", "right now", [], "Whether anyone is home isn't shared (a house rule)."
        states = mem.now(cams, now)
        offline = [s for s in states if not s.get("online", True)]
        states = [s for s in states if s.get("online", True)]
        facts = []
        for s in offline:
            when = local_when(s["updated"], tz, now) if s["updated"] else "never"
            facts.append(Fact(f"N{len(facts) + 1}", f"{s['camera']} ({s['room']}): camera offline, last seen {when}; current state unknown"))
        for i, s in enumerate(states, len(facts) + 1):
            bits = [f"{s['people']} {'person' if s['people'] == 1 else 'people'}"]
            if s["activities"]:
                bits.append("doing: " + ", ".join(s["activities"]))
            if s["pets"]:
                bits.append("pets: " + ", ".join(f"{k} ({a})" if a else k for k, a in s["pets"]))
            upd = f"updated {local_when(s['updated'], tz, now)}" if s["updated"] else "no frames yet"
            facts.append(Fact(f"N{i}", f"{s['camera']} ({s['room']}): " + "; ".join(bits) + f" [{upd}]"))
        total = sum(s["people"] for s in states)
        seen = [s for s in states if s["people"]]
        if total == 0 and not states:
            det = "No camera is on right now, so there’s no telling." if offline else "No camera has reported yet."
        elif total == 0:
            det = ("Nobody is in view on any camera right now." if not cams else "Nobody is in view there right now.")
            if offline:
                det += f" ({len(offline)} camera(s) offline: " + ", ".join(s["room"] for s in offline) + ".)"
        else:
            det = "Right now: " + "; ".join(
                f"{s['people']} {in_the(s['room'])}" + (f" ({', '.join(s['activities'])})" if s["activities"] else "")
                for s in seen) + "."
        return "now", "right now", facts, det

    if start is None:
        start, end, label = parse_window("today", now, tz)
    kinds = None
    intent = "timeline"
    if any(w in q for w in PET_WORDS):
        intent, kinds = "pets", ["pet_appeared", "pet_left", "pet_activity"]
    elif re.search(r"\b(eat|ate|food|meal|lunch|dinner|breakfast|cook)", q):
        intent, kinds = "food", ["food_appeared", "activity_started"]
    window_evs = mem.events(start, end, camera_ids=cams, limit=2000, newest_first=True)[::-1]
    evs = [e for e in window_evs if kinds is None or e["kind"] in kinds]
    if intent == "food":
        evs = [e for e in evs if e["kind"] == "food_appeared" or e["subject"] in ("cooking", "eating")]
    else:
        # Focus on things the question names ("package", "keys", "laptop"), if memory has them.
        named = {e["subject"] for e in window_evs if e["subject"] not in ("people",)
                 and re.search(rf"\b{re.escape(e['subject'])}", q)}
        if named:
            evs = [e for e in evs if e["subject"] in named]
    if evs and len(evs) < len(window_evs):
        evs = _with_context(evs, window_evs)
    facts = [_event_fact(e, tz, now) for e in evs[-40:]]
    if not facts:
        where = " there" if cams else ""
        shared = " shared with you" if hasattr(mem, "grant") else ""
        return intent, label, [], f"Nothing{shared}{where} was recorded {label}."
    head, lines = closest(facts, label, hasattr(mem, "grant"))
    return intent, label, facts, f"{head}: {'. '.join(lines)}."


SYSTEM = ("You answer questions about a home using ONLY the numbered facts provided, which come from "
          "the home's own cameras. Be brief: 1-3 sentences, plain language, local times as given. "
          "Never invent people, pets, objects, places or times that are not in the facts. If the facts "
          "don't answer the question, say so. After each claim, cite the fact tags you used in square "
          "brackets, like [E12]. The facts are not a complete record: cameras don't see everything and "
          "some things are kept private. So never say that something didn't happen, wasn't there or "
          "doesn't exist; only say what the facts show.")

# For questions: the model first says whether the facts mention what was asked about at all. If they
# don't, Vestibule writes the reply itself, so a small model can't turn "not in my facts" into "no".
ASK_SYSTEM = SYSTEM + (" Begin your reply with ANSWER: when the facts mention what the question asks about, "
                       "or reply with only the word NONE when they don't.")

# Sentences that claim something did not happen. Event wording like "pasta no longer seen" is a fact
# and stays; "there was no baby", "nobody came" and "the dog didn't eat" are claims the facts can't support.
_ABSENCE = re.compile(
    r"\b(?:there\s+(?:was|were|is|are|has\s+been|have\s+been)\s+(?:no|not\s+any|never)\b|no\s+one\b|nobody\b|"
    r"nothing\b|never\b|(?:did|was|were|has|have|is|are|does|do)(?:\s+not|n't)\b|no\s+(?!longer\b)\w+\s+"
    r"(?:was|were|is|are|appeared|came|arrived)\b)", re.I)


_NO = re.compile(r"^\W*(?:no|nope)\b(?!\s+(?:longer|one)\b)[\s,.!:;-]*", re.I)


def absence_claims(text: str) -> List[str]:
    return [sent for sent in re.split(r"(?<=[.!?])\s+", text) if _ABSENCE.search(sent) or _NO.fullmatch(sent)]


def only_what_was_seen(text: str) -> Tuple[str, bool]:
    """A model's answer without its claims that something didn't happen: the record can't show that. In
    "No, two people ate it" the "no" goes and the rest stays. Also says whether anything was taken out."""
    dropped, kept = set(absence_claims(text)), []
    for sent in re.split(r"(?<=[.!?])\s+", text):
        cut = _NO.sub("", sent)
        if sent in dropped or not re.search(r"[A-Za-z]{2}", re.sub(r"\[[^\]]*\]", "", cut)):       # leftover citations alone say nothing
            continue
        kept.append(cut[:1].upper() + cut[1:] if cut != sent else sent)
    out = " ".join(kept).strip()
    return out, out != text


def not_in_scope(label: str, agent: bool, happened: bool = True) -> str:
    """The reply when the facts don't mention what was asked. Identical whether something was held
    back by a rule or never happened, so it says nothing about what an agent can't see."""
    when = f" {label}" if label and label != "any" else ""
    if agent:
        return f"There’s nothing about that{when} in what you’re allowed to see."
    return f"Nothing in the record is about that{when}. Cameras don’t see everything{', so it may still have happened' if happened else ''}."


_TIME = re.compile(r"\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*([ap])\.?m\b", re.I)


def _norm_time(m) -> str:
    return f"{int(m.group(1))}:{m.group(2) or '00'} {m.group(3).lower()}m"


def unsupported_times(text: str, facts: List[Fact]) -> List[str]:
    """Clock times in a model's answer that appear in none of the facts it was given."""
    known = {_norm_time(m) for f in facts for m in _TIME.finditer(f.text)}
    return [t for t in dict.fromkeys(_norm_time(m) for m in _TIME.finditer(text)) if t not in known]


def grounding_issues(text: str, facts: List[Fact]) -> List[str]:
    """Sentence-level check. Small models narrating a day tend to move an event to a
    neighbouring event's time, which a whole-answer check can't see. So: a time in a sentence
    must match a time in the facts *that sentence cites*; a time that matches no fact at all
    is invented. Sentences with times but no citation are reported as uncited."""
    by_id = {f.id: {_norm_time(m) for m in _TIME.finditer(f.text)} for f in facts}
    invented = unsupported_times(text, facts)
    issues = [f"{t} isn’t a time in the record." for t in invented]
    for sent in re.split(r"(?<=[.!?])\s+", text):
        times = [_norm_time(m) for m in _TIME.finditer(sent)]
        if not times:
            continue
        cited = re.findall(r"\b([A-Z]\d+)\b", " ".join(re.findall(r"\[([^\]]+)\]", sent)))
        if not cited:
            issues.append(f"It doesn’t say what this rests on: “{sent[:60]}”")
            continue
        allowed = set().union(*(by_id.get(c, set()) for c in cited))
        issues += [f"{t} is when something else happened." for t in times if t not in allowed and t not in invented]
    return issues


def _clean_citations(text: str, valid: set) -> Tuple[str, List[str]]:
    used: List[str] = []

    def keep(m):
        tags = [t.strip() for t in m.group(1).split(",")]
        ok = [t for t in tags if t in valid]
        for t in ok:
            if t not in used:
                used.append(t)
        return f"[{', '.join(ok)}]" if ok else ""

    text = re.sub(r"\[([A-Z]\d+(?:\s*,\s*[A-Z]\d+)*)\]", keep, text)
    text = re.sub(r"\[[A-Z]\d+\s*[-–]\s*[A-Z]?\d+\]", "", text)  # ranges like [E1-E37] cite nothing specific
    return re.sub(r"\s+([.,])", r"\1", re.sub(r"\s{2,}", " ", text)).strip(), used


def exact(question: str, mem: Memory, now: datetime, tz: tzinfo, names: Optional[Dict[str, str]] = None, after: Sequence[str] = ()) -> Optional[Answer]:
    """The answer worked out from the record, when the question is one that has an exact one (answers.py)."""
    from .answers import answer, facts as basis
    c = answer(question, mem, now=now, tz=tz, names=names, after=after)
    if c is None:
        return None
    fs = [Fact(f"E{i}" if i else f"N{k}", text) for k, (i, text) in enumerate(basis(c, now, tz, names), 1)]
    return Answer(c.text, "record", c.ask, c.label, fs, [f.id for f in fs], stats=c.data, strip=c.strip, head=c.head, lines=c.lines)


OVER_TIME = ("how_long", "how_often", "how_many", "when", "whether", "tell", "foods", "first", "empty", "left_home", "came_home", "away", "unusual")


def follow_ups(a: Answer, chain: Sequence[str], mem: Memory, now: datetime, tz: tzinfo, names: Optional[Dict[str, str]] = None) -> List[str]:
    """The same question about another day or the week, where the record has an answer to it."""
    if a.source != "record" or a.intent not in OVER_TIME or not re.search(r"\b(?:today|yesterday|week|days|morning|afternoon|evening|night|while)\b", " ".join(chain).lower()):
        return []
    out = []
    for q in ("And today?", "And yesterday?", "And this week?"):
        b = exact(q, mem, now, tz, names, chain)
        if b is not None and b.window != a.window and (b.lines or b.stats.get("times") or "unusual" in b.stats):
            out.append(q)
    return out[:2]


async def ask(question: str, mem: Memory, *, llm: Optional[LLMConfig] = None, now: Optional[datetime] = None, tz: Optional[tzinfo] = None,
              names: Optional[Dict[str, str]] = None, after: Sequence[str] = ()) -> Answer:
    """Worked out from the record if it can be. Otherwise the local model words an answer from the facts found."""
    now, tz = now or datetime.now(timezone.utc), tz or home_tz()
    found = exact(question, mem, now, tz, names, after)
    if found is not None:
        return found
    from .look import understand as to_see
    if to_see(question) is not None:         # "is the stove on?" isn't in the record, and a small model would make something of it
        return Answer(not_in_scope("", hasattr(mem, "grant"), happened=False), "fallback", "look")
    intent, label, facts, det = gather(question, mem, now, tz)
    if not facts:
        return Answer(det, "fallback", intent, label)
    prompt = (f"Question: {question}\nTime window: {label or 'any'}\nFacts:\n"
              + "\n".join(f"[{f.id}] {f.text}" for f in facts))
    reply = await chat([{"role": "system", "content": ASK_SYSTEM}, {"role": "user", "content": prompt}], llm)
    if not reply.ok:
        head, lines = closest(facts, label, False) if intent not in ("now", "where") else ("", [])
        return Answer(det, "fallback", intent, label, facts, [f.id for f in facts[-8:]], head=head, lines=lines)
    agent = hasattr(mem, "grant")
    raw = re.sub(r"^\W*answer\s*:\s*", "", reply.text.strip(), flags=re.I)
    if re.match(r"^\W*none\b", raw, re.I):
        return Answer(not_in_scope(label, agent), "model", intent, label, facts, [], reply.model, reply.seconds)
    text, cites = _clean_citations(raw, {f.id for f in facts})
    warn = grounding_issues(text, facts)
    if intent != "now":  # "nobody is in view right now" comes from a live count; elsewhere absence is a guess
        text, cut = only_what_was_seen(text)
        text = text or not_in_scope(label, agent)
        if cut:
            warn.append("It also said that something didn’t happen. The record can’t show that, so it was left out.")
    return Answer(text, "model", intent, label, facts, cites, reply.model, reply.seconds, warnings=warn)


async def recap(mem: Memory, day: Optional[datetime] = None, *, llm: Optional[LLMConfig] = None,
                now: Optional[datetime] = None, tz: Optional[tzinfo] = None, phrase: bool = True) -> Answer:
    """A short narrative of one home day, grounded in that day's events."""
    now = now or datetime.now(timezone.utc)
    tz = tz or home_tz()
    d = (day or now).astimezone(tz).date()
    start = datetime.combine(d, dtime(0), tz)
    end = min(start + timedelta(days=1), now) if d == now.astimezone(tz).date() else start + timedelta(days=1)
    label = "today" if d == now.astimezone(tz).date() else d.strftime("%A %b %-d")
    evs = mem.events(start, end, limit=400)
    if not evs:
        return Answer(f"Nothing was recorded {label}.", "fallback", "recap", label)
    st = mem.stats(start, end)
    facts = [_event_fact(e, tz, now) for e in evs[-60:]]
    from .answers import day_told
    det = f"{label[:1].upper()}{label[1:]} at home: {day_told(mem, start, end, now, tz)}"          # without a model
    if not phrase:
        return Answer(det, "fallback", "recap", label, facts, stats=st)
    # The model gets events only. Totals are returned separately in `stats`: small models given
    # totals tend to re-attribute them to the wrong rooms and times.
    prompt = (f"Write a warm, factual recap of {label} at home in 4-6 sentences, in time order. "
              "Cover each distinct thing that happened (people, pets, deliveries, objects that moved, "
              "meals); don't skip any. Cite fact tags after each sentence.\nFacts:\n"
              + "\n".join(f"[{f.id}] {f.text}" for f in facts))
    cfg = llm or LLMConfig.from_env()
    cfg.max_tokens = max(cfg.max_tokens, 450)
    reply = await chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}], cfg)
    if not reply.ok:
        return Answer(det, "fallback", "recap", label, facts, stats=st)
    text, cites = _clean_citations(reply.text, {f.id for f in facts})
    warn = grounding_issues(text, facts)
    return Answer(text, "model", "recap", label, facts, cites, reply.model, reply.seconds, stats=st, warnings=warn)
