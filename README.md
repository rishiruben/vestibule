# Vestibule

**The filter between your home and your AI agents.**

Vestibule runs on a computer in your home. A local model turns what your cameras see into a text
timeline, and your agents (Hermes, Claude or any MCP client) get only the text you allow. Pictures
never leave the house.

<picture>
  <source srcset="docs/assets/app-home-dark.webp" media="(prefers-color-scheme: dark)">
  <img src="docs/assets/app-home.webp" width="1280" alt="The Vestibule app: cameras online, rooms with people and pets, and a timeline of what changed.">
</picture>

## Install

You need Python 3.11 or newer and [Lemonade](https://lemonade-server.ai) running on the same
computer. The demo home works without Lemonade.

```bash
git clone https://github.com/rishiruben/vestibule.git
cd vestibule
python3 install.py
```

`install.py` creates `.venv`, installs Vestibule, downloads the vision model through Lemonade
(LFM3-VL-2B, about 1.4 GB) and runs a check. On Windows, use `py install.py`.

```bash
.venv/bin/vestibule demo     # a demo home with no cameras: http://localhost:8090
.venv/bin/vestibule start    # your home: http://localhost:8080
.venv/bin/vestibule doctor   # checks Python, Lemonade, the model and a test frame
```

In the app, add a camera under **Cameras**: this computer's webcam, a phone's browser, any snapshot
URL on your network, or a Reolink camera. Then tell it about your home under **Household**.

## How it works

1. **A model on your computer describes each frame.** Lemonade serves the vision model locally.
   Frames where nothing changed skip the model, and the rest become one searchable timeline of
   changes ("dog appeared, lying", "keys moved from coffee table to bookshelf").
2. **Your rules decide what the text can say.** House rules hold back children, valuables, health,
   private rooms or quiet hours from every agent. Each agent also gets its own rooms, kinds of facts,
   detail level and history window.
3. **Agents ask over MCP.** They can ask who's home, where the keys are or what happened today.
   Every request is logged, and you can revoke access at any time.

From the demo home, the Hermes agent sees "dog appeared", "2 people arrived" and "keys moved", but
not the parent holding a baby (children rule), the laptop on the sofa (valuables rule) or anything
in the nursery (a private room, which to Hermes looks the same as a room with no camera).

## What Vestibule guarantees

- **Pictures stay home.** Home frames can only be sent to a local address. The check runs in code
  before any network call, and public hostnames are refused even when they resolve to your network
  ([`vestibule/privacy.py`](vestibule/privacy.py)).
- **Rules no agent can override.** House rules apply to every agent, whatever access it was given.
  A recommended set is on from the first run.
- **Saved frames are yours alone.** The one frame behind each change is encrypted on disk, deleted
  after 3 days, never kept for private rooms or moments a house rule touched, and unreachable by agents.
- **Every request on the record.** Each agent has its own token. Every request, answered or refused,
  is logged with what was held back.

## Connect an agent

In the app, **Agents → Connect Hermes** gives you one command to paste; it adds Vestibule to Hermes
and tests the connection. For agents on another machine, run `vestibule start --lan`. Other MCP
clients, the tool list and the manual setup are in [docs/AGENTS.md](docs/AGENTS.md).

| Tool | Returns |
|---|---|
| `who_is_home` | Anyone home, and per room: people and what they're doing |
| `where_is` | Where an item is now, or where it was last seen |
| `pets_status` | Pets now and over the last 12 hours |
| `recent_events` | The timeline of changes |
| `ask_home` | An answer built only from facts the agent may see |
| `daily_recap` | The day's summary with exact totals |

## Accuracy

Vestibule learns your home: tell it which pets live there and what each camera usually shows, and
fix wrong labels from the timeline. Under **Household → Check what it saw** you can mark saved
frames right or wrong, and `scripts/eval_home.py` scores local models on those frames without
anything leaving the computer. Results on a public test set are in
[eval/RESULTS.md](eval/RESULTS.md).

## More

- [docs/CAMERAS.md](docs/CAMERAS.md): phones, snapshot URLs and Reolink cameras
- [docs/AGENTS.md](docs/AGENTS.md): access options, MCP setup, Hermes
- [eval/RESULTS.md](eval/RESULTS.md): model comparisons and live tests

> This is an independent second implementation of the Homebase product
> ([rishiruben/homebase](https://github.com/rishiruben/homebase)).

## Third-party

- [Lemonade](https://lemonade-server.ai) serves the local models.
- [reolink-aio](https://github.com/starkillerOG/reolink_aio) (MIT) for Reolink cameras over port 9000;
  it pulls in aiortsp (LGPL-3.0, used unmodified as a library).
- MCP Python SDK (MIT).

## License

Private for now. It will be published under the MIT license.
