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

SMALL_W = 160          # width of the low-resolution comparison picture
CHANGE_PX = 25         # grey-level difference (0-255) at which a pixel counts as changed
GATE_AREA = 0.25       # % of the picture that must change for a frame to count as new (the model gate)
MIN_SPOT = 3           # smallest lasting change worth a close-up, in comparison pixels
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
    """% of the picture that changed between two small pictures (100 if there's nothing to compare)."""
    if a is None or a.size != b.size:
        return 100.0
    return area(changed(a, b))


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
    looks: int = 0                                         # close-ups asked, for the stats


class Closeups:
    """Finds spots worth a closer look and asks the model about them. One per pipeline.

    `see()` runs on every frame a camera sends (cheap, low resolution): it keeps recent frames and
    notices where someone stayed. `observe()` runs on frames the model described: it asks about
    those stays, and, once the room is empty, compares it with how it looked before.
    """

    def __init__(self, ask: Asker, *, strong: Optional[Asker] = None, max_looks: int = MAX_LOOKS):
        """`ask` answers the empty-room comparisons (the home's usual model is enough). `strong`, a more
        capable model, also checks the spots where someone stopped: small models see an open drawer in
        every picture of a person, so without one that check is off."""
        self.ask = strong or ask
        self.strong = strong
        self.max_looks = max_looks
        self.cams: Dict[str, _Cam] = {}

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
        """A frame the model described: ask about recent stays, and compare an empty room with before."""
        self.see(camera_id, jpeg, ts)
        c = self.cams.get(camera_id)
        if c is None or c.ref_small is None or not c.history:
            return []
        cur = c.history[-1].small
        out: List[Change] = []
        looks = 0

        # 1. Someone stopped at a spot and moved on: did they open a drawer, cabinet or bag there?
        while c.stays and looks < self.max_looks and self.strong is not None:
            box, frame = c.stays.pop(0)
            looks += 1
            c.looks += 1
            close = crop(frame.jpeg, box, cur.size, pad=0.35, min_side=0.18)
            seen = await self.strong([close], OPEN_PROMPT)
            opened = str((seen or {}).get("open") or "none").lower()
            if not isinstance(seen, dict) or not seen.get("person") or opened not in ("drawer", "cabinet", "bag"):
                continue
            ans = await self.strong([context(frame.jpeg, box, cur.size), close], ACTION_PROMPT.format(open=opened))
            ch = action_change(ans)
            if ch is not None:
                out.append(ch)
        if self.strong is None:
            c.stays.clear()

        # 2. The room is empty: what's different at each changed spot? Each close-up is described on its
        # own and the lists compared here, so the model never has to keep "before" and "after" apart.
        if scene.people.count == 0 and c.ref_small.size == cur.size:
            total = cur.width * cur.height
            left = 0
            for box in sorted(spots(changed(c.ref_small, cur)), key=lambda b: (b[2] - b[0]) * (b[3] - b[1])):
                if (box[2] - box[0]) * (box[3] - box[1]) > MAX_SPOT * total:
                    continue      # the lighting or something big: the new reference takes it
                if looks >= self.max_looks:
                    left += 1
                    continue
                looks += 1
                c.looks += 1
                before = item_list(await self.ask([crop(c.ref_jpeg, box, cur.size, pad=0.3)], LIST_PROMPT))
                after = item_list(await self.ask([crop(jpeg, box, cur.size, pad=0.3)], LIST_PROMPT))
                if before is None or after is None:
                    left += 1     # try again on a later empty frame
                    continue
                person, added, removed = list_diff(before, after)
                if person:
                    left += 1
                    continue
                # Two descriptions of the same spot can differ by chance. Keep a difference only if a
                # yes/no question about that item flips between the before and after close-ups.
                b_img, a_img = crop(c.ref_jpeg, box, cur.size, pad=0.3), crop(jpeg, box, cur.size, pad=0.3)
                real_added, real_removed = [], []
                for name, keep, was, now in [(n, real_added, False, True) for n in added[:1]] + \
                                            [(n, real_removed, True, False) for n in removed[:1]]:
                    if looks + 2 > self.max_looks * 3:
                        break
                    before_yes = _present(await self.ask([b_img], CHECK_PROMPT.format(item=name)))
                    after_yes = _present(await self.ask([a_img], CHECK_PROMPT.format(item=name)))
                    if before_yes is was and after_yes is now:
                        keep.append(name)
                if real_added or real_removed:
                    named = (real_added or real_removed)[0]
                    w = await self.ask([context(jpeg if real_added else c.ref_jpeg, box, cur.size)],
                                       WHERE_PROMPT.format(item=named))
                    where = _where((w or {}).get("furniture")) if isinstance(w, dict) else ""
                    out += [Change("object_appeared", n, where, after=where or None) for n in real_added]
                    out += [Change("object_gone", n, before=where or None) for n in real_removed]
                self._absorb(c, jpeg, cur, box)
            if not left:
                self._set_ref(c, jpeg, cur)   # everything accounted for: this is how the room looks now
        return _moves(out)

    # ------------------------------------------------------------ helpers

    def _set_ref(self, c: _Cam, jpeg: bytes, cur: Image.Image) -> None:
        c.ref_jpeg, c.ref_small = jpeg, cur
        c.stay = [0] * (cur.width * cur.height)

    def _absorb(self, c: _Cam, jpeg: bytes, cur: Image.Image, box: Box) -> None:
        c.ref_jpeg = _patch(c.ref_jpeg, jpeg, box, cur.size)
        ref = c.ref_small.copy()
        g = 2
        b = (max(0, box[0] - g), max(0, box[1] - g), min(cur.width, box[2] + g), min(cur.height, box[3] + g))
        ref.paste(cur.crop(b), b[:2])
        c.ref_small = ref

    def _middle_of_stay(self, c: _Cam, box: Box) -> Optional[_Frame]:
        """The frame from the middle of someone's stay at a spot (where it differed from the reference)."""
        frames = [f for f in list(c.history)[:-1]
                  if f.small.size == c.ref_small.size and _frac(changed(c.ref_small, f.small), box) > 0.15]
        return frames[len(frames) // 2] if frames else None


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
    from .vlm import VLMConfig, ask_images
    cfg = config or VLMConfig.from_env()

    async def ask(images: List[bytes], prompt: str) -> Optional[dict]:
        return await ask_images(images, prompt, provenance=Provenance.HOME, config=cfg)
    return ask
