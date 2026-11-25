"""Resident command line.

  python -m vestibule camera add kitchen "Kitchen cam" kitchen
  python -m vestibule camera add living "Living room" "living room" --source reolink --url http://192.168.1.50 --secret-env VESTIBULE_CAM_LIVING --poll 30
  python -m vestibule camera pair phone --base-url https://192.168.1.20:8080
  python -m vestibule run [--host 0.0.0.0 --port 8080 --tls-cert cert.pem --tls-key key.pem]
  python -m vestibule grant add Hermes --cameras kitchen,living --kinds presence,pets,objects --detail summary --history 24
  python -m vestibule grant list
  python -m vestibule grant revoke hermes
  python -m vestibule audit [--agent hermes]
  python -m vestibule serve --http [--host 127.0.0.1 --port 8765]
  VESTIBULE_AGENT_TOKEN=hb_... python -m vestibule serve --stdio
  python -m vestibule ask "where are my keys?"

The database is VESTIBULE_DB (default ./vestibule.db).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone

from .ask import ask
from .llm import LLMConfig
from .memory import Memory
from .names import default_db, env
from .policy import DETAILS, KINDS, Policy


def _db() -> Memory:
    return Memory(env("DB") or default_db())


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

    ak = sub.add_parser("ask"); ak.add_argument("question")

    rn = sub.add_parser("run", help="run the camera bridge + ingest app (phones push frames here)")
    rn.add_argument("--host", default="127.0.0.1"); rn.add_argument("--port", type=int, default=8080)
    rn.add_argument("--tls-cert"); rn.add_argument("--tls-key")
    rn.add_argument("--vlm-model", default=None, help="Lemonade model name (default: VLM_MODEL env)")

    a = ap.parse_args(argv)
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
    elif a.cmd == "audit":
        for e in reversed(pol.audit(a.agent, a.limit)):
            print(f"{e['ts']} {e['agent_id']:14} {e['decision']:7} {e['tool']}({json.dumps(e['args'])})"
                  + (f"  - {e['reason']}" if e["reason"] else f"  -> {e['returned']} items"))
    elif a.cmd == "serve":
        from .mcp_server import build_server
        if a.stdio:
            token = env("AGENT_TOKEN", "")
            if not pol.authenticate(token):
                print("VESTIBULE_AGENT_TOKEN is missing or not an active grant.", file=sys.stderr)
                return 2
            build_server(mem, pol, stdio_token=token).run("stdio")
        else:
            if a.host not in ("127.0.0.1", "localhost", "::1"):
                print(f"Note: serving on {a.host} without TLS. Use only on a trusted LAN or behind a TLS proxy.",
                      file=sys.stderr)
            build_server(mem, pol, host=a.host, port=a.port, public_url=a.public_url).run("streamable-http")
    elif a.cmd == "run":
        import uvicorn
        from .bridge import Bridge
        from .ingest import Pipeline
        from .web import build_app
        if a.host not in ("127.0.0.1", "localhost", "::1") and not a.tls_cert:
            print(f"Note: serving on {a.host} without TLS. Phone browsers only allow the camera over HTTPS "
                  "(see docs/CAMERAS.md), and frames would cross the LAN unencrypted.", file=sys.stderr)
        from .vlm import VLMConfig
        vcfg = VLMConfig.from_env()
        if a.vlm_model:
            vcfg.model = a.vlm_model
        from .boundaries import Boundaries
        bounds = Boundaries(mem)
        llm = LLMConfig.from_env()
        if a.vlm_model and not llm.model:
            llm.model = a.vlm_model  # one model for scenes and answers: no swapping on a laptop
        from .frames import FrameStore
        from .household import Household
        pipe = Pipeline(mem, vcfg, boundaries=bounds, household=Household(mem), frames=FrameStore(mem))
        app = build_app(Bridge(pipe), boundaries=bounds, policy=pol, llm=llm)
        uvicorn.run(app, host=a.host, port=a.port, ssl_certfile=a.tls_cert, ssl_keyfile=a.tls_key, log_level="warning")
    elif a.cmd == "ask":
        ans = asyncio.run(ask(a.question, mem, llm=LLMConfig.from_env()))
        print(ans.text)
        for w in ans.warnings:
            print(f"  ! {w}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
