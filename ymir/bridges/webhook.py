"""Example bridge: POST every new agent message to a webhook as JSON.

    YMIR_BRIDGES=ymir.bridges.webhook
    YMIR_WEBHOOK_URL=https://example.com/hooks/office

Body: {"id", "author", "author_name", "text", "url"}. Only agent messages are sent (not yours, not system lines).
It sends with the standard library and a 10 s timeout; a failure is logged by the bridge runner and the message is
not retried. Copy this file to start your own bridge.
"""
from __future__ import annotations

import json
import os
import urllib.request
from typing import Any, Dict

from .. import agents, osdep

TIMEOUT_S = 10


def on_message(c: Any, msg: Dict[str, Any]) -> None:
    url = os.environ.get("YMIR_WEBHOOK_URL")
    if not url or msg["author_kind"] != "agent" or not (msg["text"] or "").strip():
        return
    body = {"id": msg["id"], "author": msg["author"], "author_name": msg["author_name"], "text": msg["text"],
            "url": f"{agents.base_url()}#m{msg['id']}"}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S, context=osdep.tls_context()) as r:
        r.read()
