"""MCP server: how Hermes Agent, Claude or any MCP client asks about the home.

Two transports:
- Streamable HTTP (remote or other-machine agents): each request carries
  `Authorization: Bearer <grant token>`. The token is checked against the grant store on every
  request *and* every tool call, so revoking a grant cuts the agent off immediately.
- stdio (an agent on this machine): the token comes from VESTIBULE_AGENT_TOKEN when the process starts,
  and is re-checked on every call.

Only text crosses this boundary, and only the text the agent's grant allows. The one exception is
`see_room`: a picture with people blurred on this computer, sent only to agents the resident turned
pictures on for (see redact_image.py).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

import anyio
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.fastmcp import FastMCP, Image
from mcp.types import ToolAnnotations

from .agent_api import AgentAPI
from .llm import LLMConfig
from .memory import Memory
from .policy import Grant, Policy

INSTRUCTIONS = (
    "Vestibule is a private gateway to what the cameras in one home have seen, turned into text "
    "locally. You only receive what the resident shared with you; call what_can_i_see first to "
    "learn your rooms, kinds of facts, detail level and history window. Answers cite the home's "
    "own records. If a tool says something isn't shared, don't try to infer it another way: if you "
    "need it for what the resident asked you to do, call request_access with a short, honest reason. "
    "The resident answers in their app, and the call waits for them for up to a minute."
)
WAIT_MAX = 120.0     # seconds request_access may hold on for an answer


class _Left(logging.Filter):
    """An agent that ends its session isn't an error, but the SDK logs it as one, with a page of traceback every time."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not (record.exc_info and isinstance(record.exc_info[1], (anyio.ClosedResourceError, anyio.BrokenResourceError)))


logging.getLogger("mcp.server.streamable_http").addFilter(_Left())


class GrantTokenVerifier:
    """Bearer-token check for the HTTP transport, backed by the grant store."""

    def __init__(self, policy: Policy):
        self.policy = policy
        self._seen: set = set()

    async def verify_token(self, token: str) -> Optional[AccessToken]:
        g = self.policy.authenticate(token)
        if g is None:
            return None
        if g.id not in self._seen:  # first connection since start: shows as "Connected" in the app
            self._seen.add(g.id)
            self.policy.log(g.id, "connected", {}, "allowed", "agent connected", 0)
        return AccessToken(token=token, client_id=g.id, scopes=["vestibule"])


def build_server(memory: Memory, policy: Policy, *, llm: Optional[LLMConfig] = None,
                 stdio_token: Optional[str] = None, host: str = "127.0.0.1", port: int = 8765,
                 public_url: Optional[str] = None, api: Optional[AgentAPI] = None) -> FastMCP:
    if api is None:
        llm = llm or LLMConfig.from_env()
        from .frames import FrameStore
        from .redact_image import ImageSharing
        from .sources import Sources
        from .text_redact import local_asker
        try:
            asker = local_asker(llm)
        except Exception:  # noqa: BLE001 - no local model: 'redact' documents stay held back
            asker = None
        api = AgentAPI(memory, policy, llm=llm, frames=FrameStore(memory), pictures=ImageSharing(memory),
                       sources=Sources(memory, ask=asker))
    kwargs: Dict[str, Any] = {}
    if stdio_token is None:
        url = (public_url or f"http://{host}:{port}").rstrip("/")
        kwargs = {"token_verifier": GrantTokenVerifier(policy),
                  "auth": AuthSettings(issuer_url=url, resource_server_url=f"{url}/mcp",
                                       validate_token_resource=False, required_scopes=["vestibule"])}
    mcp = FastMCP("vestibule", instructions=INSTRUCTIONS, host=host, port=port, log_level="WARNING", **kwargs)

    def current() -> Optional[Grant]:
        if stdio_token is not None:
            return policy.authenticate(stdio_token)
        tok = get_access_token()
        return policy.authenticate(tok.token) if tok else None

    # One-command connection (see connect.py): a single-use, 10-minute code returns an installer script.
    from starlette.requests import Request
    from starlette.responses import JSONResponse, PlainTextResponse
    from .connect import ConnectCodes, hermes_script
    codes = ConnectCodes(memory)
    misses: list = []

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request):
        return JSONResponse({"app": "vestibule"})       # so the app can tell this server from another program on the port

    @mcp.custom_route("/connect/{code}", methods=["GET"])
    async def connect(request: Request):
        import time as _t
        now = _t.monotonic()
        misses[:] = [m for m in misses if now - m < 600]
        if len(misses) > 30:
            return PlainTextResponse("echo 'Too many attempts; wait a few minutes.'; exit 1\n", status_code=429)
        got = codes.redeem(request.path_params["code"])
        if got is None:
            misses.append(now)
            return PlainTextResponse("echo 'This Vestibule link has expired or was already used. "
                                     "Make a new one in Vestibule: Agents, Add an agent.' >&2; exit 1\n",
                                     status_code=404)
        return PlainTextResponse(hermes_script(got["mcp_url"], got["token"]), media_type="text/x-shellscript")

    def read(title: str):
        """A tool that only reads, from this home and nowhere else."""
        return mcp.tool(title=title, annotations=ToolAnnotations(title=title, readOnlyHint=True, openWorldHint=False))

    @read("What can I see?")
    def what_can_i_see() -> dict:
        """What the resident has shared with you: rooms, kinds of facts, detail level, history window, expiry."""
        return api.what_can_i_see(current())

    @read("Who is home")
    def who_is_home(room: Optional[str] = None) -> dict:
        """Who is in view right now: whether anyone is home, and per shared room how many people and what they're doing."""
        return api.who_is_home(current(), room)

    @read("Where is an item")
    def where_is(item: str) -> dict:
        """Where an object (keys, phone, wallet, remote...) is now, or where a shared camera last saw it."""
        return api.where_is(current(), item)

    @read("Pets")
    def pets_status() -> dict:
        """What the pets are doing now and what they did in the last 12 hours (within your access)."""
        return api.pets_status(current())

    @read("Plants")
    def plants_status() -> dict:
        """How the houseplants are doing: leaves, soil, whether any need water, and plant events from the last 7 days (within your access)."""
        return api.plants_status(current())

    @read("What happened")
    def recent_events(hours: float = 6, room: Optional[str] = None) -> dict:
        """Timeline of changes (arrivals, departures, activities, pets, objects moving) in the last N hours."""
        return api.recent_events(current(), hours, room)

    @read("Ask about the home")
    async def ask_home(question: str) -> dict:
        """Ask about the home in plain words, answered only from what you're allowed to see. Good at exact answers, worked out from the record:
        where something is ("where are the keys?"), when ("when did the dog last eat?"), how long and how often ("how long was someone in the kitchen
        today?"), what's usual ("when do they usually eat dinner?"), what stands out ("anything unusual today?") and what happened ("while they were out").
        Those come with `data`: the numbers and every time it happened. "Nothing about that" also covers things you may not see: don't report it as a no."""
        return await api.ask_home(current(), question)

    @read("Workouts")
    def workout_summary(date: Optional[str] = None) -> dict:
        """Workout sets on one day (default today; date like 2026-11-20): exercise, reps, form problems and coaching."""
        return api.workout_summary(current(), date)

    @read("Recap of a day")
    async def daily_recap(date: Optional[str] = None) -> dict:
        """A short recap of one day at home (default today; date like 2026-11-20), with exact totals."""
        return await api.daily_recap(current(), date)

    @read("Routines")
    def routine_status(days: int = 7) -> dict:
        """Routine baselines and gentle anomalies (pet sightings, unusual-hour room activity) over the last N days."""
        return api.routine_status(current(), days)

    @read("Alerts")
    def recent_alerts(hours: float = 24) -> dict:
        """The resident's own alerts that went off in the last N hours, those you may hear about."""
        return api.recent_alerts(current(), hours)

    @read("Search documents")
    def search_documents(query: str, source: Optional[str] = None, limit: int = 5) -> Dict[str, Any]:
        """Search the resident's email, Google Drive and local files you've been given (source: Email, Google Drive or Local files)."""
        return api.search_documents(current(), query, source, limit)

    @read("Read a document")
    def read_document(document_id: str) -> Dict[str, Any]:
        """Read one document from search_documents. Details the resident chose to hide appear as [removed]."""
        return api.read_document(current(), document_id)

    @read("See a room")
    def see_room(room: str) -> Any:
        """The latest saved picture of a room with every person and face blurred, if the resident turned pictures on for you."""
        r = api.picture(current(), room)
        jpeg = r.pop("_jpeg", None)
        return [r, Image(data=jpeg, format="jpeg")] if jpeg else r

    @mcp.tool(title="Ask the resident for access",
              annotations=ToolAnnotations(title="Ask the resident for access", readOnlyHint=False, destructiveHint=False,
                                          idempotentHint=True, openWorldHint=False))
    async def request_access(reason: str, kinds: Optional[List[str]] = None, rooms: Optional[List[str]] = None,
                             hours: Optional[float] = None, detail: Optional[str] = None,
                             history_hours: Optional[float] = None, wait_seconds: float = 50) -> dict:
        """Ask the resident to share something you can't see. Say plainly why you need it: they read your reason before deciding.

        kinds: presence, activities, pets, objects, food, workouts, audio, sensors, plants, pictures.
        rooms: leave out for the rooms you already have. hours: how long you need it (leave out if ongoing).
        detail: summary or full. history_hours: how far back you need to look.
        Waits up to wait_seconds (at most 120) for the answer. If it's still "waiting", carry on and call access_request later."""
        g = current()
        r = api.request_access(g, kinds or (), reason, rooms or (), hours, detail or "", history_hours)
        rid = r["request"]["id"] if r.get("ok") else None
        until = asyncio.get_running_loop().time() + min(max(float(wait_seconds), 0.0), WAIT_MAX)
        while rid and r["request"]["status"] == "waiting" and asyncio.get_running_loop().time() < until:
            await asyncio.sleep(min(1.0, max(0.05, until - asyncio.get_running_loop().time())))
            latest = api.access_request(g, rid, quiet=True)
            if latest.get("ok") and latest["request"]["status"] != "waiting":
                return api.access_request(current(), rid)      # logged: this is where it learns the answer
        return r

    @read("How did my request go?")
    def access_request(request_id: int) -> dict:
        """Whether the resident answered a request: waiting, approved (and until when), denied or expired."""
        return api.access_request(current(), request_id)

    return mcp
