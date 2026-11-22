"""Resident command line.

  python -m homebase camera add kitchen "Kitchen cam" kitchen
  python -m homebase grant add Hermes --cameras kitchen,living --kinds presence,pets,objects --detail summary --history 24
  python -m homebase grant list
  python -m homebase grant revoke hermes
  python -m homebase audit [--agent hermes]
  python -m homebase serve --http [--host 127.0.0.1 --port 8765]
  HOMEBASE_AGENT_TOKEN=hb_... python -m homebase serve --stdio
  python -m homebase ask "where are my keys?"

The database is HOMEBASE_DB (default ./homebase.db).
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
from .policy import DETAILS, KINDS, Policy


def _db() -> Memory:
    return Memory(os.environ.get("HOMEBASE_DB", "homebase.db"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="homebase")
    sub = ap.add_subparsers(dest="cmd", required=True)

    cam = sub.add_parser("camera").add_subparsers(dest="action", required=True)
    ca = cam.add_parser("add"); ca.add_argument("id"); ca.add_argument("name"); ca.add_argument("room")
    cam.add_parser("list")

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

    a = ap.parse_args(argv)
    mem = _db()
    pol = Policy(mem)

    if a.cmd == "camera":
        if a.action == "add":
            mem.add_camera(a.id, a.name, a.room); print(f"camera {a.id} added")
        else:
            for c in mem.cameras():
                print(f"{c.id:12} {c.name:24} {c.room}")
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
            token = os.environ.get("HOMEBASE_AGENT_TOKEN", "")
            if not pol.authenticate(token):
                print("HOMEBASE_AGENT_TOKEN is missing or not an active grant.", file=sys.stderr)
                return 2
            build_server(mem, pol, stdio_token=token).run("stdio")
        else:
            if a.host not in ("127.0.0.1", "localhost", "::1"):
                print(f"Note: serving on {a.host} without TLS. Use only on a trusted LAN or behind a TLS proxy.",
                      file=sys.stderr)
            build_server(mem, pol, host=a.host, port=a.port, public_url=a.public_url).run("streamable-http")
    elif a.cmd == "ask":
        ans = asyncio.run(ask(a.question, mem, llm=LLMConfig.from_env()))
        print(ans.text)
        for w in ans.warnings:
            print(f"  ! {w}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
