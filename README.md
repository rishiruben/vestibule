# Vestibule

Vestibule runs on a computer in your home. It takes a frame from each camera, asks a small vision
model on that computer what's in it, and keeps the answer as text: "2 people in the kitchen,
cooking", "keys moved from the coffee table to the bookshelf". AI agents such as Hermes or Claude
connect over MCP and ask things like who's home or where the keys are. They get text, filtered by
house rules you set, and never a picture.

<picture>
  <source srcset="docs/assets/app-home-dark.webp" media="(prefers-color-scheme: dark)">
  <img src="docs/assets/app-home.webp" width="1280" alt="The Vestibule app on a demo home: rooms with people and pets, and today's timeline of changes.">
</picture>

## Install

You need Python 3.11 or newer. For real cameras you also need [Lemonade](https://lemonade-server.ai)
running on the same computer; the demo home works without it.

```bash
git clone https://github.com/rishiruben/vestibule.git
cd vestibule
python3 install.py
```

`install.py` creates `.venv`, installs Vestibule, downloads the vision model through Lemonade
(LFM3-VL-2B, 1.4 GB) and runs a check. On Windows, use `py install.py`.

```bash
.venv/bin/vestibule demo     # demo home, no cameras: http://localhost:8090
.venv/bin/vestibule start    # your home: http://localhost:8080
.venv/bin/vestibule doctor   # checks Python, Lemonade, the model and a test frame
```

Add cameras from the app: this computer's webcam, a phone's browser, any snapshot URL on your
network, or a Reolink camera. For phones, start with `vestibule start --phone` (phone browsers need
HTTPS for the camera; see [docs/CAMERAS.md](docs/CAMERAS.md)).

**Rep coach:** open **Workouts** in the app, or `/workout` on a paired phone. It counts squats,
push-ups, bicep curls and lunges and checks form with pose tracking on the device. After each set,
the local model writes two sentences of coaching. Agents with the "workouts" permission see the
numbers and the coaching, never the frames.

## How it works

1. A camera sends a frame, every 30 seconds by default.
2. If the picture hasn't changed, nothing else happens. In one 90-second test, 89 frames needed 10
   model calls.
3. Otherwise Lemonade runs LFM3-VL-2B on the frame, which takes about 4 seconds on an M2 Mac.
4. Vestibule compares the description with the last one and records what changed.
5. When an agent asks, the answer is built only from the changes its access allows, after the
   house rules.

You can tell it which pets live in the home and what each camera usually sees, and fix a wrong label
from the timeline. A fix rewrites past entries and applies to every later frame from that camera.

## What an agent sees

In the demo home, the Hermes agent sees the dog, people arriving in the kitchen and the keys moving.
It doesn't see the parent holding a baby (children rule), the laptop on the sofa (valuables rule) or
anything in the nursery (a private room). Asked "was there a baby in the living room today?", it gets
"I can't see anything about that today in what I'm allowed to see", which is the same reply it gets
when nothing happened.

## Privacy

- Frames from your cameras can only be sent to an address on this computer or your home network.
  The check runs before any network call ([`vestibule/privacy.py`](vestibule/privacy.py)).
- House rules apply to every agent, whatever access it has: children, valuables, health, private
  rooms, quiet hours and whether anyone is home. A recommended set is on from the start.
- A room an agent can't see gets the same reply as a room with no camera.
- For each change, one frame is kept so you can check the label. It's encrypted, deleted after 3
  days by default, never kept for private rooms, and no MCP tool can read it
  ([`vestibule/frames.py`](vestibule/frames.py)).
- Each agent has its own token. Every request, answered or refused, is logged with what was held
  back, and you can revoke access at any time.

## Agents

In the app, Agents → Connect Hermes gives you one command that adds Vestibule to Hermes and tests
the connection. For an agent on another computer, run `vestibule start --lan`. Other MCP clients and
manual setup are in [docs/AGENTS.md](docs/AGENTS.md).

| Tool | Returns |
|---|---|
| `who_is_home` | Whether anyone is home, and per room: people and what they're doing |
| `where_is` | Where an item is now, or where it was last seen |
| `pets_status` | Pets now and over the last 12 hours |
| `recent_events` | The timeline of changes |
| `ask_home` | An answer built only from facts the agent may see |
| `daily_recap` | A summary of the day with exact totals |

## Accuracy

Household → Check what it saw lets you mark saved frames right or wrong, and
`scripts/eval_home.py` scores local models on those frames without anything leaving the computer.
Results on a public test set are in [eval/RESULTS.md](eval/RESULTS.md).

## Status

Early. It has been built and run on one M2 Mac with 16 GB of memory, with a MacBook webcam, a
Reolink camera and Hermes as the agent.

- In the dark, the 2B model sometimes calls a dog a cat. Telling Vestibule which pets you have, and
  fixing labels, corrects it.
- The installer is written for Windows and Linux too, but has only been tested on macOS.
- The agent server uses plain HTTP on your home network. There's no TLS yet.
- Video only for now. Audio, and rep counting with form feedback, are next.

More: [docs/CAMERAS.md](docs/CAMERAS.md), [docs/AGENTS.md](docs/AGENTS.md),
[eval/RESULTS.md](eval/RESULTS.md).

This is an independent second implementation of the Homebase product
([rishiruben/homebase](https://github.com/rishiruben/homebase)).

## Third-party

- [Lemonade](https://lemonade-server.ai) serves the local models.
- [reolink-aio](https://github.com/starkillerOG/reolink_aio) (MIT) for Reolink cameras over port 9000;
  it pulls in aiortsp (LGPL-3.0, used unmodified as a library).
- MCP Python SDK (MIT).

## License

Not yet licensed. It will be published under the MIT license.
