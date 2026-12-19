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

from typing import Any, Dict, Optional

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.fastmcp import FastMCP, Image

from .agent_api import AgentAPI
from .llm import LLMConfig
from .memory import Memory
from .policy import Grant, Policy

INSTRUCTIONS = (
    "Vestibule is a private gateway to what the cameras in one home have seen, turned into text "
    "locally. You only receive what the resident shared with you; call what_can_i_see first to "
    "learn your rooms, kinds of facts, detail level and history window. Answers cite the home's "
    "own records. If a tool says something isn't shared, don't try to infer it another way."
)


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
    mcp = FastMCP("vestibule", instructions=INSTRUCTIONS, host=host, port=port, **kwargs)

    def current() -> Optional[Grant]:
        if stdio_token is not None:
            return policy.authenticate(stdio_token)
        tok = get_access_token()
        return policy.authenticate(tok.token) if tok else None

    # One-command connection (see connect.py): a single-use, 10-minute code returns an installer script.
    from starlette.requests import Request
    from starlette.responses import PlainTextResponse
    from .connect import ConnectCodes, hermes_script
    codes = ConnectCodes(memory)
    misses: list = []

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
                                     "Make a new one in Vestibule: Agents, Connect Hermes.' >&2; exit 1\n",
                                     status_code=404)
        return PlainTextResponse(hermes_script(got["mcp_url"], got["token"]), media_type="text/x-shellscript")

    @mcp.tool()
    def what_can_i_see() -> dict:
        """What the resident has shared with you: rooms, kinds of facts, detail level, history window, expiry."""
        return api.what_can_i_see(current())

    @mcp.tool()
    def who_is_home(room: Optional[str] = None) -> dict:
        """Who is in view right now: whether anyone is home, and per shared room how many people and what they're doing."""
        return api.who_is_home(current(), room)

    @mcp.tool()
    def where_is(item: str) -> dict:
        """Where an object (keys, phone, wallet, remote...) is now, or where a shared camera last saw it."""
        return api.where_is(current(), item)

    @mcp.tool()
    def pets_status() -> dict:
        """What the pets are doing now and what they did in the last 12 hours (within your access)."""
        return api.pets_status(current())

    @mcp.tool()
    def plants_status() -> dict:
        """How the houseplants are doing: leaves, soil, whether any need water, and plant events from the last 7 days (within your access)."""
        return api.plants_status(current())

    @mcp.tool()
    def recent_events(hours: float = 6, room: Optional[str] = None) -> dict:
        """Timeline of changes (arrivals, departures, activities, pets, objects moving) in the last N hours."""
        return api.recent_events(current(), hours, room)

    @mcp.tool()
    async def ask_home(question: str) -> dict:
        """Ask a natural-language question about the home ("when did the package arrive?"). Answered only from facts you're allowed to see."""
        return await api.ask_home(current(), question)

    @mcp.tool()
    def workout_summary(date: Optional[str] = None) -> dict:
        """Workout sets on one day (default today; date like 2026-11-20): exercise, reps, form problems and coaching."""
        return api.workout_summary(current(), date)

    @mcp.tool()
    async def daily_recap(date: Optional[str] = None) -> dict:
        """A short recap of one day at home (default today; date like 2026-11-20), with exact totals."""
        return await api.daily_recap(current(), date)

    @mcp.tool()
    def routine_status(days: int = 7) -> dict:
        """Routine baselines and gentle anomalies (pet sightings, unusual-hour room activity) over the last N days."""
        return api.routine_status(current(), days)

    @mcp.tool()
    def recent_alerts(hours: float = 24) -> dict:
        """Recent watcher alerts from the last N hours (within your access and house rules)."""
        return api.recent_alerts(current(), hours)

    @mcp.tool()
    def search_documents(query: str, source: Optional[str] = None, limit: int = 5) -> Dict[str, Any]:
        """Search the resident's email, Google Drive and local files you've been given (source: Email, Google Drive or Local files)."""
        return api.search_documents(current(), query, source, limit)

    @mcp.tool()
    def read_document(document_id: str) -> Dict[str, Any]:
        """Read one document from search_documents. Details the resident chose to hide appear as [removed]."""
        return api.read_document(current(), document_id)

    @mcp.tool()
    def see_room(room: str) -> Any:
        """The latest saved picture of a room with every person and face blurred, if the resident turned pictures on for you."""
        r = api.picture(current(), room)
        jpeg = r.pop("_jpeg", None)
        return [r, Image(data=jpeg, format="jpeg")] if jpeg else r

    return mcp
