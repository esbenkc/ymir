"""Recently opened threads: the thread the user last had open in any browser, plus a few before it.

The UI shows them as chips (also in the compact `?bar=1` view), so the thread worked in at the big window is one
click away from another device. Kept in meta('opened') as [[node_id, ts], ...], newest first. Channels are left out:
they have their own place.
"""
from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, Dict, List, Optional

from . import focus, store

KEEP = 12
SHOWN = 4
KEY = "opened"


def _load(c: sqlite3.Connection) -> List[List[Any]]:
    r = c.execute("SELECT v FROM meta WHERE k=?", (KEY,)).fetchone()
    try:
        v = json.loads(r[0]) if r else []
    except ValueError:
        v = []
    return [x for x in v if isinstance(x, list) and len(x) == 2] if isinstance(v, list) else []


def mark(c: sqlite3.Connection, node_id: int, now: Optional[float] = None) -> List[Dict[str, Any]]:
    """The user opened this thread node. Raises store.NotFound for an unknown message."""
    m = c.execute("SELECT id, deleted FROM messages WHERE id=?", (node_id,)).fetchone()
    if not m or m["deleted"]:
        raise store.NotFound()
    rows = _load(c)
    if rows and rows[0][0] == node_id:
        return view(c)                                   # already the newest: no rev bump, no wake-up of every client
    rows = [[node_id, time.time() if now is None else now]] + [x for x in rows if x[0] != node_id]
    with c:
        c.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                  (KEY, json.dumps(rows[:KEEP])))
        store.bump(c)
    return view(c)


def forget(c: sqlite3.Connection, root: int) -> List[Dict[str, Any]]:
    """The user removed this thread from the recent chips: drop every opened node under this root."""
    rows = _load(c)
    keep = []
    for node_id, ts in rows:
        m = c.execute("SELECT id, root_id FROM messages WHERE id=?", (node_id,)).fetchone()
        if m and (m["root_id"] or m["id"]) == root:
            continue
        keep.append([node_id, ts])
    if len(keep) != len(rows):
        with c:
            c.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                      (KEY, json.dumps(keep)))
            store.bump(c)
    return view(c)


def view(c: sqlite3.Connection) -> List[Dict[str, Any]]:
    """[{id, root, name, working}], newest first, one per root thread, no channels, at most SHOWN."""
    chans = {r[0] for r in c.execute("SELECT msg_id FROM channels")}
    names = {r["root_id"]: r["name"] for r in c.execute("SELECT root_id, name FROM focus")}
    out: List[Dict[str, Any]] = []
    seen = set()
    for node_id, _ts in _load(c):
        m = c.execute("SELECT id, root_id, deleted FROM messages WHERE id=?", (node_id,)).fetchone()
        if not m or m["deleted"]:
            continue
        root = m["root_id"] or m["id"]
        if root in chans or root in seen:
            continue
        r = c.execute("SELECT text, deleted FROM messages WHERE id=?", (root,)).fetchone()
        if not r or r["deleted"]:
            continue
        seen.add(root)
        working = bool(c.execute("SELECT 1 FROM messages WHERE root_id=? AND author_kind='agent' AND status='working' "
                                 "AND deleted=0 LIMIT 1", (root,)).fetchone())
        out.append({"id": node_id, "root": root, "name": names.get(root) or focus.heuristic_name(r["text"]),
                    "working": working})
        if len(out) >= SHOWN:
            break
    return out
