"""Sources: where each rule or lesson that an agent keeps comes from.

A lesson is one dated line in an agent's memory.md. This plugin keeps one row per lesson with its source: the human
message it comes from, or the mark that an agent made it. The human reads one list and can confirm or delete each.

The source is bound on the worker's side, from the message that started the turn. The lesson's own words never
decide it: an id, a "source:" tail or "(the user said)" inside the lesson changes nothing.

States:
    HUMAN                the lesson is the whole human message that came from the app window (or a linked chat) and
                         started this turn; or the human confirmed the rule; or made it by a click
    AFTER_HUMAN_MESSAGE  such a message started the turn, but the lesson is not the whole message: the agent's own
                         words, or a part that the agent picked
    MADE_BY_AGENT        every other trigger: an agent, a hook, the system, a schedule, a deleted message, or a human
                         message that did not come from the window (another program posted or edited it)
    FROM_AGENT           the words of another agent, with no human source. Held: kept out of the prompt
    NO_SOURCE_OLD        the line was in the memory.md of an agent that is older than this plugin's first run, when
                         the plugin first saw that agent
    ADDED_OUTSIDE        the line appeared in memory.md with no lesson stored by the core. Held when the agent was
                         made after the plugin's first run, or when the words are another agent's own rule

A held rule and a rule the human deleted are hidden from the memory block of the agent's prompt at once (a filter
over rows). Their lines also leave memory.md, and a confirm or an undelete puts a line back at the end of the file.

Who writes memory.md, and when. A route never writes a file: not the list, not the human's delete, undelete,
confirm or make. They run in the server process and change rows only. This plugin writes an agent's memory.md only
inside that agent's own turn, in the worker: at turn start (before the prompt is built), right after the core
stored a lesson, and at turn end. There it makes the file match the rows: lines of held and deleted rules go out,
lines of confirmed and undeleted rules go back in. Until that turn the list shows the rule as waiting (pending).
Each write is one read, a temp file with a random name in the same folder, and a replace, under one lock per file
path inside this process, so two turns of the same agent in one worker do not write over each other. The lock does
NOT cover the core's own remember(), which reads and writes the file with no lock: a lesson that the core stores
for the same agent in another thread or process between this plugin's read and its replace can be lost. That
window is the few lines of take_out() and put_back(), only at the hooks named above.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Set, Tuple

from .. import store
from . import call, ensure

STATIC = Path(__file__).parent / "sources_ui"
UI = ["sources.css", "sources.js"]

HUMAN = "HUMAN"
AFTER_HUMAN = "AFTER_HUMAN_MESSAGE"
BY_AGENT = "MADE_BY_AGENT"
FROM_AGENT = "FROM_AGENT"
OLD = "NO_SOURCE_OLD"
OUTSIDE = "ADDED_OUTSIDE"
NOT_HUMAN = (BY_AGENT, OUTSIDE, FROM_AGENT)     # a rule in one of these has no human source at all
# Not the human's words: the three above, and a lesson in the agent's own wording after a human message. The same
# words kept by a second agent are a rule that went from agent to agent, whatever started either turn.
UNCONFIRMED = NOT_HUMAN + (AFTER_HUMAN,)

HUMAN_KINDS = ("human", "person")  # the office owner; another human (a host may have this kind). No other kind counts
OWNER_KIND = "human"               # the office owner; only the owner's own words are a rule with no confirm
QUOTE_WORDS = 3                   # a quote needs one sentence of at least this many words
RUN_WORDS = 6                     # a copy of another agent's words is at least this many words in a row,
COPY_SHARE = 0.6                  # and that run is this share of the lesson or more (a note that only cites is not a copy),
COPY_WORDS = 40                   # or the run is this long, whatever its share (a long passage inside a longer lesson)
RULE_V = "2"                      # the version of the hold rule; rows held under an older one are looked at again
SEEN_WORDS = 4                    # a rule shorter than this is not looked for in charters and the rules file

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources_rules(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  agent TEXT NOT NULL,                      -- handle; '' = a made rule for all agents
  kind TEXT NOT NULL DEFAULT 'memory',      -- memory (a line of memory.md) | made (the human's click on a message)
  line TEXT NOT NULL DEFAULT '',            -- the stored line, as it is in memory.md
  lesson TEXT NOT NULL,
  key TEXT NOT NULL,                        -- the lesson, normalized
  state TEXT NOT NULL,
  source_msg INTEGER,                       -- the human message, when there is one
  source_text TEXT NOT NULL DEFAULT '',     -- a copy of its full text at that time
  source_via TEXT NOT NULL DEFAULT '',
  source_author TEXT NOT NULL DEFAULT '',   -- the name of the human who wrote it
  job INTEGER,
  trigger_msg INTEGER,
  trigger_kind TEXT NOT NULL DEFAULT '',    -- human | agent | system | hook | '' (no message)
  trigger_author TEXT NOT NULL DEFAULT '',
  made_at REAL NOT NULL,
  confirmed_at REAL,
  deleted_at REAL,
  came_back INTEGER NOT NULL DEFAULT 0,
  came_back_deleted_at REAL,                -- when the human deleted the rule that came back
  held INTEGER NOT NULL DEFAULT 0,
  seen_in TEXT NOT NULL DEFAULT '[]',
  gone_at REAL,                             -- the line left memory.md, and not by this plugin
  gone_why TEXT NOT NULL DEFAULT '',        -- trimmed (the core, for size) | removed
  out_at REAL,                              -- this plugin took the line out of memory.md (held or deleted)
  put_why TEXT NOT NULL DEFAULT ''          -- why the line goes back in: rule_confirmed | rule_restored | rule_not_a_copy
);
CREATE INDEX IF NOT EXISTS sources_rules_agent ON sources_rules(agent, key);
CREATE TABLE IF NOT EXISTS sources_agents(agent TEXT PRIMARY KEY, first_seen REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sources_meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sources_acts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, rule INTEGER NOT NULL, act TEXT NOT NULL, at REAL NOT NULL,
  window INTEGER NOT NULL);
"""



def trusted_via() -> Tuple[str, ...]:
    """The ways in which a message is known to be the human's. The host says which (store.VIA_HUMAN); a host that
    does not say: the app window and a linked chat. Read at each call."""
    return tuple(getattr(store, "VIA_HUMAN", ("app", "bridge")))


# ---------------------------------------------------------------- text

_DATE = re.compile(r"^-\s+\d{4}-\d{2}-\d{2}:\s*")
_MENTION = re.compile(r"^(?:@[\w-]+[,:]?\s+)+")
_TAIL = " \t.!?;:,"


def norm(text: str) -> str:
    """Case-folded, one space between words, no punctuation at the end."""
    return " ".join(str(text).casefold().split()).rstrip(_TAIL)


def is_quote(lesson: str, message: str) -> bool:
    """True when the lesson IS the whole message (3 words or more). One sentence or one list item of a longer
    message is not: which part to keep was the agent's choice. @names at the start of the message are ignored.
    A message with a question mark is never a quote: the human asked, the human did not rule."""
    if "?" in str(message):              # a question is not a rule: "ship it?" must not become "Ship it."
        return False
    mine = norm(lesson)
    whole = (norm(message), norm(_MENTION.sub("", str(message).strip() + " ")))
    return len(mine.split()) >= QUOTE_WORDS and mine in whole


def _words(text: str) -> List[str]:
    return re.findall(r"\w+", str(text).casefold())


def shared_run(lesson: str, message: str) -> int:
    """The longest run of words that the lesson and the message have in common, in words."""
    a, b = _words(lesson), _words(message)
    best, prev = 0, [0] * (len(b) + 1)
    for x in a:
        cur = [0] * (len(b) + 1)
        for j, y in enumerate(b, 1):
            if x == y:
                cur[j] = prev[j - 1] + 1
                best = max(best, cur[j])
        prev = cur
    return best


def repeats(lesson: str, message: str) -> bool:
    """True when the lesson is a COPY of words of the message: one run of words from the message is most of the
    lesson (COPY_SHARE) and at least RUN_WORDS long, or the run is COPY_WORDS long whatever its share (a long passage
    taken over inside a longer lesson). An agent's own note that cites a command or a file name from
    the message is not a copy: holding those back would empty the memory of an agent whose turns other agents start."""
    n, run = len(_words(lesson)), shared_run(lesson, message)
    return n > 0 and (run >= max(RUN_WORDS, -(-n * COPY_SHARE // 1)) or run >= COPY_WORDS)


def lesson_of(line: str) -> str:
    """The lesson in one line of memory.md: without the dash and the date."""
    s = line.strip()
    cut = _DATE.sub("", s)
    return (cut if cut != s else s.lstrip("-* ")).strip()


def memory_path(handle: str) -> Path:
    return store.agent_dir(handle) / "memory.md"


def memory_lines(handle: str) -> List[str]:
    try:
        return [x for x in memory_path(handle).read_text(encoding="utf-8").splitlines() if lesson_of(x)]
    except OSError:
        return []


# ---------------------------------------------------------------- writing memory.md: only in the agent's own turn

_turn = threading.local()            # .agent = the handle whose turn hook runs in this thread
_locks: Dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


@contextmanager
def own_turn(handle: str) -> Iterator[None]:
    """Inside this block the plugin may write the memory file of `handle`, and of no other agent."""
    before = getattr(_turn, "agent", None)
    _turn.agent = handle
    try:
        yield
    finally:
        _turn.agent = before


def _file_lock(path: Path) -> threading.Lock:
    """One lock per file path in this process, for the plugin's own read, change and replace."""
    with _locks_guard:
        return _locks.setdefault(str(path), threading.Lock())


def _write_whole(c, handle: str, path: Path, data: bytes, by: str, why: str) -> None:
    """Write the file in one step: a temp file with a random name next to it, then a replace. Just before, the
    other plugins are told (hook file_written: path, by, why, sha256 of the new bytes), so a plugin that watches
    the file knows who wrote. Refuses outside the agent's own turn hook: a route never writes a file."""
    if getattr(_turn, "agent", None) != handle:
        raise RuntimeError("sources: a memory file is written only in its agent's own turn")
    inside = c.in_transaction
    try:
        call("file_written", c, str(path), by, why, hashlib.sha256(data).hexdigest())
    except Exception:  # noqa: BLE001  (nobody has to answer; the write goes on)
        pass
    if inside and not c.in_transaction:
        # The host notes a listener that failed, and the first such note creates its table with a script, which
        # ends the caller's open transaction. The rows written so far are kept; go on in a new one.
        c.execute("BEGIN IMMEDIATE")
    fd, tmp = tempfile.mkstemp(prefix=".memory.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, stat.S_IMODE(os.stat(str(path)).st_mode))     # the temp file is made private; keep the mode
        except OSError:
            pass
        os.replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def take_out(c, handle: str, key: str, by: str, why: str) -> List[str]:
    """Take the lines with this lesson out of the agent's memory.md. The other lines keep their bytes. Returns the
    lines that were taken out."""
    path = memory_path(handle)
    with _file_lock(path):
        try:
            raw = path.read_bytes()
        except OSError:
            return []
        keep, out = [], []
        for b in raw.splitlines(True):
            text = b.decode("utf-8", "replace").rstrip("\r\n")
            if lesson_of(text) and norm(lesson_of(text)) == key:
                out.append(text)
            else:
                keep.append(b)
        if out:
            _write_whole(c, handle, path, b"".join(keep), by, why)
        return out


def put_back(c, handle: str, line: str, by: str, why: str) -> bool:
    """Append a line to the agent's memory.md, unless its lesson is in the file."""
    key = norm(lesson_of(line))
    path = memory_path(handle)
    with _file_lock(path):
        if not key or key in {norm(lesson_of(x)) for x in memory_lines(handle)}:
            return False
        try:
            raw = path.read_bytes()
        except OSError:
            raw = b""
        if raw and not raw.endswith(b"\n"):
            raw += b"\n"
        _write_whole(c, handle, path, raw + line.encode("utf-8") + b"\n", by, why)
        return True


# ---------------------------------------------------------------- when the plugin was first on, and how old an agent is

_ready_dbs: Set[str] = set()


def ready(c) -> None:
    """The plugin's tables, and the time of its first run in this office (written once, never changed)."""
    ensure(c, SCHEMA)
    db = c.execute("PRAGMA database_list").fetchone()
    name = str(db[2] if db else "")
    if name in _ready_dbs:
        return
    have = [r[1] for r in c.execute("PRAGMA table_info(sources_rules)")]
    for col, kind in (("out_at", "REAL"), ("put_why", "TEXT NOT NULL DEFAULT ''")):     # a table from an older version
        if col not in have:
            c.execute(f"ALTER TABLE sources_rules ADD COLUMN {col} {kind}")
    c.execute("INSERT OR IGNORE INTO sources_meta(k,v) VALUES('first_on',?)", (repr(time.time()),))
    _recheck(c)
    _ready_dbs.add(name)


def _recheck(c) -> None:
    """Once per office and per version of the hold rule: a rule that is held as 'words of another agent' and that the
    human has not touched is judged again by the rule of this version. One that is no copy becomes 'made by an
    agent' and is no longer held; its line goes back at the agent's next turn (or stays, when someone put it back).
    A rule whose first message is gone, deleted or edited since stays held: it cannot be judged."""
    row = c.execute("SELECT v FROM sources_meta WHERE k='rule_v'").fetchone()
    if row and row[0] == RULE_V:
        return
    for r in c.execute("SELECT id, agent, key, lesson, trigger_msg, made_at FROM sources_rules WHERE state=? AND "
                       "held=1 AND kind='memory' AND deleted_at IS NULL AND confirmed_at IS NULL",
                       (FROM_AGENT,)).fetchall():
        m = _message(c, r["trigger_msg"]) if r["trigger_msg"] else None
        # Only a message that still stands as it was when the lesson was stored can be judged. Gone, deleted or
        # edited since (an agent can do both to its own message): the rule stays held.
        if not m or m["deleted"] or (m.get("edited") or 0) >= (r["made_at"] or 0) \
                or m.get("author_kind") != "agent" or m.get("author") == r["agent"]:
            continue
        if not repeats(r["lesson"], m["text"]) and not _others_key(c, r["agent"], r["key"]):
            c.execute("UPDATE sources_rules SET state=?, held=0, put_why='rule_not_a_copy' WHERE id=?", (BY_AGENT, r["id"]))
    c.execute("INSERT INTO sources_meta(k,v) VALUES('rule_v',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (RULE_V,))


def first_on(c) -> float:
    ready(c)
    return float(c.execute("SELECT v FROM sources_meta WHERE k='first_on'").fetchone()[0])


def agent_made(c, handle: str) -> Optional[float]:
    """When the agent was made: the `created` time the store keeps for it. A host with no such field: the time of
    the agent's oldest message or job. None when nothing says it; then the agent counts as new."""
    a = store.get_agent(c, handle)
    made = dict(a).get("created") if a else None
    if made:
        return float(made)
    times = []
    for sql in ("SELECT MIN(created) FROM messages WHERE author=?", "SELECT MIN(created) FROM jobs WHERE agent=?"):
        try:
            t = c.execute(sql, (handle,)).fetchone()[0]
        except sqlite3.Error:
            continue
        if t:
            times.append(float(t))
    return min(times) if times else None


def older_than_plugin(c, handle: str) -> bool:
    """True when the agent was there before this plugin's first run. Only such an agent has old lines."""
    made = agent_made(c, handle)
    if made is None:
        return False
    return made <= first_on(c)


# ---------------------------------------------------------------- the source of one lesson

def _message(c, mid: Any) -> Optional[Dict[str, Any]]:
    """The message as it is in the database now; None when there is none."""
    try:
        return store.get(c, int(mid))
    except (store.NotFound, TypeError, ValueError):
        return None


def from_human(m: Optional[Dict[str, Any]]) -> bool:
    """True when a message is known to be the human's: written by a human, not deleted, and its words came in
    through the app window or a linked chat. A message that another program posted or edited last is not."""
    if not m or m["deleted"]:
        return False
    if m.get("author_kind") not in HUMAN_KINDS:
        return False
    if (m.get("meta") or {}).get("via") not in trusted_via():
        return False
    return True


def _author(m: Dict[str, Any]) -> str:
    return str(m.get("author_name") or m.get("author") or "")


def _others_key(c, agent: str, key: str) -> List[str]:
    """The other agents that keep the same lesson with no human source."""
    marks = ",".join("?" * len(UNCONFIRMED))
    return [r[0] for r in c.execute(
        f"SELECT DISTINCT agent FROM sources_rules WHERE key=? AND agent<>? AND agent<>'' AND kind='memory' "
        f"AND state IN ({marks})", (key, agent, *UNCONFIRMED))]


def classify(c, agent: str, lesson: str, trigger: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The source of a lesson that `agent` stored in the turn that `trigger` started. Only that one message can be
    a source. It is read again here, so an edit or a delete made during the turn counts."""
    now = _message(c, trigger["id"]) if trigger else None
    out: Dict[str, Any] = {"state": BY_AGENT, "source_msg": None, "source_text": "", "source_via": "", "held": 0,
                           "source_author": "", "trigger_msg": trigger["id"] if trigger else None,
                           "trigger_kind": str((now or trigger or {}).get("author_kind") or ""),
                           "trigger_author": str((now or trigger or {}).get("author") or "")}
    human = from_human(now)
    if now and not now["deleted"] and now.get("author_kind") in HUMAN_KINDS:
        # the link and a copy stay also when the message did not come from the window: the list says so
        out.update(source_msg=now["id"], source_text=now["text"], source_via=(now.get("meta") or {}).get("via") or "",
                   source_author=_author(now))
    if human and is_quote(lesson, now["text"]):
        if now.get("author_kind") == OWNER_KIND:
            out["state"] = HUMAN
        else:                            # another person's words (a host with more people): the list says whose,
            out.update(state=AFTER_HUMAN, held=1)        # and the rule waits for the office owner's confirm
        return out
    other = bool(now) and now.get("author_kind") == "agent" and now.get("author") != agent
    if _others_key(c, agent, norm(lesson)) or (other and not now["deleted"] and repeats(lesson, now["text"])):
        out.update(state=FROM_AGENT, held=1)
    elif human:
        out["state"] = AFTER_HUMAN
    return out


# ---------------------------------------------------------------- the file and the rows

def _row(c, agent: str, key: str):
    return c.execute("SELECT * FROM sources_rules WHERE agent=? AND key=? AND kind='memory' ORDER BY id LIMIT 1",
                     (agent, key)).fetchone()


def _insert(c, agent: str, line: str, now: float, src: Dict[str, Any], job: Optional[int] = None,
            kind: str = "memory", lesson: Optional[str] = None) -> int:
    lesson = lesson_of(line) if lesson is None else lesson
    return c.execute(
        "INSERT INTO sources_rules(agent,kind,line,lesson,key,state,source_msg,source_text,source_via,source_author,"
        "job,trigger_msg,trigger_kind,trigger_author,made_at,held) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (agent, kind, line, lesson, norm(lesson), src["state"], src.get("source_msg"), src.get("source_text", ""),
         src.get("source_via", ""), src.get("source_author", ""), job, src.get("trigger_msg"),
         src.get("trigger_kind", ""),
         src.get("trigger_author", ""), now, int(src.get("held", 0)))).lastrowid


def _note_seen(c, rule_id: int, places: Iterable[str]) -> None:
    r = c.execute("SELECT seen_in FROM sources_rules WHERE id=?", (rule_id,)).fetchone()
    have = json.loads(r[0]) if r else []
    new = [p for p in places if p not in have]
    if r and new:
        c.execute("UPDATE sources_rules SET seen_in=? WHERE id=?", (json.dumps(have + new), rule_id))


def _blocked(r) -> bool:
    """True when the line of this rule must not be in memory.md: the rule is held, or the human deleted it."""
    return r["deleted_at"] is not None or bool(r["held"])


def _settle(c, rule_id: int, now: float) -> None:
    """Make the file match one rule. Only in the agent's own turn (see _write_whole).
    Held or deleted: the line goes out; the human's delete is carried out as by "human", a hold as by "system".
    Neither, and this plugin took the line out before: the line goes back to the end of the file, as by "human"
    (only a confirm or an undelete of the human ends a hold or a delete)."""
    r = c.execute("SELECT * FROM sources_rules WHERE id=?", (rule_id,)).fetchone()
    if r is None or r["kind"] != "memory":
        return
    if _blocked(r):
        by, why = ("human", "rule_deleted") if r["deleted_at"] is not None else ("system", "rule_held")
        out = take_out(c, r["agent"], r["key"], by, why)
        if out:
            c.execute("UPDATE sources_rules SET line=?, out_at=?, gone_at=NULL, gone_why='' WHERE id=?",
                      (out[0], now, r["id"]))
    elif r["out_at"] is not None:
        why = r["put_why"] or "rule_restored"       # the hold rule changing is the system's act, not the human's
        put_back(c, r["agent"], r["line"], "system" if why == "rule_not_a_copy" else "human", why)
        c.execute("UPDATE sources_rules SET out_at=NULL, put_why='' WHERE id=?", (r["id"],))


def reconcile(c, agent: str, now: Optional[float] = None, skip: str = "", write: bool = False) -> None:
    """Match the lines of the agent's memory.md to the rows. Two modes.

    Read-only (write=False; the routes): rows only, the file is read and never written.
    A line with no row gets one: NO_SOURCE_OLD at the first sight of an agent that is older than the plugin; else
    ADDED_OUTSIDE, and held when the agent was made after the plugin's first run or the words are another agent's.
    A row whose line left the file, and not by this plugin, gets gone_at. Nothing is counted here: the list is read
    again and again, and what it finds twice must not count twice.

    Write (write=True; the three turn hooks, for their own agent): the same, and the file is made to match the
    rows. The line of a held or deleted rule goes out; if this plugin took it out before, or it was gone, and it is
    in the file again, a deleted rule came back (counted once, here, and the line goes out again). The line of a
    rule that was confirmed or undeleted goes back in.
    skip: one line that the caller stores itself (the lesson of this turn)."""
    ready(c)
    now = now or time.time()
    with store.tx(c):
        first = c.execute("SELECT 1 FROM sources_agents WHERE agent=?", (agent,)).fetchone() is None
        if first:
            c.execute("INSERT INTO sources_agents(agent,first_seen) VALUES(?,?)", (agent, now))
        old_agent = older_than_plugin(c, agent)
        settle: List[int] = []
        keys: Dict[str, str] = {}
        for line in memory_lines(agent):
            keys.setdefault(norm(lesson_of(line)), line)
        skip_key = norm(lesson_of(skip)) if skip else ""
        rows = {r["key"]: r for r in c.execute("SELECT * FROM sources_rules WHERE agent=? AND kind='memory' "
                                               "ORDER BY id DESC", (agent,))}
        for key, line in keys.items():
            r = rows.get(key)
            if r is None:
                if key == skip_key:
                    continue
                if first and old_agent:
                    _insert(c, agent, line, now, {"state": OLD})
                    continue
                others = _others_key(c, agent, key)
                # Held: the words of another agent's own rule written into this file; and a line in the file of an
                # agent made after the plugin's first run (a memory file written for a new agent passes a rule on).
                held = 1 if others or not old_agent else 0
                rid = _insert(c, agent, line, now, {"state": OUTSIDE, "held": held})
                if others:
                    _note_passed(c, agent, key)
                if held:
                    settle.append(rid)
            elif key == skip_key:
                continue
            elif _blocked(r):
                if not write:
                    continue                      # the list shows it as waiting; the agent's next turn takes it out
                # In the file again after it was out: a deleted rule came back. Else this is the first take-out.
                again = r["out_at"] is not None or r["gone_at"] is not None
                back = 1 if again and r["deleted_at"] is not None else 0
                c.execute("UPDATE sources_rules SET gone_at=NULL, gone_why='', line=?, came_back=came_back+?, "
                          "came_back_deleted_at=CASE WHEN ? THEN deleted_at ELSE came_back_deleted_at END "
                          "WHERE id=?", (line, back, back, r["id"]))
                settle.append(r["id"])
            elif r["gone_at"] is not None or r["out_at"] is not None:
                c.execute("UPDATE sources_rules SET gone_at=NULL, gone_why='', out_at=NULL, put_why='', line=? "
                          "WHERE id=?", (line, r["id"]))
        for key, r in rows.items():
            if key in keys or key == skip_key:
                continue
            if r["out_at"] is not None:
                if not _blocked(r):
                    settle.append(r["id"])        # confirmed or undeleted: the line goes back in
            elif r["gone_at"] is None:
                c.execute("UPDATE sources_rules SET gone_at=?, gone_why='removed' WHERE id=?", (now, r["id"]))
        if write:
            for rid in settle:
                _settle(c, rid, now)


def _note_passed(c, agent: str, key: str) -> None:
    """Write on the other agents' rows that their rule was found in this agent's memory."""
    marks = ",".join("?" * len(UNCONFIRMED))
    for r in c.execute(f"SELECT id FROM sources_rules WHERE key=? AND agent<>? AND agent<>'' AND kind='memory' "
                       f"AND state IN ({marks})", (key, agent, *UNCONFIRMED)).fetchall():
        _note_seen(c, r[0], [f"memory:{agent}"])


# ---------------------------------------------------------------- hooks

def remembered(c, ctx: Dict[str, Any]) -> None:
    """The core stored one lesson. Bind its source from the message that started this turn. The line of a held
    rule, and of a rule the human deleted, is taken out of the file again right here: the core has just written
    the file in this same thread, in this agent's own turn."""
    with own_turn(ctx["agent"]):
        _remembered(c, ctx)


def _remembered(c, ctx: Dict[str, Any]) -> None:
    ready(c)
    agent, line, now = ctx["agent"], ctx["line"], time.time()
    lesson = lesson_of(line)
    key = norm(lesson)
    job = (ctx.get("job") or {}).get("id")
    reconcile(c, agent, now, skip=line, write=True)
    src = classify(c, agent, lesson, ctx.get("trigger"))
    with store.tx(c):
        r = _row(c, agent, key)
        if r is None:
            rid = _insert(c, agent, line, now, src, job)
        else:
            rid = r["id"]
            # the same lesson again: one row. A delete by the human stands, and the row says that it came back.
            back = 1 if r["deleted_at"] is not None else 0
            keep = src["state"] != HUMAN and (r["state"] == HUMAN or r["held"])
            if keep:
                src = {k: r[k] for k in ("state", "source_msg", "source_text", "source_via", "source_author", "held",
                                         "trigger_msg", "trigger_kind", "trigger_author")}
            c.execute(
                "UPDATE sources_rules SET line=?, lesson=?, state=?, source_msg=?, source_text=?, source_via=?, "
                "source_author=?, held=?, trigger_msg=?, trigger_kind=?, trigger_author=?, job=?, gone_at=NULL, "
                "gone_why='', came_back=came_back+?, came_back_deleted_at=CASE WHEN ? THEN deleted_at ELSE "
                "came_back_deleted_at END WHERE id=?",
                (line, lesson, src["state"], src["source_msg"], src["source_text"], src["source_via"],
                 src["source_author"], int(src["held"]), src["trigger_msg"], src["trigger_kind"],
                 src["trigger_author"], job, back, back, r["id"]))
        if src["state"] == FROM_AGENT:
            _note_passed(c, agent, key)
        _settle(c, rid, now)
        have = {norm(lesson_of(x)) for x in memory_lines(agent)}
        for old in ctx.get("dropped") or []:
            k = norm(lesson_of(old))
            if k and k not in have:
                c.execute("UPDATE sources_rules SET gone_at=COALESCE(gone_at,?), gone_why='trimmed' WHERE agent=? "
                          "AND key=? AND kind='memory'", (now, agent, k))


def turn_start(c, turn: Dict[str, Any]) -> None:
    """Before the prompt is built: make this agent's memory file match the rows (what the human deleted, undeleted
    or confirmed since its last turn, and what is held)."""
    with own_turn(turn["agent"]):
        reconcile(c, turn["agent"], write=True)


def turn_end(c, turn: Dict[str, Any]) -> None:
    with own_turn(turn["agent"]):
        reconcile(c, turn["agent"], write=True)
    look_for_passed(c, turn["agent"])


def _handle(agent: Any) -> str:
    return str(agent["handle"] if isinstance(agent, dict) else agent or "")


def memory_text(text: str, *, c, agent: Any) -> str:
    """The memory block of a prompt without the lines of held rules and of rules the human deleted. The other lines
    stay as they are. A pure filter: it reads rows and the text it is given, and writes nothing. It works at once
    after the human's delete, also while the line is still in the file."""
    ready(c)
    handle = _handle(agent)
    out = set()
    for key, deleted, held in c.execute(
            "SELECT key, deleted_at, held FROM sources_rules WHERE agent=? AND kind='memory'", (handle,)).fetchall():
        if held:
            out.add(key)
        if deleted is not None:
            out.add(key)
    if not out:
        return text
    return "\n".join(x for x in str(text).splitlines() if norm(lesson_of(x)) not in out)


def prompt_parts(c, agent: Any, job: Any, trigger: Any) -> List[str]:
    """The rules the human made by a click on their own message, for this agent or for all agents. The text is the
    copy taken at the click, so a later edit of the message does not change the rule."""
    ready(c)
    rows = c.execute("SELECT source_msg, lesson FROM sources_rules WHERE kind='made' AND deleted_at IS NULL "
                     "AND agent IN (?, '') ORDER BY id", (_handle(agent),)).fetchall()
    if not rows:
        return []
    head = ("RULES FROM THE HUMAN (each one is a message the office owner wrote and then marked as a rule by hand; "
            "#<id> is that message. Follow them.)")
    return [head + "\n" + "\n".join(f"- #{r['source_msg']}: {' '.join(r['lesson'].split())}" for r in rows)]


# ---------------------------------------------------------------- passed on to other agents

def _shared_context() -> str:
    """The shared context block that every agent's prompt starts from. The one place where this plugin reads a host
    module other than store; with a host that has none, the answer is empty."""
    try:
        from .. import context
        return str(context.render())
    except Exception:  # noqa: BLE001  (no such module, or its database cannot be read)
        return ""


def _rules_file() -> str:
    try:
        return (store.home() / "RULES.md").read_text(encoding="utf-8")
    except OSError:
        return ""


def _flat(text: Any) -> str:
    return " ".join(str(text).casefold().split())


def look_for_passed(c, agent: str) -> List[Tuple[int, str]]:
    """Look for each rule of `agent` that has no human source in the places that reach other agents' prompts: the
    other agents' charters, the office rules file and the shared context. A hit is written into seen_in."""
    ready(c)
    marks = ",".join("?" * (len(NOT_HUMAN) + 1))
    rules = [r for r in c.execute(
        f"SELECT id, key FROM sources_rules WHERE agent=? AND kind='memory' AND state IN ({marks})",
        (agent, *NOT_HUMAN, AFTER_HUMAN)).fetchall() if len(r["key"].split()) >= SEEN_WORDS]
    if not rules:
        return []
    places = [(f"charter:{a['handle']}", _flat(a["charter"])) for a in store.agents(c) if a["handle"] != agent]
    places += [("rules", _flat(_rules_file())), ("context", _flat(_shared_context()))]
    # a host that keeps its rules for every agent elsewhere names those places through another plugin:
    # sources_places(c) -> [{"name": "rules", "text": "..."}]
    for more in call("sources_places", c):
        places += [(str(p.get("name") or "rules")[:40], _flat(p.get("text") or ""))
                   for p in (more if isinstance(more, list) else []) if isinstance(p, dict)]
    hits: List[Tuple[int, str]] = []
    with store.tx(c):
        for r in rules:
            found = [name for name, text in places if r["key"] in text]
            if found:
                _note_seen(c, r["id"], found)
                hits += [(r["id"], name) for name in found]
    return hits


# ---------------------------------------------------------------- the list

def _file_keys(handle: str) -> Set[str]:
    """The lessons that are in the agent's memory.md now (normalized). A read; nothing is written."""
    return {norm(lesson_of(x)) for x in memory_lines(handle)}


def _pending(r, in_file: Set[str]) -> Optional[str]:
    """What the agent's next turn will do to the file for this rule: "out" = the line is still in the file and
    will be taken out; "in" = the line is out and will be put back; None = the file matches the rule."""
    if r["kind"] != "memory":
        return None
    if _blocked(r):
        return "out" if r["key"] in in_file else None
    return "in" if r["out_at"] is not None and r["key"] not in in_file else None


def _view(c, r, in_file: Optional[Set[str]] = None) -> Dict[str, Any]:
    if in_file is None:
        in_file = _file_keys(r["agent"]) if r["kind"] == "memory" else set()
    source = None
    changed = False
    if r["source_msg"] is not None:
        m = _message(c, r["source_msg"])
        gone = m is None or bool(m["deleted"])
        via_now = "" if gone else (m.get("meta") or {}).get("via") or ""
        changed = gone or m["text"] != r["source_text"] or via_now != r["source_via"]
        source = {"id": r["source_msg"], "copy": r["source_text"], "via": r["source_via"],
                  "author": r["source_author"],
                  "now": None if gone else m["text"], "via_now": via_now, "deleted": gone,
                  "edited": bool(m and m.get("edited")), "window": r["source_via"] in trusted_via(),
                  "root": None if m is None else m["root_id"] or m["id"]}
    came = r["came_back"] > 0
    return {"id": r["id"], "agent": r["agent"], "kind": r["kind"], "text": r["lesson"], "line": r["line"],
            "state": r["state"], "mark": "CAME_BACK" if came and r["deleted_at"] is not None else r["state"],
            "held": bool(r["held"]), "deleted_at": r["deleted_at"], "confirmed_at": r["confirmed_at"],
            "made_at": r["made_at"], "came_back": r["came_back"], "came_back_deleted_at": r["came_back_deleted_at"],
            "gone_at": r["gone_at"], "gone_why": r["gone_why"], "out_at": r["out_at"],
            "pending": _pending(r, in_file),
            "seen_in": json.loads(r["seen_in"]),
            "source": source, "source_changed": changed, "job": r["job"],
            "trigger": {"id": r["trigger_msg"], "kind": r["trigger_kind"], "author": r["trigger_author"]},
            "acts": [{"act": a["act"], "at": a["at"], "window": bool(a["window"])} for a in c.execute(
                "SELECT act, at, window FROM sources_acts WHERE rule=? ORDER BY id", (r["id"],))]}


def rules(c, args: Dict[str, Any]) -> Dict[str, Any]:
    """The list: every rule of one agent (args agent) or of all, newest first."""
    ready(c)
    team = store.agents(c)
    for a in team:
        reconcile(c, a["handle"])
    q, vals = "SELECT * FROM sources_rules", []
    agent = str(args.get("agent") or "").strip().lower()
    if agent:
        q += " WHERE agent IN (?, '')"
        vals.append(agent)
    files: Dict[str, Set[str]] = {}
    got = c.execute(q + " ORDER BY id DESC", vals).fetchall()
    for r in got:
        if r["kind"] == "memory" and r["agent"] not in files:
            files[r["agent"]] = _file_keys(r["agent"])
    return {"rules": [_view(c, r, files.get(r["agent"], set())) for r in got],
            "agents": [{"handle": a["handle"], "name": a["name"]} for a in team]}


def can_make(c, args: Dict[str, Any]) -> Dict[str, Any]:
    """Which of the messages `ids` the human can make a rule of, and which already are one."""
    ready(c)
    ids: Set[int] = {int(x) for x in str(args.get("ids") or "").split(",") if x.strip().isdigit()}
    msgs = [_message(c, i) for i in sorted(ids)[:200]]
    ok = [m["id"] for m in msgs if from_human(m) and m["author_kind"] == "human"]
    made = [r[0] for r in c.execute("SELECT DISTINCT source_msg FROM sources_rules WHERE kind='made' "
                                    "AND deleted_at IS NULL")]
    return {"ok": ok, "made": [i for i in ok if i in made]}


def _act(c, rule_id: Any, act: str, args: Dict[str, Any], sql: str, vals: Tuple = ()) -> Dict[str, Any]:
    """One action of the human on one rule; who did it and when is written next to it. Rows only: this runs in the
    server process and never writes a memory file. The agent's next turn makes the file match (see reconcile)."""
    ready(c)
    now = time.time()
    with store.tx(c):
        r = c.execute("SELECT id FROM sources_rules WHERE id=?", (int(rule_id),)).fetchone()
        if r is None:
            raise ValueError("no_rule")
        c.execute(f"UPDATE sources_rules SET {sql} WHERE id=?", (*[now if v is _NOW else v for v in vals], r[0]))
        c.execute("INSERT INTO sources_acts(rule,act,at,window) VALUES(?,?,?,?)",
                  (r[0], act, now, 1 if args.get("_window") else 0))
        return _view(c, c.execute("SELECT * FROM sources_rules WHERE id=?", (r[0],)).fetchone())


_NOW = object()


def confirm(c, args: Dict[str, Any]) -> Dict[str, Any]:
    """The human says: this rule is mine. It becomes HUMAN and is no longer held. A line that was taken out goes
    back into the file at the agent's next turn start."""
    return _act(c, args.get("id"), "confirm", args, "state=?, held=0, confirmed_at=?, put_why='rule_confirmed'",
                (HUMAN, _NOW))


def delete(c, args: Dict[str, Any]) -> Dict[str, Any]:
    """The human deletes a rule. The prompt filter hides its line at once; the line leaves memory.md at the agent's
    next turn start. The row keeps the line, so an undelete can put it back and the list can say if it comes back."""
    return _act(c, args.get("id"), "delete", args, "deleted_at=COALESCE(deleted_at,?)", (_NOW,))


def undelete(c, args: Dict[str, Any]) -> Dict[str, Any]:
    """The line goes back to the end of memory.md at the agent's next turn start, unless the rule is still held."""
    return _act(c, args.get("id"), "undelete", args, "deleted_at=NULL, put_why='rule_restored'")


def make(c, args: Dict[str, Any]) -> Dict[str, Any]:
    """The human's click on their own message: its text becomes a rule for one agent or for all ('')."""
    ready(c)
    m = _message(c, args.get("msg_id"))
    if not from_human(m) or m["author_kind"] != "human":
        raise ValueError("not_your_message")       # not the owner's message, or one that did not come from the window
    if not m["text"].strip():
        raise ValueError("no_text")
    agent = str(args.get("agent") or "").strip().lower()
    if agent and store.get_agent(c, agent) is None:
        raise ValueError("no_agent")
    now = time.time()
    with store.tx(c):
        r = c.execute("SELECT id FROM sources_rules WHERE kind='made' AND source_msg=? AND agent=? "
                      "AND deleted_at IS NULL", (m["id"], agent)).fetchone()
        rid = r[0] if r else _insert(
            c, agent, "", now, {"state": HUMAN, "source_msg": m["id"], "source_text": m["text"],
                                "source_via": m["meta"]["via"], "source_author": _author(m),
                                "trigger_msg": m["id"], "trigger_kind": "human",
                                "trigger_author": m["author"]}, kind="made", lesson=m["text"].strip())
        if not r:
            c.execute("UPDATE sources_rules SET confirmed_at=? WHERE id=?", (now, rid))
            c.execute("INSERT INTO sources_acts(rule,act,at,window) VALUES(?,?,?,?)",
                      (rid, "make", now, 1 if args.get("_window") else 0))
        return _view(c, c.execute("SELECT * FROM sources_rules WHERE id=?", (rid,)).fetchone())


ROUTES = [
    ("GET", "/api/x/sources/rules", rules),
    ("GET", "/api/x/sources/can_make", can_make),
    ("POST", "/api/x/sources/rules/{id}/confirm", confirm, "human"),
    ("POST", "/api/x/sources/rules/{id}/delete", delete, "human"),
    ("POST", "/api/x/sources/rules/{id}/undelete", undelete, "human"),
    ("POST", "/api/x/sources/make", make, "human"),
]
