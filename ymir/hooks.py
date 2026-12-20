"""Incoming Slack notifications. A token can only append data to its own active channel."""
import hashlib
import json
import secrets
import time
from urllib.parse import parse_qs

from . import slack, store

MAX_BYTES = 64 * 1024
PER_MINUTE = 30


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def active(c, mid):
    channel = store.channel_of(c, mid)
    return channel and channel["status"] == "active" and not store.get(c, mid)["deleted"]


def command(c, args):
    if args.operation == "create":
        with store.tx(c):
            if not active(c, args.channel):
                raise ValueError("choose an active channel")
            token = secrets.token_urlsafe(32)
            c.execute("INSERT INTO hooks(channel,digest) VALUES(?,?)", (args.channel, digest(token)))
        print("/hooks/" + token)
    elif args.operation == "list":
        for row in c.execute("SELECT h.id,h.channel,c.name,c.status FROM hooks h "
                             "JOIN channels c ON c.msg_id=h.channel ORDER BY h.id"):
            print(f"{row['id']}  channel {row['channel']}  #{row['name']}  {row['status']}")
    elif not c.execute("DELETE FROM hooks WHERE id=?", (args.id,)).rowcount:
        raise ValueError("unknown hook")
    return 0


def deliver(c, token, raw, form):
    # Serialize rate checks and delivery with revocation, including across server processes.
    with store.tx(c):
        hook = c.execute("SELECT * FROM hooks WHERE digest=?", (digest(token),)).fetchone()
        if not hook or not active(c, hook["channel"]):
            return 404
        now = time.time()
        times = [t for t in json.loads(hook["times"]) if t > now - 60]
        if len(times) >= PER_MINUTE:
            return 429
        c.execute("UPDATE hooks SET times=? WHERE id=?", (json.dumps(times + [now]), hook["id"]))
        try:
            body = raw.decode("utf-8")
            if form:
                fields = parse_qs(body, errors="strict", max_num_fields=32)
                body, = fields.get("payload", [])
            text, card = slack.normalize(json.loads(body))
            # Reject lone surrogates before writing either the message or its metadata.
            text.encode()
            json.dumps(card, ensure_ascii=False).encode()
        except (ValueError, RecursionError):
            return 400
        store.post(c, text=text, author=f"hook-{hook['id']}", author_kind="hook",
                   author_name=f"Webhook #{hook['id']}", parent_id=hook["channel"],
                   meta={"slack": card}, route_jobs=False)
        return 200
