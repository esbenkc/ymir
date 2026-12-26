"""Ymir store: one SQLite file, shared by the web server, the worker and the CLI.

Model
- One tree of messages. depth 0 = a post in #general. depth 1 = a reply in its thread. depth 2 = a reply in a
  sub-thread under a depth-1 message. Nothing deeper (post() raises TooDeep).
- A channel is a pinned depth-0 message with an active recurring agent. Opening a channel shows the children of that
  message as the main stream; each child can hold a sub-thread. Demote = unpin; it stays a thread in #general.
  Invariant (sync_channels): a channel is active only while its agent is active and has a schedule.
- Agents: one row per handle ('odin' is the CEO and always exists). Short distinct names, the user tags them as @Name.
- Jobs: work for the worker. post() routes every human or agent message to the agents that must answer it.
- rev: a global change counter. Every write stamps the touched rows with a new rev; clients poll changes(since).

Python 3.10+.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

MAX_DEPTH = 2
ODIN = "odin"   # the CEO agent's handle
USER = "you"    # the author handle of the human
RETIRE_DAYS = 14
AGENT_TURNS_PER_HOUR = 12  # per depth-0 tree, agent messages since the user's newest message there (max 1 h back);
# above this, agent->agent routing stops and a system line says so
AUTHOR_KINDS = ("human", "agent", "system", "hook")
JOB_KINDS = ("reply", "action", "scheduled", "review", "watch")
WATCH_GAP_S = 1800  # a member looks at new channel activity at most every 30 min per channel
RESERVED = {ODIN, USER, "system", "general", "all", "ymir"}
LOOP_NOTE = "Loop guard:"
LOOP_NOTE_END = " did not get a turn"


class TooDeep(ValueError):
    pass


class NotFound(KeyError):
    pass


def home() -> Path:
    """The data dir: YMIR_HOME, default ~/.ymir."""
    p = Path(os.environ.get("YMIR_HOME") or (Path.home() / ".ymir")).expanduser()
    p.mkdir(parents=True, exist_ok=True)
    return p


_settings: Dict[str, Any] = {"key": None, "d": {}}


def settings() -> Dict[str, Any]:
    """YMIR_HOME/settings.json: what you set in the app (today: your name). Read again when the file changed."""
    p = home() / "settings.json"
    try:
        key = (str(p), p.stat().st_mtime_ns)
    except OSError:
        return {}
    if _settings["key"] != key:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        _settings.update(key=key, d=d if isinstance(d, dict) else {})
    return _settings["d"]


def user_name() -> str:
    """Display name of the human: YMIR_USER, else the name saved in the app (settings.json), else 'You'."""
    return (os.environ.get("YMIR_USER") or "").strip() or str(settings().get("user") or "").strip()[:40] or "You"


def ceo_name() -> str:
    """Display name of the seeded CEO agent (YMIR_CEO_NAME, default 'Odin')."""
    return (os.environ.get("YMIR_CEO_NAME") or "").strip() or "Odin"


def flag_path(name: str) -> Path:
    """A flag file under home()/flags. The kill switch is flag_path('stop')."""
    p = home() / "flags"
    p.mkdir(parents=True, exist_ok=True)
    return p / name


def _handle(s: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


def media_dir() -> Path:
    p = home() / "media"
    p.mkdir(parents=True, exist_ok=True)
    return p


AVATAR_MAX = 2 * 1024 * 1024
AVATAR_EXT = ("png", "jpg", "webp", "gif")


def avatar_dir() -> Path:
    p = home() / "avatars"
    p.mkdir(parents=True, exist_ok=True)
    return p


def avatar_path(handle: str) -> Optional[Path]:
    """The profile picture of an agent (or of the user, handle USER), or None."""
    h = _handle(handle)
    if not h:
        return None
    for ext in AVATAR_EXT:
        p = avatar_dir() / f"{h}.{ext}"
        if p.is_file():
            return p
    return None


def avatar_ver(handle: str) -> int:
    """0 when there is no picture, else its mtime (the cache-busting version the UI puts in the URL)."""
    p = avatar_path(handle)
    return int(p.stat().st_mtime) if p else 0


def set_avatar(handle: str, data: bytes) -> Path:
    """Store a raster picture (png/jpg/webp/gif, at most 2 MB) as handle's profile picture. SVG is refused."""
    h = _handle(handle)
    if not h:
        raise ValueError("bad handle")
    if not data or len(data) > AVATAR_MAX:
        raise ValueError("avatar must be 1 byte to 2 MB")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = "png"
    elif data.startswith(b"\xff\xd8\xff"):
        ext = "jpg"
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        ext = "webp"
    elif data[:6] in (b"GIF87a", b"GIF89a"):
        ext = "gif"
    else:
        raise ValueError("avatar must be png, jpg, webp or gif")
    for e in AVATAR_EXT:
        (avatar_dir() / f"{h}.{e}").unlink(missing_ok=True)
    p = avatar_dir() / f"{h}.{ext}"
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(p)
    return p


def agent_dir(handle: str) -> Path:
    p = home() / "agents" / handle.lower()
    p.mkdir(parents=True, exist_ok=True)
    return p


def db_path() -> Path:
    return home() / "ymir.db"


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  parent_id INTEGER REFERENCES messages(id),
  root_id INTEGER,                      -- depth-0 ancestor (itself for depth 0)
  depth INTEGER NOT NULL DEFAULT 0,
  author TEXT NOT NULL,                 -- 'you' | agent handle | 'system'
  author_kind TEXT NOT NULL,            -- human | agent | system | hook
  author_name TEXT NOT NULL DEFAULT '', -- display name
  text TEXT NOT NULL DEFAULT '',
  attachments TEXT NOT NULL DEFAULT '[]', -- [{type:image|file|link|embed, url?, name?, mime?, size?}]
  actions TEXT NOT NULL DEFAULT '[]',     -- [{id, label, style?: primary|danger|plain, payload?}]
  meta TEXT NOT NULL DEFAULT '{}',        -- {mentions:[...], chosen:{action_id,at}, job_id, ...}
  status TEXT NOT NULL DEFAULT '',        -- agent progress on its own message: '' | working | done | failed
  created REAL NOT NULL,
  edited REAL,
  deleted INTEGER NOT NULL DEFAULT 0,
  reply_count INTEGER NOT NULL DEFAULT 0,
  last_reply REAL,
  rev INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS msg_parent ON messages(parent_id, id);
CREATE INDEX IF NOT EXISTS msg_root ON messages(root_id, id);
CREATE INDEX IF NOT EXISTS msg_rev ON messages(rev);
CREATE TABLE IF NOT EXISTS channels(
  msg_id INTEGER PRIMARY KEY REFERENCES messages(id),
  name TEXT NOT NULL UNIQUE,            -- slug shown as #name
  agent TEXT,                           -- the recurring agent that keeps it alive
  status TEXT NOT NULL DEFAULT 'active',-- active | dormant
  created REAL NOT NULL,
  changed REAL NOT NULL,
  last_activity REAL NOT NULL,
  rev INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS hooks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  channel INTEGER NOT NULL REFERENCES channels(msg_id),
  digest TEXT NOT NULL UNIQUE,
  times TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS channel_members(
  msg_id INTEGER NOT NULL REFERENCES messages(id),  -- the channel
  agent TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'member',  -- owner (runs the channel's schedule) | member (watches, drops in, answers tags)
  schedule TEXT NOT NULL DEFAULT '',    -- owner of a channel that is not its home: its run here ('' = the agent's own)
  next_run REAL,
  seen_id INTEGER NOT NULL DEFAULT 0,   -- newest message in the channel this member has looked at
  last_watch REAL,
  added REAL NOT NULL,
  PRIMARY KEY(msg_id, agent)
);
CREATE TABLE IF NOT EXISTS agents(
  handle TEXT PRIMARY KEY,              -- lower-case tag, e.g. 'pip'
  name TEXT NOT NULL,                   -- display name, e.g. 'Pip'
  title TEXT NOT NULL DEFAULT '',       -- very short role, e.g. 'signups'
  kind TEXT NOT NULL DEFAULT 'task',    -- task | permanent
  model TEXT NOT NULL DEFAULT 'sonnet',
  charter TEXT NOT NULL DEFAULT '',     -- markdown: Goal / Done when / Recurring / Constraints / Reads first
  home_msg_id INTEGER,                  -- the thread it lives in
  schedule TEXT NOT NULL DEFAULT '',    -- '' | every:<minutes> | daily:HH:MM | weekdays:HH:MM (local time)
  next_run REAL,
  last_run REAL,
  last_activity REAL NOT NULL,          -- last useful output or human interaction; drives the 14-day retire
  status TEXT NOT NULL DEFAULT 'active',-- active | retired
  created REAL NOT NULL,
  created_by TEXT NOT NULL DEFAULT 'odin',
  rev INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  agent TEXT NOT NULL,
  msg_id INTEGER,                       -- the message that triggered it (None for scheduled runs)
  kind TEXT NOT NULL DEFAULT 'reply',
  payload TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'queued',-- queued | running | done | failed
  created REAL NOT NULL,
  started REAL,
  finished REAL,
  error TEXT
);
CREATE INDEX IF NOT EXISTS job_status ON jobs(status, id);
CREATE TABLE IF NOT EXISTS notifications(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  msg_id INTEGER NOT NULL,
  created REAL NOT NULL,
  sent REAL
);
CREATE TABLE IF NOT EXISTS focus(         -- focus threads: the short names above the composer (ymir/focus.py)
  root_id INTEGER PRIMARY KEY,
  name TEXT NOT NULL DEFAULT '',        -- short name from the model ('' = use the heuristic)
  state TEXT NOT NULL DEFAULT '',       -- '' | pin | hide
  mark INTEGER NOT NULL DEFAULT 0,      -- hide: the user's newest message id in the thread when it was hidden
  tried REAL,                           -- last naming attempt or name check
  named_mark INTEGER NOT NULL DEFAULT 0,-- the user's newest message id in the thread when the name was set or checked
  prev TEXT NOT NULL DEFAULT ''         -- the name before the last rename (tooltip)
);
CREATE TABLE IF NOT EXISTS reads(node TEXT PRIMARY KEY, rev INTEGER NOT NULL);  -- node: 'general' | 'm:<id>'
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(text, content='messages', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS msg_ai AFTER INSERT ON messages BEGIN
  INSERT INTO messages_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TRIGGER IF NOT EXISTS msg_au AFTER UPDATE OF text ON messages BEGIN
  INSERT INTO messages_fts(messages_fts, rowid, text) VALUES('delete', old.id, old.text);
  INSERT INTO messages_fts(rowid, text) VALUES (new.id, new.text); END;
"""


def connect(path: Optional[Path] = None) -> sqlite3.Connection:
    c = sqlite3.connect(str(path or db_path()), timeout=10, isolation_level=None, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=10000")
    c.execute("PRAGMA foreign_keys=ON")
    c.executescript(SCHEMA)
    # The mark time: from here on every message of the user says how it came in (meta.via). Written once, at the
    # first connect of a version that has the mark; a message with no mark is "older" only when made before it.
    c.execute("INSERT OR IGNORE INTO meta(k,v) VALUES('via_since',?)", (repr(time.time()),))
    _seed(c)
    _migrate_members(c)
    return c


def via_since(c: sqlite3.Connection) -> float:
    """When this office began to mark how a message of the user came in (0.0 = unknown)."""
    r = c.execute("SELECT v FROM meta WHERE k='via_since'").fetchone()
    try:
        return float(r[0]) if r else 0.0
    except (TypeError, ValueError):
        return 0.0


def _migrate_members(c: sqlite3.Connection) -> None:
    """Every channel has its agent as owner in channel_members. Existing messages count as seen."""
    for r in c.execute("SELECT ch.msg_id, ch.agent FROM channels ch WHERE ch.agent IS NOT NULL AND NOT EXISTS "
                       "(SELECT 1 FROM channel_members cm WHERE cm.msg_id=ch.msg_id AND cm.agent=ch.agent)").fetchall():
        c.execute("INSERT OR IGNORE INTO channel_members(msg_id,agent,role,seen_id,added) VALUES(?,?,?,?,?)",
                  (r[0], r[1], "owner", _max_id(c, r[0]), time.time()))


def _max_id(c: sqlite3.Connection, root: int) -> int:
    return c.execute("SELECT COALESCE(MAX(id),0) FROM messages WHERE root_id=?", (root,)).fetchone()[0]


def _seed(c: sqlite3.Connection) -> None:
    if not c.execute("SELECT 1 FROM agents WHERE handle=?", (ODIN,)).fetchone():
        now = time.time()
        c.execute("INSERT INTO agents(handle,name,title,kind,model,charter,last_activity,created,created_by,rev)"
                  " VALUES(?,?,?,?,?,?,?,?,?,0)",
                  (ODIN, ceo_name(), "CEO", "permanent", "opus", CEO_CHARTER, now, now, "system"))


CEO_CHARTER = ("## Goal\nRun this office. Answer #general, hand work to the right agent, create agents for recurring "
               "work, review their output, and tag the user only for decisions that are theirs.\n")


# ---------------------------------------------------------------- helpers

def _j(v: Any) -> str:
    return json.dumps(v if v is not None else {}, ensure_ascii=False)


def bump(c: sqlite3.Connection) -> int:
    c.execute("INSERT INTO meta(k,v) VALUES('rev','1') ON CONFLICT(k) DO UPDATE SET v=CAST(v AS INTEGER)+1")
    return int(c.execute("SELECT v FROM meta WHERE k='rev'").fetchone()[0])


def rev(c: sqlite3.Connection) -> int:
    r = c.execute("SELECT v FROM meta WHERE k='rev'").fetchone()
    return int(r[0]) if r else 0


def row(r: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if r is None:
        return None
    d = dict(r)
    for k in ("attachments", "actions", "meta", "payload"):
        if k in d and isinstance(d[k], str):
            try:
                d[k] = json.loads(d[k])
            except ValueError:
                d[k] = [] if k in ("attachments", "actions") else {}
    return d


def slug(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:40] or "channel"


class _Tx:
    """BEGIN IMMEDIATE ... COMMIT, nestable (inner levels are no-ops)."""

    def __init__(self, c: sqlite3.Connection):
        self.c = c
        self.outer = not c.in_transaction

    def __enter__(self):
        if self.outer:
            self.c.execute("BEGIN IMMEDIATE")
        return self.c

    def __exit__(self, et, ev, tb):
        if self.outer:
            self.c.execute("ROLLBACK" if et else "COMMIT")
        return False


def tx(c: sqlite3.Connection) -> _Tx:
    return _Tx(c)


# ---------------------------------------------------------------- messages

def get(c: sqlite3.Connection, mid: int) -> Dict[str, Any]:
    r = row(c.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone())
    if not r:
        raise NotFound(mid)
    return r


def reply_parent(msg: Dict[str, Any]) -> int:
    """Where an answer to msg goes: into msg's thread if msg is a #general post, else next to msg."""
    return msg["id"] if msg["depth"] == 0 else msg["parent_id"]


def post(c: sqlite3.Connection, *, text: str, author: str, author_kind: str, author_name: str = "",
         parent_id: Optional[int] = None, attachments: Iterable[dict] = (), actions: Iterable[dict] = (),
         mentions: Iterable[dict] = (), meta: Optional[dict] = None, status: str = "",
         route_jobs: bool = True) -> Dict[str, Any]:
    """Insert a message and route it. mentions: [{kind: agent|user, handle?}] from the client; @Handle words for
    known agents (and @you / the user's name) in text are added automatically."""
    if author_kind not in AUTHOR_KINDS:
        raise ValueError("author_kind")
    now = time.time()
    with tx(c):
        depth, root = 0, None
        if parent_id is not None:
            p = get(c, parent_id)
            depth = p["depth"] + 1
            if depth > MAX_DEPTH:
                raise TooDeep("max two levels: reply next to this message instead")
            root = p["root_id"] or p["id"]
        ments = [] if author_kind == "hook" else _merge_mentions(c, text, list(mentions))
        m = dict(meta or {})
        if ments:
            m["mentions"] = ments
        if not author_name:
            author_name = _display(c, author, author_kind)
        r = bump(c)
        cur = c.execute(
            "INSERT INTO messages(parent_id,root_id,depth,author,author_kind,author_name,text,attachments,actions,"
            "meta,status,created,rev) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (parent_id, root, depth, author, author_kind, author_name, text, json.dumps(list(attachments)),
             json.dumps(_action_ids(list(actions))), _j(m), status, now, r))
        mid = cur.lastrowid
        if root is None:
            c.execute("UPDATE messages SET root_id=? WHERE id=?", (mid, mid))
        if parent_id is not None:
            c.execute("UPDATE messages SET reply_count=reply_count+1, last_reply=?, rev=? WHERE id=?",
                      (now, r, parent_id))
            if depth == 2:  # the sub-thread's parent's parent shows activity too
                c.execute("UPDATE messages SET last_reply=?, rev=? WHERE id=(SELECT parent_id FROM messages "
                          "WHERE id=?)", (now, r, parent_id))
        top = root or mid
        c.execute("UPDATE channels SET last_activity=?, rev=? WHERE msg_id=?", (now, r, top))
        if author_kind == "human":
            _touch_thread_agents(c, top, now)
        if author_kind == "agent":
            c.execute("UPDATE agents SET last_activity=?, rev=? WHERE handle=?", (now, r, author))
        msg = get(c, mid)
        if route_jobs:
            route(c, msg)
        if author_kind == "agent" and any(x.get("kind") == "user" for x in ments):
            c.execute("INSERT INTO notifications(msg_id,created) VALUES(?,?)", (mid, now))
    return msg


def edit(c: sqlite3.Connection, mid: int, **fields: Any) -> Dict[str, Any]:
    """fields: text, attachments, actions, meta (merged), status."""
    allowed = {"text", "attachments", "actions", "meta", "status"}
    bad = set(fields) - allowed
    if bad:
        raise ValueError(f"cannot edit {bad}")
    with tx(c):
        cur = get(c, mid)
        sets, vals = [], []
        for k, v in fields.items():
            if k == "meta":
                merged = dict(cur["meta"])
                merged.update(v or {})
                v = _j(merged)
            elif k == "actions":
                v = json.dumps(_action_ids(list(v or [])))
            elif k == "attachments":
                v = json.dumps(list(v or []))
            sets.append(f"{k}=?")
            vals.append(v)
        r = bump(c)
        sets += ["rev=?"]
        vals += [r]
        if "text" in fields:
            sets.append("edited=?")
            vals.append(time.time())
        c.execute(f"UPDATE messages SET {', '.join(sets)} WHERE id=?", (*vals, mid))
        if cur["parent_id"] is not None:  # the parent shows this reply as its preview line
            c.execute("UPDATE messages SET rev=? WHERE id=?", (r, cur["parent_id"]))
        return get(c, mid)


def delete(c: sqlite3.Connection, mid: int) -> None:
    """Soft delete. The parent's reply_count drops, so a post whose replies are all deleted can be hidden."""
    with tx(c):
        m = get(c, mid)
        if m["deleted"]:
            return
        r = bump(c)
        c.execute("UPDATE messages SET deleted=1, text='', attachments='[]', actions='[]', rev=? WHERE id=?", (r, mid))
        if m["parent_id"] is not None:
            c.execute("UPDATE messages SET reply_count=MAX(reply_count-1, 0), rev=? WHERE id=?", (r, m["parent_id"]))


def children(c: sqlite3.Connection, parent_id: Optional[int], limit: int = 100,
             before: Optional[int] = None) -> List[Dict[str, Any]]:
    """Messages one level under parent_id (None = #general). Oldest first, the newest `limit`."""
    q = "SELECT * FROM messages WHERE " + ("parent_id IS NULL" if parent_id is None else "parent_id=?")
    args: list = [] if parent_id is None else [parent_id]
    if before:
        q += " AND id<?"
        args.append(before)
    q += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    return [row(r) for r in reversed(c.execute(q, args).fetchall())]


def ancestors(c: sqlite3.Connection, mid: int) -> List[Dict[str, Any]]:
    """Path from the depth-0 message down to mid (inclusive)."""
    out = []
    cur: Optional[int] = mid
    while cur is not None:
        m = get(c, cur)
        out.append(m)
        cur = m["parent_id"]
    return list(reversed(out))


def tree(c: sqlite3.Connection, root_id: int) -> List[Dict[str, Any]]:
    """Every message under a depth-0 message (inclusive), oldest first. For agent context."""
    return [row(r) for r in c.execute("SELECT * FROM messages WHERE root_id=? ORDER BY id", (root_id,))]


def changes(c: sqlite3.Connection, since: int, limit: int = 500) -> Dict[str, Any]:
    msgs = [row(r) for r in c.execute("SELECT * FROM messages WHERE rev>? ORDER BY rev LIMIT ?", (since, limit))]
    chans = [row(r) for r in c.execute("SELECT * FROM channels WHERE rev>?", (since,))]
    ags = [row(r) for r in c.execute("SELECT * FROM agents WHERE rev>?", (since,))]
    return {"rev": rev(c), "messages": msgs, "channels": chans, "agents": ags}


def search(c: sqlite3.Connection, q: str, limit: int = 30) -> List[Dict[str, Any]]:
    q = " ".join(f'"{w}"' for w in re.findall(r"\w+", q))
    if not q:
        return []
    return [row(r) for r in c.execute(
        "SELECT m.* FROM messages_fts f JOIN messages m ON m.id=f.rowid WHERE messages_fts MATCH ? AND m.deleted=0 "
        "ORDER BY m.id DESC LIMIT ?", (q, limit))]


VIA = ("app", "bridge", "api", "cli")   # how a human message came in (meta.via): the user's own window; a chat the
# office owner linked, which checks the sender itself; another local program over HTTP; the ymir command. Only the
# first two are known to be the user. No value: the message is older than this mark.


def click(c: sqlite3.Connection, mid: int, action_id: str, by: str = USER, note: str = "",
          via: str = "") -> Dict[str, Any]:
    """The user pressed a button on message mid. Records the choice on mid, posts the choice next to it and queues an
    'action' job for the message's author (agent). Returns the posted message. via: see VIA."""
    with tx(c):
        m = get(c, mid)
        act = next((a for a in m["actions"] if a.get("id") == action_id), None)
        if not act:
            raise NotFound(action_id)
        if m["meta"].get("chosen"):
            raise ValueError("already chosen")
        how = {"via": via} if via else {}
        edit(c, mid, meta={"chosen": {"action_id": action_id, "label": act.get("label"), "at": time.time(), **how}})
        text = f"▸ {act.get('label', action_id)}" + (f"\n{note}" if note else "")
        posted = post(c, text=text, author=by, author_kind="human", parent_id=reply_parent(m),
                      meta={"action": {"msg_id": mid, "id": action_id, "payload": act.get("payload")}, **how},
                      route_jobs=False)
        if m["author_kind"] == "agent":
            enqueue(c, m["author"], posted["id"], "action",
                    {"msg_id": mid, "action": act, "note": note})
        return posted


REACTIONS = ("👍", "👎", "❤️", "🎯")   # the user's feedback on an agent message: good, not good, loved it, exactly right
REACTION_NOTE = 400


def react(c: sqlite3.Connection, mid: int, emoji: str, by: str = USER, note: Optional[str] = None) -> Dict[str, Any]:
    """The user's reaction on an agent message (meta.reactions = {emoji: {by, at, note}}). The same emoji again takes it
    off; with a note it stays on and gets the note. 👍 and 👎 replace each other. No agent turn starts: the agent
    reads its reactions at the start of its next turns (agents.feedback_text)."""
    if emoji not in REACTIONS:
        raise ValueError("unknown reaction")
    with tx(c):
        m = get(c, mid)
        if m["deleted"] or m["author_kind"] != "agent" or m["status"] == "working":
            raise ValueError("only a finished agent message takes a reaction")
        rx = dict(m["meta"].get("reactions") or {})
        if note is not None:
            cur = dict(rx.get(emoji) or {"by": by, "at": time.time()})
            cur["note"] = " ".join(str(note).split())[:REACTION_NOTE]
            rx[emoji] = cur
        elif emoji in rx:
            rx.pop(emoji)
        else:
            rx[emoji] = {"by": by, "at": time.time(), "note": ""}
        if emoji in rx:
            rx.pop({"👍": "👎", "👎": "👍"}.get(emoji, ""), None)
        return edit(c, mid, meta={"reactions": rx})


def reacted(c: sqlite3.Connection, handle: Optional[str] = None, since: float = 0, limit: int = 12) -> List[Dict[str, Any]]:
    """Agent messages with a reaction, newest reaction first: [{msg, ask, emoji, at, note}]. handle None = every
    agent. ask = the message the reply sits under (what the user asked for)."""
    q = "SELECT * FROM messages WHERE author_kind='agent' AND deleted=0 AND meta LIKE '%\"reactions\"%'"
    args: List[Any] = []
    if handle:
        q += " AND author=?"
        args.append(handle)
    out = []
    for r in c.execute(q + " ORDER BY id DESC LIMIT 400", args):
        m = row(r)
        for e, v in (m["meta"].get("reactions") or {}).items():
            if isinstance(v, dict) and float(v.get("at") or 0) >= since:
                ask = c.execute("SELECT text FROM messages WHERE id=?", (m["parent_id"],)).fetchone() if m["parent_id"] else None
                out.append({"msg": m, "ask": ask[0] if ask else "", "emoji": e, "at": float(v.get("at") or 0),
                            "note": str(v.get("note") or "")})
    out.sort(key=lambda x: -x["at"])
    return out[:limit]


def _action_ids(actions: List[dict]) -> List[dict]:
    out = []
    for i, a in enumerate(actions[:6]):
        a = dict(a)
        a.setdefault("id", f"a{i}")
        a["label"] = str(a.get("label", a["id"]))[:40]
        out.append(a)
    return out


def _display(c: sqlite3.Connection, author: str, kind: str) -> str:
    if kind == "human":
        return user_name() if author == USER else author
    if kind == "agent":
        a = c.execute("SELECT name FROM agents WHERE handle=?", (author,)).fetchone()
        return a[0] if a else author
    if kind == "system":
        return "Ymir"
    return author


MENTION = re.compile(r"(?<![\w@])@([A-Za-z\u00c0-\u00ff][\w\u00c0-\u00ff-]*)")


def _user_words() -> set:
    """The words that tag the human: @you, and the configured name when it is one word."""
    out = {USER}
    n = user_name().lower()
    if MENTION.fullmatch("@" + n):
        out.add(n)
    return out


def parse_mentions(c: sqlite3.Connection, text: str) -> List[dict]:
    """@Word -> agent (active handle, name or title, e.g. @COO) or the user. A title counts only when it is one word,
    exactly one active non-bridge agent has it, and it is not an agent's handle or name. An agent name wins over the
    user's name."""
    out = []
    rows = c.execute("SELECT handle,name,title,model FROM agents WHERE status='active'").fetchall()
    names = {r["handle"]: r["handle"] for r in rows}
    names.update({r["name"].lower(): r["handle"] for r in rows})
    titles: Dict[str, List[str]] = {}
    for r in rows:
        t = (r["title"] or "").strip().lower()
        if t and r["model"] != "bridge" and MENTION.fullmatch("@" + t):
            titles.setdefault(t, []).append(r["handle"])
    me = _user_words()
    for t, hs in titles.items():
        if len(hs) == 1 and t not in names and t not in me:
            names[t] = hs[0]
    for w in MENTION.findall(text or ""):
        k = w.lower()
        if k in names:
            out.append({"kind": "agent", "handle": names[k]})
        elif k in me:
            out.append({"kind": "user"})
    return out


def _merge_mentions(c: sqlite3.Connection, text: str, given: List[dict]) -> List[dict]:
    out, seen = [], set()
    for m in given + parse_mentions(c, text):
        kind = m.get("kind")
        key = (kind, m.get("handle"))
        if kind not in ("agent", "user") or key in seen:
            continue
        seen.add(key)
        out.append({k: v for k, v in m.items() if k in ("kind", "handle")})
    return out


# ---------------------------------------------------------------- routing

def home_agent(c: sqlite3.Connection, msg: Dict[str, Any]) -> str:
    """Who answers an untagged human message:
    - in a sub-thread (depth 2): the newest agent there, else up the parent chain;
    - in a channel's main stream: the channel's agent;
    - in a plain thread: the newest agent there;
    - else Odin."""
    top = msg["root_id"] or msg["id"]
    ch = c.execute("SELECT agent FROM channels WHERE msg_id=? AND status='active'", (top,)).fetchone()
    chan_agent = ch[0] if ch and ch[0] and _active(c, ch[0]) else None
    parent = msg["parent_id"]
    if parent is None:
        return ODIN
    if parent == top and chan_agent:
        return chan_agent
    r = c.execute("SELECT author FROM messages WHERE parent_id=? AND author_kind='agent' AND id<? "
                  "ORDER BY id DESC LIMIT 1", (parent, msg["id"])).fetchone()
    if r and _active(c, r[0]):
        return r[0]
    for a in reversed(ancestors(c, parent)):
        if a["author_kind"] == "agent" and _active(c, a["author"]):
            return a["author"]
    return chan_agent or ODIN


def _active(c: sqlite3.Connection, handle: str) -> bool:
    return bool(c.execute("SELECT 1 FROM agents WHERE handle=? AND status='active'", (handle,)).fetchone())


def route(c: sqlite3.Connection, msg: Dict[str, Any]) -> List[int]:
    """Queue jobs for a new message. Rules:
    - human: tagged agents answer; an untagged message goes to home_agent().
    - agent: tagged agents answer (including the author), unless the tree passed AGENT_TURNS_PER_HOUR agent messages.
    - system: no routing.
    """
    ments = msg["meta"].get("mentions", [])
    agents = [m["handle"] for m in ments if m.get("kind") == "agent" and _active(c, m["handle"])]
    jobs: List[int] = []
    if msg["author_kind"] == "human":
        if not agents:
            agents = [home_agent(c, msg)]
    elif msg["author_kind"] == "agent":
        if agents and _agent_turns(c, msg["root_id"] or msg["id"]) > AGENT_TURNS_PER_HOUR:
            _note_unrouted(c, msg, agents)
            agents = []
    else:
        agents = []
    for a in dict.fromkeys(agents):
        jobs.append(enqueue(c, a, msg["id"], "reply"))
    return jobs


def _agent_turns(c: sqlite3.Connection, root: int) -> int:
    """Agent messages in the tree in the last hour, counted from the user's newest message there: the guard stops
    unattended agent ping-pong, and a human writing in the thread starts a new round (otherwise tags in answers to
    the human's orders would be dropped)."""
    since = time.time() - 3600
    h = c.execute("SELECT MAX(created) FROM messages WHERE (root_id=? OR id=?) AND author_kind='human'",
                  (root, root)).fetchone()[0]
    return c.execute("SELECT COUNT(*) FROM messages WHERE root_id=? AND author_kind='agent' AND created>?",
                     (root, max(since, h or 0))).fetchone()[0]


def _note_unrouted(c: sqlite3.Connection, msg: Dict[str, Any], agents: List[str]) -> None:
    """A tag the loop guard dropped must be visible: one system line next to the message, so nobody waits for an
    answer that was never asked for. An agent already named in a line in this tree in the last 10 min is not named
    again; another agent still gets its line, so a later order to a different agent is never dropped silently."""
    root = msg["root_id"] or msg["id"]
    seen: set = set()
    for (t,) in c.execute("SELECT text FROM messages WHERE root_id=? AND author_kind='system' AND created>? AND "
                          "text LIKE ?", (root, time.time() - 600, LOOP_NOTE + "%")):
        seen.update(n.strip() for n in t[len(LOOP_NOTE):].split(LOOP_NOTE_END)[0].split(","))
    agents = [a for a in dict.fromkeys(agents) if a not in seen]
    if not agents:
        return
    names = ", ".join(agents)
    post(c, text=f"{LOOP_NOTE} {names}{LOOP_NOTE_END} (over {AGENT_TURNS_PER_HOUR} agent messages in this thread "
                 "since your last message). Write in the thread, or tag the agent again, to give it the turn.",
         author="system", author_kind="system", author_name="Ymir",
         parent_id=msg["parent_id"] or msg["id"], route_jobs=False)


def _touch_thread_agents(c: sqlite3.Connection, top: int, now: float) -> None:
    """The user talking in a tree keeps its agents alive (resets their 14-day clock)."""
    c.execute("UPDATE agents SET last_activity=? WHERE status='active' AND (home_msg_id=? OR handle IN "
              "(SELECT agent FROM channels WHERE msg_id=?))", (now, top, top))


# ---------------------------------------------------------------- jobs

def enqueue(c: sqlite3.Connection, agent: str, msg_id: Optional[int], kind: str = "reply",
            payload: Optional[dict] = None) -> int:
    if kind not in JOB_KINDS:
        raise ValueError("job kind")
    with tx(c):
        chan = (payload or {}).get("channel")
        r = c.execute("SELECT id FROM jobs WHERE agent=? AND msg_id IS ? AND kind=? AND status IN ('queued','running')"
                      " AND json_extract(payload,'$.channel') IS ?", (agent, msg_id, kind, chan)).fetchone()
        if r:
            return r[0]
        return c.execute("INSERT INTO jobs(agent,msg_id,kind,payload,created) VALUES(?,?,?,?,?)",
                         (agent, msg_id, kind, _j(payload), time.time())).lastrowid


PARALLEL = 100  # one agent may run this many turns at once, each in a different tree


def claim(c: sqlite3.Connection, agents: Optional[Iterable[str]] = None,
          exclude: Iterable[str] = ()) -> Optional[Dict[str, Any]]:
    """Take the oldest queued job (optionally only for some agents). Every agent may run up to PARALLEL jobs at once,
    never two in the same tree (and at most one run without a message, i.e. one scheduled run): a long build must not
    block the user's next question, and two turns must not write the same thread at once. Bridge agents stay serial
    (one job at a time)."""
    with tx(c):
        q = ("SELECT j.* FROM jobs j LEFT JOIN messages m ON m.id=j.msg_id WHERE j.status='queued' AND"
             " (SELECT COUNT(*) FROM jobs WHERE status='running' AND agent=j.agent)<"
             "   (CASE WHEN j.agent IN (SELECT handle FROM agents WHERE model='bridge')"
             "    THEN 1 ELSE ? END) AND"
             " COALESCE(m.root_id, -1) NOT IN (SELECT COALESCE(m2.root_id, -1) FROM jobs j2"
             "   LEFT JOIN messages m2 ON m2.id=j2.msg_id WHERE j2.status='running' AND j2.agent=j.agent)")
        args: list = [PARALLEL]
        if agents is not None:
            ags = list(agents)
            q += f" AND j.agent IN ({','.join('?' * len(ags))})"
            args += ags
        ex = list(exclude)
        if ex:
            q += f" AND j.agent NOT IN ({','.join('?' * len(ex))})"
            args += ex
        r = c.execute(q + " ORDER BY j.id LIMIT 1", args).fetchone()
        if not r:
            return None
        c.execute("UPDATE jobs SET status='running', started=? WHERE id=?", (time.time(), r["id"]))
        return row(c.execute("SELECT * FROM jobs WHERE id=?", (r["id"],)).fetchone())


def finish(c: sqlite3.Connection, job_id: int, ok: bool = True, error: str = "") -> None:
    c.execute("UPDATE jobs SET status=?, finished=?, error=? WHERE id=?",
              ("done" if ok else "failed", time.time(), error[:2000] or None, job_id))


def steer_candidates(c: sqlite3.Connection, job: Dict[str, Any], trigger: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The user's new messages that a running turn should read now (steering): queued reply jobs for the same
    agent on a human message in the same visible thread as the trigger. claim() never runs two jobs of one agent in
    one tree, so these jobs sit queued until the turn takes them (steer_take) or ends."""
    rp = reply_parent(trigger)
    out = []
    for r in c.execute("SELECT j.id AS job_id, m.* FROM jobs j JOIN messages m ON m.id=j.msg_id WHERE j.status='queued'"
                       " AND j.kind='reply' AND j.agent=? AND m.root_id=? AND m.author_kind='human' AND m.deleted=0"
                       " AND m.id>? ORDER BY m.id", (job["agent"], trigger["root_id"] or trigger["id"], trigger["id"])):
        m = row(r)
        if reply_parent(m) == rp:
            out.append(m)
    return out


def steer_answered(c: sqlite3.Connection, into_job: int, reply_msg: int) -> List[int]:
    """The turn that took the user's follow-up messages has posted its answer: each of them notes it (meta
    answered_in), and the UI shows a check mark on it, so the missing separate answer does not look like a miss."""
    ids = [r[0] for r in c.execute("SELECT msg_id FROM jobs WHERE status='done' AND error=? AND msg_id IS NOT NULL",
                                   (f"steered into job {into_job}",))]
    for mid in ids:
        try:
            edit(c, mid, meta={"answered_in": reply_msg})
        except Exception:  # noqa: BLE001
            pass
    return ids


def steer_take(c: sqlite3.Connection, job_id: int, into_job: int, msg_id: int, reply_msg: Optional[int]) -> bool:
    """The turn read the message: its own job is done (no second answer), and the message notes where it went."""
    with tx(c):
        n = c.execute("UPDATE jobs SET status='done', finished=?, error=? WHERE id=? AND status='queued'",
                      (time.time(), f"steered into job {into_job}", job_id)).rowcount
    if n:
        try:
            edit(c, msg_id, meta={"steered_into": reply_msg})
        except Exception:  # noqa: BLE001
            pass
    return bool(n)


def reset_stale(c: sqlite3.Connection, older_than_s: int = 3600) -> int:
    """Running jobs whose worker died go back to queued."""
    return c.execute("UPDATE jobs SET status='queued', started=NULL WHERE status='running' AND started<?",
                     (time.time() - older_than_s,)).rowcount


# ---------------------------------------------------------------- agents

def get_agent(c: sqlite3.Connection, handle: str) -> Optional[Dict[str, Any]]:
    return row(c.execute("SELECT * FROM agents WHERE handle=?", (handle.lower(),)).fetchone())


def agents(c: sqlite3.Connection, include_retired: bool = False) -> List[Dict[str, Any]]:
    q = "SELECT * FROM agents" + ("" if include_retired else " WHERE status='active'") + " ORDER BY created"
    return [row(r) for r in c.execute(q)]


def create_agent(c: sqlite3.Connection, *, handle: str, name: str, title: str, charter: str,
                 home_msg_id: Optional[int], model: str = "sonnet", kind: str = "task", schedule: str = "",
                 created_by: str = ODIN) -> Dict[str, Any]:
    h = _handle(handle)
    if not h or h in RESERVED:
        raise ValueError(f"handle not allowed: {handle}")
    if schedule:
        next_run(schedule)  # validates
    now = time.time()
    with tx(c):
        old = get_agent(c, h)
        if old and old["status"] == "active":
            raise ValueError(f"@{name} exists")
        c.execute("INSERT OR REPLACE INTO agents(handle,name,title,kind,model,charter,home_msg_id,schedule,next_run,"
                  "last_activity,status,created,created_by,rev) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (h, name.strip()[:24], title.strip()[:40], kind, model, charter, home_msg_id, schedule,
                   next_run(schedule) if schedule else None, now, "active", now, created_by, bump(c)))
        (agent_dir(h) / "charter.md").write_text(charter, encoding="utf-8")
        sync_channels(c)
        return get_agent(c, h)


def update_agent(c: sqlite3.Connection, handle: str, **fields: Any) -> Dict[str, Any]:
    allowed = {"title", "charter", "schedule", "model", "status", "home_msg_id", "last_run", "next_run",
               "last_activity", "name", "kind"}
    bad = set(fields) - allowed
    if bad:
        raise ValueError(f"cannot update {bad}")
    if "schedule" in fields and fields["schedule"]:
        fields["next_run"] = next_run(fields["schedule"])
    elif "schedule" in fields:
        fields["next_run"] = None
    with tx(c):
        if not get_agent(c, handle):
            raise NotFound(handle)
        sets = ", ".join(f"{k}=?" for k in fields) + ", rev=?"
        c.execute(f"UPDATE agents SET {sets} WHERE handle=?", (*fields.values(), bump(c), handle.lower()))
        if "charter" in fields:
            (agent_dir(handle) / "charter.md").write_text(fields["charter"], encoding="utf-8")
        sync_channels(c)
        return get_agent(c, handle)


def retire(c: sqlite3.Connection, handle: str) -> Dict[str, Any]:
    if handle == ODIN:
        raise ValueError("Odin does not retire")
    return update_agent(c, handle, status="retired", schedule="")


def keep_alive(c: sqlite3.Connection, handle: str) -> Dict[str, Any]:
    return update_agent(c, handle, last_activity=time.time())


def stale_agents(c: sqlite3.Connection, now: Optional[float] = None) -> List[Dict[str, Any]]:
    """Active non-permanent agents with no useful output or human touch for RETIRE_DAYS."""
    cut = (now or time.time()) - RETIRE_DAYS * 86400
    return [row(r) for r in c.execute("SELECT * FROM agents WHERE status='active' AND kind='task' AND "
                                       "last_activity<?", (cut,))]


def due_agents(c: sqlite3.Connection, now: Optional[float] = None) -> List[Dict[str, Any]]:
    return [row(r) for r in c.execute("SELECT * FROM agents WHERE status='active' AND schedule!='' AND "
                                       "next_run IS NOT NULL AND next_run<=?", (now or time.time(),))]


def mark_ran(c: sqlite3.Connection, handle: str, useful: bool, now: Optional[float] = None) -> None:
    now = now or time.time()
    a = get_agent(c, handle)
    if not a:
        return
    f: Dict[str, Any] = {"last_run": now}
    if a["schedule"]:
        f["next_run"] = next_run(a["schedule"], now)
    if useful:
        f["last_activity"] = now
    with tx(c):
        sets = ", ".join(f"{k}=?" for k in f) + ", rev=?"
        c.execute(f"UPDATE agents SET {sets} WHERE handle=?", (*f.values(), bump(c), handle))


def next_run(schedule: str, after: Optional[float] = None) -> float:
    """every:<minutes> | daily:HH:MM | weekdays:HH:MM, local time. Raises ValueError on anything else."""
    after = after or time.time()
    kind, _, arg = schedule.partition(":")
    if kind == "every":
        mins = int(arg)
        if mins < 15:
            raise ValueError("every: at least 15 minutes")
        return after + mins * 60
    if kind in ("daily", "weekdays"):
        hh, mm = (int(x) for x in arg.split(":"))
        base = datetime.fromtimestamp(after)
        t = base.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if t.timestamp() <= after:
            t += timedelta(days=1)
        while kind == "weekdays" and t.weekday() >= 5:
            t += timedelta(days=1)
        return t.timestamp()
    raise ValueError(f"bad schedule {schedule!r}")


# ---------------------------------------------------------------- channels

def channels(c: sqlite3.Connection, include_dormant: bool = False) -> List[Dict[str, Any]]:
    q = "SELECT * FROM channels" + ("" if include_dormant else " WHERE status='active'") + " ORDER BY name"
    return [row(r) for r in c.execute(q)]


def promote(c: sqlite3.Connection, msg_id: int, name: str, agent: str, schedule: Optional[str] = None,
            members: Iterable[str] = ()) -> Dict[str, Any]:
    """Pin a depth-0 thread as #name with `agent` as owner (a channel always has recurring work).
    - The agent's first channel becomes its home and runs on the agent's schedule (`schedule` sets it).
    - An agent that already owns another active channel keeps that home; this channel gets its own run
      (`schedule`, else a copy of the agent's), and the agent now works in both (one agent per kind of work, also
      across channels).
    `members` are invited too (they watch the channel, drop in, answer tags)."""
    with tx(c):
        m = get(c, msg_id)
        if m["depth"] != 0:
            raise ValueError("only a #general thread can become a channel")
        a = get_agent(c, agent)
        if not a or a["status"] != "active":
            raise ValueError("a channel needs an active agent")
        if schedule:
            next_run(schedule)  # validates
        now, r = time.time(), bump(c)
        n = slug(name)
        taken = c.execute("SELECT msg_id FROM channels WHERE name=? AND msg_id!=?", (n, msg_id)).fetchone()
        if taken:
            raise ValueError(f"#{n} exists")
        home = a["home_msg_id"]
        other_home = bool(home and home != msg_id and c.execute(
            "SELECT 1 FROM channels WHERE msg_id=? AND status='active' AND agent=?", (home, a["handle"])).fetchone())
        own = ""
        if other_home:
            own = schedule or a["schedule"]
            if not own:
                raise ValueError("a channel needs a recurring schedule")
        else:
            if schedule and schedule != a["schedule"]:
                c.execute("UPDATE agents SET schedule=?, next_run=?, rev=? WHERE handle=?",
                          (schedule, next_run(schedule), r, a["handle"]))
            elif not a["schedule"]:
                raise ValueError("a channel needs an active agent with a recurring schedule")
            if home != msg_id:
                c.execute("UPDATE agents SET home_msg_id=?, rev=? WHERE handle=?", (msg_id, r, a["handle"]))
        c.execute("INSERT INTO channels(msg_id,name,agent,status,created,changed,last_activity,rev) "
                  "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(msg_id) DO UPDATE SET name=excluded.name, "
                  "agent=excluded.agent, status='active', changed=excluded.changed, rev=excluded.rev",
                  (msg_id, n, a["handle"], "active", now, now, now, r))
        c.execute("UPDATE channel_members SET role='member', schedule='', next_run=NULL WHERE msg_id=? AND agent!=? "
                  "AND role='owner'", (msg_id, a["handle"]))
        c.execute("INSERT INTO channel_members(msg_id,agent,role,schedule,next_run,seen_id,added) "
                  "VALUES(?,?,?,?,?,?,?) ON CONFLICT(msg_id,agent) DO UPDATE SET role='owner', "
                  "schedule=excluded.schedule, next_run=excluded.next_run",
                  (msg_id, a["handle"], "owner", own, next_run(own) if own else None, _max_id(c, msg_id), now))
        add_members(c, msg_id, members)
        return row(c.execute("SELECT * FROM channels WHERE msg_id=?", (msg_id,)).fetchone())


def add_members(c: sqlite3.Connection, msg_id: int, handles: Iterable[str]) -> List[str]:
    """Invite agents into a channel as members. Returns the handles added now (unknown or retired ones are skipped)."""
    added = []
    with tx(c):
        ch = c.execute("SELECT msg_id FROM channels WHERE msg_id=?", (msg_id,)).fetchone()
        if not ch:
            raise ValueError("not a channel")
        for h in handles:
            h = str(h).lower().lstrip("@")
            if h == ODIN or not _active(c, h):
                continue
            cur = c.execute("INSERT OR IGNORE INTO channel_members(msg_id,agent,role,seen_id,added) VALUES(?,?,?,?,?)",
                            (msg_id, h, "member", _max_id(c, msg_id), time.time()))
            if cur.rowcount:
                added.append(h)
        if added:
            c.execute("UPDATE channels SET rev=? WHERE msg_id=?", (bump(c), msg_id))
    return added


def remove_member(c: sqlite3.Connection, msg_id: int, handle: str) -> bool:
    with tx(c):
        cur = c.execute("DELETE FROM channel_members WHERE msg_id=? AND agent=? AND role='member'",
                        (msg_id, handle.lower()))
        if cur.rowcount:
            c.execute("UPDATE channels SET rev=? WHERE msg_id=?", (bump(c), msg_id))
        return bool(cur.rowcount)


def members(c: sqlite3.Connection, msg_id: int) -> List[Dict[str, Any]]:
    """Active agents in a channel, owner first."""
    return [row(r) for r in c.execute(
        "SELECT cm.* FROM channel_members cm JOIN agents a ON a.handle=cm.agent WHERE cm.msg_id=? AND "
        "a.status='active' ORDER BY cm.role='owner' DESC, cm.added", (msg_id,))]


def agent_channels(c: sqlite3.Connection, handle: str) -> List[Dict[str, Any]]:
    """The active channels an agent is in: [{msg_id, name, role, schedule, home, others: [handles]}]."""
    out = []
    a = get_agent(c, handle)
    for r in c.execute("SELECT ch.msg_id, ch.name, cm.role, cm.schedule FROM channel_members cm JOIN channels ch ON "
                       "ch.msg_id=cm.msg_id WHERE cm.agent=? AND ch.status='active' ORDER BY ch.name", (handle,)):
        home = bool(a and a["home_msg_id"] == r["msg_id"])
        others = [m["agent"] for m in members(c, r["msg_id"]) if m["agent"] != handle]
        out.append({"msg_id": r["msg_id"], "name": r["name"], "role": r["role"], "home": home,
                    "schedule": (a["schedule"] if home else r["schedule"]) if r["role"] == "owner" else "",
                    "others": others})
    return out


def due_channel_runs(c: sqlite3.Connection, now: Optional[float] = None) -> List[Dict[str, Any]]:
    """Owners of a channel that is not their home, whose run there is due."""
    return [row(r) for r in c.execute(
        "SELECT cm.* FROM channel_members cm JOIN channels ch ON ch.msg_id=cm.msg_id JOIN agents a ON "
        "a.handle=cm.agent WHERE ch.status='active' AND a.status='active' AND cm.role='owner' AND cm.schedule!='' "
        "AND COALESCE(a.home_msg_id,-1)!=cm.msg_id AND cm.next_run IS NOT NULL AND cm.next_run<=?",
        (now or time.time(),))]


def mark_channel_ran(c: sqlite3.Connection, msg_id: int, handle: str, useful: bool,
                     now: Optional[float] = None) -> None:
    now = now or time.time()
    r = c.execute("SELECT schedule FROM channel_members WHERE msg_id=? AND agent=?", (msg_id, handle)).fetchone()
    if r and r[0]:
        c.execute("UPDATE channel_members SET next_run=? WHERE msg_id=? AND agent=?",
                  (next_run(r[0], now), msg_id, handle))
    with tx(c):
        f = "last_run=?" + (", last_activity=?" if useful else "")
        c.execute(f"UPDATE agents SET {f}, rev=? WHERE handle=?",
                  (now, *([now] if useful else []), bump(c), handle))


def watch_due(c: sqlite3.Connection, now: Optional[float] = None, gap: float = WATCH_GAP_S) -> List[Dict[str, Any]]:
    """Channel members with new activity they have not seen and were not already asked about (tagged or routed).
    Returns [{agent, channel, msg_id (newest new message), ids}] and marks it seen. At most one look per member and
    channel per `gap`; drop-ins (meta.watch) never trigger another look, so members cannot chain each other."""
    now = now or time.time()
    out = []
    rows = c.execute(
        "SELECT cm.* FROM channel_members cm JOIN channels ch ON ch.msg_id=cm.msg_id JOIN agents a ON "
        "a.handle=cm.agent WHERE ch.status='active' AND a.status='active' AND a.model!='bridge'").fetchall()
    for m in rows:
        if m["last_watch"] and now - m["last_watch"] < gap:
            continue
        if c.execute("SELECT 1 FROM jobs WHERE agent=? AND kind='watch' AND status IN ('queued','running') AND "
                     "json_extract(payload,'$.channel')=?", (m["agent"], m["msg_id"])).fetchone():
            continue
        new = c.execute("SELECT id, author, author_kind, status, meta FROM messages WHERE root_id=? AND id>? AND "
                        "deleted=0 ORDER BY id", (m["msg_id"], m["seen_id"])).fetchall()
        seen, ids = m["seen_id"], []
        for r in new:
            if r["status"] == "working":
                break  # an answer still being written: look again when it is done
            seen = r["id"]
            if r["author"] == m["agent"] or r["author_kind"] not in ("human", "agent"):
                continue
            if json.loads(r["meta"] or "{}").get("watch"):
                continue
            if c.execute("SELECT 1 FROM jobs WHERE agent=? AND msg_id=?", (m["agent"], r["id"])).fetchone():
                continue  # it was tagged or routed there: it answers anyway
            ids.append(r["id"])
        if seen == m["seen_id"]:
            continue
        c.execute("UPDATE channel_members SET seen_id=?" + (", last_watch=?" if ids else "") +
                  " WHERE msg_id=? AND agent=?", (seen, *([now] if ids else []), m["msg_id"], m["agent"]))
        if ids:
            out.append({"agent": m["agent"], "channel": m["msg_id"], "msg_id": ids[-1], "ids": ids})
    return out


def demote(c: sqlite3.Connection, msg_id: int) -> None:
    with tx(c):
        c.execute("UPDATE channels SET status='dormant', changed=?, rev=? WHERE msg_id=?",
                  (time.time(), bump(c), msg_id))


def sync_channels(c: sqlite3.Connection) -> List[int]:
    """Enforce: an active channel has an active agent with a schedule. Returns msg_ids demoted now."""
    with tx(c):
        bad = [r[0] for r in c.execute(
            "SELECT ch.msg_id FROM channels ch LEFT JOIN agents a ON a.handle=ch.agent LEFT JOIN channel_members cm "
            "ON cm.msg_id=ch.msg_id AND cm.agent=ch.agent WHERE ch.status='active' AND (a.handle IS NULL OR "
            "a.status!='active' OR (COALESCE(a.home_msg_id,-1)=ch.msg_id AND a.schedule='') OR "
            "(COALESCE(a.home_msg_id,-1)!=ch.msg_id AND COALESCE(cm.schedule,'')='' AND a.schedule=''))")]
        for mid in bad:
            demote(c, mid)
        return bad


def channel_of(c: sqlite3.Connection, msg_id: int) -> Optional[Dict[str, Any]]:
    return row(c.execute("SELECT * FROM channels WHERE msg_id=?", (msg_id,)).fetchone())


def charter_section(charter: str, word: str) -> Dict[str, Any]:
    """The first '## <word>...' section of a charter: {'heading': rest of the heading line, 'items': top-level
    bullet or numbered lines, 'text': the raw body}."""
    lines = (charter or "").splitlines()
    out: Dict[str, Any] = {"heading": "", "items": [], "text": ""}
    start = None
    for i, ln in enumerate(lines):
        m = re.match(r"^##\s+(.*)$", ln)
        if m and start is None and m.group(1).lower().startswith(word.lower()):
            start, out["heading"] = i + 1, m.group(1)[len(word):].strip(" ():—-")
        elif m and start is not None:
            lines = lines[start:i]
            break
    else:
        lines = lines[start:] if start is not None else []
    out["text"] = "\n".join(lines).strip()
    out["items"] = [re.sub(r"^(?:[-*]|\d+[.)])\s+", "", ln).strip() for ln in lines
                    if re.match(r"^(?:[-*]|\d+[.)])\s+\S", ln)]
    return out


def channel_info(c: sqlite3.Connection, msg_id: int, now: Optional[float] = None) -> Dict[str, Any]:
    """Overview of a channel for the sidebar menu: its agent and recurring jobs, message counts, and who posts or
    is tagged in it."""
    now = now or time.time()
    ch = channel_of(c, msg_id)
    if not ch:
        raise NotFound(msg_id)
    a = get_agent(c, ch["agent"]) if ch["agent"] else None
    rec = charter_section(a["charter"], "Recurring") if a else {"heading": "", "items": [], "text": ""}
    goal = charter_section(a["charter"], "Goal")["text"] if a else ""
    tot, week, last = c.execute(
        "SELECT COUNT(*), SUM(created>?), MAX(created) FROM messages WHERE root_id=? AND deleted=0",
        (now - 7 * 86400, msg_id)).fetchone()
    posters = [{"author": r[0], "kind": r[1], "name": _display(c, r[0], r[1]), "n": r[3], "last": r[4]}
               for r in c.execute("SELECT author, author_kind, MAX(author_name), COUNT(*), MAX(created) FROM messages "
                                  "WHERE root_id=? AND deleted=0 AND author_kind!='system' GROUP BY author, author_kind "
                                  "ORDER BY COUNT(*) DESC", (msg_id,))]
    tagged: Dict[str, Dict[str, Any]] = {}
    for (meta,) in c.execute("SELECT meta FROM messages WHERE root_id=? AND deleted=0", (msg_id,)):
        try:
            ms = (json.loads(meta or "{}") or {}).get("mentions") or []
        except ValueError:
            continue
        for m in ms:
            if not isinstance(m, dict):
                continue
            key = m.get("handle") or m.get("id") or m.get("name")
            if not key:
                continue
            t = tagged.setdefault(str(key), {"kind": m.get("kind") or "", "name": m.get("name") or (
                _display(c, m["handle"], "agent") if m.get("handle") else str(key)), "n": 0})
            t["n"] += 1
    busy = sorted({r[0] for r in c.execute(
        "SELECT DISTINCT j.agent FROM jobs j LEFT JOIN messages m ON m.id=j.msg_id WHERE j.status IN ('queued','running') "
        "AND (m.root_id=? OR (j.msg_id IS NULL AND j.agent=?))", (msg_id, ch["agent"] or ""))})
    return {
        "channel": ch,
        "agent": {k: a[k] for k in ("handle", "name", "title", "model", "kind", "schedule", "next_run", "last_run")}
        if a else None,
        "goal": goal, "recurring": rec,
        "messages": {"total": tot or 0, "week": int(week or 0), "last": last},
        "posters": posters, "tagged": sorted(tagged.values(), key=lambda t: -t["n"]), "working": busy,
        "members": [{"handle": m["agent"], "name": _display(c, m["agent"], "agent"), "role": m["role"],
                     "schedule": m["schedule"] or (a["schedule"] if a and m["role"] == "owner" else "")}
                    for m in members(c, msg_id)],
    }


def channel_takeaway(name: str) -> Dict[str, Any]:
    """Odin's newest sweep line about a channel (agents/odin/overview.md: '## <date> sweep' then '- #name (Agent): ...'):
    {text, at}. The ⋯ overview shows it as the channel's takeaway. {} when there is none."""
    try:
        lines = (agent_dir(ODIN) / "overview.md").read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    at, hit = "", {}
    tag = re.compile(r"#" + re.escape(name) + r"(?![\w-])")
    for ln in lines:
        m = re.match(r"##\s+(\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2})?)", ln)
        if m:
            at = m.group(1)
            continue
        m = re.match(r"-\s+(.{0,160}?):\s+(.+)", ln)        # ': ' ends the label; '09:00' inside it does not
        if m and tag.search(m.group(1)):
            hit = {"text": _plain(m.group(2), 600), "at": at}
    return hit


def channel_msg_ids(c: sqlite3.Connection, msg_id: int, since: float) -> List[int]:
    return [msg_id] + [r[0] for r in c.execute("SELECT id FROM messages WHERE root_id=? AND created>?", (msg_id, since))]


def avatar_why(handle: str) -> str:
    """The agent's own line about why it chose its picture (avatars/<handle>.txt), or ''."""
    h = _handle(handle)
    try:
        return (avatar_dir() / f"{h}.txt").read_text(encoding="utf-8").strip()[:400] if h else ""
    except OSError:
        return ""


def _plain(text: str, n: int = 140) -> str:
    t = re.sub(r"```.*?(```|$)", " ", text or "", flags=re.S)
    t = re.sub(r"[*_`#>]+", "", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = " ".join(t.split())
    return t if len(t) <= n else t[:n - 1].rstrip() + "…"


def agent_profile(c: sqlite3.Connection, handle: str, now: Optional[float] = None) -> Dict[str, Any]:
    """Everything the profile card shows for one agent (click on a profile picture): who it is, what it does now,
    its channels, a week of numbers, the user's reactions and its newest messages."""
    now = now or time.time()
    a = get_agent(c, handle)
    if not a:
        raise NotFound(handle)
    week = now - 7 * 86400

    def where(mid: Optional[int]) -> Dict[str, Any]:
        """The thread a message sits in: {id (thread to open), root, channel, title}."""
        m = c.execute("SELECT id, parent_id, root_id, depth, text FROM messages WHERE id=?", (mid,)).fetchone() if mid else None
        if not m:
            return {"id": None, "root": None, "channel": "", "title": ""}
        root = m["root_id"] or m["id"]
        ch = channel_of(c, root)
        # #general: the thread is the root post. A channel: its depth-1 posts are the threads.
        top = root if not ch or m["depth"] == 0 else m["id"] if m["depth"] == 1 else m["parent_id"]
        t = c.execute("SELECT text FROM messages WHERE id=?", (top,)).fetchone()
        return {"id": top, "root": root, "channel": ch["name"] if ch else "", "title": _plain(t[0] if t else "", 80)}

    working = []
    for j in c.execute("SELECT id, msg_id, kind, status, created, started FROM jobs WHERE agent=? AND status IN "
                       "('queued','running') ORDER BY id", (handle,)):
        w = where(j["msg_id"]) if j["msg_id"] else where(a["home_msg_id"])
        working.append({**w, "kind": j["kind"], "status": j["status"], "since": j["started"] or j["created"]})
    durs = sorted(r[0] for r in c.execute(
        "SELECT finished-started FROM jobs WHERE agent=? AND status='done' AND started IS NOT NULL AND finished>? "
        "AND kind!='watch'", (handle, week)) if r[0] is not None and r[0] >= 1)  # real turns: no silent looks, no instant button ops
    failed = c.execute("SELECT COUNT(*) FROM jobs WHERE agent=? AND status='failed' AND created>?", (handle, week)).fetchone()[0]
    msgs, last_msg = c.execute("SELECT COUNT(*), MAX(created) FROM messages WHERE author=? AND author_kind='agent' AND "
                               "deleted=0 AND created>?", (handle, week)).fetchone()
    rx: Dict[str, int] = {}
    notes = []
    for r in reacted(c, handle, since=now - 30 * 86400, limit=200):
        rx[r["emoji"]] = rx.get(r["emoji"], 0) + 1
        if r["note"] and len(notes) < 3:
            notes.append({"emoji": r["emoji"], "note": r["note"], "at": r["at"], **where(r["msg"]["id"])})
    recent = []
    for m in c.execute("SELECT id, text, created FROM messages WHERE author=? AND author_kind='agent' AND deleted=0 "
                       "AND text!='' ORDER BY id DESC LIMIT 6", (handle,)):
        recent.append({**where(m["id"]), "msg": m["id"], "text": _plain(m["text"], 150), "created": m["created"]})
    rec = charter_section(a["charter"], "Recurring")
    return {
        "agent": {k: a[k] for k in ("handle", "name", "title", "model", "kind", "schedule", "next_run", "last_run",
                                    "home_msg_id", "created", "status")},
        "avatar": avatar_ver(handle), "why": avatar_why(handle),
        "goal": charter_section(a["charter"], "Goal")["text"], "recurring": rec["items"],
        "channels": agent_channels(c, handle), "working": working,
        "week": {"messages": msgs or 0, "turns": len(durs), "median_s": durs[len(durs) // 2] if durs else None,
                 "total_s": sum(durs), "failed": failed, "last_message": last_msg},
        "reactions": rx, "notes": notes, "recent": recent,
    }


def user_profile(c: sqlite3.Connection, now: Optional[float] = None) -> Dict[str, Any]:
    """The user's own card: a week of their posts and the reactions they gave."""
    now = now or time.time()
    week = now - 7 * 86400
    posts, threads = c.execute("SELECT COUNT(*), SUM(depth=0) FROM messages WHERE author_kind='human' AND deleted=0 "
                               "AND created>?", (week,)).fetchone()
    today = c.execute("SELECT COUNT(*) FROM messages WHERE author_kind='human' AND deleted=0 AND created>?",
                      (now - 86400,)).fetchone()[0]
    rx: Dict[str, int] = {}
    to: Dict[str, int] = {}
    for r in reacted(c, None, since=week, limit=400):
        rx[r["emoji"]] = rx.get(r["emoji"], 0) + 1
    for (meta,) in c.execute("SELECT meta FROM messages WHERE author_kind='human' AND deleted=0 AND created>?", (week,)):
        try:
            for m in (json.loads(meta or "{}") or {}).get("mentions") or []:
                if isinstance(m, dict) and m.get("handle"):
                    to[m["handle"]] = to.get(m["handle"], 0) + 1
        except ValueError:
            pass
    return {"me": True, "name": user_name(), "avatar": avatar_ver(USER),
            "week": {"messages": posts or 0, "threads": int(threads or 0), "today": today},
            "reactions": rx,
            "tagged": [{"handle": k, "name": _display(c, k, "agent"), "n": v} for k, v in sorted(to.items(), key=lambda x: -x[1])[:6]]}


# ---------------------------------------------------------------- reads / unread

def mark_read(c: sqlite3.Connection, node: str, at_rev: Optional[int] = None) -> None:
    c.execute("INSERT INTO reads(node,rev) VALUES(?,?) ON CONFLICT(node) DO UPDATE SET rev=MAX(rev, excluded.rev)",
              (node, at_rev if at_rev is not None else rev(c)))


def unread(c: sqlite3.Connection) -> Dict[str, Any]:
    """{'general': n, 'm:<channel msg id>': n, 'mentions': n, 'at:<node>': @user count per node}. Counts messages not
    by the user, newer than the read mark. general counts depth-0 posts plus replies in non-channel threads."""
    reads = {r["node"]: r["rev"] for r in c.execute("SELECT * FROM reads")}
    chans = {r["msg_id"] for r in c.execute("SELECT msg_id FROM channels WHERE status='active'")}
    out: Dict[str, Any] = {"general": 0, "mentions": 0}
    g = reads.get("general", 0)
    base = min([g] + [reads.get(f"m:{x}", 0) for x in chans])
    for r in c.execute("SELECT id, root_id, rev, meta FROM messages WHERE author!=? AND deleted=0 AND rev>?",
                       (USER, base)):
        root = r["root_id"]
        node = f"m:{root}" if root in chans else "general"
        if r["rev"] > reads.get(node, 0):
            out[node] = out.get(node, 0) + 1
            if '"kind": "user"' in (r["meta"] or ""):
                out["mentions"] += 1
                out[f"at:{node}"] = out.get(f"at:{node}", 0) + 1
    return out


# ---------------------------------------------------------------- notifications

def pending_notifications(c: sqlite3.Connection) -> List[Dict[str, Any]]:
    return [row(r) for r in c.execute("SELECT * FROM notifications WHERE sent IS NULL ORDER BY id")]


def mark_notified(c: sqlite3.Connection, nid: int) -> None:
    c.execute("UPDATE notifications SET sent=? WHERE id=?", (time.time(), nid))
