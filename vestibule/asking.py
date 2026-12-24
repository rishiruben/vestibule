"""Reading a question about the home: what's asked, about whom or what, doing what, where and when.

`read` has to understand every word. If something is left over ("did the plumber fix the sink?"), or two
things are asked at once, it gives up and the local model gets the question instead: better no exact
answer than an exact answer to a different question. answers.py works out what `read` understood.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from typing import Dict, List, Optional, Sequence, Tuple

from . import when as time_words
from .story import outdoors
from .when import MEALS, When

VOCAB_DAYS = 60
UNKNOWN_WHO = "The cameras don’t know who’s who."


class Unshared(Exception):
    """The question needs a kind of fact this agent doesn't have, or a room it can't see."""

    def __init__(self, kind: str = "", room: str = ""):
        super().__init__(kind or room)
        self.kind, self.room = kind, room


# ---------------------------------------------------------------------------- vocabulary

@dataclass(frozen=True)
class Doing:
    """Something people or pets do: how it's asked about, and how the home's model writes it down."""
    key: str
    asks: str
    seen: str
    past: str
    ing: str
    pets: bool = False       # something a pet can be seen doing


DOINGS = (
    Doing("sleep", r"sle(?:ep|eps|eping|pt)|asleep|nap(?:s|ped|ping)?|doz(?:e|es|ed|ing)", r"sleep|asleep|\bnap|doz|curled", "slept", "sleeping", True),
    Doing("rest", r"rest(?:s|ed|ing)?|lie|lies|lying(?: down)?|lay|laid", r"rest|lying|sleep|asleep|curled|\bnap", "lay down", "lying down", True),
    Doing("eat", r"eat(?:s|en|ing)?|ate|fed|feed(?:s|ing)?|meals?|breakfasts?|lunch(?:es)?|dinners?|supper|snack(?:s|ed|ing)?",
          r"\beat|feeding|snack|having (?:a )?(?:meal|breakfast|lunch|dinner)", "ate", "eating", True),
    Doing("drink", r"drink(?:s|ing)?|drank|drunk", r"drink", "drank", "drinking", True),
    Doing("cook", r"cook(?:s|ed|ing)?|bak(?:e|es|ed|ing)", r"cook|\bbak|chopping|stirring|(?:prepar|mak)ing (?:food|a meal|breakfast|lunch|dinner)", "cooked", "cooking"),
    Doing("clean", r"clean(?:s|ed|ing)?|vacuum(?:s|ed|ing)?|hoover(?:ed|ing)?|mop(?:s|ped|ping)?|sweep(?:s|ing)?|swept|tid(?:y|ied|ying)(?: up)?"
          r"|(?:do|did|doing|done|wash(?:ed|ing)?) the dishes|wash(?:ed|ing)? up|laundry", r"clean|vacuum|\bmop|sweep|tidy|washing|dishes|laundry|wiping", "cleaned", "cleaning"),
    Doing("tv", r"(?:watch(?:es|ed|ing)?|see|saw) (?:the |some |a )?(?:tv|television|telly|movies?|films?|shows?)|tv|television|telly", r"\btv\b|television|movie|\bfilm|watching (?:a )?show",
          "watched TV", "watching TV"),
    Doing("read", r"read(?:s|ing)?", r"\bread", "read", "reading"),
    Doing("exercise", r"exercis(?:e|es|ed|ing)|work(?:ed|ing|s)? out|workouts?|yoga|stretch(?:es|ed|ing)?", r"exercis|work(?:ing)? ?out|yoga|stretch|squat|push.?up|lunge|lifting",
          "exercised", "exercising"),
    Doing("work", r"work(?:s|ed|ing)?|typ(?:e|ed|ing)", r"\bwork(?!ing out)|typing|computer|laptop|at (?:a |the )?desk", "worked", "working"),
    Doing("play", r"play(?:s|ed|ing)?", r"play", "played", "playing", True),
    Doing("talk", r"talk(?:s|ed|ing)?|chat(?:s|ted|ting)?", r"talk|chat|convers", "talked", "talking"),
    Doing("walk", r"walk(?:s|ed|ing)?(?: around)", r"walk", "walked around", "walking around", True),
    Doing("wait", r"wait(?:s|ed|ing)?", r"wait", "waited", "waiting", True),
)
PETS = {"dog": r"dogs?|pup(?:s|py|pies)?|doggy|doggie", "cat": r"cats?|kitt(?:y|en|ens)", "bird": r"birds?|parrot", "rabbit": r"rabbits?|bunny", "pet": r"pets?|animals?"}
PEOPLE = (r"(?:any ?one|any ?body|some ?one|some ?body|every ?one|every ?body|no ?one|nobody|people|persons?|visitors?|guests?|folks|who|we|us|i|me|he|she|him|they|them"
          r"|(?:the|my|our) family|humans?)(?:'s|'re|'ve|'d|'m|'ll)?")
RELATIVES = (r"(?:my |our |the )?(?:wife|husband|partner|spouse|girlfriend|boyfriend|son|daughter|mom|mum|mother|dad|father|brother|sister|roommate|flatmate|nanny|babysitter|cleaner"
             r"|parents|grandma|grandpa)(?:'s)?")
MENTIONS = {"baby": r"bab(?:y|ies)", "child": r"child(?:ren)?|kids?|toddlers?"}
THINGS = {"package": r"packages?|parcels?|deliver(?:y|ies)|box(?:es)?", "letter": r"letters?|mail|post", "phone": r"phones?|cell ?phones?|mobile", "keys": r"keys?|car keys|house keys",
          "glasses": r"(?:sun)?glasses|specs", "remote": r"remotes?|remote controls?", "wallet": r"wallets?|purses?", "backpack": r"backpacks?|rucksacks?|bags?"}
SOUNDS = {"doorbell": (r"door ?bell|bell|r[aiu]ng", "The doorbell rang"), "baby_crying": (r"cry(?:ing)?|cries|cried", "A baby was crying"),
          "dog_bark": (r"bark(?:s|ed|ing)?", "A dog barked"), "smoke_alarm": (r"(?:smoke |fire )?alarm(?: go off| went off)?", "The smoke alarm went off"),
          "glass_breaking": (r"glass (?:break(?:ing)?|broke)", "Glass broke")}
ROOMS = ("garage", "bathroom", "bedroom", "nursery", "office", "kitchen", "living room", "dining room", "hallway", "porch", "garden", "driveway", "basement", "attic", "laundry room",
         "playroom", "patio", "balcony", "guest room", "gym", "stairs")
SAME_ROOM = (("living room", "lounge", "family room", "sitting room", "den"), ("office", "study", "home office"), ("porch", "front porch", "doorstep", "front step", "front door"),
             ("nursery", "baby's room"), ("hallway", "hall", "corridor"), ("garden", "backyard", "back yard", "yard", "back garden"))
# Rooms this home may not have, by their last word: "the wine cellar", "the guest bathroom".
_NOT_A_NAME = r"(?!(?:the|a|an|this|that|which|what|my|our|your|his|her|their|any|every|each|another|same|other|one|in|on|at|to|from|of|near|by|inside|into|empty) )"
OTHER_ROOM = (rf"{_NOT_A_NAME}(?:[a-z']+ )?(?:bedroom|bathroom|kitchen|office|cellar|loft|shed|barn|pantry|closet|studio|library|terrace|deck|pool|roof|workshop|conservatory|sunroom|mudroom"
              rf"|foyer|lobby|landing|greenhouse)|{_NOT_A_NAME}[a-z']+ room")

# Words that say nothing of their own here. Anything else has to be understood.
FILLER = set("""a an the my our your their his her its this that these those there here it is are was were be been being am do does did done doing has have had having can could
in on at to of for from with by into onto near around inside outside through up down out off over and or but if so as then just really actually please thanks thank you hey hi hello ok okay
tell me know show give find let see check how what when where which who long much many often time times ago since last first latest recent recently most total amount number any some all every each
ever yet still already again else happen happens happened happening going gone go goes went come comes came get gets got take takes took leave leaves left arrive arrived arrives arriving return
returned enter entered pick picked removed remove disappear disappears disappeared appear appears appeared leaving visit visits visited stay stayed stays spend spends spent sit sat stand stood use used using home house apartment flat place room rooms camera cameras view seen saw looks look
like about approximately roughly exactly usually normally typically generally average usual normal typical routine routines habit habits schedule day days hour hours minute minutes week not no yes
once twice somewhere anywhere something anything everything nothing thing things move moved moves moving put away lose lost forget forgot themselves also too latest start started starts begin began turn turned turns
show showed shown miss missed new news summary recap one's it's that's there's what's where's when's how's didn't doesn't don't isn't wasn't aren't weren't hasn't haven't hadn't""".split())

YES_NO = r"^(?:so |hey |ok |please )*(?:did|didn't|was|wasn't|were|weren't|has|hasn't|have|haven't|had|is|isn't|are|does|do|any|anyone|anybody|nobody|no one)\b"
NOT_ABOUT_THE_RECORD = r"\b(?:will|won't|would|should|shall|tomorrow|going to|why|might|may)\b"
SWITCHED = r"\b(?:tv|television|telly|oven|stove|lights?|lamps?|fan|heating|radio|music)\b[^?]*\b(?:on|off|running)\b"


@dataclass
class Question:
    text: str
    ask: str                               # which do_* in answers.py works it out
    about: str = "anything"                # people activity pet pet_doing thing food sound sensor plant mention anything
    subject: str = ""                      # the pet's kind, or the thing's name
    doing: Optional[Doing] = None
    rooms: Optional[List[str]] = None      # None: the whole home
    when: Optional[When] = None
    hours: Optional[Tuple[float, float]] = None       # "breakfast", "lunch": only at this time of day
    note: str = ""
    gone: bool = False                     # about it leaving, not appearing
    state: str = ""                        # a sensor or a plant: only changes to this ("open", "water")
    pet: str = ""                          # "how long was the dog alone": the pet that was
    yes: bool = False                      # a yes-or-no question. Not "has nobody fed the dog?": there, either word would mislead
    outside: bool = False                  # "did the dog go out?": the rooms are the ones outdoors
    spot: str = ""                         # "on the counter": understood, but answers and alerts go by the room

    @property
    def who(self) -> bool:
        return re.search(r"\bwho\b", self.text.lower()) is not None


def quiet(view):
    """The same view, for looking things up without noting what a house rule held back."""
    return view.quiet() if hasattr(view, "quiet") else view


def vocabulary(view, now: datetime) -> Dict[str, List[str]]:
    """The home's own words: what its model has called things, foods and activities lately. The longest first."""
    v, out = quiet(view), {k: set() for k in ("doing", "pet_doing", "thing", "place", "food", "sensor", "plant")}
    groups = {"activity_started": "doing", "object_appeared": "thing", "object_moved": "thing", "food_appeared": "food", "sensor_changed": "sensor",
              "plant_needs_water": "plant", "plant_watered": "plant", "plant_unwell": "plant", "pet_appeared": "pet_doing", "pet_activity": "pet_doing"}
    for e in v.events(now - timedelta(days=VOCAB_DAYS), now, kinds=list(groups), limit=20_000, newest_first=True):
        g = groups[e["kind"]]
        out[g].add((e["after"] or e["detail"] or "") if g == "pet_doing" else e["subject"])
        if g == "thing":
            out["place"] |= {e["after"] or "", e["detail"] or "", e["before"] or ""}
    for s in v.now(None, now):
        out["thing"] |= {o for o, _ in s["objects"]}
        out["place"] |= {p for _, p in s["objects"]}
    return {k: sorted((n for n in x if n), key=lambda n: (-len(n), n)) for k, x in out.items()}


def _room(name: str, known, cams) -> Optional[str]:
    """The room a word means: one this home has, the same room by another name, or the one a camera is named after."""
    if name in known:
        return name
    by_camera = next((c.room.lower() for c in cams if c.name.lower() == name), None)
    return by_camera or next((r for g in SAME_ROOM if name in g for r in g if r in known), None)


class _Words:
    """The question's words, crossed off as they're understood."""

    def __init__(self, text: str):
        self.rest = f" {text} "

    def take(self, pattern: str) -> Optional[str]:
        m = re.search(rf"(?<![\w'])(?:{pattern})(?!\w)", self.rest)
        if m is None:
            return None
        self.rest = f"{self.rest[:m.start()]} {self.rest[m.end():]}"
        return m.group(0)

    def left(self) -> List[str]:
        return [w for w in re.findall(r"[a-z][a-z']*|\d+", self.rest) if w not in FILLER]


# ---------------------------------------------------------------------------- reading

def follows(question: str) -> Optional[str]:
    """What's new in a question that leans on the one before it ("and yesterday?" gives "yesterday?"), or None."""
    m = re.match(r"^(?:and |or |so )?(?:what about|how about|and|or)\b\s*(.*)$", question.lower().strip())
    return m.group(1) if m else None


def read(question: str, view, now: datetime, tz: tzinfo, names: Optional[Dict[str, str]] = None, after: Sequence[str] = (),
         missed: Optional[List[str]] = None) -> Optional[Question]:
    """What a question asks, or None when it isn't fully understood. `names` are the pets' own names
    ({"dog": "Biscuit"}), `after` are the questions it leans on, for "and yesterday?". The words that weren't
    understood are added to `missed`."""
    q = re.sub(r"\s+", " ", re.sub(r"[\u2018\u2019]", "'", question.lower())).strip()
    if after and follows(question) is not None:
        return _follow_up(follows(question) or "", after, view, now, tz, names)
    if re.search(NOT_ABOUT_THE_RECORD, q):
        return None
    w = time_words.parse(q, now, tz)
    words, names, vocab = _Words(w.rest if w else re.sub(r"[?!.,;]", " ", q)), names or {}, vocabulary(view, now)
    take, out = words.take, Question(question, "", when=w)
    out.yes = re.match(YES_NO, q) is not None and re.search(r"\b(?:nobody|no ?one|never|not|no)\b|n't\b", q) is None

    # --- the shape of it
    away = take(r"(?:while|when|since|as) (?:(?:i|we|everyone|everybody|they|the (?:house|home|family))(?:'re|'m|'ve)? ?(?:was|were|is|are|have been|has been)? ?(?:all )?"
                r"(?:out|away|gone|not home|empty|left|at work|not in|not here|not there)|(?:nobody|no one)(?:'s)? ?(?:was|is)? ?(?:home|at home|in|here|there|around))")
    alone = take(r"(?:home |left |all )?(?:alone|by (?:him|her|it)self|unattended|on (?:his|her|its) own)") or take(r"empty|unoccupied|unused") \
        or take(r"(?:was|were|been|are|is) (?:(?:i|we|everyone|everybody|they) )?(?:all )?(?:out|away|gone)(?! to)") \
        or take(r"(?:nobody|no ?one)(?:'s| was| is| has| been| has been)? (?:at home|home|around|here)")
    if alone and re.search(r"\b(?:out|away|gone)$", alone) and not re.search(r"\b(?:i|we|everyone|everybody|they|family|people|nobody|no one|someone|somebody|anyone|anybody)\b", q):
        words.rest += f" {alone} "                        # "the keys are gone", "is the dog out": about them, not about us
        alone = None
    unusual = take(r"unusual|odd|strange|weird|out of the ordinary|different|abnormal")
    compare = take(r"(?:more|less|longer|shorter|earlier|later|better|worse)(?: often)?(?: \w+)?(?: \w+)? than (?:usual|normal|always|other days|most days)")
    ended = take(r"wak(?:e|es|ing)(?: up)?|woke(?:n)?(?: up)?|g[eo]t up") and "sleep" or take(r"finish(?:ed|es)?|stop(?:ped|s)?|ended|ends?|done with|(?:until|till) (?:when|what time)")

    # --- where
    cams = view.cameras()
    known = {c.room.lower() for c in cams if c.room != "unknown"}
    sensor = next((s for s in vocab["sensor"] if take(re.escape(s.lower()))), "")
    if sensor:
        state = take(r"open(?:ed|s|ing)?|shut|clos(?:e|es|ed|ing)|unlock(?:ed|s)?|lock(?:ed|s)?|on|off")
        out.state = next((stem for stem in ("unlock", "lock", "open", "clos", "shut", "on", "off") if state and state.startswith(stem)), "")
    elif re.search(SWITCHED, q):
        return None                                       # "is the TV on" isn't "is anyone watching TV"
    words.rest = re.sub(r"\b(to|at|by|near) the door\b", r"\1 the front door", words.rest)
    rooms: List[str] = []
    for name in sorted({*known, *(c.name.lower() for c in cams), *(r for g in SAME_ROOM for r in g), *ROOMS}, key=len, reverse=True):
        if take(re.escape(name)):
            room = _room(name, known, cams)
            if room is None:
                raise Unshared(room=name)
            rooms.append(room)
    other = None if rooms else take(OTHER_ROOM)
    if other:
        raise Unshared(room=other)
    out.rooms = sorted(set(rooms)) or None

    # --- who, what
    pet = next((k for k, name in names.items() if name and take(re.escape(name.lower()) + r"(?:'s)?")), None) or next((k for k, p in PETS.items() if take(rf"(?:{p})(?:'s)?")), "")
    if pet and any(take(p) for p in PETS.values()):
        return None                                       # two of them at once
    sound = next((k for k, (p, _) in SOUNDS.items() if take(p)), "")
    if sound:
        take(r"r[aiu]ng(?:s|ing)?|(?:go|goes|going|went) off|sound(?:ed|s)?")
    if sound == "baby_crying":
        take(MENTIONS["baby"])
    if sound == "dog_bark":
        pet = ""
    meal = re.search(r"\b(breakfast|lunch|dinner|supper)\b", words.rest)
    doing = next((d for d in DOINGS if take(d.asks)), None)
    while doing and take(doing.asks):                     # "eat dinner"
        pass
    if ended == "sleep":
        doing = doing or DOINGS[0]
    plant = next((p for p in vocab["plant"] if take(re.escape(p.lower()))), "")
    plants = plant or take(r"plants?")
    if plants:
        out.state = "water" if take(r"water(?:ed|ing|s)?") else ""
    elif doing and doing.key == "drink":
        take("water")
    thing = "" if sound else next((t for t in vocab["thing"] if take(re.escape(t) + ("" if t.endswith("s") else "s?"))), "")
    if not thing and not sound:
        for key, p in THINGS.items():
            if take(p):
                thing = next((t for t in vocab["thing"] if t == key or key in t.split() or re.fullmatch(p, t)), key)
                break
    food = "" if thing or sound else next((f for f in vocab["food"] if take(re.escape(f) + "s?")), "") or (take("food") and "food") or ""
    if thing or food:                                     # "on the counter": the answer says where it is
        out.spot = next(filter(None, [take(re.escape(place)) for place in (*vocab["place"], "table", "counter")]), "") or ""
    if doing is None and not (thing or food or sound or plants or sensor):
        for a in vocab["pet_doing" if pet else "doing"]:       # a word only this home's model uses: "knitting"
            stem = next((x[:max(4, len(x) - 3)] for x in re.findall(r"[a-z]{4,}", a) if x not in FILLER), "")
            if stem and take(re.escape(stem) + r"\w{0,5}"):
                doing = Doing(a, a, re.escape(stem), "", a, bool(pet))
                break
    mention = next((k for k, p in MENTIONS.items() if take(p)), "")
    relative, people = take(RELATIVES), []
    while (p := take(PEOPLE)):
        people.append(p.split("'")[0])
    named = [n for n in re.findall(r"(?<=[a-z,'] )([A-Z][a-z]{2,})\b", question) if n.lower() not in FILLER and take(re.escape(n.lower()) + r"(?:'s)?")]

    left = words.left()
    if left and len(left) <= 3 and " ".join(left) in q and re.match(r"(?:so |hey |ok |okay |please )*where\b", q) and not (sensor or plants or sound or pet or mention or thing or food or doing or relative or named) and set(people) <= {"i", "me", "we", "us"}:
        thing, left, people = " ".join(left), [], []      # "where is my umbrella?": nothing here was ever called that, and that's an answer
    if left:
        if missed is not None:
            missed += [w for w in left if w not in missed]
        return None
    whats = [k for k, v in (("sensor", sensor), ("plant", plants), ("sound", sound), ("pet", pet), ("mention", mention), ("thing", thing), ("food", food)) if v]
    if len(whats) > 1:
        return None                                       # "did the dog take the keys?": a relation, not a lookup
    what = whats[0] if whats else ""
    if doing and (what in ("sensor", "plant", "sound", "mention", "thing") or (what == "food" and doing.key not in ("eat", "drink", "cook")) or (what == "pet" and not doing.pets)):
        return None
    if not out.rooms and not away and not alone and (what == "pet" and re.search(r"\b(?:out|outside)\b", q) or not what and re.search(r"\boutside\b", q)):
        out.rooms, out.outside = sorted(r for r in known if outdoors(r)) or None, True
        if out.rooms is None:
            return None                                   # no camera looks outside, so there's no telling

    out.doing, out.hours = doing, MEALS[meal.group(1)] if meal else None
    out.about = {"pet": "pet_doing" if doing else "pet"}.get(what, what) or ("activity" if doing else "people" if people or relative or named or alone or away or ended else "anything")
    out.subject = {"sensor": sensor, "plant": plant, "sound": sound, "pet": pet, "mention": mention, "thing": thing, "food": "" if food == "food" else food}.get(what, "")
    if re.search(r"\bmiss(?:ed)?\b", q) and out.about == "people":       # "what did I miss?"
        out.about, people = "anything", []
    out.gone = out.about == "thing" and re.search(r"\b(?:gone|disappear\w*|taken|took|take|picked|removed)\b", q) is not None
    out.ask = _what_is_asked(q, out, bool(away), bool(alone), compare or "", bool(unusual), bool(ended), pet)
    if not out.ask:
        return None
    me = {"i", "me", "he", "she", "him"} & set(people)
    if out.about in ("people", "activity", "thing", "food") and (relative or named or (me and out.about in ("people", "activity")) or ("who" in people and out.ask not in ("now", "at", "where"))):
        out.note = UNKNOWN_WHO
    return out


def _what_is_asked(q: str, x: Question, away: bool, alone: bool, compare: str, unusual: bool, ended: bool, pet: str) -> str:
    has = lambda p: re.search(rf"\b(?:{p})\b", q) is not None  # noqa: E731
    w, home = x.when, x.about == "people" and x.rooms is None
    present = has("is|are|who's|what's|where's|isn't|aren't|there's") and not has("was|were|did|been|has|have|had|do|does|happened")
    now = w is not None and w.now
    if x.about == "anything" and not x.rooms and not away and not unusual and not (w is not None and not now) \
            and not has("happen(?:s|ed|ing)?|going on|anything|something|everything|new|news|summary|recap|miss(?:ed)?|day|home|house|rooms?"):
        return ""                                         # "what time is it?"
    if unusual:
        return "unusual" if x.about in ("anything", "pet", "people") else ""
    if compare:
        return "compare" if x.about in ("activity", "pet", "pet_doing", "people", "thing", "food") else ""
    if away:
        return "away"
    if alone:
        x.about, x.subject, x.pet = "people", "", pet
        return "at" if w is not None and w.point is not None and not now else "now" if present and (w is None or now) else "empty"
    if has("usually|normally|typically|generally|on average|most days|usual|normal|typical|routines?|habits?|schedule") or (
            has("what time|when|how long|how often|how many times") and has("do|does") and not has("did|was|were") and w is None):
        return "usual" if x.about != "anything" else ""
    if x.about in ("people", "pet") and has("leave|left|leaves") and x.rooms or ended:
        return "ended" if x.about != "pet" or x.rooms else ""
    if x.about == "pet" and has("leave|left|leaves"):
        return ""                                         # leaving home and leaving the camera's view look the same
    if has("how long|how much time|how many (?:hours|minutes)") and not has("ago|since"):
        return "where" if x.about == "thing" else "how_long" if x.about in ("people", "activity", "pet", "pet_doing") else ""
    if has("how long ago|how long since|how long (?:has it been|is it|was it) since|how recently|how many (?:days|hours) (?:ago|since)"):
        return "last"
    if has("how often|how many times|how frequently|number of times"):
        return "how_often"
    if has("how many") or (has("how much") and x.about in ("thing", "food")):
        return "now" if x.about == "people" and present and (w is None or now) else "how_many"
    if home and has("leave|left|(?:go|goes|going|gone|went|head|headed) out"):
        return "left_home"
    if home and has("when|what time|did|has|have") and has("(?:come|came|coming|get|got|getting|arrive|arrived|went|go|been) (?:back|home|in)|back|return|returned|arrive|arrived"):
        return "at" if w is not None and w.point is not None and not now else "came_home"
    if x.about == "activity" and x.doing.key in ("eat", "cook", "drink") and has("what|which|what's") and not has("what time|when"):
        return "foods"
    if has("where|where's") or (x.about == "thing" and (has("leave|left|lose|lost|forget|forgot") or (has("last") and has("seen|see|saw|had")))):
        there = w is not None and w.point is not None and not now
        return "" if x.about not in ("thing", "pet", "people", "pet_doing") else "where" if not there else "thing_at" if x.about == "thing" else "at"
    if has("last|latest|most recent|most recently") and not (w is not None and x.about == "anything"):
        return "last" if x.about != "anything" else ""
    if has("first|earliest"):
        return "first" if x.about != "anything" else ""
    looks_now = x.about in ("people", "pet", "activity", "pet_doing", "anything")
    if now:
        return "now" if looks_now else "where" if x.about == "thing" else ""
    if w is not None and w.point is not None:
        return "at" if looks_now else "thing_at" if x.about == "thing" else "tell"
    if w is None and present and looks_now:
        return "now"
    if w is None and present and x.about == "thing":
        return "where"
    if has("when|what time"):
        return "when" if x.about != "anything" else ""
    if x.about == "people" and has("who"):
        return "how_many"
    if re.match(YES_NO, q):
        return "whether" if x.about != "anything" else "tell"
    return "tell"


def _follow_up(q: str, after: Sequence[str], view, now: datetime, tz: tzinfo, names) -> Optional[Question]:
    """"And yesterday?", "what about the cat?", "and in the office?": the question before, with one part changed."""
    a = read(after[-1], view, now, tz, names, after[:-1])
    if a is None:
        return None
    b = read(q, view, now, tz, names)
    if b is None:
        # "Yesterday?" has nothing of its own to be about, so on its own it isn't a question.
        w = time_words.parse(q, now, tz)
        if w is None or _Words(w.rest).left():
            return None
        b = Question(q, "tell", when=w)
    if b.about != "anything":
        pets = b.about == "pet" and a.doing is not None and a.doing.pets
        a.about, a.subject, a.pet, a.doing = "pet_doing" if pets else b.about, b.subject, "", b.doing or (a.doing if pets else None)
    a.rooms = b.rooms or a.rooms
    if b.when is not None and not b.when.now:
        a.when = b.when
        if a.ask in ("now", "where", "last", "at") and b.when.point is None:
            a.ask, a.yes = "how_many" if a.about == "people" else "whether", False
    a.text = f"{a.text} {q}"
    return a


__all__ = ["read", "follows", "Question", "Unshared", "Doing", "DOINGS", "SOUNDS", "MENTIONS", "UNKNOWN_WHO", "quiet", "vocabulary"]
