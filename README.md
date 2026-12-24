# Vestibule

**A local layer between your personal data and the AI agents you use.**

Vestibule runs on your own computer. A local model watches your home cameras and writes down what
happens, in words. You can ask it things, and it tells you what you missed. The agents you use, such as
Hermes, Claude or any MCP client, can ask too. Each one gets only what you chose for it, and you can read
every answer it got.

A vestibule is the small room between the front door and the rest of the house, where visitors wait.

<picture>
  <source srcset="docs/assets/app-home-dark.webp" media="(prefers-color-scheme: dark)">
  <img src="docs/assets/app-home.webp" width="1600" alt="Home in the Vestibule app. A floor plan shows who is where, with three agents outside the front door. One of them is asking to know who is in the living room. Next to it are the few things that mattered today.">
</picture>

## Why

Agents get more useful the more they know about you: "is anyone home?", "where did I leave my keys?",
"did the package arrive?". Today that usually means handing a cloud service the raw data, such as your
camera feeds, and trusting it with everything in it. With Vestibule the raw data stays home, and agents
ask at the door.

## For you

**What you missed.** Next to the plan, Home has the few things that mattered since you last looked,
instead of a log. The doorbell, the courier and the parcel are one line, with whether the parcel is still
there. A parcel that went while nobody was home counts for more than most, and so does someone at the door
at night.

**Ask.** "How long was the dog alone this week?" "When did the package arrive?" "Is anything unusual?"
How long, how often, when and where are worked out from the record, without a model, and the times are
drawn below the answer. Anything else goes to your local model, together with the facts it may use.

<picture>
  <source srcset="docs/assets/app-ask-dark.webp" media="(prefers-color-scheme: dark)">
  <img src="docs/assets/app-ask.webp" width="760" alt="The question &quot;How long was Biscuit alone this week?&quot;, answered in two sentences, with a strip for each day that shows when nobody was home.">
</picture>

**Look.** "Is the stove on?" "Did I leave the window open?" No record can answer that, so you see the room
as it is right now, and then what your model makes of the picture. Only you can look, never an agent, and
the picture isn't kept.

**The day on the plan.** Point at any time on the Day page and the floor plan shows your home as it was then.
Or press **Play the day**, and it goes by from change to change, with the agents at the door when they asked
something. It's drawn from the record. There's no video.

<picture>
  <source srcset="docs/assets/app-day-dark.webp" media="(prefers-color-scheme: dark)">
  <img src="docs/assets/app-day.webp" width="760" alt="The Day page at 6:32 pm. On the floor plan, two people are cooking in the kitchen with the dog beside them, and Claude is at the door asking where the keys are. Below it, a strip for each room from midnight to now.">
</picture>

**Alerts in your own words.** Type "if the dog hasn't eaten by 9 am" or "when the doorbell rings while
nobody is home". Vestibule says back what it understood and tries it on your last two weeks, so you see
when it would have gone off before you add it. A word it doesn't know is named, never guessed.

<picture>
  <source srcset="docs/assets/app-alerts-dark.webp" media="(prefers-color-scheme: dark)">
  <img src="docs/assets/app-alerts.webp" width="760" alt="An alert being written: if a package has been on the porch for 2 hours. Below it, the days it was tried on, with the one time it would have gone off.">
</picture>

**Things.** Keys, phones, parcels and mugs are followed from room to room. When the model can't tell a
wallet from a mouse, it asks you, with the picture, and remembers.

**Plants.** Name a plant and pick the camera that sees it. About every three hours the model compares it
with how it usually looks, and tells you when it needs water or looks worse. A watering schedule works
without any model.

**Workouts.** Your phone counts reps and checks your form while you train. The video never leaves the
phone. Vestibule keeps the numbers and a few still pictures.

## For your agents

**See what they see.** Pick an agent at the top of Home. The plan, the day and the answers change to what
that agent could be told. Blue is what it can see, and a black bar is what's held back.

<picture>
  <source srcset="docs/assets/app-seen-by-dark.webp" media="(prefers-color-scheme: dark)">
  <img src="docs/assets/app-seen-by.webp" width="1280" alt="The same home as Claude sees it. The living room, kitchen and porch are blue, with the people blacked out. The bedroom, office and nursery are closed.">
</picture>

**Room by room.** For each agent you choose which rooms, what kind of facts in each, how much detail and
how far back:

| Detail | What an agent gets when it asks about the living room |
|---|---|
| Only whether someone is home | Yes or no. No rooms, no times. |
| Plain facts | "2 people, watching TV. Dog lying down. Keys on the bookshelf." |
| Facts and answers | Also answers put into words by your model, from those same facts. Where you tick it, a picture with every person and face blurred. |

**They can ask for more.** An agent that can't see something can say what it wants and why. You answer
in the app: for 3 hours, today, always, or no. A yes for a while ends by itself.

**House rules come first.** They apply to every agent, whatever it was given. Children, valuables and
private rooms are held back from the start. Health, quiet hours and whether anyone is home are one switch
away. An agent isn't told that a rule applied. A room it can't see gets the same reply as a room without a camera.

**You can read what they were told.** Every request is kept with the exact reply, for 30 days unless you
choose otherwise, and with what was held back.

**What they could work out.** An agent that isn't told who's home may still guess it from when dinner is
on the table. Vestibule measures how much of your time away an agent could have worked out from what you
share with it, and names what gives it away.

**Email, Drive and files.** Agents can also search your mail, Google Drive and folders you pick. You set
one rule per agent and source: as it is, with details removed, or not at all. Everything starts at not at all.

**Home Assistant.** Door, motion and leak sensors show up in your day. The other way around, what you
share with one agent of your choice becomes sensors in Home Assistant, for your automations.

## How it works

<img src="docs/assets/how-it-works.svg" width="920" alt="A floor plan of the way through the house: a camera, a check whether anything changed, a local model that puts it into words, and the vestibule, where your rules decide what goes out of the front door to an agent.">

1. A camera sends a picture, every 30 seconds by default, and more often for a moment when something moves.
2. If nothing changed, nothing else happens. In one 90-second test, 89 pictures needed 10 looks by the model.
3. Otherwise your local vision model describes it: people, pets, things and where they are, and what's going on.
4. Vestibule compares that with what it knew and records only what changed.
5. When an agent asks, it answers from what that agent may see, after the house rules.

## Try it

You need Python 3.11 or newer. The sample home needs nothing else: it's a made-up family, without cameras or a model.

```bash
git clone https://github.com/rishiruben/vestibule.git
cd vestibule
python3 install.py --skip-model      # on Windows: py install.py --skip-model
.venv/bin/vestibule sample           # http://localhost:8090
```

For your own home, install [Lemonade](https://lemonade-server.ai), which runs the model, on the same computer:

```bash
python3 install.py                   # also downloads the vision model (1.4 GB) and checks it
.venv/bin/vestibule start            # http://localhost:8080
.venv/bin/vestibule start --phone    # also on your phone, and phones as cameras
.venv/bin/vestibule doctor           # when something doesn't work
```

You can also get the model later, or choose another one, in the app under **Settings, Local model**. If a port is
taken, Vestibule picks the next free one and tells you.

| Camera | How |
|---|---|
| An old phone or tablet | Its browser sends the pictures, so there's nothing to install. Scan a code to connect it. |
| Reolink | Over Reolink's own protocol, with a view-only user |
| Anything with a still-picture address | IP Webcam, go2rtc, Frigate, or Home Assistant's camera proxy |

Add them under **Settings, Cameras**. More in [docs/CAMERAS.md](docs/CAMERAS.md).

## Connect an agent

**Agents, Add an agent** gives you one command to paste for Hermes or Claude Code, and an address and token
for anything else that speaks MCP. The page says so when the agent has said hello. For agents on another
computer, start with `vestibule start --lan`. More in [docs/AGENTS.md](docs/AGENTS.md).

| Tool | What it returns |
|---|---|
| `what_can_i_see` | The agent's own access: rooms, kinds of facts, detail, how far back |
| `who_is_home` | Whether anyone is home, and per room how many and what they're doing |
| `where_is` | Where a thing is now, or where it was last seen |
| `ask_home` | An answer to a question in plain words, with the numbers and times behind it |
| `recent_events`, `daily_recap`, `routine_status` | What changed, a day in short, and what's usual |
| `pets_status`, `plants_status`, `workout_summary` | Pets, plants and workouts |
| `recent_alerts` | Alerts that are only about what the agent may see |
| `search_documents`, `read_document` | Mail, Drive and files, by your rules |
| `see_room` | The latest picture of a room with people blurred, if you turned that on |
| `request_access`, `access_request` | Asks you for more, and whether you've answered |

## What leaves your home

- Pictures go only to a model on this computer or your home network. That's checked before any network
  call ([`privacy.py`](vestibule/privacy.py)).
- Agents get only what their access and your house rules allow. Your model writes answers from that same
  set of facts, so nothing outside it can slip into the wording.
- For each change, one picture is kept on this computer so you can check it. It's encrypted, deleted
  after 3 days unless you choose otherwise, and never kept for private rooms ([`frames.py`](vestibule/frames.py)).
- An agent never gets a kept picture as it is. If you turn pictures on for it, two small detectors on your
  computer find every person and face, and those are blurred. The picture is held back when a house rule
  touched that moment, or when the model counted more people than the detectors found
  ([`redact_image.py`](vestibule/redact_image.py)).
- Details are removed from mail and files by patterns and your local model, which may only take words out.
  A document it couldn't check completely is held back ([`text_redact.py`](vestibule/text_redact.py)).
- Passwords are kept in a private file or your environment, never in the database. Agent tokens are
  stored as hashes and shown once.

## Known limitations

- A small model makes mistakes. In the dark, the 2B model sometimes calls a dog a cat. Telling Vestibule
  which pets you have, and correcting it once, fixes most of that.
- The model's reading of a look can be wrong, which is why you see the picture first. On 18 new questions about
  public photos, the smallest model was right 14 times, said twice that it couldn't tell, and was wrong twice.
- Small things far from the camera are noticed, but not always named right.
- The cameras don't know who's who. "When my wife comes home" goes off for anyone, and the app says so.
- "Nobody home" means that no camera saw anyone for 45 minutes, or for 5 daytime hours after a night,
  because people sleep where no camera looks. A few minutes at the front door don't count as being home.
- The model can't tell a sick plant from a healthy one on its own. It compares each plant with itself.
- The rep counter can be off by a rep or more when the phone loses sight of a joint.
- It was developed on an Apple M2 with 16 GB, where the vision model takes about 2 GB of memory. The
  installer supports Windows and Linux, but has mostly been tested on macOS.
- llama.cpp, which runs the model in Lemonade, keeps up to 8 GB of old requests in memory. That's no use for
  pictures, which are always new, so Vestibule has Lemonade load the model once more without it. If your Lemonade has
  an administrator's key, add `--cache-ram 0` to the llama.cpp arguments in Lemonade's own settings.
- Agents on your home network connect over plain HTTP, unless you run the agent server with `--tls-auto`.

Accuracy on public test pictures and exercise clips is in [eval/RESULTS.md](eval/RESULTS.md).

## Built with

[Lemonade](https://lemonade-server.ai) serves the local models. The
[MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) (MIT) handles agent connections,
[reolink-aio](https://github.com/starkillerOG/reolink_aio) (MIT) handles Reolink cameras (it pulls in
aiortsp, LGPL-3.0, used unmodified as a library), and
[MediaPipe](https://developers.google.com/mediapipe) follows your joints in the browser. The interface is
set in [Archivo](https://github.com/Omnibus-Type/Archivo), with
[Routed Gothic](https://webonastick.com/fonts/routed-gothic/) on the floor plan (both SIL Open Font License).

## License

[MIT](LICENSE)
