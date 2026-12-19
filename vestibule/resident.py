"""Resident API: what the Vestibule app (served at /) uses. Only reachable from this machine.

The resident sees everything Vestibule recorded. Agents see what their grant allows, minus the
house rules. The preview endpoint shows the resident exactly what a given agent would get.
"""
from __future__ import annotations

import json

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .agent_api import AgentAPI
from .ask import ask, home_tz, local_time, local_when, recap
from .boundaries import TOPICS, Boundaries, Rule
from .bridge import Bridge
from .household import CATEGORIES, Household
from .llm import LLMConfig
from .memory import parse_iso
from .modules import BUILTIN_MODULES as MODULES, load_modules
from .names import env
from .policy import DETAILS, KINDS, Grant, Policy

LOCAL_CLIENTS = {"127.0.0.1", "::1", "localhost", "testclient"}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "testserver"}


def local_host(request: Request) -> bool:
    """The page must have been opened as localhost. A web page that points some other name at
    127.0.0.1 (DNS rebinding) arrives with that other name and is refused."""
    host = request.headers.get("host", "")
    name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    return name.lower() in LOCAL_HOSTS

MODS_IMPORTED = True  # modules defined in .modules


def _lan_ip() -> str:
    """This computer's address on the home network (no packets are sent)."""
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("10.255.255.255", 1))
            return sk.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resident_routes(bridge: Bridge, *, policy: Policy, boundaries: Boundaries,
                    llm: Optional[LLMConfig] = None,
                    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> List[Route]:
    mem = bridge.memory
    tz = boundaries.tz
    pipe = bridge.pipeline
    if getattr(pipe, "household", None) is None:
        pipe.household = Household(mem)
    household = pipe.household
    frames = getattr(pipe, "frames", None)
    from .redact_image import ImageSharing
    pictures = ImageSharing(mem)
    from .sources import SOURCES, Sources
    from .text_redact import DETAIL_LABEL, local_asker
    try:
        asker = local_asker(llm)
    except Exception:  # noqa: BLE001 - not a local model: 'redact' documents stay held back
        asker = None
    sources = Sources(mem, boundaries, ask=asker, clock=clock)
    from .plants import EVENT_KINDS as PLANT_EVENTS, PlantWatcher
    plants = getattr(pipe, "plants", None) or PlantWatcher(mem, boundaries=boundaries, clock=clock)
    api = AgentAPI(mem, policy, llm=llm, clock=clock, tz=tz, boundaries=boundaries, frames=frames,
                   pictures=pictures, sources=sources, plants=plants)
    if getattr(pipe, "questions", None) is None:
        from .questions import QuestionStore
        pipe.questions = QuestionStore(mem, frames)
    questions = pipe.questions
    fixable = {k for kinds in CATEGORIES.values() for k in kinds}
    checkable = fixable - {"pet_left", "object_gone"}  # the thing is in the frame (not a frame of it missing)

    def local(fn):
        async def wrapped(request: Request):
            if (request.client.host if request.client else "") not in LOCAL_CLIENTS or not local_host(request):
                return JSONResponse({"error": "the Vestibule app is only available on this machine"}, status_code=403)
            try:
                return await fn(request)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
        return wrapped

    def ev(e: Dict[str, Any], now: datetime) -> Dict[str, Any]:
        return {"id": e["id"], "ts": e["ts"], "time": local_time(e["ts"], tz), "when": local_when(e["ts"], tz, now),
                "room": e["room"], "camera": e["camera"], "kind": e["kind"], "text": e["text"],
                "subject": e["subject"], "fixable": e["kind"] in fixable, "checkable": e["kind"] in checkable,
                "frame": e["observation_id"] if frames is not None and frames.has(e["observation_id"]) else None}

    # ------------------------------------------------------------------ home

    async def overview(request: Request):
        now = clock()
        status = {c["camera"]: c for c in bridge.status()["cameras"]}
        rooms = []
        for s in mem.now(None, now):
            st = status.get(s["camera_id"], {})
            rooms.append({"camera_id": s["camera_id"], "camera": s["camera"], "room": s["room"],
                          "online": s["online"], "enabled": st.get("enabled", True),
                          "last_seen": local_when(s["updated"], tz, now) if s["updated"] else None,
                          "people": s["people"], "activities": s["activities"],
                          "pets": [{"kind": k, "doing": a} for k, a in s["pets"]],
                          "objects": [{"name": o, "where": l} for o, l in s["objects"]],
                          "private": boundaries._camera_blocked(s["camera_id"], "share", None) is not None})
        day0 = now.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
        events = [ev(e, now) for e in mem.events(now - timedelta(hours=24), now, limit=60, newest_first=True)]
        # What Vestibule couldn't name goes on the timeline too, where it happened, with its close-up and
        # a way to say what it was. Only here: agents see nothing until the resident answers.
        asks = [{**q, "time": local_time(q["ts"], tz), "when": local_when(q["ts"], tz, now)}
                for q in questions.open() if parse_iso(q["ts"]) >= now - timedelta(hours=24)]
        grants = [g for g in policy.grants() if g.active(now)]
        audit = policy.audit(limit=200)
        today_calls = [a for a in audit if parse_iso(a["ts"]) >= day0]
        return JSONResponse({
            "now": local_time(now.strftime("%Y-%m-%dT%H:%M:%SZ"), tz), "paused": bridge.paused,
            "rooms": rooms, "events": events, "asks": asks, "stats": mem.stats(day0, now),
            "rules_on": len(boundaries.rules(enabled_only=True)), "household_set": household.profile()["set"],
            "agents": len(grants), "agent_calls_today": len(today_calls), "questions": questions.count_open(),
            "withheld_today": sum(1 for a in today_calls if a["reason"].startswith("withheld") or a["decision"] == "denied"),
        })

    async def get_questions(request: Request):
        now = clock()
        out = []
        for q in questions.open():
            q["when"] = local_when(q["ts"], tz, now)
            out.append(q)
        return JSONResponse({"questions": out})

    async def question_image(request: Request):
        img = questions.image(int(request.path_params["qid"]))
        if img is None:
            return JSONResponse({"error": "no picture for that question"}, status_code=404)
        return Response(img, media_type="image/jpeg", headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    async def answer_question(request: Request):
        """The resident says what it was (or that nothing was there). It becomes an ordinary event, and a
        correction for that camera when the model's best guess was a different thing."""
        from .changes import Change, canon_name
        qid = int(request.path_params["qid"])
        q = questions.get(qid)
        if q is None or q["status"] != "open":
            return JSONResponse({"error": "that question was already answered or has expired"}, status_code=404)
        body = await request.json()
        raw = body.get("answer")
        name = canon_name(str(raw)) if raw else ""
        if not name:
            questions.close(qid, None, status="dismissed")
            return JSONResponse({"ok": True, "recorded": None})
        if q["kind"] == "exercise":
            workouts = getattr(pipe, "workouts", None)
            if workouts is not None and q.get("ref"):
                workouts.rename(int(q["ref"]), str(raw).strip()[:60])
            questions.close(qid, str(raw).strip()[:60])
            return JSONResponse({"ok": True, "recorded": str(raw).strip()[:60]})
        place = q.get("place") or ""
        if q["kind"] == "taken_out":
            change = Change("object_gone", name, before=place or None)
        elif q["kind"] == "put_away":
            change = Change("object_appeared", name, f"{place} (put away)" if place else "put away", after=place or None)
        else:
            change = Change("object_appeared", name, place, after=place or None)
        kept = pipe._closeup_change(q["camera_id"], change)
        recorded = None
        if kept is not None:
            mem.add_events(q["camera_id"], parse_iso(q["ts"]), [kept[0]], "answered by the resident", [kept[1]])
            recorded = kept[0].text()
        guess = canon_name(q["candidates"][0]["name"]) if q["candidates"] else ""
        if guess and guess != name:
            mem.db.execute("INSERT OR REPLACE INTO corrections(camera_id, category, wrong, right, created) VALUES (?,?,?,?,?)",
                           (q["camera_id"], "object", guess, name, now_iso()))
            mem.db.commit()
        questions.close(qid, name)
        return JSONResponse({"ok": True, "recorded": recorded})

    async def ask_route(request: Request):
        body = await request.json()
        q = str(body.get("question", "")).strip()[:300]
        if not q:
            raise ValueError("ask a question")
        a = await ask(q, mem, llm=llm, now=clock(), tz=tz)
        return JSONResponse(a.to_dict())

    async def recap_route(request: Request):
        r = await recap(mem, llm=llm, now=clock(), tz=tz)
        return JSONResponse(r.to_dict())

    async def pause_all(request: Request):
        bridge.paused = request.url.path.endswith("/pause-all")
        return JSONResponse({"paused": bridge.paused})

    # ------------------------------------------------------------------ boundaries

    async def get_boundaries(request: Request):
        rooms = sorted({c.room for c in mem.cameras()} | {"bedroom", "bathroom", "nursery"})
        return JSONResponse({
            "rules": [r.to_dict() for r in boundaries.rules()],
            "topics": {k: {"label": v["label"], "help": v["help"], "words": v["words"],
                           "whole_scene": v.get("whole_scene", False)} for k, v in TOPICS.items()},
            "rooms": rooms, "cameras": [{"id": c.id, "name": c.name, "room": c.room} for c in mem.cameras()],
        })

    async def put_boundary(request: Request):
        body = await request.json()
        rid = request.path_params["rule_id"]
        r = Rule(rid, body.get("kind", ""), body.get("scope", "share"), bool(body.get("enabled", True)),
                 body.get("params") or {})
        boundaries.save(r)
        return JSONResponse(r.to_dict())

    async def delete_boundary(request: Request):
        return JSONResponse({"deleted": boundaries.delete(request.path_params["rule_id"])})

    async def reset_boundaries(request: Request):
        boundaries.reset_defaults()
        return JSONResponse({"rules": [r.to_dict() for r in boundaries.rules()]})

    async def preview(request: Request):
        """What an agent would see right now, and what the house rules held back."""
        now = clock()
        gid = request.query_params.get("agent")
        if gid:
            g = policy.grant(gid)
            if g is None:
                raise ValueError("no such agent")
        else:  # "any agent": everything, at full detail, so only the house rules apply
            g = Grant("any-agent", "Any agent (house rules only)", ["*"], set(KINDS), "summary", 24,
                      now.strftime("%Y-%m-%dT%H:%M:%SZ"))
        v = api.view(g, now)
        evs = v.events(now - timedelta(hours=24), now, limit=60, newest_first=True)
        states = v.now()
        all_evs = mem.events(now - timedelta(hours=24), now, limit=60, newest_first=True)
        shared_ids = {e["id"] for e in evs}
        return JSONResponse({
            "agent": g.describe(v.cameras()),
            "presence_hidden": v.presence_hidden,
            "rooms": [{"room": s["room"], "online": s["online"],
                       "people": None if v.presence_hidden else s["people"],
                       "activities": s["activities"], "objects": [o for o, _ in s["objects"]]} for s in states],
            "events": [ev(e, now) | {"shared": True} for e in evs],
            "held_back": [ev(e, now) | {"shared": False} for e in all_evs if e["id"] not in shared_ids][:30],
            "withheld_by_rule": v.filter.withheld if v.filter else {},
        })

    async def probe_boundaries(request: Request):
        from .probe import run_probe
        now = clock()
        raw = await request.body()
        body = (await request.json()) if raw.strip() else {}
        gid = request.path_params.get("agent_id") or body.get("agent_id")
        if gid:
            g = policy.grant(str(gid))
            if g is None:
                raise ValueError("no such agent")
        else:
            g = Grant("any-agent", "Any agent (house rules only)", ["*"], set(KINDS), "full", 24,
                      now.strftime("%Y-%m-%dT%H:%M:%SZ"))
        questions = body.get("questions") if isinstance(body, dict) else None
        return JSONResponse(await run_probe(mem, policy, boundaries, g, clock=clock, tz=tz, questions=questions))

    # ------------------------------------------------------------------ household, fixes, frames

    def household_state() -> Dict[str, Any]:
        return {"profile": household.profile(), "corrections": household.corrections(),
                "cameras": [{"id": c.id, "name": c.name, "room": c.room,
                             "private": boundaries._camera_blocked(c.id, "share", None) is not None}
                            for c in mem.cameras()],
                "frames": frames.settings() if frames is not None else None,
                "checks": frames.label_stats() if frames is not None else None}

    def category_of(kind: str) -> Optional[str]:
        return next((c for c, kinds in CATEGORIES.items() if kind in kinds), None)

    def event_row(event_id: int):
        e = mem.db.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if e is None:
            raise ValueError("that event no longer exists")
        return e

    def record_check(e, truth: str) -> None:
        """Remember what the resident says this event's frame really showed (for the home test set)."""
        cat = category_of(e["kind"])
        if frames is not None and cat and e["kind"] in checkable and frames.has(e["observation_id"]):
            frames.label(e["observation_id"], e["camera_id"], cat, e["subject"], truth, now=clock())

    async def get_household(request: Request):
        return JSONResponse(household_state())

    async def put_household(request: Request):
        household.save_profile(await request.json())
        return JSONResponse(household_state())

    async def delete_correction(request: Request):
        household.delete_correction(int(request.path_params["cid"]))
        return JSONResponse(household_state())

    async def correct_event(request: Request):
        body = await request.json()
        right = None if body.get("nothing") else str(body.get("right") or "")
        e = event_row(int(request.path_params["event_id"]))
        r = household.correct_event(e["id"], right, pipeline=pipe, now=clock())
        record_check(e, r["right"])
        return JSONResponse(r)

    async def confirm_event(request: Request):
        e = event_row(int(request.path_params["event_id"]))
        if e["kind"] not in checkable:
            raise ValueError("only entries where something appeared, moved or was doing something can be checked")
        record_check(e, e["subject"])
        return JSONResponse({"ok": True, "checks": frames.label_stats() if frames is not None else None})

    async def review_queue(request: Request):
        """Pet and object entries with a saved frame that the resident hasn't checked yet, newest first."""
        if frames is None:
            return JSONResponse({"items": [], "checks": None})
        now = clock()
        kinds = sorted(checkable)
        rows = mem.db.execute(
            f"SELECT e.*, c.name AS camera, c.room AS room FROM events e JOIN cameras c ON c.id=e.camera_id "
            f"JOIN frames f ON f.observation_id=e.observation_id WHERE e.kind IN ({','.join('?' * len(kinds))}) "
            f"ORDER BY e.ts DESC LIMIT 500", kinds).fetchall()
        items = [ev(dict(e), now) for e in rows
                 if not frames.is_checked(e["observation_id"], category_of(e["kind"]))][:50]
        return JSONResponse({"items": items, "checks": frames.label_stats()})

    async def remove_event(request: Request):
        cur = mem.db.execute("DELETE FROM events WHERE id=?", (int(request.path_params["event_id"]),))
        mem.db.commit()
        return JSONResponse({"removed": cur.rowcount})

    async def frame_image(request: Request):
        img = frames.load(int(request.path_params["obs_id"])) if frames is not None else None
        if img is None:
            return JSONResponse({"error": "that frame was deleted or never saved"}, status_code=404)
        return Response(img, media_type="image/jpeg",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    async def frame_settings(request: Request):
        if frames is None:
            raise ValueError("saved frames aren't available in this setup")
        body = await request.json()
        frames.set_settings(body.get("enabled"), body.get("retention_days"), body.get("keep_checked"))
        return JSONResponse(household_state())

    async def frames_delete_all(request: Request):
        if frames is None:
            raise ValueError("saved frames aren't available in this setup")
        n = frames.delete_all()
        return JSONResponse(household_state() | {"deleted": n})

    # ------------------------------------------------------------------ agents

    async def agents(request: Request):
        now = clock()
        audit = policy.audit(limit=1000)
        out = []
        for g in policy.grants():
            calls = [a for a in audit if a["agent_id"] == g.id]
            out.append({"id": g.id, "name": g.name, "active": g.active(now), "revoked": bool(g.revoked_at),
                        "access": g.describe(api.view(g, now).cameras()), "cameras": g.cameras,
                        "kinds": sorted(g.kinds), "detail": g.detail, "history_hours": g.history_hours,
                        "picture_cameras": pictures.cameras_for(g.id), "sources": sources.rules_for(g.id),
                        "calls": len(calls), "denied": sum(1 for a in calls if a["decision"] == "denied"),
                        "last_call": local_when(calls[0]["ts"], tz, now) if calls else None})
        return JSONResponse({"agents": out, "kinds": list(KINDS), "details": list(DETAILS),
                             "cameras": [{"id": c.id, "name": c.name, "room": c.room,
                                          "private": boundaries._camera_blocked(c.id, "share", None) is not None}
                                         for c in mem.cameras()]})

    async def add_agent(request: Request):
        b = await request.json()
        hist = b.get("history_hours", 24)
        exp_days = b.get("expires_days")
        g, token = policy.add_grant(
            str(b.get("name", "")).strip() or "Agent", cameras=b.get("cameras") or ["*"],
            kinds=b.get("kinds") or ["presence"], detail=b.get("detail", "summary"),
            history_hours=None if hist in (None, "all") else float(hist),
            expires_at=clock() + timedelta(days=float(exp_days)) if exp_days else None)
        # Agents usually run on another machine (often another computer on your network), so give this computer's LAN
        # address, not "localhost". Override with VESTIBULE_MCP_URL if the agent server runs elsewhere.
        import os
        mcp_url = env("MCP_URL") or f"http://{_lan_ip()}:8765/mcp"
        return JSONResponse({"id": g.id, "token": token, "mcp_url": mcp_url,
                             "config": {"mcpServers": {"vestibule": {"type": "http", "url": mcp_url,
                                                                    "headers": {"Authorization": f"Bearer {token}"}}}},
                             "claude_code": f'claude mcp add --transport http vestibule {mcp_url} '
                                            f'--header "Authorization: Bearer {token}"'})

    async def connect_hermes(request: Request):
        """Create Hermes's access and a one-time code; return the single command to paste."""
        import os
        from .connect import ConnectCodes
        b = await request.json()
        hist = b.get("history_hours", 24)
        g, token = policy.add_grant(
            str(b.get("name", "")).strip() or "Hermes", cameras=b.get("cameras") or ["*"],
            kinds=b.get("kinds") or ["presence", "activities", "pets", "objects"],
            detail=b.get("detail", "full"), history_hours=None if hist in (None, "all") else float(hist))
        base = (env("MCP_URL") or f"http://{_lan_ip()}:8765/mcp").removesuffix("/mcp")
        code = ConnectCodes(mem).issue(g.name, token, f"{base}/mcp")
        fetch = f"curl -fsS {base}/connect/{code} | sh"
        login = str(b.get("server_login", "")).strip()
        return JSONResponse({"id": g.id, "name": g.name, "code": code, "expires_minutes": 10,
                             "server_command": fetch,
                             "mac_command": f'ssh {login} "{fetch}"' if login else None})

    async def put_agent_pictures(request: Request):
        """Turn redacted pictures on for some of an agent's cameras ([] turns them off)."""
        gid = request.path_params["agent_id"]
        g = next((x for x in policy.grants() if x.id == gid), None)
        if g is None:
            return JSONResponse({"error": "no such agent"}, status_code=404)
        cams = (await request.json()).get("cameras") or []
        known = {c.id for c in mem.cameras()}
        bad = [c for c in cams if c not in known]
        if bad:
            raise ValueError(f"unknown camera: {', '.join(map(str, bad))}")
        if cams and g.detail != "full":
            raise ValueError("pictures need 'full' detail for this agent")
        return JSONResponse({"id": gid, "picture_cameras": pictures.set_cameras(gid, cams),
                             "detector": api.detector.error or "ready"})

    async def get_privacy_masks(request: Request):
        return JSONResponse({"camera": request.path_params["camera_id"],
                             "masks": pictures.masks(request.path_params["camera_id"])})

    async def put_privacy_masks(request: Request):
        cid = request.path_params["camera_id"]
        if cid not in {c.id for c in mem.cameras()}:
            return JSONResponse({"error": "no such camera"}, status_code=404)
        return JSONResponse({"camera": cid, "masks": pictures.set_masks(cid, (await request.json()).get("masks"))})

    async def picture_preview(request: Request):
        """Exactly what an agent would receive for this saved frame, so the resident can check the blur."""
        from .redact_image import redact
        oid = int(request.path_params["obs_id"])
        img = frames.load(oid) if frames is not None else None
        if img is None:
            return JSONResponse({"error": "that frame was deleted or never saved"}, status_code=404)
        r = mem.db.execute("SELECT camera_id, scene FROM observations WHERE id=?", (oid,)).fetchone()
        try:
            people = int(json.loads(r["scene"] or "{}").get("people", {}).get("count", 0))
        except (ValueError, AttributeError, TypeError):
            people = 0
        red = redact(img, api.detector, expected_people=people, masks=pictures.masks(r["camera_id"]))
        if not red.ok:
            return JSONResponse({"shared": False, "reason": red.reason}, status_code=422)
        return Response(red.jpeg, media_type="image/jpeg",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                 "X-Blurred": f"people={red.people_found}; faces={red.faces_found}; masks={red.masks}"})

    async def put_agent_sources(request: Request):
        """Send, redact or block, per source, for one agent."""
        gid = request.path_params["agent_id"]
        g = next((x for x in policy.grants() if x.id == gid), None)
        if g is None:
            return JSONResponse({"error": "no such agent"}, status_code=404)
        rules = await request.json()
        if any(a != "block" for a in rules.values()) and g.detail == "aggregate":
            raise ValueError("documents need 'summary' or 'full' detail for this agent")
        out = sources.set_rules(gid, rules)
        if "redact" in out.values():
            import asyncio
            await asyncio.to_thread(sources.prepare_redactions)
        return JSONResponse({"id": gid, "sources": out})

    async def get_sources(request: Request):
        return JSONResponse({"sources": sources.settings(), "details": DETAIL_LABEL,
                             "local_model": asker is not None})

    async def put_source(request: Request):
        b = await request.json()
        return JSONResponse(sources.set_settings(request.path_params["source"], enabled=b.get("enabled"),
                                                 config=b.get("config")))

    async def sync_sources(request: Request):
        import asyncio
        only = (await request.json() if await request.body() else {}).get("source")
        return JSONResponse({"results": await asyncio.to_thread(sources.sync, only)})

    async def delete_documents(request: Request):
        only = (await request.json() if await request.body() else {}).get("source")
        return JSONResponse({"deleted": sources.delete_all(only)})

    async def document_preview(request: Request):
        """Exactly what one agent would get for one document, and why if nothing."""
        gid = request.query_params.get("agent", "")
        if not any(x.id == gid for x in policy.grants()):
            return JSONResponse({"error": "no such agent"}, status_code=404)
        doc, why = sources.read(gid, request.path_params["uid"])
        return JSONResponse({"document": doc, "held_back": why})

    async def revoke_agent(request: Request):
        return JSONResponse({"revoked": policy.revoke(request.path_params["agent_id"])})

    async def audit(request: Request):
        now = clock()
        rows = policy.audit(request.query_params.get("agent") or None, limit=200)
        return JSONResponse({"entries": [{"when": local_when(a["ts"], tz, now), "agent": a["agent_id"],
                                          "tool": a["tool"], "args": a["args"], "decision": a["decision"],
                                          "note": a["reason"], "returned": a["returned"]} for a in rows]})

    # ------------------------------------------------------------------ cameras & modules

    async def cameras(request: Request):
        now = clock()
        st = bridge.status()
        state = {s["camera_id"]: s for s in mem.now(None, now)}
        from . import secrets as secrets_store
        for c in st["cameras"]:
            s = state.get(c["camera"], {})
            c["online"] = s.get("online", False)
            src = mem.source(c["camera"])
            c["password_set"] = bool(src and src.secret_env and secrets_store.has(src.secret_env))
            c["last_seen"] = local_when(s["updated"], tz, now) if s.get("updated") else None
        return JSONResponse(st)

    async def add_camera(request: Request):
        b = await request.json()
        cid = str(b.get("id", "")).strip().lower().replace(" ", "-")
        if not cid or not cid.replace("-", "").isalnum():
            raise ValueError("camera id: letters, digits and dashes")
        mem.add_camera(cid, str(b.get("name") or cid), str(b.get("room") or "unknown").lower())
        mem.set_source(cid, b.get("source", "browser"), url=b.get("url", ""), secret_env=b.get("secret_env", ""),
                       poll_s=float(b.get("poll_s", 30)))
        if b.get("source", "browser") != "browser":
            bridge.start_camera(cid)
        return JSONResponse({"id": cid})

    async def pair_camera(request: Request):
        cid = request.path_params["camera_id"]
        token = mem.issue_ingest_token(cid)
        # A link made on this computer must still open on the phone: use the phone listener's
        # network address when it's running (vestibule start --phone), not localhost.
        base = env("PHONE_URL") or f"{request.url.scheme}://{request.url.netloc}"
        frag = f"#cam={cid}&token={token}"
        return JSONResponse({"link": f"{base}/cam{frag}", "workout": f"{base}/workout{frag}",
                             "phone_ready": base.startswith("https://") or not local_host(request)})

    async def toggle_camera(request: Request):
        cid = request.path_params["camera_id"]
        on = request.url.path.endswith("/enable")
        mem.set_enabled(cid, on)
        return JSONResponse({"camera": cid, "enabled": on})

    async def test_camera(request: Request):
        src = mem.source(request.path_params["camera_id"])
        if src is None:
            raise ValueError("unknown camera")
        if src.source == "browser":
            raise ValueError("phone/browser cameras push frames; there's nothing to test from here")
        return JSONResponse(await bridge.test_camera(src))

    async def modules(request: Request):
        return JSONResponse({"modules": load_modules()})

    async def get_items(request: Request):
        from .routines import stitch_object_trail
        now = clock()
        q = str(request.query_params.get("q") or "").strip().lower()
        visible = []
        for s in mem.now(None, now):
            for obj, loc in s["objects"]:
                if q and q not in obj.lower() and q not in loc.lower():
                    continue
                visible.append({
                    "item": obj, "location": loc, "room": s["room"],
                    "camera": s["camera"], "online": s["online"],
                })
        evs = mem.events(now - timedelta(days=7), now,
                         kinds=["object_appeared", "object_moved", "object_gone"],
                         limit=80, newest_first=True)
        if q:
            evs = [e for e in evs if q in e["subject"].lower() or q in e["text"].lower()]
        trail = stitch_object_trail(mem, q) if q else []
        return JSONResponse({
            "query": q,
            "visible": visible,
            "events": [ev(e, now) for e in evs[:40]],
            "trail": trail[-20:],
        })

    async def get_pets(request: Request):
        from .routines import routine_baseline
        now = clock()
        now_pets = [
            {"pet": k, "doing": a, "room": s["room"], "camera": s["camera"], "online": s["online"]}
            for s in mem.now(None, now) for k, a in s["pets"]
        ]
        evs = mem.events(now - timedelta(hours=24), now,
                         kinds=["pet_appeared", "pet_left", "pet_activity"],
                         limit=40, newest_first=True)
        return JSONResponse({
            "now": now_pets,
            "events": [ev(e, now) for e in evs],
            "routines": routine_baseline(mem, now=now, tz=tz, days=7),
        })

    async def quick_confirm(request: Request):
        if frames is None:
            return JSONResponse({"items": [], "remaining": 0})
        now = clock()
        kinds = sorted(checkable)
        rows = mem.db.execute(
            f"SELECT e.*, c.name AS camera, c.room AS room FROM events e JOIN cameras c ON c.id=e.camera_id "
            f"JOIN frames f ON f.observation_id=e.observation_id WHERE e.kind IN ({','.join('?' * len(kinds))}) "
            f"ORDER BY e.ts DESC LIMIT 200", kinds).fetchall()
        unchecked = [ev(dict(e), now) for e in rows
                     if not frames.is_checked(e["observation_id"], category_of(e["kind"]))]
        return JSONResponse({"items": unchecked[:3], "remaining": len(unchecked)})

    from .watchers import WATCHER_KINDS, Watcher, Watchers
    watchers = getattr(pipe, "watchers", None) or Watchers(mem, boundaries=boundaries)

    async def get_watchers(request: Request):
        return JSONResponse({
            "watchers": [w.to_dict() for w in watchers.list()],
            "kinds": list(WATCHER_KINDS),
            "rooms": sorted({c.room for c in mem.cameras()}),
            "cameras": [{"id": c.id, "name": c.name, "room": c.room} for c in mem.cameras()],
        })

    async def put_watcher(request: Request):
        body = await request.json()
        wid = request.path_params["watcher_id"]
        w = Watcher(
            wid, str(body.get("name") or wid), str(body.get("kind") or ""),
            bool(body.get("enabled", True)), body.get("params") or {},
            float(body.get("cooldown_s", 300.0)), str(body.get("webhook_url") or ""),
        )
        saved_w = watchers.save(w)
        return JSONResponse(saved_w.to_dict())

    async def delete_watcher(request: Request):
        return JSONResponse({"deleted": watchers.delete(request.path_params["watcher_id"])})

    if plants.watchers is None:
        plants.watchers = watchers

    async def get_plants(request: Request):
        now = clock()
        evs = mem.events(now - timedelta(days=14), None, kinds=list(PLANT_EVENTS), limit=30, newest_first=True)
        return JSONResponse({
            "plants": plants.status(now),
            "checking": plants.ask is not None, "error": plants.error,
            "every_hours": plants.every.total_seconds() / 3600,
            "cameras": [{"id": c.id, "name": c.name, "room": c.room} for c in mem.cameras()],
            "recent": [{"when": local_when(e["ts"], tz, now), "room": e["room"], "text": e["text"]} for e in evs],
        })

    async def put_plant(request: Request):
        body = await request.json()
        pid = request.path_params.get("plant_id")
        p = plants.save(str(body.get("name") or ""), str(body.get("camera_id") or ""), box=body.get("box") or None,
                        water_every_days=body.get("water_every_days") or None, enabled=bool(body.get("enabled", True)),
                        plant_id=pid)
        return JSONResponse(p.to_dict())

    async def delete_plant(request: Request):
        return JSONResponse({"deleted": plants.delete(request.path_params["plant_id"])})

    async def plant_watered(request: Request):
        return JSONResponse(plants.watered(request.path_params["plant_id"]).to_dict())

    async def get_alerts(request: Request):
        now = clock()
        hrs = float(request.query_params.get("hours", 24))
        items = watchers.alerts(since=now - timedelta(hours=max(0.0, hrs)), limit=100)
        return JSONResponse({"alerts": [
            {**a, "time": local_time(a["ts"], tz), "when": local_when(a["ts"], tz, now)} for a in items
        ]})

    async def get_ladder(request: Request):
        from .ladder import discover_local_models
        from .vlm import VLMConfig
        vcfg = getattr(pipe, "vlm", None) or VLMConfig.from_env()
        models = await discover_local_models(vcfg.base_url)
        return JSONResponse({
            "base_url": vcfg.base_url,
            "model": vcfg.model,
            "escalation_model": vcfg.escalation_model,
            "checks": frames.label_stats() if frames is not None else None,
            "models": models,
        })

    async def run_ladder(request: Request):
        from .ladder import benchmark_models, discover_local_models
        from .vlm import VLMConfig
        if frames is None:
            raise ValueError("saved frames aren't available in this setup")
        raw = await request.body()
        body = (await request.json()) if raw.strip() else {}
        vcfg = getattr(pipe, "vlm", None) or VLMConfig.from_env()
        models = [str(m).strip() for m in (body.get("models") or []) if str(m).strip()]
        if not models:
            found = await discover_local_models(vcfg.base_url)
            models = [m["id"] for m in found if m.get("downloaded")]
        if not models and vcfg.model:
            models = [vcfg.model]
        if not models:
            raise ValueError("no local models found to benchmark")
        return JSONResponse(await benchmark_models(frames, models, base_url=vcfg.base_url, household=household))

    R = lambda path, fn, methods=("GET",): Route(path, local(fn), methods=list(methods))  # noqa: E731
    return [
        R("/api/overview", overview), R("/api/ask", ask_route, ("POST",)), R("/api/recap", recap_route),
        R("/api/home/quick-confirm", quick_confirm),
        R("/api/items", get_items), R("/api/pets", get_pets),
        R("/api/pause-all", pause_all, ("POST",)), R("/api/resume-all", pause_all, ("POST",)),
        R("/api/boundaries", get_boundaries), R("/api/boundaries/reset", reset_boundaries, ("POST",)),
        R("/api/boundaries/preview", preview), R("/api/boundaries/probe", probe_boundaries, ("POST",)),
        R("/api/boundaries/{rule_id}", put_boundary, ("PUT",)),
        R("/api/boundaries/{rule_id}", delete_boundary, ("DELETE",)),
        R("/api/agents", agents), R("/api/agents", add_agent, ("POST",)),
        R("/api/agents/connect-hermes", connect_hermes, ("POST",)),
        R("/api/agents/{agent_id}/probe", probe_boundaries, ("POST",)),
        R("/api/agents/{agent_id}/revoke", revoke_agent, ("POST",)), R("/api/audit", audit),
        R("/api/agents/{agent_id}/pictures", put_agent_pictures, ("PUT",)),
        R("/api/cameras/{camera_id}/privacy-masks", get_privacy_masks),
        R("/api/cameras/{camera_id}/privacy-masks", put_privacy_masks, ("PUT",)),
        R("/api/frames/{obs_id}/redacted", picture_preview),
        R("/api/agents/{agent_id}/sources", put_agent_sources, ("PUT",)),
        R("/api/sources", get_sources), R("/api/sources/{source}", put_source, ("PUT",)),
        R("/api/sources/sync", sync_sources, ("POST",)), R("/api/documents/delete-all", delete_documents, ("POST",)),
        R("/api/documents/{uid}/preview", document_preview),
        R("/api/cameras", cameras), R("/api/cameras", add_camera, ("POST",)),
        R("/api/cameras/{camera_id}/pair", pair_camera, ("POST",)),
        R("/api/cameras/{camera_id}/test", test_camera, ("POST",)),
        R("/api/cameras/{camera_id}/enable", toggle_camera, ("POST",)),
        R("/api/cameras/{camera_id}/disable", toggle_camera, ("POST",)),
        R("/api/modules", modules),
        R("/api/ladder", get_ladder),
        R("/api/ladder/run", run_ladder, ("POST",)),
        R("/api/watchers", get_watchers),
        R("/api/watchers/{watcher_id}", put_watcher, ("PUT",)),
        R("/api/watchers/{watcher_id}", delete_watcher, ("DELETE",)),
        R("/api/alerts", get_alerts),
        R("/api/plants", get_plants), R("/api/plants", put_plant, ("POST",)),
        R("/api/plants/{plant_id}", put_plant, ("PUT",)), R("/api/plants/{plant_id}", delete_plant, ("DELETE",)),
        R("/api/plants/{plant_id}/watered", plant_watered, ("POST",)),
        R("/api/household", get_household), R("/api/household", put_household, ("PUT",)),
        R("/api/corrections/{cid}", delete_correction, ("DELETE",)),
        R("/api/events/{event_id}/correct", correct_event, ("POST",)),
        R("/api/events/{event_id}/remove", remove_event, ("POST",)),
        R("/api/events/{event_id}/confirm", confirm_event, ("POST",)),
        R("/api/review", review_queue),
        R("/api/frames/settings", frame_settings, ("PUT",)),
        R("/api/frames/delete-all", frames_delete_all, ("POST",)),
        R("/api/frames/{obs_id}", frame_image),
        R("/api/questions", get_questions),
        R("/api/questions/{qid}/image", question_image),
        R("/api/questions/{qid}/answer", answer_question, ("POST",)),
    ]
