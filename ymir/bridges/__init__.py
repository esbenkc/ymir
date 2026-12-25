"""Bridges: small modules that connect the office to the outside world.

A bridge is a Python module with one or both of these functions:

    def tick(c) -> None                 # called every 20 s on the worker's ticker thread
    def on_message(c, msg) -> None      # called once for every new message (yours, an agent's, the system's)

`c` is a sqlite3 connection to the office database (use ymir.store to read and post). List bridges as dotted
module names in YMIR_BRIDGES, comma-separated, e.g. YMIR_BRIDGES=ymir.bridges.webhook,mybridge.
A failing bridge is logged and never stops the worker. See README.md in this folder.

notify(text) is the built-in bridge for messages that tag you: it appends to YMIR_HOME/logs/notify.log and, when
YMIR_NOTIFY_CMD is set, runs that shell command with the text on stdin (e.g. a desktop notification, ntfy, a
chat bot of your own).
"""
from __future__ import annotations

import importlib
import json
import logging
import os
import subprocess
import time
from typing import Any, List

from .. import osdep, store

log = logging.getLogger("ymir")

NOTIFY_TIMEOUT_S = 30
BATCH = 200  # messages handed to on_message per tick
WORKING_WAIT_S = 2 * 3600  # a reply still 'working' holds back the messages after it for at most this long


def notify(text: str) -> None:
    d = store.home() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    with (d / "notify.log").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.time(), "text": text}, ensure_ascii=False) + "\n")
    cmd = os.environ.get("YMIR_NOTIFY_CMD")
    if cmd:
        subprocess.run(cmd, shell=True, input=text, text=True, encoding="utf-8", timeout=NOTIFY_TIMEOUT_S,
                       check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **osdep.QUIET)


def configured() -> List[str]:
    return [m.strip() for m in os.environ.get("YMIR_BRIDGES", "").split(",") if m.strip()]


def _state_file():
    return store.home() / "bridges.json"


def _last_id() -> int:
    try:
        return int(json.loads(_state_file().read_text(encoding="utf-8")).get("last_id", 0))
    except (OSError, ValueError, AttributeError):
        return -1


def _save_last_id(i: int) -> None:
    p = _state_file()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"last_id": i}))
    osdep.replace(tmp, p)


def tick(c: Any) -> None:
    names = configured()
    if not names:
        return
    mods = []
    for name in names:
        try:
            mods.append(importlib.import_module(name))
        except Exception:  # noqa: BLE001
            log.exception("bridge %s does not import", name)
    for m in mods:
        if hasattr(m, "tick"):
            try:
                m.tick(c)
            except Exception:  # noqa: BLE001
                log.exception("bridge %s: tick failed", m.__name__)
    hooks = [m for m in mods if hasattr(m, "on_message")]
    newest = c.execute("SELECT COALESCE(MAX(id),0) FROM messages").fetchone()[0]
    last = _last_id()
    if last < 0:  # first run: start from now, never replay the whole history
        _save_last_id(newest)
        return
    if not hooks or newest <= last:
        _save_last_id(max(last, newest))
        return
    # A reply in progress ('working') is delivered once it is done: stop at it, or the cursor would move past it
    # and the finished reply would never reach on_message. A placeholder stuck longer than WORKING_WAIT_S is skipped.
    rows = c.execute("SELECT id, status, created FROM messages WHERE id>? AND deleted=0 ORDER BY id LIMIT ?",
                     (last, BATCH)).fetchall()
    for mid, status, created in rows:
        if status == "working":
            if time.time() - (created or 0) < WORKING_WAIT_S:
                break
            last = mid
            continue
        msg = store.get(c, mid)
        for m in hooks:
            try:
                m.on_message(c, msg)
            except Exception:  # noqa: BLE001
                log.exception("bridge %s: on_message(%s) failed", m.__name__, mid)
        last = mid
    _save_last_id(last)
