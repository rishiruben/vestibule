# Connecting an agent

Homebase exposes the home to other agents (Hermes, Muse, Claude, any MCP client) through an MCP
server. Each agent gets its own **grant** and token. Only text crosses the boundary, and only the
text that grant allows. Every call, allowed or denied, is written to the audit log.

## 1. Give the agent access

```bash
python -m homebase grant add Hermes --cameras living,porch --kinds presence,activities,pets,objects --detail full --history 24
```

| Option | Values | Meaning |
|---|---|---|
| `--cameras` | camera ids, or `*` | Which cameras, and so which rooms, it can see |
| `--kinds` | `presence`, `activities`, `pets`, `objects`, `food` | Which kinds of facts |
| `--detail` | `aggregate` | Home-level yes/no only, no rooms, times to the hour |
| | `summary` | Per-room facts and events with exact times; wording is deterministic (no model) |
| | `full` | Everything above, plus answers and recaps phrased by the local model |
| `--history` | hours, `0` (live only) or `all` | How far back it can look |
| `--expires-days` | number | Optional expiry |

The token (`hb_...`) is printed **once**; only its hash is stored. Revoke at any time with
`python -m homebase grant revoke hermes`, which takes effect on the agent's next call. Review what each
agent asked with `python -m homebase audit --agent hermes`.

## 2. Start the server

```bash
python -m homebase serve --http --port 8765          # http://127.0.0.1:8765/mcp
```

It listens on localhost by default. To reach it from another machine (for example Hermes on the home
server), use `--host <this machine's LAN IP>`, and put it behind TLS or keep it on a trusted LAN.
The tokens are bearer tokens. For an agent on the same machine, stdio needs no network at all:

```bash
HOMEBASE_AGENT_TOKEN=hb_... python -m homebase serve --stdio
```

## 3. Point the agent at it

Any MCP client that supports Streamable HTTP with a custom header works. Generic config:

```json
{
  "mcpServers": {
    "homebase": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp",
      "headers": { "Authorization": "Bearer hb_..." }
    }
  }
}
```

Claude Code: `claude mcp add --transport http homebase http://127.0.0.1:8765/mcp --header "Authorization: Bearer hb_..."`

## Tools

| Tool | Needs | Returns |
|---|---|---|
| `what_can_i_see()` | any grant | The agent's own rooms, kinds, detail, history window, expiry |
| `who_is_home(room?)` | presence | Anyone home; per room: people, activities (aggregate: yes/no only) |
| `where_is(item)` | objects, summary+ | Where it is now, or where it was last seen, and since when |
| `pets_status()` | pets | Pets now plus the last 12 hours (aggregate: pet kinds in view only) |
| `recent_events(hours, room?)` | summary+ | Timeline of changes within the history window |
| `ask_home(question)` | summary+ | Answer built only from facts in the grant (full detail: phrased by the local model, with sources) |
| `daily_recap(date?)` | summary+ | Narrative (full) or highlights (summary), plus exact totals |

A room that isn't shared gets the same reply as a room with no camera, so an agent can't map
unshared parts of the home. An answer at `full` detail is generated from the grant's facts only:
the local model never sees anything outside the grant, so nothing can leak through its wording.
