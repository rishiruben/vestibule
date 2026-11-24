# Homebase Gateway

**Your home's cameras, turned into text your agents can use, on your terms.**

Homebase Gateway runs on hardware in your home. Local vision models watch your cameras and turn what
they see into an indexed text timeline: who's home, where the keys are, what the dog is doing, how
your workout went. Your other AI agents (Hermes, Muse, or any MCP client, even cloud-based ones) can
then ask about your world in real time, but they only ever receive the **text you allow**. Pixels
never leave the house.

> **Status:** 2026-11-23. The resident app and house-rule boundaries are in, and the first live test on a real camera recorded only things that actually happened. See [eval/RESULTS.md](eval/RESULTS.md).
> This is an independent second implementation of the Homebase product
> ([rishiruben/homebase](https://github.com/rishiruben/homebase)), and the two will be compared.

## Try it (on this computer)

```bash
python3 -m venv .venv && .venv/bin/pip install pydantic==2.11.7 httpx==0.27.2 pillow==11.0.0 mcp==1.30.0 reolink-aio==0.23.2 cryptography==50.0.2
.venv/bin/python scripts/demo_app.py                 # a demo home, no cameras: open http://localhost:8090
```

With a real camera (needs [Lemonade](https://lemonade-server.ai/) running a vision model):

```bash
.venv/bin/python -m homebase camera add laptop "MacBook camera" "living room"
.venv/bin/python -m homebase run --vlm-model LFM3-VL-2B-GGUF   # app at http://localhost:8080
```

Then pair the camera from **Cameras → Pairing link** and open the link on the device. More:
[docs/CAMERAS.md](docs/CAMERAS.md), [docs/AGENTS.md](docs/AGENTS.md).

## Why

People want their persistent agents to have context about home life, but they won't hand a cloud
company images of their living room and family. A local model is the only thing that can sit in the
middle: it sees the pixels, so nothing else has to.

## What it will do

- **Perceive locally:** a vision-language model served by [Lemonade](https://lemonade-server.ai/)
  describes each camera frame as structured text.
- **Remember:** one searchable timeline of changes (not duplicate frames), with exact aggregates.
- **Learn the home:** tell it which pets live here and what each camera usually shows, and fix wrong
  labels from the timeline ("that wasn't a cat, it was the dog"). Fixes rewrite the past and apply to
  every future frame from that camera.
- **Saved frames, for you only:** the one frame behind each change, encrypted on disk, deleted after
  3 days by default, never kept for private rooms or moments a house rule touched, and unreachable
  by agents.
- **Boundaries:** house rules no agent can override: never share (or never record) children, valuables,
  private rooms, quiet hours, whether anyone is home, or your own words. A recommended set is on by default.
- **Share on your terms:** for each agent, choose cameras, rooms, kinds of data, level of detail,
  name masking and time windows. Every read is logged and access can be revoked.
- **Connect:** an MCP server (`ask_home`, `where_is`, `who_is_home`, `recent_events`,
  `workout_summary`, event subscriptions) filtered through those rules.
- **Flagship widgets:** rep coach, item finder, presence & pets, daily recap / ask-your-memory.

## Third-party

- [reolink-aio](https://github.com/starkillerOG/reolink_aio) (MIT) for Reolink cameras over port 9000; it pulls in
  aiortsp (LGPL-3.0, used unmodified as a library).
- MCP Python SDK (MIT).

## License

Private for now. It will be published under the MIT license before submission.
