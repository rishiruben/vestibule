"""MCP server: how Hermes, Muse, Claude or any MCP client asks about the home.

Two transports:
- Streamable HTTP (remote or other-machine agents): each request carries
  `Authorization: Bearer <grant token>`. The token is checked against the grant store on every
  request *and* every tool call, so revoking a grant cuts the agent off immediately.
- stdio (an agent on this machine): the token comes from HOMEBASE_AGENT_TOKEN when the process starts,
  and is re-checked on every call.

Only text ever crosses this boundary, and only the text the agent's grant allows.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.fastmcp import FastMCP

from .agent_api import AgentAPI
from .llm import LLMConfig
from .memory import Memory
from .policy import Grant, Policy

INSTRUCTIONS = (
    "Homebase is a private gateway to what the cameras in one home have seen, turned into text "
    "locally. You only receive what the resident shared with you; call what_can_i_see first to "
    "learn your rooms, kinds of facts, detail level and history window. Answers cite the home's "
    "own records. If a tool says something isn't shared, don't try to infer it another way."
)


class GrantTokenVerifier:
    """Bearer-token check for the HTTP transport, backed by the grant store."""

    def __init__(self, policy: Policy):
        self.policy = policy

    async def verify_token(self, token: str) -> Optional[AccessToken]:
        g = self.policy.authenticate(token)
        if g is None:
            return None
        return AccessToken(token=token, client_id=g.id, scopes=["homebase"])


def build_server(memory: Memory, policy: Policy, *, llm: Optional[LLMConfig] = None,
                 stdio_token: Optional[str] = None, host: str = "127.0.0.1", port: int = 8765,
                 public_url: Optional[str] = None, api: Optional[AgentAPI] = None) -> FastMCP:
    api = api or AgentAPI(memory, policy, llm=llm)
    kwargs: Dict[str, Any] = {}
    if stdio_token is None:
        url = (public_url or f"http://{host}:{port}").rstrip("/")
        kwargs = {"token_verifier": GrantTokenVerifier(policy),
                  "auth": AuthSettings(issuer_url=url, resource_server_url=f"{url}/mcp",
                                       validate_token_resource=False, required_scopes=["homebase"])}
    mcp = FastMCP("homebase", instructions=INSTRUCTIONS, host=host, port=port, **kwargs)

    def current() -> Optional[Grant]:
        if stdio_token is not None:
            return policy.authenticate(stdio_token)
        tok = get_access_token()
        return policy.authenticate(tok.token) if tok else None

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
    def recent_events(hours: float = 6, room: Optional[str] = None) -> dict:
        """Timeline of changes (arrivals, departures, activities, pets, objects moving) in the last N hours."""
        return api.recent_events(current(), hours, room)

    @mcp.tool()
    async def ask_home(question: str) -> dict:
        """Ask a natural-language question about the home ("when did the package arrive?"). Answered only from facts you're allowed to see."""
        return await api.ask_home(current(), question)

    @mcp.tool()
    async def daily_recap(date: Optional[str] = None) -> dict:
        """A short recap of one day at home (default today; date like 2026-11-20), with exact totals."""
        return await api.daily_recap(current(), date)

    return mcp
