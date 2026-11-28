# Two agents, one home (MCP over HTTP)

Scripted day: 154 frames → 37 events. Local model for full-detail answers: `Qwen3-VL-4B-Instruct-GGUF` via Lemonade. Time of questions: 9:00 PM local.

| Agent | Rooms | Kinds | Detail | History |
|---|---|---|---|---|
| Hermes | living room, porch | activities, objects, pets, presence | full | last 24 hours |
| Cloud assistant | whole home (no per-room detail) | presence | aggregate | last 24 hours |

## Hermes

**what_can_i_see()** · 0.0s
```json
{
  "ok": true,
  "access": {
    "agent": "Hermes",
    "rooms": [
      "living room",
      "porch"
    ],
    "cameras": [
      "Living room cam",
      "Porch cam"
    ],
    "kinds": [
      "activities",
      "objects",
      "pets",
      "presence"
    ],
    "detail": "full",
    "history": "last 24 hours",
    "expires": "never"
  }
}
```
**who_is_home()** · 0.0s
```json
{
  "ok": true,
  "anyone_home": true,
  "rooms": [
    {
      "room": "living room",
      "camera": "Living room cam",
      "people": 2,
      "activities": [
        "watching tv"
      ],
      "as_of": "today at 8:41 pm"
    },
    {
      "room": "porch",
      "camera": "Porch cam",
      "people": 0,
      "activities": [],
      "as_of": "today at 5:48 pm"
    }
  ]
}
```
**where_is(item="keys")** · 0.0s
```json
{
  "ok": true,
  "found": true,
  "results": [
    {
      "item": "keys",
      "location": "bookshelf",
      "room": "living room",
      "camera": "Living room cam",
      "visible_now": true,
      "since": "today at 8:40 pm"
    }
  ]
}
```
**ask_home(question="Did a package come today, and is it still there?")** · 1.7s
```json
{
  "ok": true,
  "answer": "Yes, a package appeared at the front door step at 11:30 am today, but it was no longer there by 5:47 pm today [E15, E22].",
  "phrased_by": "Qwen3-VL-4B-Instruct-GGUF",
  "sources": [
    "today at 11:30 am, Porch cam (porch): package appeared on/at front door step",
    "today at 5:47 pm, Porch cam (porch): package no longer seen at front door step"
  ]
}
```
**ask_home(question="What did we eat today?")** · 0.0s
```json
{
  "ok": true,
  "answer": "Nothing shared with you was recorded today.",
  "phrased_by": "fallback",
  "sources": []
}
```
**who_is_home(room="kitchen")** · 0.0s
```json
{
  "ok": false,
  "error": "No shared camera covers 'kitchen'."
}
```
**daily_recap()** · 10.0s
```json
{
  "ok": true,
  "recap": "At 9:00 am, the dog was sleeping in the living room [E14]. By 11:30 am, a package appeared on the front door step [E15]. At 12:30 pm, the dog woke up and began waiting, then ate at 1:00 pm before leaving at 1:10 pm [E16, E17, E18]. At 5:45 pm, a person arrived and stood at the porch, then left by 5:47 pm, leaving the package gone [E19, E20, E21, E22]. At 5:50 pm, another person arrived, started working, and placed keys on the coffee table and a laptop on the sofa [E23, E24, E25, E26]. At 7:15 pm, a second person joined, someone started watching TV, the dog appeared lying down, the worker stopped, and the laptop was removed from the sofa [E32, E33, E34, E35, E36]. Finally, at 8:40 pm, the keys were moved from the coffee table to the bookshelf [E37].",
  "phrased_by": "Qwen3-VL-4B-Instruct-GGUF",
  "totals": {
    "events": 19,
    "arrivals": 2,
    "departures": 1,
    "activities": [
      "standing",
      "watching tv",
      "working"
    ],
    "pets_seen": [
      "dog"
    ],
    "objects_moved": [
      "keys"
    ],
    "rooms": [
      "living room",
      "porch"
    ]
  }
}
```

## Cloud assistant

**what_can_i_see()** · 0.0s
```json
{
  "ok": true,
  "access": {
    "agent": "Cloud assistant",
    "rooms": [
      "whole home (no per-room detail)"
    ],
    "cameras": [
      "3 camera(s)"
    ],
    "kinds": [
      "presence"
    ],
    "detail": "aggregate",
    "history": "last 24 hours",
    "expires": "never"
  }
}
```
**who_is_home()** · 0.0s
```json
{
  "ok": true,
  "anyone_home": true,
  "as_of": "8pm"
}
```
**where_is(item="keys")** · 0.0s
```json
{
  "ok": false,
  "error": "Not shared with you: object locations. Ask the resident to add 'objects' to your access."
}
```
**ask_home(question="What is everyone doing?")** · 0.0s
```json
{
  "ok": false,
  "error": "Not shared with you: questions about the home (needs 'summary' detail; your access is 'aggregate')."
}
```

## Resident's audit log

| Time | Agent | Tool | Decision | Note |
|---|---|---|---|---|
| 02:00Z | hermes | what_can_i_see({}) | allowed | 1 items |
| 02:00Z | hermes | who_is_home({"room": null}) | allowed | 2 items |
| 02:00Z | hermes | where_is({"item": "keys"}) | allowed | 1 items |
| 02:00Z | hermes | ask_home({"question": "Did a package come today, and is it still there?"}) | allowed | 4 items |
| 02:00Z | hermes | ask_home({"question": "What did we eat today?"}) | allowed | 0 items |
| 02:00Z | hermes | who_is_home({"room": "kitchen"}) | denied | No shared camera covers 'kitchen'. |
| 02:00Z | hermes | daily_recap({"date": null}) | allowed | 19 items |
| 02:00Z | cloud-assistant | what_can_i_see({}) | allowed | 1 items |
| 02:00Z | cloud-assistant | who_is_home({"room": null}) | allowed | 1 items |
| 02:00Z | cloud-assistant | where_is({"item": "keys"}) | denied | Not shared with you: object locations. Ask the resident to add 'objects' to your access. |
| 02:00Z | cloud-assistant | ask_home({"question": "What is everyone doing?"}) | denied | Not shared with you: questions about the home (needs 'summary' detail; your access is 'aggregate'). |
