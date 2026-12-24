"""The API behind the app's pages. Only for the resident: this computer, or a device they signed in.

`resident.py` has the older routes (house rules, pictures, plants, alerts...). This file has the ones
the redesigned app is built on: the home at a glance, the day, the door, receipts, settings.
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from . import plan as floor
from . import qr
from . import secrets as secrets_store
from .ask import local_when
from .devices import COOKIE
from .house import House, is_https
from .memory import parse_iso, utc_iso
from .names import env
from .phone import stopping
from .policy import KINDS

NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def guard(house: House, fn):
    """Only the resident, and problems they can fix come back as plain sentences."""
    async def wrapped(request: Request):
        if not house.is_resident(request):
            return JSONResponse({"error": "sign in on this device first"}, status_code=403)
        try:
            return await fn(request)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
    return wrapped


async def body_of(request: Request) -> Dict[str, Any]:
    raw = await request.body()
    try:
        b = json.loads(raw) if raw.strip() else {}
    except ValueError:
        raise ValueError("that wasn't readable")
    if not isinstance(b, dict):
        raise ValueError("expected an object")
    return b


def app_routes(house: House) -> List[Route]:
    mem, policy, door = house.memory, house.policy, house.door

    def the_agent(gid: Optional[str]):
        if not gid:
            return None
        g = policy.grant(str(gid))
        if g is None:
            raise ValueError("no such agent")
        return g

    def lens(request: Request, now: datetime):
        g = the_agent(request.query_params.get("as"))
        return house.api.view(g, now) if g is not None else None

    # ------------------------------------------------------------------ home

    async def home(request: Request):
        now = house.clock()
        view = lens(request, now)
        rooms = house.rooms(now, view)
        door_state = policy.door(now)
        cams = [c for r in rooms for c in r["cameras"]]
        day = house.day0(now)
        asks = [{**q, "time": house.clock_time(q["ts"]), "when": house.when(q["ts"], now)} for q in house.questions.open()]
        paused_until = house.bridge.paused_until
        return JSONResponse({
            "ts": utc_iso(now), "now": house.clock_time(utc_iso(now)), "date": now.astimezone(house.tz).strftime("%Y-%m-%d"),
            "weekday": now.astimezone(house.tz).strftime("%A, %B %-d"),
            "watching": {"on": not house.bridge.paused, "until": paused_until, "until_label": house.when(paused_until, now),
                         "error": house.bridge.stopped_by_error},
            "door": {"open": not door_state["closed"], "until": door_state["until"], "until_label": house.when(door_state["until"], now)},
            "headline": house.headline(rooms, view, now), "pets": house.pet_names(), "wanted": house.household.profile()["watch"], "tries": house.tries(now, view),
            "rooms": rooms, "plan": floor.current(mem.get_meta("plan"), [r["room"] for r in rooms]),
            "agents": [a for a in house.agents(now) if a["active"]], "requests": [house.request(q, now) for q in door.waiting()],
            "moments": house.moments(day, now + timedelta(seconds=1), now, view, limit=14), "asks": asks,
            "missed": house.missed(request.query_params.get("since"), now) if view is None else None,
            "attention": house.attention(now, rooms),
            "as": None if view is None else {"id": view.grant.id, "name": view.grant.name, "detail": view.grant.detail},
            "setup": {"cameras": len(cams), "watched": any(c["updated"] for c in cams), "agents": len(policy.grants()),
                      "rules_seen": bool(mem.get_meta("rules_seen")), "model": house.model, "done": bool(mem.get_meta("setup_done"))},
        })

    async def state(request: Request):
        """The little the frame around every page shows: the two switches, and what's waiting."""
        now = house.clock()
        d = policy.door(now)
        return JSONResponse({
            "ts": utc_iso(now), "watching": {"on": not house.bridge.paused, "until": house.when(house.bridge.paused_until, now), "error": house.bridge.stopped_by_error},
            "door": {"open": not d["closed"], "until": house.when(d["until"], now)},
            "agents": [{"id": g.id, "name": g.name, "paused": bool(g.paused_at)} for g in policy.grants() if g.active(now)],
            "cameras": len(mem.cameras()), "requests": len(door.waiting()), "questions": house.questions.count_open(),
            "thirsty": sum(p["enabled"] and p["needs_water"] for p in house.plants.status(now)), "date": now.astimezone(house.tz).strftime("%Y-%m-%d")})

    async def day(request: Request):
        now = house.clock()
        return JSONResponse(house.day(request.query_params.get("date"), now, lens(request, now)))

    async def changes(request: Request):
        """What a moment is made of: every change, with its picture and a way to correct it."""
        try:
            ids = [int(i) for i in request.query_params.get("ids", "").split(",") if i][:300]
        except ValueError:
            raise ValueError("ids are numbers")
        now = house.clock()
        return JSONResponse({"changes": house.changes(ids, now, lens(request, now))})

    async def live(request: Request):
        """Says which areas changed, as it happens. The page then reloads just those."""
        async def stream():
            last, quiet = None, 0
            yield "retry: 2000\n\n"
            while not stopping(request.app) and not await request.is_disconnected():
                v = house.version()
                if v != last:
                    changed = [k for k in v if last is None or v[k] != last[k]]
                    yield f"data: {json.dumps({'changed': changed, 'first': last is None})}\n\n"
                    last, quiet = v, 0
                elif quiet >= 15:
                    yield ": still here\n\n"
                    quiet = 0
                await asyncio.sleep(1)
                quiet += 1
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    async def put_plan(request: Request):
        b = await body_of(request)
        mem.set_meta("plan", floor.check(b) if b.get("rooms") else None)
        return JSONResponse(floor.current(mem.get_meta("plan"), [c.room for c in mem.cameras()]))

    async def watching(request: Request):
        """The cameras' switch: stop watching (for a while, or until it's turned on again), or start."""
        b = await body_of(request)
        if b.get("on"):
            house.bridge.resume()
        else:
            house.bridge.pause(house.until(b.get("for"), house.clock()))
        return JSONResponse({"on": not house.bridge.paused, "until": house.when(house.bridge.paused_until, house.clock())})

    async def door_switch(request: Request):
        """The agents' switch: close the door to all of them, or open it."""
        b, now = await body_of(request), house.clock()
        if b.get("open"):
            policy.open_door()
        else:
            policy.close_door(house.until(b.get("for"), now), now)
        d = policy.door(now)
        return JSONResponse({"open": not d["closed"], "until": house.when(d["until"], now)})

    async def things(request: Request):
        """Everything that was seen lately, once each, with where it is or was last."""
        now = house.clock()
        found: Dict[str, Dict[str, Any]] = {}
        for e in mem.events(now - timedelta(days=30), None, kinds=["object_appeared", "object_moved", "object_gone"], limit=20000, newest_first=True):
            t = found.setdefault(e["subject"], {"item": e["subject"], "now": False, "where": None, "room": e["room"], "ts": e["ts"],
                                                "gone": e["kind"] == "object_gone", "trail": [], "frame": None})
            place = e["before"] if e["kind"] == "object_gone" else (e["after"] or e["detail"])
            if t["where"] is None and place:
                t["where"] = place
            if t["frame"] is None and house.frames is not None and house.frames.has(e["observation_id"]):
                t["frame"] = e["observation_id"]
            if len(t["trail"]) < 12:
                t["trail"].append({"text": e["text"][:1].upper() + e["text"][1:], "room": e["room"], "when": house.when(e["ts"], now), "id": e["id"]})
        for s in mem.now(None, now):
            for obj, loc in s["objects"]:
                t = found.setdefault(obj, {"item": obj, "ts": s["updated"], "trail": [], "frame": None, "gone": False})
                if s["online"]:
                    t.update(now=True, where=loc or t.get("where"), room=s["room"], gone=False)
        watch = {w.lower() for w in house.household.profile().get("watch") or []}
        rows = [{**t, "when": house.when(t["ts"], now), "wanted": t["item"].lower() in watch} for t in found.values()]
        return JSONResponse({"things": sorted(rows, key=lambda t: (not t["now"], not t["wanted"], _older(t["ts"]))), "watch": sorted(watch)})

    # ------------------------------------------------------------------ the door

    async def answer_yes(request: Request):
        b, now = await body_of(request), house.clock()
        q = door.approve(int(request.path_params["rid"]), until=house.until(b.get("for", "hour"), now), kinds=b.get("kinds"), cameras=b.get("cameras"))
        return JSONResponse(house.request(q, now))

    async def answer_no(request: Request):
        return JSONResponse(house.request(door.deny(int(request.path_params["rid"])), house.clock()))

    async def requests(request: Request):
        now = house.clock()
        return JSONResponse({"waiting": [house.request(q, now) for q in door.waiting()], "answered": [house.request(q, now) for q in door.answered()]})

    async def end_extra(request: Request):
        return JSONResponse({"ended": policy.end_extra(int(request.path_params["xid"]))})

    async def agent_server(request: Request):
        """Whether the part agents connect to is running, where, and whether other computers can reach it."""
        from .resident import agent_url
        url = urlsplit(agent_url())
        port = url.port or (443 if url.scheme == "https" else 80)

        async def who(host: str) -> str:
            """"us", "other" (another program has the port) or "" (nobody)."""
            try:
                async with httpx.AsyncClient(timeout=1.5, verify=False, trust_env=False) as c:      # our own address and certificate
                    r = await c.get(f"{url.scheme}://{host}:{port}/health")
                return "us" if r.status_code == 200 and '"vestibule"' in r.text else "other"
            except httpx.ConnectError:
                return ""
            except httpx.HTTPError:
                return "other"
        here, there = await asyncio.gather(who("127.0.0.1"), who(url.hostname or "127.0.0.1"))
        network = there == "us" and url.hostname not in ("127.0.0.1", "localhost", "::1")
        return JSONResponse({"url": url.geturl(), "port": port, "up": "us" in (here, there), "taken": "us" not in (here, there) and "other" in (here, there),
                             "network": network})

    async def put_agent(request: Request):
        """Change what an agent may see. Everything is checked first, so it's all saved or nothing is."""
        gid, b, now = request.path_params["agent_id"], await body_of(request), house.clock()
        g = the_agent(gid)
        change: Dict[str, Any] = {}
        if "name" in b:
            change["name"] = b["name"]
        if "access" in b:
            change["access"] = policy.check_access({c: k for c, k in (b["access"] or {}).items()})
        detail = b.get("detail", g.detail)
        if "detail" in b:
            change["detail"] = policy._detail(b["detail"])
        if "history_hours" in b:
            h = b["history_hours"]
            change["history_hours"] = None if h in (None, "all") else float(h)
        if "expires" in b:
            change["expires_at"] = house.until(b["expires"], now)
        pics = b.get("pictures")
        if pics is not None:
            bad = [c for c in pics if mem.camera(c) is None]
            if bad:
                raise ValueError(f"unknown camera: {', '.join(map(str, bad))}")
            if pics and detail != "full":
                raise ValueError("pictures need the most detailed access")
        elif detail != "full" and house.pictures.cameras_for(gid):
            pics = []                      # turning the detail down takes the pictures away too
        rules = b.get("sources")
        if rules and any(a != "block" for a in rules.values()) and detail == "aggregate":
            raise ValueError("documents need more than home-level access")
        house.sources.check_rules(rules or {})
        policy.update_grant(gid, **change)
        if pics is not None:
            house.pictures.set_cameras(gid, pics)
        if rules:
            house.sources.set_rules(gid, rules)
            if "redact" in rules.values():
                await asyncio.to_thread(house.sources.prepare_redactions)
        return JSONResponse(one_agent(gid, now))

    def one_agent(gid: str, now: datetime) -> Dict[str, Any]:
        a, g = next(a for a in house.agents(now) if a["id"] == gid), policy.grant(gid)
        tells = house.agent_could_tell(g, now) if g.active(now) else {"state": "nothing", "signs": []}
        return a | {"could_tell": {"state": tells["state"], "from": [s["name"] for s in tells["signs"] if s["without"]["state"] == "no"]}}

    async def get_agent(request: Request):
        return JSONResponse(one_agent(the_agent(request.path_params["agent_id"]).id, house.clock()))

    async def could_tell(request: Request):
        """For access that's being chosen, before it's saved: could it tell when nobody's home?"""
        b = await body_of(request)
        pics = [str(c) for c in b.get("pictures") or [] if mem.camera(str(c)) is not None]
        return JSONResponse(house.could_tell({c: k for c, k in (b.get("access") or {}).items()}, str(b.get("detail") or "summary"), pics))

    async def pause_agent(request: Request):
        gid = request.path_params["agent_id"]
        policy.pause_grant(gid, request.url.path.endswith("/pause"), house.clock())
        return JSONResponse(one_agent(gid, house.clock()))

    async def forget_agent(request: Request):
        """Take an agent off the list of former agents. One that still has access isn't touched, and that has to be said."""
        gid = request.path_params["agent_id"]
        if not policy.forget_grant(gid):
            raise ValueError("this agent still has access, so end that first" if policy.grant(gid) else "no such agent")
        return JSONResponse({"forgotten": True})

    async def receipts(request: Request):
        q = request.query_params
        got = house.receipts.list(house.clock(), agent=q.get("agent") or None, limit=min(int(q.get("limit", 40)), 200),
                                  before_id=int(q["before"]) if q.get("before") else None)
        return JSONResponse(got | {"keep_days": house.keep()["receipt_days"]})

    # ------------------------------------------------------------------ settings

    async def settings(request: Request):
        now = house.clock()
        return JSONResponse({**house.keep(), "notify_url": door.notify_url(), "model": house.model, "phone_url": env("PHONE_URL") or "",
                             "this_device": house.device(request), "local": house.is_local(request),
                             "devices": [{**d, "seen": house.when(d["last_seen"], now)} for d in house.devices.list()],
                             "events": mem.db.execute("SELECT COUNT(*) FROM events").fetchone()[0],
                             "since": house.when((mem.db.execute("SELECT MIN(ts) AS t FROM events").fetchone()["t"]), now)})

    async def put_settings(request: Request):
        b = await body_of(request)
        if "notify_url" in b:
            door.set_notify_url(b["notify_url"])
        for key, least in (("history_days", 1), ("receipt_days", 1)):
            if key in b:
                v = b[key]
                if v in (None, "", "forever") and key == "history_days":
                    mem.set_meta(key, None)
                    continue
                try:
                    days = int(v)
                except (TypeError, ValueError):
                    raise ValueError("a whole number of days")
                if not least <= days <= 3650:
                    raise ValueError("between 1 day and 10 years")
                mem.set_meta(key, days)
        for flag in ("rules_seen", "setup_done"):
            if flag in b:
                mem.set_meta(flag, bool(b[flag]) or None)
        return await settings(request)

    async def notify_test(request: Request):
        import httpx
        url = door.notify_url()
        if not url:
            raise ValueError("fill in an address first")
        try:
            async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as c:
                r = await c.post(url, json={"type": "test", "text": "Vestibule can reach you here."})
        except Exception as e:  # noqa: BLE001
            raise ValueError(f"nothing answered at that address ({type(e).__name__})")
        if not 200 <= r.status_code < 300:
            raise ValueError(f"that address answered with an error (HTTP {r.status_code})")
        return JSONResponse({"ok": True})

    async def forget_history(request: Request):
        """Delete what was recorded: everything, or everything before a day."""
        b = await body_of(request)
        if b.get("everything") is True:
            n = mem.forget(before=house.clock() + timedelta(days=1))
            mem.db.execute("DELETE FROM alerts")
            mem.db.commit()
            if house.frames is not None:
                house.frames.delete_all()
            for q in house.questions.open():
                house.questions.close(q["id"], None, status="dismissed")
        elif b.get("before"):
            try:
                n = mem.forget(before=datetime.strptime(str(b["before"]), "%Y-%m-%d").replace(tzinfo=house.tz))
            except ValueError:
                raise ValueError("the date must look like 2026-12-20")
        else:
            raise ValueError("say what to delete")
        return JSONResponse({"deleted": n})

    async def check_model(request: Request):
        return JSONResponse(await house.check_model())

    async def models(request: Request):
        return JSONResponse(await house.models.list())

    async def model_do(request: Request):
        """Choose a model, have it downloaded, or stop that."""
        do = {"choose": house.models.choose, "get": house.models.get, "stop": house.models.stop}.get(request.path_params["what"])
        if do is None:
            return JSONResponse({"error": "no such thing to do"}, status_code=404)
        return JSONResponse(await do(str((await body_of(request)).get("name") or "").strip()))

    # ------------------------------------------------------------------ cameras

    def camera(request: Request):
        c = mem.camera(request.path_params["camera_id"])
        if c is None:
            raise ValueError("no such camera")
        return c

    async def edit_camera(request: Request):
        c, b = camera(request), await body_of(request)
        src = mem.source(c.id)
        name = str(b.get("name", c.name)).strip()[:60] or c.name
        room = re.sub(r"\s+", " ", str(b.get("room", c.room))).strip().lower()[:40] or c.room
        if any(k in b for k in ("url", "poll_s", "source")):
            mem.set_source(c.id, b.get("source", src.source), url=str(b.get("url", src.url)).strip(), secret_env=src.secret_env,
                           poll_s=float(b.get("poll_s", src.poll_s)), enabled=src.enabled)
        mem.add_camera(c.id, name, room)
        if mem.source(c.id).source != "browser":
            house.bridge.start_camera(c.id)
        return JSONResponse({"id": c.id, "name": name, "room": room})

    async def remove_camera(request: Request):
        """The camera and everything it recorded, including its saved pictures."""
        c = camera(request)
        if house.frames is not None:
            house.frames.delete_camera(c.id)
        for p in house.plants.list():
            if p.camera_id == c.id:
                house.plants.delete(p.id)
        mem.db.execute("DELETE FROM alerts WHERE camera_id=?", (c.id,))
        mem.db.execute("DELETE FROM cameras WHERE id=?", (c.id,))
        mem.db.commit()
        house.bridge.forget_camera(c.id)
        return JSONResponse({"removed": c.id})

    async def camera_password(request: Request):
        c, b = camera(request), await body_of(request)
        user, pwd = str(b.get("user", "")).strip(), str(b.get("password", ""))
        if not user or not pwd:
            raise ValueError("both a username and a password are needed")
        src = mem.source(c.id)
        name = src.secret_env or "VESTIBULE_CAM_" + re.sub(r"[^A-Z0-9]", "_", c.id.upper())
        if not src.secret_env:
            mem.set_source(c.id, src.source, url=src.url, secret_env=name, poll_s=src.poll_s, enabled=src.enabled)
        secrets_store.put(name, user, pwd)
        return JSONResponse({"saved": True})

    async def camera_picture(request: Request):
        """What this camera shows, for placing plants and privacy masks on it. The newest picture still in
        memory or saved, or a fresh one from a camera Vestibule polls. Nothing extra is stored."""
        c = camera(request)
        if house.boundaries.recording_blocked(c.id, house.clock()):
            return JSONResponse({"error": "a house rule says nothing is recorded here, so there's no picture"}, status_code=409)
        img = getattr(house.pipe, "_image", {}).get(c.id)
        src = mem.source(c.id)
        if not img and src and src.source != "browser":
            from .bridge import PrivacyModeOn
            from .vlm import prepare_image
            try:
                img = prepare_image(await house.bridge.fetch_snapshot(src), 768)
            except PrivacyModeOn:
                return JSONResponse({"error": "the camera's own privacy mode is on"}, status_code=409)
        if not img and house.frames is not None:
            r = mem.db.execute("SELECT o.id FROM observations o JOIN frames f ON f.observation_id=o.id WHERE o.camera_id=? ORDER BY o.ts DESC LIMIT 1", (c.id,)).fetchone()
            img = house.frames.load(r["id"]) if r else None
        if not img:
            return JSONResponse({"error": "no picture from this camera yet"}, status_code=404)
        return Response(img, media_type="image/jpeg", headers=NO_STORE)

    # ------------------------------------------------------------------ a look, right now

    async def take_look(request: Request):
        """One picture from now, for the resident. What the model makes of it follows at /api/look/{id}."""
        b, now = await body_of(request), house.clock()
        x = await house.looks.take(str(b.get("camera", "")), str(b.get("question", ""))[:300].strip(), now)
        old = (now - x.taken).total_seconds()
        return JSONResponse({"id": x.id, "camera": x.camera, "room": x.room, "name": x.name, "reading": x.reading is not None, "model": house.model["name"],
                             "taken": "" if old < 60 else house.when(utc_iso(x.taken), now)})

    async def get_look(request: Request):
        """What the model says about it: waits for it a while. `said` stays empty until it's there."""
        x = house.looks.get(request.path_params["id"], house.clock())
        if x.reading is not None and x.said is None:
            await asyncio.wait([x.reading], timeout=20)
        return JSONResponse({"said": x.said, "done": x.said is not None or x.reading is None})

    async def look_picture(request: Request):
        return Response(house.looks.get(request.path_params["id"], house.clock()).jpeg, media_type="image/jpeg", headers=NO_STORE)

    # ------------------------------------------------------------------ Home Assistant

    def ha_state(now: datetime) -> Dict[str, Any]:
        st = house.ha.settings()
        return {**st, "on": bool(mem.get_meta("ha_on")), "last_run_label": house.when(st["last_run"], now),
                "agents": [{"id": g.id, "name": g.name} for g in policy.grants() if g.active(now)],
                "cameras": [{"id": c.id, "name": c.name, "room": c.room} for c in mem.cameras()]}

    async def get_ha(request: Request):
        return JSONResponse(ha_state(house.clock()))

    async def put_ha(request: Request):
        from .privacy import PrivacyError
        b, now = await body_of(request), house.clock()
        if b.get("token"):
            house.ha.save_token(str(b["token"]).strip())
        try:
            house.ha.configure(url=b.get("url"), grant_id=b.get("grant_id"), entities=b.get("entities"))
        except PrivacyError as e:
            raise ValueError(str(e))
        if "on" in b:
            mem.set_meta("ha_on", bool(b["on"]) or None)
        return JSONResponse(ha_state(now))

    async def run_ha(request: Request):
        result = await asyncio.to_thread(house.ha.run_once)
        if result.startswith("failed"):
            raise ValueError(result.removeprefix("failed: "))
        return JSONResponse(ha_state(house.clock()) | {"result": result})

    async def ha_entities(request: Request):
        try:
            return JSONResponse({"entities": await asyncio.to_thread(house.ha.available)})
        except Exception as e:  # noqa: BLE001
            raise ValueError(f"Home Assistant didn't answer ({type(e).__name__})" if not isinstance(e, ValueError) else str(e))

    # ------------------------------------------------------------------ documents

    async def mail_password(request: Request):
        """The app password for the mailbox. Kept in the private secrets file, never in the database."""
        b = await body_of(request)
        pwd = str(b.get("password", "")).strip()
        if not pwd:
            raise ValueError("type the app password")
        secrets_store.put("VESTIBULE_IMAP", str(house.sources.settings()["gmail"]["config"].get("user", "")), pwd)
        return JSONResponse({"saved": True})

    async def documents(request: Request):
        q = request.query_params
        rows = mem.db.execute("SELECT uid, source, title, author, ts, length(body) AS size FROM documents WHERE (?='' OR source=?) "
                              "ORDER BY ts DESC LIMIT 100", (q.get("source", ""),) * 2).fetchall()
        now = house.clock()
        return JSONResponse({"documents": [dict(r) | {"when": house.when(r["ts"], now)} for r in rows]})

    # ------------------------------------------------------------------ the two optional downloads

    async def downloads(request: Request):
        return JSONResponse(house.downloads.state())

    async def start_download(request: Request):
        house.downloads.start(request.path_params["what"])
        return JSONResponse(house.downloads.state())

    # ------------------------------------------------------------------ devices

    async def new_device(request: Request):
        b = await body_of(request)
        base = (env("PHONE_URL") or (f"https://{request.url.netloc}" if is_https(request) else "")).rstrip("/")
        code = house.devices.new_code(b.get("name", ""), house.clock())
        link = f"{base}/signin#{code}" if base else ""
        return JSONResponse({"code": code, "link": link, "qr": qr.svg(link) if link else "", "minutes": 10})

    async def remove_device(request: Request):
        return JSONResponse({"removed": house.devices.remove(int(request.path_params["did"]))})

    async def sign_in(request: Request):
        """The one route a new device can reach. A code from the resident turns into a cookie."""
        if not is_https(request) and not house.is_local(request):
            return JSONResponse({"error": "open this page over https, so nobody on the network can read along"}, status_code=400)
        try:
            token = house.devices.sign_in(str((await body_of(request)).get("code", ""))[:40], request.headers.get("user-agent", ""), house.clock())
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=429)
        if token is None:
            return JSONResponse({"error": "that code is wrong, already used or older than ten minutes"}, status_code=403)
        r = JSONResponse({"ok": True})
        r.set_cookie(COOKIE, token, max_age=400 * 86400, path="/", secure=True, httponly=True, samesite="strict")
        return r

    async def sign_out(request: Request):
        did = house.device(request)
        if did is not None:
            house.devices.remove(did)
        r = JSONResponse({"ok": True})
        r.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
        return r

    R = lambda path, fn, *methods: Route(path, guard(house, fn), methods=list(methods or ("GET",)))  # noqa: E731
    return [
        R("/api/home", home), R("/api/state", state), R("/api/day", day), R("/api/changes", changes), R("/api/live", live), R("/api/plan", put_plan, "PUT"),
        R("/api/watching", watching, "POST"), R("/api/door", door_switch, "POST"), R("/api/things", things),
        R("/api/requests", requests), R("/api/requests/{rid:int}/yes", answer_yes, "POST"), R("/api/requests/{rid:int}/no", answer_no, "POST"),
        R("/api/agent-server", agent_server), R("/api/extras/{xid:int}", end_extra, "DELETE"), R("/api/receipts", receipts),
        R("/api/could-tell", could_tell, "POST"),
        R("/api/agents/{agent_id}", get_agent), R("/api/agents/{agent_id}", put_agent, "PUT"), R("/api/agents/{agent_id}", forget_agent, "DELETE"),
        R("/api/agents/{agent_id}/pause", pause_agent, "POST"), R("/api/agents/{agent_id}/resume", pause_agent, "POST"),
        R("/api/settings", settings), R("/api/settings", put_settings, "PUT"), R("/api/settings/notify-test", notify_test, "POST"),
        R("/api/history/forget", forget_history, "POST"), R("/api/model/check", check_model, "POST"), R("/api/models", models), R("/api/models/{what}", model_do, "POST"),
        R("/api/cameras/{camera_id}", edit_camera, "PATCH"), R("/api/cameras/{camera_id}", remove_camera, "DELETE"),
        R("/api/look", take_look, "POST"), R("/api/look/{id}", get_look), R("/api/look/{id}/picture", look_picture),
        R("/api/cameras/{camera_id}/password", camera_password, "PUT"), R("/api/cameras/{camera_id}/picture", camera_picture),
        R("/api/ha", get_ha), R("/api/ha", put_ha, "PUT"), R("/api/ha/run", run_ha, "POST"), R("/api/ha/entities", ha_entities),
        R("/api/downloads", downloads), R("/api/downloads/{what}", start_download, "POST"),
        R("/api/documents", documents), R("/api/sources/gmail/password", mail_password, "PUT"),
        R("/api/devices", new_device, "POST"), R("/api/devices/{did:int}", remove_device, "DELETE"), R("/api/sign-out", sign_out, "POST"),
        Route("/api/sign-in", sign_in, methods=["POST"]),
    ]


def _older(ts: Optional[str]) -> float:
    return -parse_iso(ts).timestamp() if ts else 0.0


__all__ = ["app_routes", "guard", "body_of", "local_when", "KINDS"]
