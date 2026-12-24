"""End to end over real MCP Streamable HTTP: server in a thread, official MCP client, bearer tokens."""
import asyncio
import json
import socket
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client

from vestibule.ingest import Pipeline
from vestibule.mcp_server import build_server
from vestibule.memory import Memory
from vestibule.policy import Policy
from vestibule.scene import normalize


def S(people=0, acts=(), pets=(), objects=()):
    return normalize({"people": {"count": people, "activities": list(acts)},
                      "pets": [{"kind": k, "activity": a} for k, a in pets],
                      "objects": [{"name": n, "location": l} for n, l in objects]})


@pytest.fixture(scope="module")
def server():
    m = Memory()
    m.add_camera("living", "Living room cam", "living room")
    m.add_camera("bedroom", "Bedroom cam", "bedroom")
    p = Pipeline(m)
    t0 = datetime.now(timezone.utc) - timedelta(seconds=60)  # recent: cameras count as online
    for i in range(3):
        p.process_scene("living", S(2, ["watching tv"], pets=[("dog", "lying on the rug")],
                                    objects=[("keys", "coffee table")]), t0 + timedelta(seconds=10 * i))
        p.process_scene("bedroom", S(1, ["sleeping"], objects=[("wallet", "nightstand")]), t0 + timedelta(seconds=10 * i))
    pol = Policy(m)
    hermes, hermes_token = pol.add_grant("Hermes", cameras=["living"], kinds=["presence", "pets", "objects"],
                                         detail="summary", history_hours=24)
    cloud, cloud_token = pol.add_grant("Cloud assistant", kinds=["presence"], detail="aggregate")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
    from vestibule.agent_api import AgentAPI
    from vestibule.boundaries import Boundaries
    api = AgentAPI(m, pol, boundaries=Boundaries(m, seed_defaults=False))
    app = build_server(m, pol, port=port, api=api).streamable_http_app()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=srv.run, daemon=True); th.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield {"url": f"http://127.0.0.1:{port}/mcp", "pol": pol, "hermes": (hermes, hermes_token),
           "cloud": (cloud, cloud_token)}
    srv.should_exit = True
    th.join(timeout=5)


def _http(token):
    return httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30)


async def call(url, token, tool, args=None):
    async with _http(token) as h, streamable_http_client(url, http_client=h) as (r, w, _):
        async with ClientSession(r, w) as session:
            await session.initialize()
            res = await session.call_tool(tool, args or {})
            return json.loads(res.content[0].text)


async def tools(url, token):
    async with _http(token) as h, streamable_http_client(url, http_client=h) as (r, w, _):
        async with ClientSession(r, w) as session:
            await session.initialize()
            return [t.name for t in (await session.list_tools()).tools]


def test_no_or_bad_token_is_rejected_at_the_door(server):
    r = httpx.post(server["url"], json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert r.status_code == 401
    r = httpx.post(server["url"], headers={"Authorization": "Bearer vst_nope"},
                   json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert r.status_code == 401


def test_hermes_sees_its_slice_over_mcp(server):
    url, (_, tok) = server["url"], server["hermes"]
    assert "ask_home" in asyncio.run(tools(url, tok))
    who = asyncio.run(call(url, tok, "who_is_home"))
    assert who["ok"] and [r["room"] for r in who["rooms"]] == ["living room"]  # bedroom not shared
    keys = asyncio.run(call(url, tok, "where_is", {"item": "keys"}))
    assert keys["results"][0]["location"] == "coffee table"
    wallet = asyncio.run(call(url, tok, "where_is", {"item": "wallet"}))
    assert wallet["found"] is False  # it's in the bedroom
    pets = asyncio.run(call(url, tok, "pets_status"))
    assert pets["now"] == [{"pet": "dog", "doing": "lying", "room": "living room"}]
    assert "plants_status" in asyncio.run(tools(url, tok))
    plants = asyncio.run(call(url, tok, "plants_status"))
    assert not plants["ok"] and "plants" in plants["error"]  # not in this agent's access


def test_aggregate_agent_gets_yes_no_only(server):
    url, (_, tok) = server["url"], server["cloud"]
    who = asyncio.run(call(url, tok, "who_is_home"))
    assert set(who) == {"ok", "anyone_home", "as_of"} and who["anyone_home"] is True
    assert who["as_of"].endswith(("am", "pm")) and ":" not in who["as_of"]  # to the hour only
    denied = asyncio.run(call(url, tok, "where_is", {"item": "keys"}))
    assert not denied["ok"] and "object locations" in denied["error"]


def test_revocation_takes_effect_immediately_and_everything_is_audited(server):
    url, pol = server["url"], server["pol"]
    g, tok = pol.add_grant("Assistant", kinds=["presence"], detail="summary")
    assert asyncio.run(call(url, tok, "who_is_home"))["ok"]
    pol.revoke(g.id)
    with pytest.raises(Exception):
        asyncio.run(call(url, tok, "who_is_home"))  # the HTTP layer now refuses the token
    log = [(e["agent_id"], e["tool"], e["decision"]) for e in pol.audit(limit=200)]
    assert ("assistant", "who_is_home", "allowed") in log
    assert ("cloud-assistant", "where_is", "denied") in log


def test_stdio_mode_via_the_real_cli(tmp_path):
    import os, sys
    from vestibule.policy import Policy as P
    db = tmp_path / "home.db"
    m = Memory(db); m.add_camera("living", "Living room cam", "living room")
    p = Pipeline(m); t0 = datetime.now(timezone.utc) - timedelta(seconds=60)
    for i in range(3):
        p.process_scene("living", S(1, ["reading"]), t0 + timedelta(seconds=10 * i))
    _, token = P(m).add_grant("Local agent", kinds=["presence", "activities"])
    params = StdioServerParameters(command=sys.executable, args=["-m", "vestibule", "serve", "--stdio"],
                                   env={**os.environ, "VESTIBULE_DB": str(db), "VESTIBULE_AGENT_TOKEN": token},
                                   cwd=str(__import__("pathlib").Path(__file__).resolve().parent.parent))

    async def go():
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()
                res = await session.call_tool("who_is_home", {})
                return json.loads(res.content[0].text)

    who = asyncio.run(go())
    assert who["ok"] and who["rooms"][0]["people"] == 1 and who["rooms"][0]["activities"] == ["reading"]


def test_one_time_connect_link_over_http(server):
    from vestibule.connect import ConnectCodes
    pol = server["pol"]
    g, token = pol.add_grant("Hermes", kinds=["presence"])
    base = server["url"].removesuffix("/mcp")
    code = ConnectCodes(pol.memory).issue("Hermes", token, server["url"])
    first = httpx.get(f"{base}/connect/{code}")
    assert first.status_code == 200 and token in first.text and first.text.startswith("#!/bin/sh")
    again = httpx.get(f"{base}/connect/{code}")
    assert again.status_code == 404 and token not in again.text and "expired or was already used" in again.text
    # The first authenticated connection shows up for the resident as "connected".
    asyncio.run(tools(server["url"], token))
    assert any(e["tool"] == "connected" and e["agent_id"] == g.id for e in pol.audit(limit=50))


def test_asking_at_the_door_waits_for_the_answer(server):
    """The agent asks, the resident says yes while the call is still open, and the agent carries on."""
    from vestibule.door import Door
    url, pol = server["url"], server["pol"]
    g, tok = pol.add_grant("Asker", cameras=["living"], kinds=["presence"])
    door = Door(pol.memory, pol)
    assert "request_access" in asyncio.run(call(url, tok, "pets_status"))["error"]

    async def go():
        ask = asyncio.create_task(call(url, tok, "request_access",
                                       {"kinds": ["pets"], "reason": "Is the dog on the sofa?", "hours": 1, "wait_seconds": 20}))
        mine = []
        for _ in range(100):
            await asyncio.sleep(0.1)
            mine = [q for q in door.waiting() if q.grant_id == g.id]
            if mine:
                break
        assert mine[0].reason == "Is the dog on the sofa?" and not ask.done()
        door.approve(mine[0].id, until=datetime.now(timezone.utc) + timedelta(hours=1))
        return await ask
    r = asyncio.run(go())
    assert r["ok"] and r["request"]["status"] == "approved" and "said yes, until" in r["message"]
    assert asyncio.run(call(url, tok, "pets_status"))["now"][0]["pet"] == "dog"
    r = asyncio.run(call(url, tok, "request_access", {"kinds": ["objects"], "reason": "keys", "wait_seconds": 0}))
    assert r["request"]["status"] == "waiting"                      # nobody answered: the agent isn't kept hanging


def test_tools_say_which_ones_only_read(server):
    async def go():
        async with _http(server["hermes"][1]) as h, streamable_http_client(server["url"], http_client=h) as (r, w, _):
            async with ClientSession(r, w) as session:
                await session.initialize()
                return {t.name: t for t in (await session.list_tools()).tools}
    got = asyncio.run(go())
    assert {n for n, t in got.items() if not t.annotations.readOnlyHint} == {"request_access"}
    assert all(t.title and t.description for t in got.values())


def test_an_agent_that_leaves_is_not_an_error(caplog):
    """The SDK logs a page of traceback whenever a client ends its session. Real errors still show."""
    import logging

    import anyio

    import vestibule.mcp_server  # noqa: F401 - adds the filter
    log = logging.getLogger("mcp.server.streamable_http")
    for error in (anyio.ClosedResourceError(), ValueError("something real")):
        try:
            raise error
        except Exception:  # noqa: BLE001
            log.exception("Error in standalone SSE writer")
    assert [type(r.exc_info[1]).__name__ for r in caplog.records] == ["ValueError"]
