"""Close-ups: notice small things in a wide view, then look closer.

A whole-room frame shrunk to 768 px leaves a wallet or a mug a few pixels wide, too small for the
model to name. So Vestibule compares each frame with a reference picture of the room, at low
resolution, to find *where* something changed, and only then asks the model about that spot, cut
from the full-resolution frame:

- A **lasting change** (a patch that differs from the reference and has stopped changing) gets a
  before/after close-up: "what was put down, picked up or moved here?"
- A **dwell** (someone stood at one spot for a while, and when they left it looked the same) gets
  a close-up of the person from the middle of their stay: "are they putting something away or
  taking something out?" That is how "put something in the top drawer" is caught, even though
  the drawer looks the same once it's shut.

The answers become ordinary events (object appeared / gone / moved), so house rules, corrections
and agents' access apply to them as to anything else. Close-ups go only to the local model (the
same HOME privacy check as every frame) and are never stored.
"""
from __future__ import annotations

import io
import re
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Awaitable, Callable, Deque, Dict, List, Optional, Tuple

from PIL import Image, ImageChops, ImageFilter

from .changes import Change, canon_name
from .scene import Scene

SMALL_W = 320          # width of the low-resolution comparison picture (a wallet across a room is a few pixels at 160)
CHANGE_PX = 20         # grey-level difference (0-255) at which a pixel counts as changed
GATE_AREA = 0.1        # % of the picture that must change (in patches, not speckle) for a frame to count as new
MIN_SPOT = 3           # smallest lasting change worth a close-up, in comparison pixels
MIN_BOX = 9            # smallest spot worth a look (3 x 3 comparison pixels); a wallet is ~6 x 5
MAX_SPOT = 0.15        # a "spot" bigger than this share of the picture is a person or the lighting
DWELL = 2              # frames in a row someone must stay at a spot for it to count as a stay
MAX_LOOKS = 1          # spots looked at per frame (a few short model calls each); more wait for later frames, so describing frames never stalls
HISTORY = 12           # recent frames kept in memory, for picking the middle of a stay

Box = Tuple[int, int, int, int]
Asker = Callable[[List[bytes], str], Awaitable[Optional[dict]]]

LIST_PROMPT = (
    "A close-up of one spot in a home. List the small portable items on the surfaces. Name each one as "
    "specifically as you can, never just 'object' or 'item'. If a person is in the picture, include 'person'. "
    'Reply only with JSON: {"items": [str]}'
)
CHECK_PROMPT = 'Is there a {item} in this close-up? Reply only with JSON: {{"present": bool}}'
WHERE_PROMPT = (
    "This is a whole room with one spot marked by a red box. There is a {item} in the red box. What piece of "
    'furniture is it on or in? Reply only with JSON: {{"furniture": str}}'
)
OPEN_PROMPT = (
    "Look at the close-up of the person. Is a drawer, cabinet door or bag open right next to their hands? "
    'Reply only with JSON: {"open": "drawer" | "cabinet" | "bag" | "none", "person": bool}'
)
ACTION_PROMPT = (
    "The first picture shows a whole room with one spot marked by a red box. The second is a close-up of a person "
    "at that spot, next to an open {open}. Are they putting something in or taking something out? Name the item if "
    "you can see it, and name the furniture as it appears in the whole-room picture. Reply only with JSON: "
    '{{"action": "put in" | "took out" | "unclear", "item": str, "place": str}}'
)
_PUT = re.compile(r"\b(put|putting|plac\w*|stor\w*|away|in)\b", re.I)
_TAKE = re.compile(r"\b(took|take|taking|remov\w*)\b", re.I)
_UNSEEN = {"", "none", "unknown", "not visible", "unclear", "nothing", "n/a", "something", "item", "object"}
_ON_PERSON = {"pocket", "hand", "hands", "in hand", "in hands", "person", "lap"}
_NOT_ITEMS = {"person", "people", "man", "woman", "hand", "hands", "arm", "shadow", "light", "reflection",
              "drawer", "cabinet", "shelf", "door", "cupboard", "wall", "floor", "counter", "table"}


# ---------------------------------------------------------------- low-resolution comparison

def small(jpeg: bytes) -> Image.Image:
    """A blurred grey picture 160 px wide: enough to see where things changed, cheap to compare."""
    with Image.open(io.BytesIO(jpeg)) as im:
        h = max(1, round(SMALL_W * im.height / im.width))
        return im.convert("L").resize((SMALL_W, h), Image.BILINEAR).filter(ImageFilter.GaussianBlur(1))


def changed(a: Image.Image, b: Image.Image) -> Image.Image:
    """Mask (L, 0 or 255) of pixels that differ by more than CHANGE_PX."""
    return ImageChops.difference(a, b).point(lambda v: 255 if v > CHANGE_PX else 0)


def area(mask: Image.Image) -> float:
    """% of the picture set in a mask."""
    hist = mask.histogram()
    return 100.0 * (sum(hist) - hist[0]) / (mask.width * mask.height)


def changed_area(a: Optional[Image.Image], b: Image.Image) -> float:
    """% of the picture that changed between two small pictures (100 if there's nothing to compare).
    Isolated changed pixels (sensor noise, especially at night) are ignored: only patches at least
    3 pixels across count, which a person even far away still is."""
    if a is None or a.size != b.size:
        return 100.0
    return area(changed(a, b).filter(ImageFilter.MinFilter(3)))


def spots(mask: Image.Image, *, grow: int = 5, min_px: int = MIN_SPOT) -> List[Box]:
    """Bounding boxes of the separate changed patches in a mask, nearby patches joined."""
    m = mask.filter(ImageFilter.MaxFilter(grow)) if grow > 1 else mask
    w, h = m.size
    px = list(m.getdata())
    raw = list(mask.getdata())
    seen = bytearray(w * h)
    out: List[Box] = []
    for start in range(w * h):
        if not px[start] or seen[start]:
            continue
        stack, seen[start] = [start], 1
        x0 = y0 = 10 ** 9
        x1 = y1 = -1
        n = 0
        while stack:
            i = stack.pop()
            x, y = i % w, i // w
            if raw[i]:
                n += 1
                x0, y0, x1, y1 = min(x0, x), min(y0, y), max(x1, x), max(y1, y)
            for j in (i - 1 if x else -1, i + 1 if x < w - 1 else -1, i - w, i + w):
                if 0 <= j < w * h and px[j] and not seen[j]:
                    seen[j] = 1
                    stack.append(j)
        if n >= min_px:
            out.append((x0, y0, x1 + 1, y1 + 1))
    return out


def _frac(mask: Image.Image, box: Box) -> float:
    return area(mask.crop(box)) / 100.0


# ---------------------------------------------------------------- close-up crops

def crop(jpeg: bytes, box: Box, small_size: Tuple[int, int], *, pad: float = 0.6,
         min_side: float = 0.12, out_min: int = 384, out_max: int = 768) -> bytes:
    """Cut a spot (in small-picture coordinates) out of the full-resolution frame, with context around
    it, and size it for the model."""
    with Image.open(io.BytesIO(jpeg)) as im:
        im = im.convert("RGB")
        sx, sy = im.width / small_size[0], im.height / small_size[1]
        x0, y0, x1, y1 = box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        side = min_side * im.width
        bw = max((x1 - x0) * (1 + 2 * pad), side)
        bh = max((y1 - y0) * (1 + 2 * pad), side * 0.75)
        l, t = max(0, int(cx - bw / 2)), max(0, int(cy - bh / 2))
        r, b = min(im.width, int(cx + bw / 2)), min(im.height, int(cy + bh / 2))
        c = im.crop((l, t, r, b))
        scale = max(1.0, out_min / min(c.size))
        scale = min(scale, out_max / max(c.size))
        if abs(scale - 1.0) > 0.01:
            c = c.resize((max(1, round(c.width * scale)), max(1, round(c.height * scale))), Image.LANCZOS)
        out = io.BytesIO()
        c.save(out, format="JPEG", quality=90)
        return out.getvalue()


def context(jpeg: bytes, box: Box, small_size: Tuple[int, int], *, out_max: int = 768) -> bytes:
    """The whole frame, small, with the spot marked by a red box: so the model can say *which* furniture."""
    from PIL import ImageDraw
    with Image.open(io.BytesIO(jpeg)) as im:
        im = im.convert("RGB")
        im.thumbnail((out_max, out_max))
        sx, sy = im.width / small_size[0], im.height / small_size[1]
        r = (box[0] * sx - 6, box[1] * sy - 6, box[2] * sx + 6, box[3] * sy + 6)
        ImageDraw.Draw(im).rectangle(r, outline=(255, 0, 0), width=max(2, im.width // 200))
        out = io.BytesIO()
        im.save(out, format="JPEG", quality=88)
        return out.getvalue()


def _patch(dst_jpeg: bytes, src_jpeg: bytes, box: Box, small_size: Tuple[int, int]) -> bytes:
    """The reference picture with one spot replaced by the current frame's (the change was accounted for)."""
    with Image.open(io.BytesIO(dst_jpeg)) as d, Image.open(io.BytesIO(src_jpeg)) as s:
        d, s = d.convert("RGB"), s.convert("RGB")
        if d.size != s.size:
            return src_jpeg
        sx, sy = d.width / small_size[0], d.height / small_size[1]
        g = 2  # a little margin: the blur spreads a change by a pixel or two
        b = (max(0, int((box[0] - g) * sx)), max(0, int((box[1] - g) * sy)),
             min(d.width, int((box[2] + g) * sx)), min(d.height, int((box[3] + g) * sy)))
        d.paste(s.crop(b), b[:2])
        out = io.BytesIO()
        d.save(out, format="JPEG", quality=92)
        return out.getvalue()


# ---------------------------------------------------------------- reading the answers

def _item(v) -> str:
    name = canon_name(str(v or ""))
    return "" if name in _UNSEEN or name in _NOT_ITEMS else name


def _where(v) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:80]


_ADJ = {"white", "black", "small", "large", "big", "little", "blue", "red", "green", "brown", "gray", "grey",
        "silver", "gold", "wooden", "wood", "metal", "plastic", "glass", "round", "square", "rectangular", "dark",
        "light", "folded", "stacked", "open", "closed", "empty", "full", "pink", "yellow", "orange", "purple", "beige"}


def _head(name: str) -> str:
    """'white ceramic bowl' -> 'bowl': the noun that has to match between two looks."""
    words = [w for w in canon_name(name).split() if w not in _ADJ]
    return words[-1] if words else canon_name(name)


def item_list(ans: Optional[dict]) -> Optional[List[str]]:
    """The items named in a list answer (None if the answer was unusable)."""
    if not isinstance(ans, dict) or not isinstance(ans.get("items"), list):
        return None
    out = []
    for v in ans["items"]:
        name = canon_name(str(v.get("item") if isinstance(v, dict) else v)) if v else ""
        if name and (name not in _UNSEEN or name in ("person", "people")):
            out.append(name)
    return out


def _present(ans: Optional[dict]) -> Optional[bool]:
    v = ans.get("present") if isinstance(ans, dict) else None
    if isinstance(v, str):
        v = {"true": True, "yes": True, "false": False, "no": False}.get(v.strip().lower())
    return v if isinstance(v, bool) else None


def list_diff(before: List[str], after: List[str]) -> Tuple[bool, List[str], List[str]]:
    """(someone is in view, items added, items removed), matching items by their main noun."""
    person = any(_head(x) in ("person", "people", "man", "woman") for x in after)
    hb = {_head(x): x for x in before if _item(x)}
    ha = {_head(x): x for x in after if _item(x)}
    return person, [ha[k] for k in ha if k not in hb], [hb[k] for k in hb if k not in ha]


def action_change(ans: Optional[dict]) -> Optional[Change]:
    """A put-away / took-out answer as a change, or None if they weren't doing either."""
    if not isinstance(ans, dict):
        return None
    action, place = str(ans.get("action") or ""), _where(ans.get("place"))
    if not place or canon_name(place) in _UNSEEN or canon_name(place) in _ON_PERSON:
        return None
    name = _item(ans.get("item")) or "something"
    if _TAKE.search(action) or "out" in action.lower():
        return Change("object_gone", name, before=place)
    if _PUT.search(action):
        return Change("object_appeared", name, f"{place} (put away)", after=place)
    return None


# ---------------------------------------------------------------- per camera

SURE = 0.8             # a name is recorded when the model is at least this sure of it, on two crops...
MARGIN = 0.15          # ...clearly ahead of the next guess, and the item wasn't there before
ASK_MIN = 0.45         # below SURE but at least this: ask the resident instead of guessing
GONE_BEFORE, GONE_AFTER = 0.75, 0.35   # an item is gone if it was surely there before and isn't now
DRAWER_SURE = 0.8      # stops at drawers: how sure the capable model must be that one was opened
NAME_PROMPT = (
    "A close-up of one small object on a surface in a home. What could it be? List up to 4 possibilities, most "
    'likely first. Reply only with JSON: {"items": [str]}'
)
PRESENT_Q = "Is there a {item} in this close-up?"
DRAWER_Q = "Is the person opening a drawer?"
Prober = Callable[[List[bytes], str], Awaitable[Optional[float]]]
TRACE: Optional[list] = None   # set to a list to record what each look decided (debugging)


@dataclass
class _Frame:
    ts: datetime
    jpeg: bytes
    small: Image.Image


@dataclass
class _Cam:
    ref_jpeg: Optional[bytes] = None
    ref_small: Optional[Image.Image] = None
    history: Deque[_Frame] = field(default_factory=lambda: deque(maxlen=HISTORY))
    stay: List[int] = field(default_factory=list)         # frames in a row each pixel has differed from the reference
    stays: List[Tuple[Box, _Frame]] = field(default_factory=list)   # ended stays waiting for a close-up
    waiting: List[Tuple[Box, Image.Image]] = field(default_factory=list)   # spots that showed a person: skip until they change
    looks: int = 0                                         # close-ups asked, for the stats


class Closeups:
    """Finds spots worth a closer look and asks the model about them. One per pipeline.

    `see()` runs on every frame a camera sends (cheap, low resolution): it keeps recent frames and
    notices where someone stayed. `observe()` runs on frames the model described: it compares spots
    that changed with how they looked before, and asks about stops at drawers.

    Every name is checked with a yes/no confidence score (`prob`) before it's recorded. A spot where
    something is clearly there but no name is sure becomes a question for the resident (`questions`),
    not a guess.
    """

    def __init__(self, ask: Asker, *, prob: Optional[Prober] = None, strong: Optional[Asker] = None,
                 strong_prob: Optional[Prober] = None, max_looks: int = MAX_LOOKS):
        """`ask`/`prob` use the home's usual model. `strong`/`strong_prob`, a more capable model, also check
        the spots where someone stopped: small models can't tell when a drawer is opened."""
        self.ask, self.prob = ask, prob
        self.strong, self.strong_prob = strong, strong_prob
        self.max_looks = max_looks
        self.cams: Dict[str, _Cam] = {}
        self.questions: list = []        # Question objects for the resident; the pipeline takes them

    def reset(self, camera_id: str) -> None:
        self.cams.pop(camera_id, None)

    def see(self, camera_id: str, jpeg: bytes, ts: datetime, cur: Optional[Image.Image] = None) -> None:
        """Every frame: remember it, and note where someone stayed and then moved on."""
        try:
            cur = cur if cur is not None else small(jpeg)
        except Exception:  # noqa: BLE001
            return
        c = self.cams.setdefault(camera_id, _Cam())
        if c.history and c.history[-1].jpeg is jpeg:
            return
        c.history.append(_Frame(ts, jpeg, cur))
        if c.ref_small is None or c.ref_small.size != cur.size:
            # Start from the first view, even with someone in it; the next empty, settled view replaces it.
            self._set_ref(c, jpeg, cur)
            return
        dpx = list(changed(c.ref_small, cur).getdata())
        if len(c.stay) != len(dpx):
            c.stay = [0] * len(dpx)
        ended = bytearray(len(dpx))
        for i, v in enumerate(dpx):
            if v:
                c.stay[i] += 1
            else:
                if c.stay[i] >= DWELL:
                    ended[i] = 255
                c.stay[i] = 0
        if any(ended):
            for box in spots(Image.frombytes("L", cur.size, bytes(ended)), grow=7, min_px=6):
                frame = self._middle_of_stay(c, box)
                if frame is not None:
                    c.stays.append((box, frame))
            del c.stays[:-4]   # only the latest few; a busy room doesn't queue up close-ups

    async def observe(self, camera_id: str, jpeg: bytes, scene: Scene, ts: datetime) -> List[Change]:
        """A frame the model described: look at changed spots and at stops at drawers."""
        self.see(camera_id, jpeg, ts)
        c = self.cams.get(camera_id)
        if c is None or c.ref_small is None or not c.history:
            return []
        cur = c.history[-1].small
        out: List[Change] = []
        looks = 0

        # 1. Someone stopped at a spot and moved on: did they open a drawer there? (capable model only)
        while c.stays and looks < self.max_looks and self.strong_prob is not None:
            box, frame = c.stays.pop(0)
            looks += 1
            c.looks += 1
            close = crop(frame.jpeg, box, cur.size, pad=0.35, min_side=0.18)
            p = await self.strong_prob([close], DRAWER_Q)
            if p is None or p < DRAWER_SURE:
                continue
            ans = await (self.strong or self.ask)([context(frame.jpeg, box, cur.size), close], ACTION_PROMPT.format(open="drawer"))
            ch = action_change(ans)
            if ch is None:
                continue
            if ch.subject == "something":       # it saw the drawer but not what went in: ask
                from .questions import Question
                kind = "taken_out" if ch.kind == "object_gone" else "put_away"
                self.questions.append(Question(camera_id, frame.ts, kind, [], place=ch.after or ch.before or "a drawer",
                                               image=close))
            else:
                out.append(ch)
        if self.strong_prob is None:
            c.stays.clear()

        if c.ref_small.size != cur.size or (scene.people.count > 0 and len(c.history) < 3):
            return _moves(out)
        total = cur.width * cur.height
        diff = changed(c.ref_small, cur)
        if scene.people.count == 0:
            # 2a. The room is empty: every spot that differs from before.
            cand = diff
        else:
            # 2b. Someone is here: only lasting changes well away from where they're moving (a bottle put
            # down while they carry on elsewhere). Spots that showed a person wait until they change.
            prev, prev2 = c.history[-2].small, c.history[-3].small
            still = ImageChops.multiply(changed(prev, cur).point(lambda v: 0 if v else 255),
                                        changed(prev2, prev).point(lambda v: 0 if v else 255))
            moving = ImageChops.lighter(changed(prev2, cur), changed(prev, cur)).filter(ImageFilter.MaxFilter(9))
            cand = ImageChops.multiply(ImageChops.multiply(diff, still), moving.point(lambda v: 0 if v else 255))
        # A spot set aside because someone was in its close-up gets looked at again once the room is empty.
        # Spots touching the edge of the picture are things right by the camera (a shelf catching the light),
        # not items left in the room.
        W_, H_ = cur.size
        boxes = [bx for bx in spots(cand) if MIN_BOX <= (bx[2] - bx[0]) * (bx[3] - bx[1]) <= MAX_SPOT * total
                 and bx[0] > 1 and bx[1] > 1 and bx[2] < W_ - 1 and bx[3] < H_ - 1
                 and (scene.people.count == 0 or not self._waiting(c, bx, cur))]
        if TRACE is not None:
            TRACE.append({"ts": ts.isoformat(), "people": scene.people.count, "all": len(spots(cand)), "boxes": boxes,
                          "diff_area": round(area(diff), 2)})
        _trace(f"observe {camera_id} {ts:%H:%M:%S} people={scene.people.count} diff={area(diff):.2f}% spots={len(boxes)} {boxes[:4]}")
        # Sharpest change first: an item put down is a small, high-contrast change; light shifting is big and soft.
        def strength(bx):
            d = list(ImageChops.difference(c.ref_small.crop(bx), cur.crop(bx)).getdata())
            return sum(d) / max(1, len(d))
        left = 0
        for box in sorted(boxes, key=strength, reverse=True):
            if looks >= self.max_looks:
                left += 1
                continue
            looks += 1
            c.looks += 1
            status, changes = await self._look(c, camera_id, box, jpeg, cur, ts, occupied=scene.people.count > 0)
            if status == "person":
                c.waiting.append((box, cur.crop(box)))
                left += 1
                continue
            if status == "retry":
                left += 1
                continue
            if not changes and scene.people.count > 0:
                c.waiting.append((box, cur.crop(box)))   # nothing to name while someone's here: wait for it to change
                continue
            out += changes
            self._absorb(c, jpeg, cur, box)
        if scene.people.count == 0 and not left:
            _trace(f"new reference {camera_id} {ts:%H:%M:%S}")
            self._set_ref(c, jpeg, cur)   # everything accounted for: this is how the room looks now
        return _moves(out)

    async def _look(self, c: _Cam, camera_id: str, box: Box, jpeg: bytes, cur: Image.Image, ts: datetime,
                    occupied: bool = False):
        """One changed spot: ("done" | "retry" | "person", changes).

        While someone is in the room, something missing may only be hidden behind them, so removals are
        judged only once the room is empty."""
        size = cur.size
        b_med, a_med = crop(c.ref_jpeg, box, size, pad=0.3), crop(jpeg, box, size, pad=0.3)
        a_tight = crop(jpeg, box, size, pad=0.1, min_side=0.06)
        before = item_list(await self.ask([b_med], LIST_PROMPT))
        after = item_list(await self.ask([a_med], LIST_PROMPT))
        if before is None or after is None:
            return "retry", []
        person, added, removed = list_diff(before, after)
        _trace(f"look {camera_id} {box} before={before} after={after} added={added} removed={removed} person={person}")
        prob = self.prob or (lambda imgs, q: _no_prob())
        if person and list_diff([], before)[0] and self.prob is not None:
            # "Person" in the picture of the empty room too: a small model sees one in a stool or a coat.
            # Asked directly, is someone really there?
            pp = await prob([a_med], "Is there a person in this picture?")
            person = pp is None or pp >= 0.5
            _trace(f"  person in both lists; P(person now)={pp}")
        if person:
            return "person", []
        out: List[Change] = []
        question = None
        for name in ([] if occupied else removed[:1]):
            pb, pa = await prob([b_med], PRESENT_Q.format(item=name)), await prob([a_med], PRESENT_Q.format(item=name))
            if pb is not None and pa is not None and pb >= GONE_BEFORE and pa <= GONE_AFTER:
                out.append(Change("object_gone", name))
        # Name what's at the centre of the changed spot even if the list didn't mention anything new: the
        # pixels already say something is different here, and a small model's list often leaves out a
        # small dark thing. A name counts only if it wasn't there before.
        names = item_list(await self.ask([a_tight], NAME_PROMPT)) or []
        if added or names:
            cands, seen = [], set()
            for n in added[:1] + names:
                if _item(n) and _head(n) not in seen:
                    seen.add(_head(n)); cands.append(n)
            scored = []
            for n in cands[:4]:
                pt = await prob([a_tight], PRESENT_Q.format(item=n))
                scored.append((n, pt if pt is not None else 0.0))
            scored.sort(key=lambda x: -x[1])
            if scored:
                top, p_top = scored[0]
                p_med = await prob([a_med], PRESENT_Q.format(item=top))
                pre = await prob([b_med], PRESENT_Q.format(item=top))
                conf = min(p_top, p_med if p_med is not None else p_top)
                second = scored[1][1] if len(scored) > 1 else 0.0
                _trace(f"  scored={scored} top={top} conf={conf:.2f} before={pre}")
                if conf >= SURE and conf - second >= MARGIN and (pre is None or pre <= 0.4):
                    out.append(Change("object_appeared", top))
                elif max(p for _, p in scored) >= ASK_MIN and (pre is None or pre <= 0.6) and after:
                    # Ask only when the wider view shows something there at all: a speck the model can't
                    # see from a step back isn't worth the resident's time.
                    from .questions import Question
                    shown = sorted([(top, conf)] + scored[1:], key=lambda x: -x[1])
                    question = Question(camera_id, ts, "object", shown, image=a_med)
        if out or question:
            named = next((ch.subject for ch in out), None) or (question.candidates[0][0] if question else "object")
            src = c.ref_jpeg if out and out[0].kind == "object_gone" else jpeg
            w = await self.ask([context(src, box, size)], WHERE_PROMPT.format(item=named))
            where = _where((w or {}).get("furniture")) if isinstance(w, dict) else ""
            out = [Change(ch.kind, ch.subject, where if ch.kind == "object_appeared" else "",
                          before=where or None if ch.kind == "object_gone" else None,
                          after=where or None if ch.kind == "object_appeared" else None) for ch in out]
            if question:
                question.place = where
                self.questions.append(question)
        return "done", out

    # ------------------------------------------------------------ helpers

    def _set_ref(self, c: _Cam, jpeg: bytes, cur: Image.Image) -> None:
        c.ref_jpeg, c.ref_small = jpeg, cur
        c.stay = [0] * (cur.width * cur.height)
        c.waiting.clear()

    def _absorb(self, c: _Cam, jpeg: bytes, cur: Image.Image, box: Box) -> None:
        c.ref_jpeg = _patch(c.ref_jpeg, jpeg, box, cur.size)
        ref = c.ref_small.copy()
        g = 2
        b = (max(0, box[0] - g), max(0, box[1] - g), min(cur.width, box[2] + g), min(cur.height, box[3] + g))
        ref.paste(cur.crop(b), b[:2])
        c.ref_small = ref

    def _waiting(self, c: _Cam, box: Box, cur: Image.Image) -> bool:
        """A spot that showed a person last time, and hasn't changed since: don't ask again yet."""
        for wb, before in c.waiting:
            ix = max(0, min(box[2], wb[2]) - max(box[0], wb[0])) * max(0, min(box[3], wb[3]) - max(box[1], wb[1]))
            if ix and ix >= 0.5 * min((box[2] - box[0]) * (box[3] - box[1]), (wb[2] - wb[0]) * (wb[3] - wb[1])):
                if area(changed(before, cur.crop(wb))) < 20:
                    return True
        return False

    def _middle_of_stay(self, c: _Cam, box: Box) -> Optional[_Frame]:
        """The frame from the middle of someone's stay at a spot (where it differed from the reference)."""
        frames = [f for f in list(c.history)[:-1]
                  if f.small.size == c.ref_small.size and _frac(changed(c.ref_small, f.small), box) > 0.15]
        return frames[len(frames) // 2] if frames else None


async def _no_prob():
    return None


def _trace(msg: str) -> None:
    """Close-up decisions on stderr, when VESTIBULE_TRACE_CLOSEUPS=1 (for tuning; off by default)."""
    import os, sys
    if os.environ.get("VESTIBULE_TRACE_CLOSEUPS") == "1":
        print("closeup:", msg, file=sys.stderr, flush=True)


def _moves(changes: List[Change]) -> List[Change]:
    """An item gone from one spot and appeared at another in the same look is one move."""
    gone = {_head(c.subject): c for c in changes if c.kind == "object_gone"}
    out = []
    for c in changes:
        g = gone.get(_head(c.subject)) if c.kind == "object_appeared" else None
        if g is not None and g.before != c.after:
            out.append(Change("object_moved", c.subject, before=g.before, after=c.after))
            gone.pop(_head(c.subject))
        elif c.kind != "object_gone":
            out.append(c)
    return out + list(gone.values())


def local_asker(config=None) -> Asker:
    """Close-up questions for the home's own vision model (refuses any non-local address)."""
    from .privacy import Provenance
    from .vlm import TURNS, VLMConfig, ask_images
    cfg = config or VLMConfig.from_env()

    async def ask(images: List[bytes], prompt: str) -> Optional[dict]:
        await TURNS.background()
        return await ask_images(images, prompt, provenance=Provenance.HOME, config=cfg)
    return ask


def local_prober(config=None) -> Prober:
    """Yes/no confidence from the home's own vision model."""
    from .privacy import Provenance
    from .vlm import TURNS, VLMConfig, yes_prob
    cfg = config or VLMConfig.from_env()

    async def prob(images: List[bytes], question: str) -> Optional[float]:
        await TURNS.background()
        return await yes_prob(images, question, provenance=Provenance.HOME, config=cfg)
    return prob
