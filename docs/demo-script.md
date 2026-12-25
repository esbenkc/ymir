# The demo script

`ymir demo` plays a story from [`ymir/demo/story.json`](../ymir/demo/story.json) in a fresh office on the mock
driver. The same story drives the videos (`scripts/record_demo.py`). Nothing in the server or the worker is
special-cased for the demo: scripted agent answers go through the same parser and side effects as real ones, so
a scripted `create_agent` really creates the agent.

```bash
ymir demo                 # a fresh office in a temp folder; the story plays at reading speed
ymir demo --fast          # about four times faster
ymir demo --scene 4       # scenes 1-3 happen at once, then scene 4 plays at reading speed
ymir demo --seed          # the end state at once, so you can click around
ymir demo --no-play       # an empty office with the scripted agents; you drive it
```

More flags: `--home DIR` (keep the demo office in a folder), `--port N`, `--host H`, `--no-open` (no browser).

## The file

```json
{
  "title": "Steve builds the phone",
  "user": "Steve",
  "about": "Steve, 2005: a small team is told to build a phone ...",
  "focus_names": {"hate about their phones": "Phone complaints", ...},
  "scenes": [ ... ],
  "turns": [ ... ]
}
```

- `user`: your display name in the demo (`YMIR_USER`).
- `focus_names`: names for the focus row, matched by a substring of a thread's first message.
- `unscripted` (optional): what an agent answers when you write a message of your own, or tap a button the story
  does not tap. Without it you get the mock driver's generic answer.
- `scenes`: what the user does, in order.
- `turns`: what the agents answer.

## Scenes

```json
{"n": 1, "title": "One question", "caption": "...", "steps": [
  {"id": "ask", "post": "What do people hate about their phones?", "open": true, "clip": "01-ask",
   "caption": "Odin answers in a thread, with a live trace"},
  {"pause": 2.5}
]}
```

Each step has exactly one action key. After every step except `pause`, the player waits until the office is
quiet (no queued or running job).

| Step | What it does |
|---|---|
| `{"post": "text", "id": "x", "in": ..., "open": true}` | Post a message. `id` names it for later steps. `in` is `"general"` (default), `{"thread": "x"}` or `{"channel": "name"}`. With `"open": true` the recorder opens its thread at once, so the live trace shows. |
| `{"run": "handle"}` | Run an agent now, as its schedule would. |
| `{"click": "label", "from": "handle"}` | Tap the button with that label on the newest message by that agent. |
| `{"react": "emoji", "note": "text", "from": "handle"}` | React to the newest message by that agent, with an optional note. |
| `{"secret": "value", "from": "handle"}` | Save a value in the newest key box by that agent. The demo writes it inside the demo folder, never to your `~/.config`. |
| `{"widget_send": "text", "from": "handle"}` | What a tap on a widget's send button does: a reply in the widget's thread. |
| `{"compact": true}` | Compact the shared context now. |
| `{"pause": seconds}` | Wait (scaled by `--fast`). |

`caption` on a scene is the line `ymir demo` prints when the scene starts; on a step it says what the step shows.
The videos carry no captions. `"clip": "name"` on a scene or a step marks where `scripts/record_demo.py` starts a
short clip (`assets/clips/<name>.gif` and `.mp4`).

## Turns

```json
{"match": {"agent": "odin", "kind": "reply", "contains": "hate about their phones"},
 "live": ["Reading notes/interviews.md", "Grouping 40 interviews by complaint"],
 "reply": {"reply": "**Three complaints** come up in almost every interview ...", "useful": true}}
```

In the demo, members look at a channel again after 3 seconds (30 minutes in a real office), and schedules are
checked every second.

- `match.agent`: the handle of the agent whose turn this answers.
- `match.kind`: `reply` (default), `scheduled`, `watch` or `action` (a button click).
- `match.contains`: text in the message the turn answers (case-insensitive).
- `prompt` (optional): text that must appear anywhere in the prompt, for example a reaction note.
- `live`: the steps the live trace shows before the answer lands. `delay_s` sets the time per step (default 0.6 s).
- `reply`: the JSON object a model would write ([the reply contract](reply-contract.md)).

Each turn answers once; the first unused match wins. An unscripted scheduled run or watch turn stays silent
(`useful: false`). Any other unscripted call gets the story's `unscripted` line, or the mock driver's generic answer
when the story has none.

## Write your own story

Copy `story.json`, change it, and play it with `ymir demo --story my-story.json`. The history beats of the
built-in story and their sources are in [demo-story.md](demo-story.md).
