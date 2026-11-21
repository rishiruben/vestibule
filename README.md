# Homebase Gateway

**Your home's cameras, turned into text your agents can use, on your terms.**

Homebase Gateway runs on hardware in your home. Local vision models watch your cameras and turn what
they see into an indexed text timeline: who's home, where the keys are, what the dog is doing, how
your workout went. Your other AI agents (Hermes, Muse, or any MCP client, even cloud-based ones) can
then ask about your world in real time, but they only ever receive the **text you allow**. Pixels
never leave the house.

> **Status:** Phase 0 (2026-11-20). Lemonade serves two small vision models on an M2 laptop, and both
> turn a frame into structured scene JSON in about 4–18 s ([eval/RESULTS.md](eval/RESULTS.md)).
> No app yet. See [PLAN.md](PLAN.md).
> This is an independent second implementation of the Homebase product
> ([rishiruben/homebase](https://github.com/rishiruben/homebase)), and the two will be compared.

## Why

People want their persistent agents to have context about home life, but they won't hand a cloud
company images of their living room and family. A local model is the only thing that can sit in the
middle: it sees the pixels, so nothing else has to.

## What it will do

- **Perceive locally:** a vision-language model served by [Lemonade](https://lemonade-server.ai/)
  describes each camera frame as structured text.
- **Remember:** one searchable timeline of changes (not duplicate frames), with exact aggregates.
- **Share on your terms:** for each agent, choose cameras, rooms, kinds of data, level of detail,
  name masking and time windows. Every read is logged and access can be revoked.
- **Connect:** an MCP server (`ask_home`, `where_is`, `who_is_home`, `recent_events`,
  `workout_summary`, event subscriptions) filtered through those rules.
- **Flagship widgets:** rep coach, item finder, presence & pets, daily recap / ask-your-memory.

## License

Private for now. It will be published under the MIT license before submission.
