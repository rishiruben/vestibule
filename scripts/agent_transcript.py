#!/usr/bin/env python3
"""Two agents, one home, different access, over real MCP.

Loads the scripted day (eval/ask_day.json) into memory, starts the MCP server over HTTP, and
connects two agents with the official MCP client:
- Hermes: living room + porch (NOT the kitchen); presence, activities, pets, objects; full
  detail (answers phrased by the local model); last 24 h.
- Cloud assistant: presence only, aggregate (yes/no, to the hour).
It writes the transcript and the resident's audit log to eval/results/agents_transcript.md.

  .venv/bin/python scripts/agent_transcript.py [--model Qwen3-VL-4B-Instruct-GGUF]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import socket
import sys
import threading
import time
from pathlib import Path

import httpx
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from eval_ask import build_memory  # noqa: E402
from vestibule.agent_api import AgentAPI  # noqa: E402
from vestibule.llm import LLMConfig  # noqa: E402
from vestibule.mcp_server import build_server  # noqa: E402
from vestibule.policy import Policy  # noqa: E402

SCRIPT = {
    "hermes": [("what_can_i_see", {}), ("who_is_home", {}), ("where_is", {"item": "keys"}),
               ("ask_home", {"question": "Did a package come today, and is it still there?"}),
               ("ask_home", {"question": "What did we eat today?"}),
               ("who_is_home", {"room": "kitchen"}),
               ("daily_recap", {})],
    "cloud": [("what_can_i_see", {}), ("who_is_home", {}), ("where_is", {"item": "keys"}),
              ("ask_home", {"question": "What is everyone doing?"})],
}


async def session_calls(url: str, token: str, calls):
    out = []
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=300) as h, \
            streamable_http_client(url, http_client=h) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            for tool, args in calls:
                t0 = time.monotonic()
                res = await s.call_tool(tool, args)
                out.append((tool, args, json.loads(res.content[0].text), round(time.monotonic() - t0, 1)))
    return out


def main() -> int:
    import logging
    # The SDK logs a harmless error when a client ends its session while its idle background
    # stream is open (all calls have completed by then); keep the output readable.
    logging.getLogger("mcp.server.streamable_http").setLevel(logging.CRITICAL)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="Qwen3-VL-4B-Instruct-GGUF")
    args = ap.parse_args()
    day = json.loads((ROOT / "eval" / "ask_day.json").read_text())
    mem, now, tz, info = build_memory(day)
    pol = Policy(mem)
    hermes, h_tok = pol.add_grant("Hermes", cameras=["living", "porch"],
                                  kinds=["presence", "activities", "pets", "objects"], detail="full",
                                  history_hours=24, now=now)
    cloud, c_tok = pol.add_grant("Cloud assistant", kinds=["presence"], detail="aggregate", now=now)
    api = AgentAPI(mem, pol, llm=LLMConfig(model=args.model, timeout=300), clock=lambda: now, tz=tz)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
    app = build_server(mem, pol, port=port, api=api).streamable_http_app()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.05)
    url = f"http://127.0.0.1:{port}/mcp"

    lines = [f"# Two agents, one home (MCP over HTTP)", "",
             f"Scripted day: {info['frames']} frames → {info['events']} events. Local model for full-detail answers: "
             f"`{args.model}` via Lemonade. Time of questions: {now.strftime('%-I:%M %p')} local.", "",
             "| Agent | Rooms | Kinds | Detail | History |", "|---|---|---|---|---|"]
    for g in (hermes, cloud):
        d = g.describe(mem.cameras())
        lines.append(f"| {d['agent']} | {', '.join(d['rooms'])} | {', '.join(d['kinds'])} | {d['detail']} | {d['history']} |")
    for key, token, g in (("hermes", h_tok, hermes), ("cloud", c_tok, cloud)):
        lines += ["", f"## {g.name}", ""]
        for tool, a, res, secs in asyncio.run(session_calls(url, token, SCRIPT[key])):
            arg = ", ".join(f'{k}="{v}"' for k, v in a.items())
            lines.append(f"**{tool}({arg})** · {secs}s")
            lines.append("```json\n" + json.dumps(res, indent=2)[:1800] + "\n```")
            print(f"[{g.name}] {tool}({arg}) -> {json.dumps(res)[:200]}")
    lines += ["", "## Resident's audit log", "", "| Time | Agent | Tool | Decision | Note |", "|---|---|---|---|---|"]
    for e in reversed(pol.audit(limit=100)):
        note = e["reason"] or f"{e['returned']} items"
        lines.append(f"| {e['ts'][11:16]}Z | {e['agent_id']} | {e['tool']}({json.dumps(e['args'])}) | {e['decision']} | {note} |")
    out = ROOT / "eval" / "results" / "agents_transcript.md"
    out.write_text("\n".join(lines) + "\n")
    print(f"\nwrote {out}")
    srv.should_exit = True
    return 0


if __name__ == "__main__":
    sys.exit(main())
