"""Cross-room object stitching and multi-day routine baselines (text-only, policy-filtered)."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List

from .changes import canon_name
from .memory import parse_iso


def _subject_matches(subject: str, want: str) -> bool:
    return (
        subject == want
        or want in subject.split()
        or subject in want.split()
        or (len(want) > 3 and want in subject)
    )


def stitch_object_trail(view, item: str, *, window_minutes: float = 15.0,
                        limit: int = 200) -> List[Dict[str, Any]]:
    """Collapse cross-camera gone+appeared pairs within `window_minutes` into cross-room moves."""
    want = canon_name(item)
    if not want:
        return []
    evs = [
        e for e in view.events(kinds=["object_appeared", "object_moved", "object_gone"],
                               limit=max(limit, 5000), newest_first=True)
        if _subject_matches(e["subject"], want)
    ][:limit][::-1]    # the newest ones, told in order (the oldest 200 changes ever were never what's asked about)
    if not evs:
        return []

    win = timedelta(minutes=max(0.0, float(window_minutes)))
    times = [parse_iso(e["ts"]) for e in evs]
    matched: Dict[int, Dict[str, Any]] = {}
    consumed: set[int] = set()

    for i, e in enumerate(evs):
        if i in consumed:
            continue
        k = e["kind"]
        if k not in ("object_gone", "object_appeared"):
            continue
        partner_kind = "object_appeared" if k == "object_gone" else "object_gone"
        for j in range(i + 1, len(evs)):
            if j in consumed:
                continue
            if times[j] - times[i] > win:
                break
            ej = evs[j]
            if ej["kind"] == partner_kind and ej["room"] != e["room"]:
                gone_ev, app_ev = (e, ej) if k == "object_gone" else (ej, e)
                from_loc = gone_ev.get("before") or gone_ev.get("detail") or ""
                to_loc = app_ev.get("after") or app_ev.get("detail") or ""
                subj = app_ev["subject"]
                consumed.add(i)
                consumed.add(j)
                emit_idx = j if k == "object_gone" else i
                matched[emit_idx] = {
                    "kind": "cross_room_move",
                    "item": subj,
                    "from_room": gone_ev["room"],
                    "from_location": from_loc,
                    "to_room": app_ev["room"],
                    "to_location": to_loc,
                    "ts": app_ev["ts"],
                    "text": f"{subj} moved from {gone_ev['room']} to {app_ev['room']}",
                }
                break

    trail: List[Dict[str, Any]] = []
    for idx, e in enumerate(evs):
        if idx in matched:
            trail.append(matched[idx])
        elif idx not in consumed:
            loc = e.get("before") if e["kind"] == "object_gone" else (e.get("after") or e.get("detail") or "")
            trail.append({
                "kind": e["kind"],
                "item": e["subject"],
                "room": e["room"],
                "location": loc,
                "ts": e["ts"],
                "text": e["text"],
            })
    return trail


def routine_baseline(view, *, now: datetime, tz, days: int = 7) -> Dict[str, Any]:
    """Compute pet sighting routines and unusual-hour room activity from policy-filtered events."""
    span = max(1, min(int(days), 30))
    evs = view.events(now - timedelta(days=span), now, limit=5000, newest_first=False)
    today = now.astimezone(tz).date()
    now_local_hour = now.astimezone(tz).hour

    all_dates = set()
    pet_prior: Dict[str, Dict[Any, List[int]]] = {}
    pet_today: set[str] = set()
    room_prior_days: Dict[str, set] = {}
    room_prior_night: set[str] = set()
    recent_night: List[tuple] = []
    night_cutoff = now - timedelta(hours=24)

    for e in evs:
        dt_utc = parse_iso(e["ts"])
        dt_local = dt_utc.astimezone(tz)
        d = dt_local.date()
        h = dt_local.hour
        all_dates.add(d)

        if e["kind"] in ("pet_appeared", "pet_activity"):
            pet = e["subject"]
            if d < today:
                pet_prior.setdefault(pet, {}).setdefault(d, []).append(h)
            elif d == today:
                pet_today.add(pet)

        if e["kind"] in ("arrived", "activity_started"):
            room = e["room"]
            if d < today:
                room_prior_days.setdefault(room, set()).add(d)
                if dt_utc < night_cutoff and 0 <= h <= 5:
                    room_prior_night.add(room)
            if dt_utc >= night_cutoff and 0 <= h <= 5:
                recent_night.append((room, d, h, e["ts"], e["text"]))

    pet_routines: List[Dict[str, Any]] = []
    notes: List[str] = []
    for pet in sorted(pet_prior):
        by_day = pet_prior[pet]
        if len(by_day) < 2:
            continue
        first_hours = sorted(min(hs) for hs in by_day.values())
        last_hours = sorted(max(hs) for hs in by_day.values())
        typical_first = first_hours[len(first_hours) // 2]
        typical_last = last_hours[len(last_hours) // 2]
        seen_today = pet in pet_today
        overdue = (not seen_today) and (now_local_hour >= typical_first + 1)
        pet_routines.append({
            "pet": pet,
            "days_seen": len(by_day),
            "typical_first_hour": typical_first,
            "typical_last_hour": typical_last,
            "seen_today": seen_today,
            "overdue": overdue,
        })
        if overdue:
            notes.append(f"{pet} is usually seen by {typical_first}:00; not seen yet today.")

    anomalies: List[Dict[str, Any]] = []
    if not getattr(view, "presence_hidden", False):
        seen_anom: set[tuple] = set()
        for room, d, h, ts, text in recent_night:
            if len(room_prior_days.get(room, set())) >= 2 and room not in room_prior_night:
                key = (room, d, h)
                if key in seen_anom:
                    continue
                seen_anom.add(key)
                anomalies.append({"room": room, "hour": h, "ts": ts, "text": text})
                notes.append(f"Unusual activity in {room} around {h:02d}:00.")

    return {
        "days_analyzed": len(all_dates),
        "pet_routines": pet_routines,
        "anomalies": anomalies,
        "notes": notes,
    }
