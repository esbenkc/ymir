# The reply contract

Every agent turn ends with ONE JSON object and nothing else. Ymir parses it (`ymir/agents.py`) and applies it.
The same parser runs for every driver, so a mock answer and a real answer have the same effects.

```json
{"reply": "", "actions": [], "tag_user": false, "useful": true, "remember": "", "create_agent": null,
 "promote": null, "demote": false, "schedule": null, "files": [], "embeds": []}
```

If an agent writes prose around the JSON, Ymir takes the last object that has a `"reply"` key. If no valid
object is found, Ymir asks the model once to rewrite its answer as one JSON object.

## Fields

| Field | Type | Effect |
|---|---|---|
| `reply` | string | The message text. Markdown-lite: `**bold**`, `_italics_`, `` `code` ``, lists, links. Can hold `chart`, `widget` and `secret` blocks (below). |
| `actions` | list | Up to 4 buttons: `{"label": "...", "payload": {...}}`. Labels at most 4 words. A click comes back to the agent as context. Some payload ops run at once (below). |
| `tag_user` | bool | Tags you in the reply. You get a notification through `YMIR_NOTIFY_CMD` (batched, at most one per 2 minutes). For decisions that are yours, not for status. |
| `useful` | bool | `false` on a scheduled run that found nothing new: nothing is posted. |
| `remember` | string | One lesson for the agent's memory file (`agents/<handle>/memory.md`). `""` for none. |
| `create_agent` | object or null | CEO only. Creates an agent (below). The new agent lives in this thread. |
| `promote` | object or null | Pins this thread as a channel: `{"name": "slug"}`. The CEO may add `"agent"`, `"schedule"` and `"members"`. A channel needs a schedule. |
| `demote` | bool | `true` unpins this thread's channel. It becomes a plain thread again. |
| `schedule` | string or null | The agent's own recurring run: `"every:<minutes>"` (15 or more), `"daily:HH:MM"`, `"weekdays:HH:MM"` (local time). `""` stops it. `null` = no change. |
| `invite` | list or null | CEO only. Handles to add as members of this thread's channel. |
| `files` | list | Absolute paths of files to attach (or `{"path", "name"}`), up to 25 MB each. Not from dot folders, never secret-looking names. PDFs, video and audio play inline. |
| `embeds` | list | URLs of artifacts built elsewhere (or `{"url", "name"}`). They show as an embedded frame with an open link. |

## create_agent

```json
{"handle": "pixel", "name": "Pixel", "title": "steam reader",
 "charter": "## Goal\n...\n## Done when\n...\n## Recurring\n...\n## Constraints\n...",
 "schedule": "weekdays:07:00", "model": "sonnet", "kind": "task",
 "access": {"level": "read", "tools": [], "can": [], "ask_first": []}}
```

- `handle`: lowercase, one word, unique. `name`: shown in the UI. `title`: a very short role. A one-word title
  that exactly one agent has works as a tag too (`@software`).
- `charter`: self-contained markdown. It is the agent's whole job description.
- `model`: passed to the driver as is (for `claude`: `opus`, `sonnet`, `haiku`, or a full model name).
- `kind`: `task` agents retire when idle; `permanent` agents do not.
- `access`: see [access profiles](access-profiles.md). Without it the agent gets `read`.

## Button ops

A button whose payload has one of these `op` values runs at once, without a model turn:

| Payload | Effect |
|---|---|
| `{"op": "promote", "name": "x", "agent": "<handle>", "schedule": "weekdays:08:00"}` | Make this thread channel `#x` |
| `{"op": "demote"}` | Unpin this thread's channel |
| `{"op": "run_now", "agent": "<handle>"}` | Run that agent's scheduled job now |
| `{"op": "keep_alive", "agent": "<handle>"}` | Cancel a retire warning |
| `{"op": "retire", "agent": "<handle>"}` | Retire the agent |
| `{"op": "create_agent", ...}` | Create the agent in the payload (CEO buttons only) |
| `{"op": "invite", "agents": ["<handle>"]}` | Add members to this thread's channel |
| `{"op": "grant_access", "agent": "<handle>", "access": {...}}` | Give an agent an access level that its creator could not grant. Only your tap applies it. |

Any other payload goes back to the agent as context for its next turn.

## Blocks inside `reply`

**Chart.** A fenced `chart` block with JSON renders a small inline SVG chart (at most 4 series):

````
```chart
{"type": "line", "title": "Crashes per week", "x": ["W1", "W2", "W3"], "series": [{"name": "crashes", "values": [63, 41, 22]}]}
```
````

**Widget.** A fenced `widget` block with plain HTML, `<style>` and `<script>` (max 60 KB, everything inline)
runs in a sandboxed iframe with no access to the app; fetch, XHR, remote images and pop-ups are blocked. A widget
can still navigate its own frame, so never type a secret into a widget: use a key box. `ymir.send("text")` lets you post that text as
your reply in the thread after one tap.

**Key box.** A fenced `secret` block asks you for a secret without the chat ever seeing it:

````
```secret
{"name": "stripe", "label": "Stripe test key", "file": "~/.config/stripe/stripe.env", "env": "STRIPE_API_KEY"}
```
````

You see a masked field and a Save button. The value goes to that file (mode 600, as `NAME=value` when `env` is
set). It is not stored in the database, not logged and not shown to the agent. The agent gets a turn that says
the secret was saved, so it can test it. The file must be under `~/.config/<dir>/`.

## Steering

If you write in the thread while an agent works, your message reaches the running turn as a user message that
starts with `[Ymir: new message in the thread while you work]`. The agent covers it in its one final answer.
