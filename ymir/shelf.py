"""The shelf: a thread's files and links as pills at the top of the thread pane.

The user should not have to scroll up to find the documents a thread is about. This collects every attachment and
every link in the thread (all levels), one item per thing (a page linked five times is one item), and remembers which
ones the user opened. Rule: up to LIMIT items all show. Above that only the opened ones show (filled up to FILL with
the newest), and the rest sit behind a "+N" list.

Names come from the thread itself (the link text or the attachment name), else from the URL. No network.

Table: shelf(root_id, key, clicks, clicked_at, hidden).
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlsplit

LIMIT = 5            # up to this many items: show them all
FILL = 3             # above LIMIT: when fewer than this were opened, fill up with the newest
MAX_SHOWN = 8        # never more pills than this

SCHEMA = """
CREATE TABLE IF NOT EXISTS shelf(
  root_id INTEGER NOT NULL, key TEXT NOT NULL, clicks INTEGER NOT NULL DEFAULT 0, clicked_at REAL NOT NULL DEFAULT 0,
  hidden INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(root_id, key));
"""

_FENCE = re.compile(r"^(`{3,})[^\n]*\n[\s\S]*?(?:\n\1`*[ \t]*$|\Z)", re.M)     # code, paste, chart and widget blocks
_CODE = re.compile(r"`[^`\n]*`")
_MD = re.compile(r"\[([^\]\n]{1,200})\]\(\s*(<[^>\n]+>|[^)\s]+)\s*\)")
_BARE = re.compile(r"https?://[^\s<>\"'`\])]+")
_MEDIA = re.compile(r"^/?media/([^/?#]+)")
_GENERIC = re.compile(r"^(here|link|this|the link|source|open|see here|page|the page|doc|the doc|it)$", re.I)
PASTED = "pasted-text-"   # name prefix of a long paste the UI turned into a file


def ensure(c: sqlite3.Connection) -> None:
    c.executescript(SCHEMA)


def norm(url: str) -> Optional[Tuple[str, str, str]]:
    """(key, kind, canonical url) for a link or media path, or None for something that is not a thing to keep
    (in-app hashes, mailto). kind: image | file | link."""
    u = str(url or "").strip().strip("<>")
    u = u.rstrip(".,;:!?") if not u.endswith("/") else u
    if not u:
        return None
    m = _MEDIA.match(u)
    if m and ".." not in u:
        name = m.group(1)
        kind = "image" if re.search(r"\.(png|jpe?g|gif|webp|heic|svg)$", name, re.I) else "file"
        return f"media:{name}", kind, u.split("?")[0].split("#")[0]
    if not re.match(r"^https?://", u, re.I):
        return None
    try:
        s = urlsplit(u)
    except ValueError:
        return None
    host = (s.hostname or "").lower()
    if not host:
        return None
    path = s.path.rstrip("/") or ""
    key = f"{host}{path}{'?' + s.query if s.query else ''}{'#' + s.fragment if s.fragment else ''}"
    kind = "file" if re.search(r"\.(pdf|csv|xlsx?|docx?|pptx?|zip|json|md|txt)$", path, re.I) else "link"
    return f"url:{key}", kind, u


def _fallback_name(url: str) -> str:
    if not re.match(r"^https?://", url, re.I):
        return unquote(url.rsplit("/", 1)[-1])
    s = urlsplit(url)
    host = (s.hostname or "").replace("www.", "")
    tail = unquote(s.path.rstrip("/").rsplit("/", 1)[-1]) if s.path.strip("/") else ""
    return f"{host}/{tail}"[:60] if tail else host


def _refs(text: str, atts: Any) -> List[Tuple[str, str]]:
    """(url, label) for everything a message points at; attachments first."""
    out: List[Tuple[str, str]] = []
    for a in atts if isinstance(atts, list) else []:
        if isinstance(a, dict) and a.get("url"):
            out.append((str(a["url"]), str(a.get("name") or a.get("title") or "")))
    t = _CODE.sub(" ", _FENCE.sub(" ", str(text or "")))
    for m in _MD.finditer(t):
        out.append((m.group(2), re.sub(r"[*_`]", "", m.group(1)).strip()))
    for m in _BARE.finditer(_MD.sub(" ", t)):
        out.append((m.group(0), ""))
    return out


def root_of(c: sqlite3.Connection, mid: int) -> Optional[int]:
    r = c.execute("SELECT id, root_id FROM messages WHERE id=?", (mid,)).fetchone()
    return None if r is None else int(r[1] if r[1] is not None else r[0])


def items(c: sqlite3.Connection, root_id: int) -> List[Dict[str, Any]]:
    """Every file and link of the thread, in order of first appearance."""
    ensure(c)
    by: Dict[str, Dict[str, Any]] = {}
    rows = c.execute("SELECT id, author_kind, text, attachments, created FROM messages WHERE (root_id=? OR id=?) AND "
                     "deleted=0 ORDER BY id", (root_id, root_id)).fetchall()
    for mid, akind, text, atts, created in rows:
        try:
            atts = json.loads(atts or "[]")
        except ValueError:
            atts = []
        seen_here = set()
        for url, label in _refs(text, atts):
            n = norm(url)
            if not n:
                continue
            key, kind, canon = n
            it = by.get(key)
            if it is None:
                it = by[key] = {"key": key, "kind": kind, "url": canon, "name": "", "n": 0, "first": mid, "last": mid,
                                "at": created, "by": "user" if akind == "human" else "agent", "_labels": []}
            if key not in seen_here:
                seen_here.add(key)
                it["n"] += 1
                it["last"], it["at"] = mid, created
            if label and not _GENERIC.match(label) and not re.match(r"^https?://", label):
                it["_labels"].append(label)
    if not by:
        return []
    keys = list(by)
    q = ",".join("?" * len(keys))
    state = {r[0]: r for r in c.execute(
        f"SELECT key, clicks, clicked_at, hidden FROM shelf WHERE root_id=? AND key IN ({q})", [root_id] + keys)}
    out = []
    for key, it in by.items():
        labels = it.pop("_labels")
        named = [x for x in labels if "." in x or " " in x or len(x) > 10]     # a file name or a real title
        it["name"] = ((named[0] if named else "") or (labels[0] if labels else "") or _fallback_name(it["url"]))[:90]
        s = state.get(key)
        it["clicks"], it["clicked_at"], it["hidden"] = (int(s[1]), float(s[2]), bool(s[3])) if s else (0, 0.0, False)
        out.append(it)
    return out


def view(c: sqlite3.Connection, mid: int) -> Dict[str, Any]:
    """The shelf of the thread that message `mid` is in: every item, with show=True on the ones that are pills."""
    root = root_of(c, mid)
    if root is None:
        return {"root": None, "items": [], "total": 0, "more": 0}
    its = items(c, root)
    live = [i for i in its if not i["hidden"]]
    if len(live) <= LIMIT:
        show = {i["key"] for i in live}
    else:
        opened = sorted((i for i in live if i["clicks"]), key=lambda i: -i["clicked_at"])[:MAX_SHOWN]
        show = {i["key"] for i in opened}
        if len(show) < FILL:
            # Few opened yet: documents and links first (most mentioned, then newest), then agent screenshots and
            # pasted text.
            rest = sorted((i for i in live if i["key"] not in show),
                          key=lambda i: (1 if (i["kind"] == "image" and i["by"] == "agent")
                                         or i["name"].startswith(PASTED) else 0, -i["n"], -i["last"]))
            show |= {i["key"] for i in rest[:FILL - len(show)]}
    for i in its:
        i["show"] = i["key"] in show
    return {"root": root, "items": its, "total": len(its), "more": len(its) - len(show)}


def mark(c: sqlite3.Connection, mid: int, op: str, key: str = "", url: str = "") -> Dict[str, Any]:
    """op 'click': the user opened it (it becomes a pill). 'hide': take the pill away. 'show': put it back."""
    ensure(c)
    root = root_of(c, mid)
    if not key and url:
        n = norm(url)
        key = n[0] if n else ""
    if root is None or not key or op not in ("click", "hide", "show"):
        return view(c, mid)
    if key not in {i["key"] for i in items(c, root)}:                   # only things that are in the thread
        return view(c, mid)
    now = time.time()
    with c:
        c.execute("INSERT OR IGNORE INTO shelf(root_id, key) VALUES(?,?)", (root, key))
        if op == "click":
            c.execute("UPDATE shelf SET clicks=clicks+1, clicked_at=?, hidden=0 WHERE root_id=? AND key=?", (now, root, key))
        elif op == "hide":
            c.execute("UPDATE shelf SET hidden=1, clicks=0, clicked_at=0 WHERE root_id=? AND key=?", (root, key))
        else:
            c.execute("UPDATE shelf SET hidden=0 WHERE root_id=? AND key=?", (root, key))
    return view(c, mid)
