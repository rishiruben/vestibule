"""Resident API: what the Vestibule app (served at /) uses. Only for the resident: this machine, or a
device they signed in (devices.py).

The resident sees everything Vestibule recorded. Agents see what their grant allows, minus the
house rules. "Seen as" that agent, the app shows exactly the difference.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import qr
from .app_api import guard
from .ask import ask, exact, follow_ups, local_time, local_when
from .asking import follows
from .boundaries import TOPICS, Rule
from .household import CATEGORIES
from .house import House, local_host
from .memory import parse_iso, utc_iso
from .names import env
from .policy import DETAILS, KINDS, Grant
from .telling import Tell, Unclear, plainly


def _lan_ip() -> str:
    """This computer's address on the home network (no packets are sent)."""
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("10.255.255.255", 1))
            return sk.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def agent_url() -> str:
    """Where agents connect. They often run on another computer, so it's this one's address on the home
    network, not "localhost". VESTIBULE_MCP_URL overrides it."""
    return env("MCP_URL") or f"http://{_lan_ip()}:8765/mcp"


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resident_routes(house: House) -> List[Route]:
    bridge, policy, boundaries, llm, clock = house.bridge, house.policy, house.boundaries, house.llm, house.clock
    mem, tz, pipe, frames = house.memory, house.tz, house.pipe, house.frames
    household, pictures, sources, plants = house.household, house.pictures, house.sources, house.plants
    api, questions, watchers, asker = house.api, house.questions, house.watchers, house.text_asker
    from .plants import EVENT_KINDS as PLANT_EVENTS
    fixable = {k for kinds in CATEGORIES.values() for k in kinds}
    checkable = fixable - {"pet_left", "object_gone"}  # the thing is in the frame (not a frame of it missing)

    def local(fn):
        return guard(house, fn)

    def ev(e: Dict[str, Any], now: datetime) -> Dict[str, Any]:
        return {"id": e["id"], "ts": e["ts"], "time": local_time(e["ts"], tz), "when": local_when(e["ts"], tz, now),
                "room": e["room"], "camera": e["camera"], "kind": e["kind"], "text": e["text"],
                "subject": e["subject"], "fixable": e["kind"] in fixable, "checkable": e["kind"] in checkable,
                "frame": e["observation_id"] if frames is not None and frames.has(e["observation_id"]) else None}

    # ------------------------------------------------------------------ home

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
        if body.get("as"):          # what that agent would answer, through its own access. Nothing is logged
            from .receipts import refusal
            g = policy.grant(str(body["as"]))
            if g is None:
                raise ValueError("no such agent")
            r = await house.tryout.ask_home(g, q)
            return JSONResponse({"answer": r.get("answer", ""), "refused": "" if r["ok"] else refusal(r["error"], r), "sources": r.get("sources", []),
                                 "held": house.receipts.held_words(r.get("_held", []), clock()), "warnings": r.get("warnings", []), **r.get("_shape", {})})
        now, names = clock(), house.pet_names()
        alert = house.wants_alert(q, now)
        if alert is not None:
            return JSONResponse({"alert": alert})
        # "And yesterday?" leans on the question before it: the page sends the chain along, and gets it back.
        after = [str(x)[:300] for x in body.get("after") or [] if isinstance(x, str)][-6:]
        # How something looks at this moment isn't in the record. A camera can show it.
        if not after or follows(q) is None:
            look = house.looks.about(q, now)
            if look is not None and (look["first"] or exact(q, mem, now, tz, names, after) is None):
                return JSONResponse({"look": look, "chain": [q], "next": []})
        a = await ask(q, mem, llm=llm, now=now, tz=tz, names=names, after=after)
        chain = [*after, q] if after and follows(q) is not None else [q]
        return JSONResponse({**a.to_dict(), "chain": chain, "next": (house.looks.offer(a.text, now) if a.source == "record" and a.intent in ("now", "where") else follow_ups(a, chain, mem, now, tz, names)) + house.alert_for(chain[0], a, now)})

    # ------------------------------------------------------------------ boundaries

    async def get_boundaries(request: Request):
        rooms = sorted({c.room for c in mem.cameras()} | {"bedroom", "bathroom", "nursery"})
        return JSONResponse({
            "rules": [r.to_dict() for r in boundaries.rules()],
            "topics": {k: {"label": v["label"], "help": v["help"], "words": v["words"],
                           "whole_scene": v.get("whole_scene", False)} for k, v in TOPICS.items()},
            "rooms": rooms, "cameras": [{"id": c.id, "name": c.name, "room": c.room} for c in mem.cameras()],
            "held_today": held_today(), "still_tell": still_tell(),
        })

    def still_tell() -> List[Dict[str, str]]:
        """With "whether anyone is home" kept from everyone: the agents that could work it out all the same."""
        if not any(r.kind == "empty_home" for r in boundaries.rules(enabled_only=True)):
            return []
        now = clock()
        return [{"id": g.id, "name": g.name} for g in policy.grants() if g.active(now) and house.agent_could_tell(g, now)["state"] in ("yes", "partly")]

    def held_today() -> Dict[str, int]:
        """How often each rule kept something from an agent since midnight."""
        out: Dict[str, int] = {}
        for r in mem.db.execute("SELECT held FROM audit WHERE ts >= ? AND held != '[]'", (utc_iso(house.day0()),)):
            for rid in {h["rule"] for h in json.loads(r["held"])}:
                out[rid] = out.get(rid, 0) + 1
        return out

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

    async def probe_boundaries(request: Request):
        from .probe import run_probe
        now = clock()
        raw = await request.body()
        body = (await request.json()) if raw.strip() else {}
        gid = body.get("agent_id") if isinstance(body, dict) else None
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
        counts = policy.counts()
        out = []
        for g in policy.grants():
            n = counts.get(g.id, {"calls": 0, "denied": 0, "last": None})
            out.append({"id": g.id, "name": g.name, "active": g.active(now), "revoked": bool(g.revoked_at),
                        "access": g.describe(api.view(g, now).cameras()), "cameras": g.cameras,
                        "kinds": sorted(g.kinds), "detail": g.detail, "history_hours": g.history_hours,
                        "picture_cameras": pictures.cameras_for(g.id), "sources": sources.rules_for(g.id),
                        "calls": n["calls"], "denied": n["denied"],
                        "last_call": local_when(n["last"], tz, now) if n["last"] else None})
        return JSONResponse({"agents": out, "kinds": list(KINDS), "details": list(DETAILS),
                             "cameras": [{"id": c.id, "name": c.name, "room": c.room,
                                          "private": boundaries._camera_blocked(c.id, "share", None) is not None}
                                         for c in mem.cameras()]})

    async def add_agent(request: Request):
        b = await request.json()
        hist = b.get("history_hours", 24)
        exp_days = b.get("expires_days")
        g, token = policy.add_grant(
            str(b.get("name", "")).strip()[:60] or "Agent", cameras=b.get("cameras") or ["*"],
            kinds=b.get("kinds") or ["presence"], detail=b.get("detail", "summary"), access=b.get("access"),
            history_hours=None if hist in (None, "all") else float(hist),
            expires_at=clock() + timedelta(days=float(exp_days)) if exp_days else None)
        mcp_url = agent_url()
        return JSONResponse({"id": g.id, "token": token, "mcp_url": mcp_url,
                             "config": {"mcpServers": {"vestibule": {"type": "http", "url": mcp_url,
                                                                    "headers": {"Authorization": f"Bearer {token}"}}}},
                             "claude_code": f'claude mcp add --transport http vestibule {mcp_url} '
                                            f'--header "Authorization: Bearer {token}"'})

    async def connect_hermes(request: Request):
        """Create Hermes's access and a one-time code; return the single command to paste."""
        from .connect import ConnectCodes
        b = await request.json()
        hist = b.get("history_hours", 24)
        g, token = policy.add_grant(
            str(b.get("name", "")).strip()[:60] or "Hermes", cameras=b.get("cameras") or ["*"],
            kinds=b.get("kinds") or ["presence", "activities", "pets", "objects"], access=b.get("access"),
            detail=b.get("detail", "full"), history_hours=None if hist in (None, "all") else float(hist))
        base = agent_url().removesuffix("/mcp")
        code = ConnectCodes(mem).issue(g.name, token, f"{base}/mcp")
        fetch = f"curl -fsS {base}/connect/{code} | sh"
        login = str(b.get("server_login", "")).strip()
        return JSONResponse({"id": g.id, "name": g.name, "code": code, "expires_minutes": 10,
                             "server_command": fetch,
                             "mac_command": f'ssh {login} "{fetch}"' if login else None})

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

    async def get_sources(request: Request):
        from .text_redact import DETAIL_LABEL
        from . import secrets as secrets_store
        import os
        rows, now = sources.settings(), clock()
        for s in rows.values():
            s["synced"] = house.when(s["last_sync"], now)
        rows["gmail"]["password_set"] = bool(os.environ.get("VESTIBULE_IMAP_PASSWORD")) or secrets_store.has("VESTIBULE_IMAP")
        return JSONResponse({"sources": rows, "details": DETAIL_LABEL, "local_model": asker is not None})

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

    # ------------------------------------------------------------------ cameras & modules

    async def cameras(request: Request):
        now = clock()
        st = bridge.status()
        state = {s["camera_id"]: s for s in mem.now(None, now)}
        from . import secrets as secrets_store
        for c in st["cameras"]:
            s = state.get(c["camera"], {})
            c["online"] = s.get("online", False)
            c["looking"] = not c["online"] and bridge.looking(c["camera"])
            src = mem.source(c["camera"])
            c["password_set"] = bool(src and src.secret_env and secrets_store.has(src.secret_env))
            c["last_seen"] = local_when(s["updated"], tz, now) if s.get("updated") else None
        return JSONResponse(st)

    async def add_camera(request: Request):
        """A new camera. The id comes from its name unless one is given; an existing camera is never replaced."""
        b = await request.json()
        name = str(b.get("name") or b.get("id") or "").strip()[:60]
        cid = re.sub(r"[^a-z0-9]+", "-", str(b.get("id") or name).lower()).strip("-")[:40]
        if not cid:
            raise ValueError("give the camera a name")
        if mem.camera(cid) is not None:
            if b.get("id"):
                raise ValueError(f"there's already a camera called {mem.camera(cid).name}")
            cid = next(f"{cid}-{n}" for n in range(2, 1000) if mem.camera(f"{cid}-{n}") is None)
        source, url = b.get("source", "browser"), str(b.get("url", "")).strip()
        if source != "browser":
            from .privacy import is_local_url
            if url and "://" not in url:
                url = "http://" + url
            if not is_local_url(url):
                raise ValueError("the camera's address must be on your home network, like 192.168.1.50")
        mem.add_camera(cid, name or cid, re.sub(r"\s+", " ", str(b.get("room") or "")).strip().lower()[:40] or "unknown")
        try:
            mem.set_source(cid, source, url=url, secret_env=b.get("secret_env", ""), poll_s=float(b.get("poll_s", 30)))
        except ValueError:
            mem.db.execute("DELETE FROM cameras WHERE id=?", (cid,))
            mem.db.commit()
            raise
        if source != "browser":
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
                             "qr": qr.svg(f"{base}/cam{frag}"), "workout_qr": qr.svg(f"{base}/workout{frag}"),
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

    from .watchers import WATCHER_KINDS, Watcher

    async def get_watchers(request: Request):
        now, names = clock(), house.pet_names()
        went: Dict[str, List[str]] = {}
        for r in mem.db.execute("SELECT watcher_id, ts FROM alerts WHERE ts >= ? ORDER BY ts", (utc_iso(now - timedelta(days=7)),)):
            went.setdefault(r["watcher_id"], []).append(r["ts"])
        return JSONResponse({
            "watchers": [{**w.to_dict(), "words": Tell.load(w.params).words(names) if w.kind == "told" else "",
                          "went": len(went.get(w.id, [])), "last": local_when(went[w.id][-1], tz, now) if w.id in went else ""} for w in watchers.list()],
            "ideas": house.alert_ideas(now),
            "kinds": list(WATCHER_KINDS),
            "rooms": sorted({c.room for c in mem.cameras()}),
            "cameras": [{"id": c.id, "name": c.name, "room": c.room} for c in mem.cameras()],
        })

    async def read_alert(request: Request):
        """What a sentence would mean as an alert, while it's being typed. Nothing is saved."""
        text = str((await request.json()).get("text") or "").strip()[:200]
        try:
            return JSONResponse(house.alert(text, clock()))
        except Unclear as u:
            return JSONResponse({"sentence": text, "unclear": str(u)})

    async def put_watcher(request: Request):
        body = await request.json()
        wid = request.path_params["watcher_id"]
        old = watchers.get(wid)
        if body.get("kind") == "told" or (old is not None and old.kind == "told"):
            text = str(body.get("sentence") or "").strip()[:200]
            if not text and (old is None or old.kind != "told"):
                raise ValueError("say what you want to hear about")
            a = house.alert(text, clock()) if text else None
            on = bool(body.get("enabled", old.enabled if old is not None else True))
            params = {**a["params"], "sentence": plainly(text)} if a else old.params
            if a or (on and not old.enabled):             # it isn't about what came before
                params = {**params, "since": utc_iso(clock())}
            hook = str(body["webhook_url"] or "") if "webhook_url" in body else old.webhook_url if old else ""
            w = watchers.save(Watcher(wid, a["words"] if a else old.name, "told", on, params, 300.0, hook))
            return JSONResponse({**w.to_dict(), "words": w.name})
        w = Watcher(
            wid, str(body.get("name") or wid), str(body.get("kind") or ""),
            bool(body.get("enabled", True)), body.get("params") or {},
            float(body.get("cooldown_s", 300.0)), str(body.get("webhook_url") or ""),
        )
        saved_w = watchers.save(w)
        return JSONResponse(saved_w.to_dict())

    async def delete_watcher(request: Request):
        return JSONResponse({"deleted": watchers.delete(request.path_params["watcher_id"])})

    async def get_plants(request: Request):
        now = clock()
        evs = mem.events(now - timedelta(days=14), None, kinds=list(PLANT_EVENTS), limit=30, newest_first=True)
        return JSONResponse({
            "plants": plants.status(now), "now": utc_iso(now),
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
            {**a, "text": house.named(a["text"]), "time": local_time(a["ts"], tz), "when": local_when(a["ts"], tz, now),
             "date": parse_iso(a["ts"]).astimezone(tz).strftime("%Y-%m-%d")} for a in items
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
        R("/api/ask", ask_route, ("POST",)),
        R("/api/boundaries", get_boundaries), R("/api/boundaries/reset", reset_boundaries, ("POST",)),
        R("/api/boundaries/probe", probe_boundaries, ("POST",)),
        R("/api/boundaries/{rule_id}", put_boundary, ("PUT",)),
        R("/api/boundaries/{rule_id}", delete_boundary, ("DELETE",)),
        R("/api/agents", agents), R("/api/agents", add_agent, ("POST",)),
        R("/api/agents/connect-hermes", connect_hermes, ("POST",)),
        R("/api/agents/{agent_id}/revoke", revoke_agent, ("POST",)),
        R("/api/cameras/{camera_id}/privacy-masks", get_privacy_masks),
        R("/api/cameras/{camera_id}/privacy-masks", put_privacy_masks, ("PUT",)),
        R("/api/frames/{obs_id}/redacted", picture_preview),
        R("/api/sources", get_sources), R("/api/sources/{source}", put_source, ("PUT",)),
        R("/api/sources/sync", sync_sources, ("POST",)), R("/api/documents/delete-all", delete_documents, ("POST",)),
        R("/api/documents/{uid}/preview", document_preview),
        R("/api/cameras", cameras), R("/api/cameras", add_camera, ("POST",)),
        R("/api/cameras/{camera_id}/pair", pair_camera, ("POST",)),
        R("/api/cameras/{camera_id}/test", test_camera, ("POST",)),
        R("/api/cameras/{camera_id}/enable", toggle_camera, ("POST",)),
        R("/api/cameras/{camera_id}/disable", toggle_camera, ("POST",)),
        R("/api/ladder", get_ladder),
        R("/api/ladder/run", run_ladder, ("POST",)),
        R("/api/watchers", get_watchers), R("/api/alerts/read", read_alert, ("POST",)),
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
