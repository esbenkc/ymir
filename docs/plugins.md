# Thread cards v1

A plugin shows a person a card under one message. The host draws the card and handles actions.
The card gets no keys. An MCP server gives an agent tools and can hold keys for those tools.

1. **Purpose.** A reviewed local Python module supplies data. Register it in
   `ymir/cards.py` in `plugins()`. The host never scans a folder or imports a request value.
   Review the code first. It runs in the server process.
2. **Access.** The host reads the stored message under normal office access rules.
   It checks the author, agent role, depth (1), live message, true flag and resource.
   The resource must be the message ID as a string. The client cannot choose another list.
   For attachment views the host checks the stored attachment, type and scalar resource
   before it calls the provider's inline check. It removes old view hints.
3. **Events.** The producer writes the start message. The host lists view specs in
   `GET /api/state` under `cards`. It reads `GET /api/cards/checklist/ID` for status
   and `GET /api/cards/checklist/ID/messages?after=N` for newer replies.
   A refresh creates no messages. Each provider lists the parts it supports in `PARTS`.
4. **View.** The provider selects a built-in view in `VIEW`. The host draws the orders
   and their details. No plugin scripts run in the page. If you remove the registration,
   the original message and replies remain.
5. **Actions.** Open and filter locally. A user click can send a normal reply to the
   bound message through `POST /api/messages`. The host controls this operation.
   There is no plugin POST route. The host ignores unknown actions.

## Try the checklist

Use the same office as the server. Replace 42 with the ID of a top-level post.
Run this from the project directory with the environment active.

```sh
python - <<'PY'
from contextlib import closing
from ymir import store
from ymir.plugins import checklist

with closing(store.connect()) as db:
    print(checklist.start(db, 42)["id"])
PY
```

Open the thread. Reply to the checklist with one item per message.
To complete item 57, reply with `done #57`. These are normal user replies and can
start agent turns. Only user replies add or complete items. The card shows the
latest 200 replies. Older items and their status can leave the card as replies arrive.
