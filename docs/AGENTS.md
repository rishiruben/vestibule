# Connecting an agent

Hermes, Claude and anything else that speaks MCP can ask Vestibule about your home. Each agent has its own
access and its own token, and gets only what that access and your house rules allow. Every request is kept,
with the exact reply.

## In the app

1. Open **Agents** and choose **Add an agent**.
2. Say who it is and what it may see. You can start from "Most things", "Pets and things, not people" or
   "Only whether someone is home", or choose room by room.
3. Press **Connect it** and paste what the page gives you:

| Agent | What you paste |
|---|---|
| Hermes | One command, on the computer Hermes runs on. It backs up Hermes's config, adds Vestibule and tests the connection. The code in it works once, for ten minutes. |
| Claude Code | One `claude mcp add` command, in a terminal. |
| Another agent | An address and a token, or the same as a config file. |

The page says so when the agent has said hello.

`vestibule start` runs the part that agents talk to as well. By default it only listens on this computer.
For an agent on another computer in your home, use `vestibule start --lan`.

**Good to know**

- The token is shown once. Vestibule stores only its hash, so keep the config file it goes into private
  (`chmod 600`).
- The connection is plain HTTP on your home network. For HTTPS, run the agent server yourself with
  `vestibule serve --http --host 0.0.0.0 --tls-auto`.
- If this computer's address changes, connect the agent again. Reserving the address in your router avoids that.
- If Hermes goes through a proxy, add this computer's address to `NO_PROXY`.
- To check from Hermes: `hermes mcp test vestibule`, then `/reload-mcp` or a new session. The tools are
  called `mcp_vestibule_who_is_home`, `mcp_vestibule_ask_home` and so on.

## What an agent can ask

| Tool | Needs | Returns |
|---|---|---|
| `what_can_i_see()` | nothing | Its rooms, kinds of facts, detail, how far back, and until when |
| `who_is_home(room?)` | presence | Whether anyone is home. Per room: how many people and what they're doing |
| `where_is(item)` | objects, plain facts | Where it is now, or where it was last seen, and since when |
| `ask_home(question)` | plain facts | An answer from the facts it may see, with the numbers and every time it happened in `data` |
| `recent_events(hours, room?)` | plain facts | What changed |
| `daily_recap(date?)` | plain facts | A day in short, with exact totals |
| `routine_status(days?)` | plain facts | What's usual, and what isn't |
| `pets_status()` | pets | The pets now, and in the last 12 hours |
| `plants_status()` | plants | How each plant looks next to its usual, its soil, whether it needs water and why, and the last 7 days |
| `workout_summary(date?)` | workouts, plain facts | Sets, reps, form and coaching. Never pictures |
| `recent_alerts(hours?)` | plain facts | Your alerts that went off, if it may see everything they're about |
| `search_documents(query, source?, limit?)` | a rule for that source | Mail, Drive and files, searched in the text it would get |
| `read_document(document_id)` | the same | One document, up to 8,000 characters. Details you hide read `[removed]` |
| `see_room(room)` | pictures, for that room | The latest picture with people, faces and masks blurred, or nothing when that's in doubt |
| `request_access(reason, kinds?, rooms?, hours?, ...)` | nothing | Asks you for more, and waits up to two minutes for your answer |
| `access_request(request_id)` | nothing | Whether you've answered: waiting, approved until when, denied or expired |

A room that isn't shared gets the same reply as a room without a camera, so an agent can't find out which
rooms you kept from it. At "Facts and answers" your local model puts answers into words, but only ever sees
the facts the agent may have. Nothing else can slip into the wording.

The names of your pets stay with you. An agent hears "the dog".

Questions about how something looks right now, like "is the stove on?", aren't in the record. You get to look
through the camera. An agent hears that there's nothing about that, whatever its access is.

### When it asks for more

The request shows up on Home and under **Agents**, in the agent's own words. You can say yes for 3 hours, for
today or always, share only part of it, or say no. An agent can have three requests waiting at once. After a
no, it can't ask for the same thing for six hours. House rules still win, and the request tells you when one does.

### Pictures

Pictures are off for every agent. You turn them on per room, under the agent's access, at "Facts and answers".
They need two small detectors (about 4 MB), which the app offers to download. In **Settings, Cameras, Set up**
you can mark parts of a camera's picture that are always blacked out.

### Email, Drive and files

Set them up under **Settings, Email and files**. No agent gets anything until you choose, per agent and source:

- **As it is:** the text, without what your house rules cover.
- **With details removed:** the original word for word, with what you ticked (names, contacts, account numbers,
  addresses, health) replaced by `[removed]`. Patterns find contacts and account numbers. Your local model
  finds the rest, and may only take out words that are in the text. If it isn't running, or the text is too
  long to check completely, the document is held back.
- **Not at all:** for that agent, the source doesn't exist.

A document that's held back looks the same as one that isn't there. The agent's page tells you why.

### Home Assistant

Connect it under **Settings, Home Assistant**. Sensors you add show up in your day, and agents see them only
with "sensors". The other way around, you pick one agent, and what that agent may see becomes sensors in Home
Assistant: `binary_sensor.vestibule_anyone_home`, how many people are in each room, and a `vestibule_alert`
event for each alert.

## From the command line

Everything above also works without the app. `vestibule` here is `.venv/bin/vestibule`.

```bash
vestibule grant add Hermes --cameras living,porch --kinds presence,pets,objects --detail summary --history 24
vestibule grant list
vestibule grant revoke hermes        # from its next request on
vestibule audit --agent hermes       # what it asked
```

| Option | Values | In the app |
|---|---|---|
| `--cameras` | camera ids, or `*` | Which rooms |
| `--kinds` | `presence`, `activities`, `pets`, `objects`, `food`, `workouts`, `audio`, `sensors`, `plants` | What kind of facts. The app sets these per room |
| `--detail` | `aggregate`, `summary`, `full` | Only whether someone is home, Plain facts, Facts and answers |
| `--history` | hours, `0` for only now, or `all` | How far back |
| `--expires-days` | a number | Until when |

Any MCP client that can send a header works:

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

An agent on this computer doesn't need the network at all: `VESTIBULE_AGENT_TOKEN=vst_... vestibule serve --stdio`.

The rest has commands too: `vestibule sources`, `vestibule ha`, `vestibule plants` and `vestibule models`, each
with `--help`. Without the app, passwords go in `VESTIBULE_IMAP_PASSWORD` and `VESTIBULE_HA_TOKEN`.
