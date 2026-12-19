# Connecting an agent

Vestibule exposes the home to other agents (Hermes Agent, Claude, any MCP client) through an MCP
server. Each agent gets its own **grant** and token, and receives only what that grant and your house
rules allow. Every call, allowed or denied, is written to the audit log.

## 1. Give the agent access

```bash
python -m vestibule grant add Hermes --cameras living,porch --kinds presence,activities,pets,objects --detail full --history 24
```

| Option | Values | Meaning |
|---|---|---|
| `--cameras` | camera ids, or `*` | Which cameras, and so which rooms, it can see |
| `--kinds` | `presence`, `activities`, `pets`, `objects`, `food`, `workouts`, `audio`, `sensors`, `plants` | Which kinds of facts |
| `--detail` | `aggregate` | Home-level yes/no only, no rooms, times to the hour |
| | `summary` | Per-room facts and events with exact times; wording is deterministic (no model) |
| | `full` | Everything above, plus answers and recaps phrased by the local model |
| `--history` | hours, `0` (live only) or `all` | How far back it can look |
| `--expires-days` | number | Optional expiry |

The token (`vst_...`) is printed **once**; only its hash is stored. Revoke at any time with
`python -m vestibule grant revoke hermes`, which takes effect on the agent's next call. Review what each
agent asked with `python -m vestibule audit --agent hermes`.

## 2. Start the server

```bash
python -m vestibule serve --http --port 8765          # http://127.0.0.1:8765/mcp
```

It listens on localhost by default. To reach it from another machine (for example Hermes on another
computer), use `--host 0.0.0.0`. Add `--tls-auto` to serve HTTPS with a certificate Vestibule makes
for this computer's address (kept in `~/.vestibule/certs`), or keep it on a trusted network. The
tokens are bearer tokens. For an agent on the same machine, stdio needs no network at all:

```bash
VESTIBULE_AGENT_TOKEN=vst_... python -m vestibule serve --stdio
```

## 3. Point the agent at it

Any MCP client that supports Streamable HTTP with a custom header works. Generic config:

```json
{
  "mcpServers": {
    "vestibule": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp",
      "headers": { "Authorization": "Bearer vst_..." }
    }
  }
}
```

Claude Code: `claude mcp add --transport http vestibule http://127.0.0.1:8765/mcp --header "Authorization: Bearer vst_..."`

## Hermes (Nous Research Hermes Agent)

Hermes supports HTTP MCP servers with custom headers
([docs](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp)).

1. In the Vestibule app: **Agents → Connect an agent**, name it "Hermes", and choose rooms, kinds and
   detail. Copy the token. It's shown once.
2. On the computer running Vestibule, start the agent server so Hermes can reach it:
   `python -m vestibule serve --http --host 0.0.0.0 --port 8765 --public-url http://<this computer's IP>:8765`
3. On the machine running Hermes, add to `~/.hermes/config.yaml`:
   ```yaml
   mcp_servers:
     vestibule:
       url: "http://<this computer's IP>:8765/mcp"
       headers:
         Authorization: "Bearer vst_..."
   ```
   Then check it with `hermes mcp test vestibule`, and run `/reload-mcp` in a session (or start a new one).
   Its tools appear as `mcp_vestibule_who_is_home`, `mcp_vestibule_ask_home`, and so on.
4. **Notes:**
   - The token sits in plain text in Hermes's config file, so keep that file private (`chmod 600`).
   - The connection is plain HTTP on your home network unless you start the server with `--tls-auto`.
   - If the computer's IP changes, update the URL. A DHCP reservation in the router avoids that.
   - If Hermes uses a proxy, add that IP to `NO_PROXY`.

## Tools

| Tool | Needs | Returns |
|---|---|---|
| `what_can_i_see()` | any grant | The agent's own rooms, kinds, detail, history window, expiry |
| `who_is_home(room?)` | presence | Anyone home; per room: people, activities (aggregate: yes/no only) |
| `where_is(item)` | objects, summary+ | Where it is now, or where it was last seen, and since when |
| `pets_status()` | pets | Pets now plus the last 12 hours (aggregate: pet kinds in view only) |
| `plants_status()` | plants | Each plant's room, how it looks against its usual score, soil, whether it needs water and why, plus plant events from the last 7 days (aggregate: counts only) |
| `recent_events(hours, room?)` | summary+ | Timeline of changes within the history window |
| `ask_home(question)` | summary+ | Answer built only from facts in the grant (full detail: phrased by the local model, with sources) |
| `daily_recap(date?)` | summary+ | Narrative (full) or highlights (summary), plus exact totals |
| `workout_summary(date?)` | workouts, summary+ | Sets, reps, form problems and coaching for a day; never frames |
| `routine_status(days?)` | summary+ | Routine baselines and anything unusual over the last N days |
| `recent_alerts(hours?)` | summary+ | Watcher alerts in the last N hours, after the house rules |
| `search_documents(query, source?, limit?)` | summary+, and a send/redact rule for that source | Email, Drive and local files, searched in the text the agent would get |
| `read_document(document_id)` | same | One document (up to 8 000 characters); chosen details appear as `[removed]` |
| `see_room(room)` | full, and pictures turned on for that camera | The latest saved picture with people, faces and privacy masks blurred locally, or nothing if any doubt |

Home Assistant entities brought in with `vestibule ha set --entity` appear in `recent_events` as
"sensors" events (for example "front door opened"), only for agents whose access includes `sensors`.

Plants added with `vestibule plants add` (or on the Plants page) produce "plants" events: "Fern needs
water (soil looks dry)", "Fern watered", "Fern looks worse than usual (2/5, usually 3/5: leaves
drooping)", "Fern looks like its usual self again". A plant's leaves read "learning what's usual" until
its first 6 checks are in. Only
agents whose access includes `plants` see them, in `plants_status` and `recent_events`. Plants on
cameras or rooms outside the agent's access, or hidden by a house rule, don't appear at all. Last
watering and check times are only given inside the agent's history window.

Documents are blocked for every agent and source until you pick a rule:

- **send**: the text as it is, minus your own house-rule words.
- **redact**: the original word for word, with the details you chose (`contacts`, `accounts`, `names`,
  `addresses`, `health`) replaced by `[removed]`. Contacts and account numbers are found by patterns;
  names, addresses and health details by the local model, which may only remove words copied exactly
  from the text. If the model is down or a document is too long to check fully, the document is held back.
- **block**: the source doesn't exist for that agent.

A held-back document looks the same as a missing one; the activity log says why. Set sources up with
`vestibule sources set files --folder ~/Documents --on`, email with
`vestibule sources set gmail --user you@gmail.com --on` plus `VESTIBULE_IMAP_PASSWORD` (an app password;
the mailbox is opened read-only), and Drive with either the Drive desktop folder (`--folder`) or
`--token-file` holding a `drive.readonly` OAuth token. Then `vestibule sources sync` (run it from a timer
to keep up) and `vestibule sources rule <agent-id> files redact`.

Pictures are off for every agent until you turn them on (Agents, or `PUT /api/agents/<id>/pictures`
with `{"cameras": ["living"]}`). They need `pip install 'vestibule[redact]'` and `vestibule models`
(two detectors, about 4 MB). Preview exactly what an agent would get at `/api/frames/<id>/redacted`,
and draw always-blurred rectangles per camera with `PUT /api/cameras/<id>/privacy-masks`.

A room that isn't shared gets the same reply as a room with no camera, so an agent can't map
unshared parts of the home. An answer at `full` detail is generated from the grant's facts only:
the local model never sees anything outside the grant, so nothing can leak through its wording.
