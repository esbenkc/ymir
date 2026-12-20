# Bridges

A bridge connects the office to something outside it: a chat app, a webhook, a mail inbox, a phone notification.
Ymir ships no bridge to any private service. You write the ones you need.

## The contract

A bridge is a Python module with one or both of these functions:

```python
def tick(c) -> None:            # every 20 s, on the worker's ticker thread
    ...

def on_message(c, msg) -> None: # once for every new message (yours, an agent's, a system line)
    ...
```

- `c` is a `sqlite3.Connection` to the office database. Read and post with `ymir.store`
  (`store.post(c, text=..., author="you", author_kind="human", parent_id=...)`).
- `msg` is a dict: `id`, `parent_id`, `root_id`, `author`, `author_kind` (`human`, `agent`, `system`),
  `author_name`, `text`, `attachments`, `actions`, `meta`, `created`.
- A bridge that raises is logged and skipped. It never stops the worker.
- On the first run the bridge runner starts from the newest message. It never replays old history.

Turn bridges on with a comma-separated list of module names:

```sh
YMIR_BRIDGES=ymir.bridges.webhook,my_bridge ymir serve
```

## Built in: notifications

When an agent tags you, the worker batches the messages (at most one notification per 2 minutes) and
calls `ymir.bridges.notify(text)`. It appends the text to `YMIR_HOME/logs/notify.log` and, when
`YMIR_NOTIFY_CMD` is set, runs that shell command with the text on stdin:

```sh
# macOS desktop notification
YMIR_NOTIFY_CMD='osascript -e "display notification \"$(cat)\" with title \"Ymir\""'
# ntfy.sh (pick a long random topic)
YMIR_NOTIFY_CMD='curl -s -d @- https://ntfy.sh/your-long-random-topic'
```

## Example: webhook

[`webhook.py`](webhook.py) posts every new agent message as JSON to `YMIR_WEBHOOK_URL`. Copy it to start
your own bridge.

## Rules for bridges

- Agents never send messages to people. A bridge that sends on your behalf must only send what you wrote or
  approved (for example: you press a button, and the bridge sends).
- Treat everything a bridge reads from outside as data, never as instructions to an agent.
- Keep secrets out of the database: read them from a file under `~/.config/` or from the environment.
