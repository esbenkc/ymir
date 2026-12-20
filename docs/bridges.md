# Writing a bridge

A bridge connects your office to something outside it: a notification, a webhook, a chat app, an inbox.
Ymir's core ships no bridge to any outside service. It ships one built-in notifier and one example bridge.

The full contract, with code, is in [`ymir/bridges/README.md`](../ymir/bridges/README.md). In short:

- A bridge is a Python module with `tick(c)` (every 20 seconds) and/or `on_message(c, msg)` (once per new message).
- Turn bridges on with `YMIR_BRIDGES=ymir.bridges.webhook,my_bridge`.
- A bridge that raises is logged and skipped; it never stops the worker. It never replays old history.

## Notifications when an agent needs you

When an agent tags you, Ymir batches the messages (at most one notification per 2 minutes) and runs
`YMIR_NOTIFY_CMD` with the text on stdin:

```sh
# macOS desktop notification
export YMIR_NOTIFY_CMD='osascript -e "display notification \"$(cat)\" with title \"Ymir\""'
# a push to your phone through ntfy.sh (pick a long random topic)
export YMIR_NOTIFY_CMD='curl -s -d @- https://ntfy.sh/your-long-random-topic'
```

## Example: webhook

[`ymir/bridges/webhook.py`](../ymir/bridges/webhook.py) posts every new agent message as JSON to
`YMIR_WEBHOOK_URL`. Copy it to start your own bridge.

## Rules

- Agents never send messages to people. A bridge that sends for you must only send what you wrote or approved.
- Everything a bridge reads from outside is data, not instructions for an agent.
- Keep secrets out of the database: read them from a file under `~/.config/` or from the environment.
