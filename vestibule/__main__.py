"""Resident command line.

  vestibule start [--lan] [--phone] the app (http://localhost:8080) and the agent server, together;
                                    --phone also serves phones on your network over HTTPS (:8443)
  vestibule sample                  a sample home with no cameras (http://localhost:8090)
  vestibule doctor                  check Lemonade, the model and a test frame

  python -m vestibule camera add kitchen "Kitchen cam" kitchen
  python -m vestibule camera add living "Living room" "living room" --source reolink --url http://192.168.1.50 --secret-env VESTIBULE_CAM_LIVING --poll 30
  python -m vestibule camera pair phone --base-url https://192.168.1.20:8080
  python -m vestibule run [--port 8080] [--phone-port 8443]
  python -m vestibule run [--host 0.0.0.0 --port 8080 --tls-cert cert.pem --tls-key key.pem]
  python -m vestibule grant add Hermes --cameras kitchen,living --kinds presence,pets,objects --detail summary --history 24
  python -m vestibule grant list
  python -m vestibule grant revoke hermes
  python -m vestibule audit [--agent hermes]
  python -m vestibule serve --http [--host 127.0.0.1 --port 8765]
  VESTIBULE_AGENT_TOKEN=vst_... python -m vestibule serve --stdio
  python -m vestibule ask "where are my keys?"

The database is VESTIBULE_DB (default ~/.vestibule/vestibule.db, or ./vestibule.db if one is here).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

from .ask import ask
from .llm import LLMConfig
from .memory import Memory
from .names import default_db, env, home_dir
from .policy import DETAILS, KINDS, Policy


DEFAULT_MODEL = "LFM3-VL-2B-GGUF"  # Lemonade's 1.4 GB vision model: fast enough for every camera on a laptop


def _db() -> Memory:
    path = env("DB") or default_db()
    folder = Path(path).parent
    if not folder.exists():
        folder.mkdir(parents=True, mode=0o700)
    return Memory(path)


def _model(mem: Optional[Memory] = None, given: Optional[str] = None) -> str:
    """The model that looks: the one asked for now, else the one chosen in the app, else VLM_MODEL, else ours.
    One asked for by name is remembered. The last choice counts, wherever it was made."""
    if given and mem is not None:
        mem.set_meta("model", given)
    return given or (mem.get_meta("model") if mem is not None else "") or env("VLM_MODEL") or os.environ.get("VLM_MODEL") or DEFAULT_MODEL


def _lemonade(base_url: str, model: str, timeout: float = 4.0) -> Dict[str, Any]:
    """What Lemonade says about itself and the model: {"up", "downloaded", "error"}."""
    import httpx
    root = base_url.rstrip("/").removesuffix("/v1")
    try:
        with httpx.Client(timeout=timeout) as c:
            c.get(root + "/api/v1/health").raise_for_status()
            models = c.get(root + "/api/v1/models", params={"show_all": "true"}).json().get("data", [])
    except Exception as exc:  # noqa: BLE001
        return {"up": False, "downloaded": False, "error": f"{type(exc).__name__}"}
    m = next((x for x in models if x.get("id") == model), None)
    return {"up": True, "downloaded": bool(m and m.get("downloaded", True)), "known": m is not None, "error": ""}


def _start(a) -> int:
    """Run the resident app and the agent (MCP) server as two child processes, stop both together."""
    import signal
    import subprocess
    import time
    from .resident import _lan_ip
    from .vlm import VLMConfig
    base, mem = VLMConfig.from_env().base_url, _db()
    model = _model(mem, a.model)
    lem = _lemonade(base, model)
    if not lem["up"]:
        print(f"! Lemonade isn't answering at {base}. Start it (https://lemonade-server.ai), or the app runs\n"
              "  but can't describe pictures yet.", file=sys.stderr)
    elif not lem["downloaded"]:
        print(f"! The model {model} isn't downloaded yet. The app offers to get it, or run: lemonade pull {model}", file=sys.stderr)
    # Create the database and every table once, before two processes race to set it up.
    from .boundaries import Boundaries
    from .connect import ConnectCodes
    from .frames import FrameStore
    from .household import Household
    from .sources import Sources
    Policy(mem), Boundaries(mem), Household(mem), FrameStore(mem), ConnectCodes(mem), Sources(mem)
    agent_host = "0.0.0.0" if a.lan else "127.0.0.1"
    from . import ports
    a.port = ports.pick(mem, "app", 8080, a.port, "127.0.0.1")
    a.agent_port = ports.pick(mem, "agents", 8765, a.agent_port, agent_host, avoid=(a.port,))
    if a.phone:
        a.phone_port = ports.pick(mem, "phones", 8443, a.phone_port, avoid=(a.port, a.agent_port))
    mem.db.close()
    public = f"http://{_lan_ip() if a.lan else '127.0.0.1'}:{a.agent_port}"
    py = [sys.executable, "-m", "vestibule"]
    # Both processes use the same local model: the app for scenes and answers, the agent server
    # for answers to ask_home and daily_recap (without it they fall back to listing facts).
    # Choosing another one in the app reaches both while they run (models.follow).
    child_env = {**os.environ, "VLM_MODEL": model}
    child_env.setdefault("VESTIBULE_MCP_URL", f"{public}/mcp")      # what the app tells you to paste into an agent
    phone = ["--phone-port", str(a.phone_port)] if a.phone else []
    procs = [subprocess.Popen(py + ["run", "--port", str(a.port)] + phone, env=child_env),
             subprocess.Popen(py + ["serve", "--http", "--host", agent_host, "--port", str(a.agent_port),
                                    "--public-url", public], env=child_env)]
    print(f"\nVestibule is running.\n  Your app:      http://localhost:{a.port}   (only on this computer)\n"
          f"  Agent server:  {public}/mcp   ({'other machines on your network' if a.lan else 'this computer only; add --lan for agents elsewhere'})\n"
          + (f"  Your phone:    https://{_lan_ip()}:{a.phone_port}   (let it in under Settings, Phones and laptops)\n" if a.phone else "")
          + f"  Model:         {model} via Lemonade\nPress Ctrl+C to stop.\n")
    stop = False

    def _stop(*_):
        nonlocal stop
        stop = True
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    code = 0
    while not stop:
        for p in procs:
            if p.poll() is not None:
                print(f"A Vestibule process stopped (exit {p.returncode}); stopping the other.", file=sys.stderr)
                code, stop = p.returncode or 1, True
        time.sleep(0.5)
    for p in procs:
        if p.poll() is None:
            p.terminate()
    for p in procs:
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
    return code


def _sample(argv: List[str]) -> int:
    import runpy
    script = Path(__file__).resolve().parent.parent / "scripts" / "sample_home.py"
    if not script.exists():
        print("The sample home lives in scripts/sample_home.py in the source folder.", file=sys.stderr)
        return 2
    sys.argv = [str(script)] + argv
    runpy.run_path(str(script), run_name="__main__")
    return 0


def _doctor(a) -> int:
    """Check each piece in order and say what to do about the first one that fails."""
    import io
    import time
    from PIL import Image, ImageDraw
    from .privacy import Provenance
    from .vlm import VLMConfig, describe
    ok = True

    def line(good: bool, what: str, fix: str = "") -> None:
        nonlocal ok
        ok = ok and good
        print(f"  {'ok ' if good else 'NO '} {what}" + (f"\n       -> {fix}" if fix and not good else ""))

    print("Vestibule doctor")
    line(sys.version_info >= (3, 11), f"Python {sys.version.split()[0]}", "Vestibule needs Python 3.11 or newer.")
    cfg = VLMConfig.from_env()
    db = env("DB") or default_db()
    a.model = cfg.model = a.model or _model(Memory(db) if Path(db).exists() else None)
    lem = _lemonade(cfg.base_url, a.model)
    line(lem["up"], f"Lemonade at {cfg.base_url}", "Install and start Lemonade: https://lemonade-server.ai")
    if lem["up"]:
        line(lem["downloaded"], f"model {a.model} downloaded", f"lemonade pull {a.model}")
    if ok:
        im = Image.new("RGB", (640, 360), (214, 206, 190))  # a synthetic test picture, not a camera frame
        d = ImageDraw.Draw(im)
        d.rectangle((60, 220, 330, 300), outline=(60, 50, 40), width=6)
        d.ellipse((420, 120, 520, 220), fill=(180, 60, 50))
        buf = io.BytesIO()
        im.save(buf, format="JPEG")
        t = time.monotonic()
        res = asyncio.run(describe(buf.getvalue(), provenance=Provenance.PUBLIC, config=cfg))
        line(res.ok, f"test frame described in {time.monotonic() - t:.1f}s",
             res.error or "the model answered, but not in the expected format")
    line(True, f"database: {db}")
    print("\nAll good. Run: vestibule start" if ok else "\nFix the first NO above, then run vestibule doctor again.")
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="vestibule")
    sub = ap.add_subparsers(dest="cmd", required=True)

    cam = sub.add_parser("camera").add_subparsers(dest="action", required=True)
    ca = cam.add_parser("add"); ca.add_argument("id"); ca.add_argument("name"); ca.add_argument("room")
    ca.add_argument("--source", default="browser", choices=("browser", "snapshot", "reolink"))
    ca.add_argument("--url", default="", help="snapshot URL (snapshot) or camera base URL (reolink); LAN only")
    ca.add_argument("--secret-env", default="", help="env var prefix holding <NAME>_USER / <NAME>_PASSWORD")
    ca.add_argument("--poll", type=float, default=30.0, help="seconds between snapshots")
    cam.add_parser("list")
    cp = cam.add_parser("pair", help="issue a token for a phone/browser camera and print its pairing link")
    cp.add_argument("id"); cp.add_argument("--base-url", default="http://localhost:8080")
    for verb in ("enable", "disable"):
        cam.add_parser(verb).add_argument("id")
    cs = cam.add_parser("secret", help="enter a camera's username and password (hidden; stored in a private file)")
    cs.add_argument("id")
    ct = cam.add_parser("test", help="grab one frame to check the connection (reports size only)")
    ct.add_argument("id")

    gr = sub.add_parser("grant").add_subparsers(dest="action", required=True)
    ga = gr.add_parser("add")
    ga.add_argument("name")
    ga.add_argument("--cameras", default="*", help="comma-separated camera ids, or * for all")
    ga.add_argument("--kinds", default="presence", help=f"comma-separated from: {', '.join(KINDS)}")
    ga.add_argument("--detail", default="summary", choices=DETAILS)
    ga.add_argument("--history", default="24", help="hours of history (0 = live only, 'all' = everything)")
    ga.add_argument("--expires-days", type=float, default=None)
    gr.add_parser("list")
    gv = gr.add_parser("revoke"); gv.add_argument("id")

    au = sub.add_parser("audit"); au.add_argument("--agent"); au.add_argument("--limit", type=int, default=30)

    sv = sub.add_parser("serve")
    mode = sv.add_mutually_exclusive_group(required=True)
    mode.add_argument("--http", action="store_true"); mode.add_argument("--stdio", action="store_true")
    sv.add_argument("--host", default="127.0.0.1"); sv.add_argument("--port", type=int, default=8765)
    sv.add_argument("--public-url", default=None)
    sv.add_argument("--tls-cert", default=None); sv.add_argument("--tls-key", default=None)
    sv.add_argument("--tls-auto", action="store_true", help="generate/reuse a self-signed LAN TLS certificate")

    ak = sub.add_parser("ask"); ak.add_argument("question")

    rn = sub.add_parser("run", help="run the camera bridge + ingest app (phones push frames here)")
    rn.add_argument("--host", default="127.0.0.1"); rn.add_argument("--port", type=int, default=8080)
    rn.add_argument("--tls-cert"); rn.add_argument("--tls-key")
    rn.add_argument("--tls-auto", action="store_true", help="generate/reuse a self-signed LAN TLS certificate")
    rn.add_argument("--phone-port", type=int, default=None,
                    help="also serve phones on your network over HTTPS on this port (certificate made for you)")
    rn.add_argument("--closeup-model", default=None,
                    help="a more capable local vision model for close-ups (e.g. Qwen3-VL-4B-Instruct-GGUF); also turns on "
                         "noticing things put in or taken out of drawers and cabinets (default: VLM_CLOSEUP_MODEL env)")
    rn.add_argument("--no-closeups", action="store_true",
                    help="don't take close-ups of small changes (fewer model calls; small items go unnoticed)")
    rn.add_argument("--vlm-model", default=None, help=f"the model that looks (default: the one you chose in the app, else VLM_MODEL, else {DEFAULT_MODEL})")

    st = sub.add_parser("start", help="run the app and the agent server together")
    st.add_argument("--model", help=f"the model that looks (default: the one you chose in the app, else {DEFAULT_MODEL})")
    st.add_argument("--port", type=int, help="for the app (default: 8080, or the next free one)")
    st.add_argument("--agent-port", type=int, help="for agents (default: 8765, or the next free one)")
    st.add_argument("--lan", action="store_true", help="let agents on other machines on your network connect")
    st.add_argument("--phone", action="store_true", help="also answer on your home network over HTTPS: the app on your phone, phone cameras, workouts")
    st.add_argument("--phone-port", type=int, help="for phones (default: 8443, or the next free one)")
    sub.add_parser("sample", help="a sample home with no cameras (extra options go to scripts/sample_home.py)")
    so = sub.add_parser("sources", help="email, Google Drive and local folders for agents (all blocked until you pick a rule)").add_subparsers(dest="action", required=True)
    so.add_parser("list")
    ss = so.add_parser("set", help="configure a source; secrets go in VESTIBULE_IMAP_PASSWORD or a token file")
    ss.add_argument("source", choices=["gmail", "drive", "files"])
    ss.add_argument("--folder"); ss.add_argument("--host"); ss.add_argument("--user"); ss.add_argument("--mailbox")
    ss.add_argument("--token-file"); ss.add_argument("--days", type=int); ss.add_argument("--keep-days", type=int)
    ss.add_argument("--redact", help="comma list: contacts,accounts,names,addresses,health")
    ss.add_argument("--on", action="store_true"); ss.add_argument("--off", action="store_true")
    sy = so.add_parser("sync", help="fetch new documents now"); sy.add_argument("source", nargs="?")
    sr = so.add_parser("rule", help="what one agent gets from one source")
    sr.add_argument("agent_id"); sr.add_argument("source", choices=["gmail", "drive", "files"])
    sr.add_argument("what", choices=["send", "redact", "block"])
    ha = sub.add_parser("ha", help="Home Assistant link: sensors in, what one agent access allows out").add_subparsers(dest="action", required=True)
    ha.add_parser("status")
    hs = ha.add_parser("set", help="token goes in VESTIBULE_HA_TOKEN")
    hs.add_argument("--url", help="e.g. http://homeassistant.local:8123 (must be on your home network)")
    hs.add_argument("--agent", help="the agent access whose view Home Assistant gets ('' to stop sending)")
    hs.add_argument("--entity", action="append", default=None, metavar="ENTITY=CAMERA[:LABEL]",
                    help="bring an entity in as events in that camera's room; repeat; replaces the list")
    hr = ha.add_parser("run", help="one cycle, or keep going with --every")
    hr.add_argument("--every", type=float, default=0, help="seconds between cycles (0 = once)")
    pl = sub.add_parser("plants", help="the plant watcher: plants to check, watering, one test look").add_subparsers(dest="action", required=True)
    pl.add_parser("list")
    pa = pl.add_parser("add", help="a plant on one camera; checked about every 3 hours when the room is empty and lit")
    pa.add_argument("name"); pa.add_argument("--camera", required=True)
    pa.add_argument("--box", default="", help="where it is in the picture: left,top,right,bottom as fractions 0-1 (default: whole frame)")
    pa.add_argument("--water-every", type=float, default=None, metavar="DAYS", help="optional watering reminder, counted from the last watering")
    pe = pl.add_parser("edit", help="change a plant (unset options stay as they are)")
    pe.add_argument("id"); pe.add_argument("--name"); pe.add_argument("--camera"); pe.add_argument("--box")
    pe.add_argument("--water-every", type=float, default=None, metavar="DAYS", help="0 turns the reminder off")
    pe.add_argument("--on", action="store_true"); pe.add_argument("--off", action="store_true")
    pl.add_parser("remove").add_argument("id")
    pl.add_parser("watered", help="you watered it: starts the schedule's count again").add_argument("id")
    pt = pl.add_parser("try", help="one look at a picture with the home's model; nothing is saved")
    pt.add_argument("image"); pt.add_argument("--box", default="")
    pt.add_argument("--model")
    sub.add_parser("models", help="download the two small detectors used to blur people in shared pictures (about 4 MB)")
    dr = sub.add_parser("doctor", help="check Lemonade, the model and a test frame")
    dr.add_argument("--model")

    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] in (["sample"], ["demo"]):   # "demo" is the old name
        return _sample(argv[1:])
    a = ap.parse_args(argv)
    if a.cmd == "start":
        return _start(a)
    if a.cmd == "doctor":
        return _doctor(a)
    if a.cmd == "models":
        from .redact_image import Detector, download_models
        for path in download_models():
            print(f"saved {path}")
        d = Detector()
        print("Detectors ready." if d.available else f"! {d.error}")
        return 0 if d.available else 1
    mem = _db()
    pol = Policy(mem)

    if a.cmd == "camera":
        if a.action == "add":
            mem.add_camera(a.id, a.name, a.room)
            try:
                mem.set_source(a.id, a.source, url=a.url, secret_env=a.secret_env, poll_s=a.poll)
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            print(f"camera {a.id} added ({a.source})")
        elif a.action == "pair":
            try:
                token = mem.issue_ingest_token(a.id)
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            print("Open this link on the phone (it replaces any earlier pairing for this camera):")
            print(f"{a.base_url.rstrip('/')}/cam#cam={a.id}&token={token}")
        elif a.action == "secret":
            import getpass
            from . import secrets as secrets_store
            src = mem.source(a.id)
            if src is None:
                print(f"error: unknown camera {a.id}", file=sys.stderr)
                return 2
            name = src.secret_env or "VESTIBULE_CAM_" + "".join(ch if ch.isalnum() else "_" for ch in a.id.upper())
            if not src.secret_env:
                mem.set_source(a.id, src.source, url=src.url, secret_env=name, poll_s=src.poll_s, enabled=src.enabled)
            user = input(f"Username for {a.id} (a view-only camera account): ").strip()
            pwd = getpass.getpass("Password (hidden): ")
            p = secrets_store.put(name, user, pwd)
            print(f"Saved for {a.id} in {p} (only you can read it). Check it with: python -m vestibule camera test {a.id}")
        elif a.action == "test":
            from .bridge import Bridge
            from .ingest import Pipeline
            src = mem.source(a.id)
            if src is None or src.source == "browser":
                print("error: test works for snapshot and Reolink cameras", file=sys.stderr)
                return 2
            r = asyncio.run(Bridge(Pipeline(mem)).test_camera(src))
            if r["ok"]:
                print(f"OK: got a {r.get('resolution', '?')} frame ({r['bytes'] // 1024} KB) in {r['seconds']} s. "
                      "It was discarded, not shown or saved.")
            else:
                print(f"Failed after {r['seconds']} s: {r['error']}")
                return 1
        elif a.action in ("enable", "disable"):
            mem.set_enabled(a.id, a.action == "enable"); print(f"camera {a.id} {a.action}d")
        else:
            for src in mem.sources():
                c = mem.camera(src.camera_id)
                print(f"{c.id:12} {c.name:24} {c.room:14} {src.source:9} {'on ' if src.enabled else 'off'} "
                      f"{src.url}{'  every ' + format(src.poll_s, 'g') + ' s' if src.source != 'browser' else ''}")
    elif a.cmd == "grant":
        if a.action == "add":
            hist = None if a.history == "all" else float(a.history)
            exp = datetime.now(timezone.utc) + timedelta(days=a.expires_days) if a.expires_days else None
            try:
                g, token = pol.add_grant(a.name, cameras=a.cameras.split(","), kinds=a.kinds.split(","),
                                         detail=a.detail, history_hours=hist, expires_at=exp)
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            print(json.dumps(g.describe(mem.cameras()), indent=2))
            print(f"\nToken for {g.name} (shown once, store it in the agent's config):\n{token}")
        elif a.action == "list":
            for g in pol.grants():
                state = "revoked" if g.revoked_at else "active"
                print(f"{g.id:16} {state:8} {g.detail:9} kinds={','.join(sorted(g.kinds))} cameras={','.join(g.cameras)} "
                      f"history={'all' if g.history_hours is None else g.history_hours}")
        else:
            print("revoked" if pol.revoke(a.id) else "no such active grant")
    elif a.cmd == "plants":
        from .plants import PlantWatcher
        pw = PlantWatcher(mem)
        try:
            if a.action == "list":
                rows = pw.status()
                if not rows:
                    print("no plants yet: vestibule plants add NAME --camera CAMERA_ID")
                for r in rows:
                    water = f"needs water ({r['water_why']})" if r["needs_water"] else (
                        f"next watering {r['next_watering'][:10]}" if r["next_watering"] else "no schedule")
                    print(f"{r['id']:20} {r['name']:16} {r['room'] or r['camera_id']:12} "
                          f"{'on ' if r['enabled'] else 'off'} leaves: {r['leaves']}; soil: {r['soil'] or '?'}; "
                          f"{water} last check={(r['last_check'] or 'never')[:16]}")
            elif a.action == "add":
                p = pw.save(a.name, a.camera, box=a.box, water_every_days=a.water_every)
                print(f"added {p.id}: {p.name} on {p.camera_id}" + (f", water every {p.water_every_days:g} days" if p.water_every_days else ""))
            elif a.action == "edit":
                p = pw.get(a.id)
                if p is None:
                    raise ValueError(f"no such plant: {a.id}")
                p = pw.save(a.name or p.name, a.camera or p.camera_id,
                            box=p.box if a.box is None else a.box,
                            water_every_days=p.water_every_days if a.water_every is None else a.water_every,
                            enabled=False if a.off else (True if a.on else p.enabled), plant_id=p.id)
                print(f"saved {p.id}")
            elif a.action == "remove":
                print("removed" if pw.delete(a.id) else "no such plant")
            elif a.action == "watered":
                p = pw.watered(a.id)
                nxt = p.next_watering()
                print(f"{p.name} watered" + (f"; next one due {nxt.astimezone().strftime('%a %b %-d')}" if nxt else ""))
            elif a.action == "try":
                from .closeup import local_asker
                from .plants import look
                from .vlm import VLMConfig
                vcfg = VLMConfig.from_env()
                vcfg.model = a.model or _model(mem)
                out = asyncio.run(look(local_asker(vcfg), Path(a.image).read_bytes(), a.box))
                print(json.dumps(out, indent=2))
        except ValueError as e:
            print(f"! {e}", file=sys.stderr)
            return 2
    elif a.cmd == "ha":
        from .agent_api import AgentAPI
        from .boundaries import Boundaries as _B
        from .homeassistant import HomeAssistantLink
        from .privacy import PrivacyError
        from .watchers import Watchers
        b = _B(mem)
        link = HomeAssistantLink(mem, pol, AgentAPI(mem, pol, boundaries=b), boundaries=b, watchers=Watchers(mem, boundaries=b))
        try:
            if a.action == "set":
                ents = None
                if a.entity is not None:
                    ents = []
                    for spec in a.entity:
                        eid, _, rest = spec.partition("=")
                        cam, _, label = rest.partition(":")
                        ents.append({"entity_id": eid.strip(), "camera_id": cam.strip(), "label": label.strip()})
                link.configure(url=a.url, grant_id=a.agent, entities=ents)
            elif a.action == "run":
                import time as _t
                while True:
                    print(link.run_once(), flush=True)
                    if a.every <= 0:
                        break
                    _t.sleep(max(5.0, a.every))
                return 0
        except (ValueError, PrivacyError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        st = link.settings()
        print(f"address  {st['url'] or 'not set'}")
        print(f"token    {'set' if st['token_set'] else 'missing (VESTIBULE_HA_TOKEN)'}")
        print(f"sends as {st['grant_id'] or 'nobody (nothing goes out)'}")
        for e in st["entities"]:
            print(f"in       {e['entity_id']} -> {e['camera_id']} ({e['label']})")
        print(f"last     {st['last_run'] or 'never'} {st['last_result']}")
    elif a.cmd == "sources":
        from .boundaries import Boundaries as _B
        from .sources import Sources
        from .text_redact import local_asker
        try:
            asker = local_asker()
        except Exception:  # noqa: BLE001
            asker = None
        srcs = Sources(mem, _B(mem), ask=asker)
        try:
            if a.action == "set":
                cfg = {k: v for k, v in {"folder": a.folder, "host": a.host, "user": a.user, "mailbox": a.mailbox,
                                         "token_file": a.token_file, "days": a.days, "keep_days": a.keep_days}.items() if v is not None}
                if a.redact is not None:
                    cfg["redact"] = [x.strip() for x in a.redact.split(",") if x.strip()]
                srcs.set_settings(a.source, enabled=True if a.on else False if a.off else None, config=cfg)
            elif a.action == "sync":
                for s, r in srcs.sync(a.source).items():
                    print(f"{s:6} {r}")
                return 0
            elif a.action == "rule":
                if not any(g.id == a.agent_id for g in pol.grants()):
                    raise ValueError(f"no such agent: {a.agent_id}")
                print(json.dumps(srcs.set_rules(a.agent_id, {a.source: a.what})))
                srcs.prepare_redactions()
                return 0
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        for s, st in srcs.settings().items():
            where = st["config"].get("folder") or st["config"].get("user") or st["config"].get("token_file") or "not set up"
            print(f"{s:6} {'on ' if st['enabled'] else 'off'} {st['documents']:5} docs  {where}  {st['last_result']}")
    elif a.cmd == "audit":
        for e in reversed(pol.audit(a.agent, a.limit)):
            print(f"{e['ts']} {e['agent_id']:14} {e['decision']:7} {e['tool']}({json.dumps(e['args'])})"
                  + (f"  - {e['reason']}" if e["reason"] else f"  -> {e['returned']} items"))
    elif a.cmd == "serve":
        from . import phone
        from .mcp_server import build_server
        if a.stdio:
            token = env("AGENT_TOKEN", "")
            if not pol.authenticate(token):
                print("VESTIBULE_AGENT_TOKEN is missing or not an active grant.", file=sys.stderr)
                return 2
            build_server(mem, pol, stdio_token=token).run("stdio")
        else:
            tls_cert, tls_key = a.tls_cert, a.tls_key
            if a.tls_auto and not tls_cert:
                from .tls import ensure_lan_cert
                hosts = [a.host] if a.host not in ("0.0.0.0", "127.0.0.1", "localhost") else None
                info = ensure_lan_cert(home_dir() / "certs", hosts=hosts)
                tls_cert, tls_key = str(info["cert"]), str(info["key"])
            if tls_cert and tls_key:
                pub = a.public_url or f"https://{a.host}:{a.port}"
                mcp = build_server(mem, pol, host=a.host, port=a.port, public_url=pub)
                asyncio.run(phone.together(phone.listener(mcp.streamable_http_app(), host=a.host, port=a.port, ssl_certfile=tls_cert, ssl_keyfile=tls_key)))
            else:
                if a.host not in ("127.0.0.1", "localhost", "::1"):
                    print(f"Note: serving on {a.host} without TLS. Use only on a trusted LAN or behind a TLS proxy.",
                          file=sys.stderr)
                mcp = build_server(mem, pol, host=a.host, port=a.port, public_url=a.public_url)
                asyncio.run(phone.together(phone.listener(mcp.streamable_http_app(), host=a.host, port=a.port)))
    elif a.cmd == "run":
        from .bridge import Bridge
        from .ingest import Pipeline
        from .web import build_app
        if a.tls_auto and not a.tls_cert:
            from .tls import ensure_lan_cert
            hosts = [a.host] if a.host not in ("0.0.0.0", "127.0.0.1", "localhost") else None
            info = ensure_lan_cert(home_dir() / "certs", hosts=hosts)
            a.tls_cert, a.tls_key = str(info["cert"]), str(info["key"])
        if a.host not in ("127.0.0.1", "localhost", "::1") and not a.tls_cert:
            print(f"Note: serving on {a.host} without TLS. Phone browsers only allow the camera over HTTPS "
                  "(see docs/CAMERAS.md), and frames would cross the LAN unencrypted.", file=sys.stderr)
        from .vlm import VLMConfig
        vcfg = VLMConfig.from_env()
        a.vlm_model = vcfg.model = _model(mem, a.vlm_model)
        from .boundaries import Boundaries
        bounds = Boundaries(mem)
        llm = LLMConfig.from_env()
        if not llm.own:
            llm.model = a.vlm_model  # one model for scenes and answers: no swapping on a laptop
        from .frames import FrameStore
        from .household import Household
        from .watchers import Watchers
        from dataclasses import replace as _replace
        from .closeup import Closeups, local_asker, local_prober
        strong_model = a.closeup_model or os.environ.get("VLM_CLOSEUP_MODEL", "")
        strong_cfg = _replace(vcfg, model=strong_model) if strong_model else None
        closeups = None if a.no_closeups else Closeups(
            local_asker(vcfg), prob=local_prober(vcfg),
            strong=local_asker(strong_cfg) if strong_cfg else None, strong_prob=local_prober(strong_cfg) if strong_cfg else None)
        from .plants import PlantWatcher
        watchers = Watchers(mem, boundaries=bounds)
        plants = PlantWatcher(mem, ask=local_asker(vcfg), boundaries=bounds, watchers=watchers)
        pipe = Pipeline(mem, vcfg, boundaries=bounds, household=Household(mem), frames=FrameStore(mem),
                        watchers=watchers, closeups=closeups, verify_objects=True, plants=plants)
        phone_ip = None
        if a.phone_port:
            from .resident import _lan_ip
            phone_ip = _lan_ip()
            if phone_ip == "127.0.0.1":
                print("! No home network address found, so phones can't connect. Starting without --phone-port.", file=sys.stderr)
                phone_ip = None
            else:
                os.environ["VESTIBULE_PHONE_URL"] = f"https://{phone_ip}:{a.phone_port}"   # pairing links point here
        app = build_app(Bridge(pipe), boundaries=bounds, policy=pol, llm=llm)
        from . import phone
        if phone_ip:
            cert, key = phone.ensure_cert(home_dir() / "certs", phone_ip)
            print(f"Phones on your network: https://{phone_ip}:{a.phone_port} (the certificate warning is expected once)", file=sys.stderr)
            phone.serve(app, host=a.host, port=a.port, phone_port=a.phone_port, cert=cert, key=key)
        else:
            asyncio.run(phone.together(phone.listener(app, host=a.host, port=a.port, ssl_certfile=a.tls_cert, ssl_keyfile=a.tls_key)))
    elif a.cmd == "ask":
        ans = asyncio.run(ask(a.question, mem, llm=LLMConfig.from_env()))
        print(ans.text)
        for w in ans.warnings:
            print(f"  ! {w}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
