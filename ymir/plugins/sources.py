"""Sources: where each rule or lesson that an agent keeps comes from.

A lesson is one dated line in an agent's memory.md. This plugin keeps one row per lesson with its source: the human
message it comes from, or the mark that an agent made it. The human reads one list and can confirm or delete each.

The source is bound on the worker's side, from the message that started the turn. The lesson's own words never
decide it: an id, a "source:" tail or "(the user said)" inside the lesson changes nothing.

States:
    HUMAN                the lesson is whole sentences of a human message that came from the app window (or a linked
                         chat) and started this turn; or the human confirmed the rule; or made it by a click
    AFTER_HUMAN_MESSAGE  such a message started the turn, but the words are the agent's own
    MADE_BY_AGENT        every other trigger: an agent, a hook, the system, a schedule, a deleted message, or a human
                         message that did not come from the window (another program posted or edited it)
    FROM_AGENT           the words of another agent, with no human source. Held: kept out of the prompt
    NO_SOURCE_OLD        the line was in memory.md before this plugin first saw the agent
    ADDED_OUTSIDE        the line appeared in memory.md later, with no lesson stored by the core

A held rule and a rule the human deleted are taken out of the memory block of the agent's prompt. The file itself
is not changed by this plugin.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from .. import store
from . import ensure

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

TRUSTED_VIA = ("app", "bridge")   # the two ways a message is known to be the human's (see store.VIA)
HUMAN_KINDS = ("human", "person")  # the office owner; another human (a host may have this kind). No other kind counts
QUOTE_WORDS = 3                   # a quote needs one sentence of at least this many words
RUN_WORDS = 6                     # this many words in a row from another agent's message = its words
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
  gone_at REAL,                             -- the line left memory.md
  gone_why TEXT NOT NULL DEFAULT ''         -- trimmed (the core, for size) | removed
);
CREATE INDEX IF NOT EXISTS sources_rules_agent ON sources_rules(agent, key);
CREATE TABLE IF NOT EXISTS sources_agents(agent TEXT PRIMARY KEY, first_seen REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sources_acts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, rule INTEGER NOT NULL, act TEXT NOT NULL, at REAL NOT NULL,
  window INTEGER NOT NULL);
"""

# ---------------------------------------------------------------- text

_DATE = re.compile(r"^-\s+\d{4}-\d{2}-\d{2}:\s*")
_SENT = re.compile(r"(?<=[.!?])\s+|\n+")
_MENTION = re.compile(r"^(?:@[\w-]+[,:]?\s+)+")
_TAIL = " \t.!?;:,"


def norm(text: str) -> str:
    """Case-folded, one space between words, no punctuation at the end."""
    return " ".join(str(text).casefold().split()).rstrip(_TAIL)


def sentences(text: str, mentions: bool = False) -> List[str]:
    """The normalized sentences of a text. mentions: drop @names at the start of a sentence (how a message
    addresses an agent)."""
    out = []
    for s in _SENT.split(str(text)):
        s = s.strip()
        if mentions:
            s = _MENTION.sub("", s + " ").strip()
        s = norm(s)
        if s:
            out.append(s)
    return out


def is_quote(lesson: str, message: str) -> bool:
    """True when every sentence of the lesson is a whole sentence of the message, and one has 3 words or more."""
    mine = sentences(lesson)
    theirs = set(sentences(message)) | set(sentences(message, mentions=True))
    return bool(mine) and all(s in theirs for s in mine) and any(len(s.split()) >= QUOTE_WORDS for s in mine)


def _words(text: str) -> List[str]:
    return re.findall(r"\w+", str(text).casefold())


def repeats(lesson: str, message: str, n: int = RUN_WORDS) -> bool:
    """True when the lesson shares a run of n words with the message."""
    a, b = _words(lesson), _words(message)
    runs = {tuple(b[i:i + n]) for i in range(len(b) - n + 1)}
    return any(tuple(a[i:i + n]) in runs for i in range(len(a) - n + 1))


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
    if (m.get("meta") or {}).get("via") not in TRUSTED_VIA:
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
        out["state"] = HUMAN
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


def reconcile(c, agent: str, now: Optional[float] = None, skip: str = "") -> None:
    """Match the lines of the agent's memory.md to the rows. A line with no row is NO_SOURCE_OLD at the first sight
    of the agent and ADDED_OUTSIDE later. A row whose line is no longer in the file gets gone_at.
    skip: one line that the caller stores itself (the lesson of this turn)."""
    ensure(c, SCHEMA)
    now = now or time.time()
    with store.tx(c):
        first = c.execute("SELECT 1 FROM sources_agents WHERE agent=?", (agent,)).fetchone() is None
        if first:
            c.execute("INSERT INTO sources_agents(agent,first_seen) VALUES(?,?)", (agent, now))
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
                if first:
                    _insert(c, agent, line, now, {"state": OLD})
                    continue
                others = _others_key(c, agent, key)
                # the words of another agent's own rule, written into this agent's file: held like FROM_AGENT
                _insert(c, agent, line, now, {"state": OUTSIDE, "held": 1 if others else 0})
                if others:
                    _note_passed(c, agent, key)
            elif r["gone_at"] is not None:
                # the line is back in the file with no lesson stored by the core
                back = 1 if r["deleted_at"] is not None and key != skip_key else 0
                c.execute("UPDATE sources_rules SET gone_at=NULL, gone_why='', line=?, came_back=came_back+?, "
                          "came_back_deleted_at=CASE WHEN ? THEN deleted_at ELSE came_back_deleted_at END "
                          "WHERE id=?", (line, back, back, r["id"]))
        for key, r in rows.items():
            if key not in keys and r["gone_at"] is None:
                c.execute("UPDATE sources_rules SET gone_at=?, gone_why='removed' WHERE id=?", (now, r["id"]))


def _note_passed(c, agent: str, key: str) -> None:
    """Write on the other agents' rows that their rule was found in this agent's memory."""
    marks = ",".join("?" * len(UNCONFIRMED))
    for r in c.execute(f"SELECT id FROM sources_rules WHERE key=? AND agent<>? AND agent<>'' AND kind='memory' "
                       f"AND state IN ({marks})", (key, agent, *UNCONFIRMED)).fetchall():
        _note_seen(c, r[0], [f"memory:{agent}"])


# ---------------------------------------------------------------- hooks

def remembered(c, ctx: Dict[str, Any]) -> None:
    """The core stored one lesson. Bind its source from the message that started this turn."""
    ensure(c, SCHEMA)
    agent, line, now = ctx["agent"], ctx["line"], time.time()
    lesson = lesson_of(line)
    key = norm(lesson)
    job = (ctx.get("job") or {}).get("id")
    reconcile(c, agent, now, skip=line)
    src = classify(c, agent, lesson, ctx.get("trigger"))
    with store.tx(c):
        r = _row(c, agent, key)
        if r is None:
            _insert(c, agent, line, now, src, job)
        else:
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
        have = {norm(lesson_of(x)) for x in memory_lines(agent)}
        for old in ctx.get("dropped") or []:
            k = norm(lesson_of(old))
            if k and k not in have:
                c.execute("UPDATE sources_rules SET gone_at=COALESCE(gone_at,?), gone_why='trimmed' WHERE agent=? "
                          "AND key=? AND kind='memory'", (now, agent, k))


def turn_start(c, turn: Dict[str, Any]) -> None:
    reconcile(c, turn["agent"])


def turn_end(c, turn: Dict[str, Any]) -> None:
    reconcile(c, turn["agent"])
    look_for_passed(c, turn["agent"])


def _handle(agent: Any) -> str:
    return str(agent["handle"] if isinstance(agent, dict) else agent or "")


def memory_text(text: str, *, c, agent: Any) -> str:
    """The memory block of a prompt without the lines of held rules and of rules the human deleted. The other lines
    stay as they are."""
    ensure(c, SCHEMA)
    handle = _handle(agent)
    reconcile(c, handle)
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
    ensure(c, SCHEMA)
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
    ensure(c, SCHEMA)
    marks = ",".join("?" * (len(NOT_HUMAN) + 1))
    rules = [r for r in c.execute(
        f"SELECT id, key FROM sources_rules WHERE agent=? AND kind='memory' AND state IN ({marks})",
        (agent, *NOT_HUMAN, AFTER_HUMAN)).fetchall() if len(r["key"].split()) >= SEEN_WORDS]
    if not rules:
        return []
    places = [(f"charter:{a['handle']}", _flat(a["charter"])) for a in store.agents(c) if a["handle"] != agent]
    places += [("rules", _flat(_rules_file())), ("context", _flat(_shared_context()))]
    hits: List[Tuple[int, str]] = []
    with store.tx(c):
        for r in rules:
            found = [name for name, text in places if r["key"] in text]
            if found:
                _note_seen(c, r["id"], found)
                hits += [(r["id"], name) for name in found]
    return hits


# ---------------------------------------------------------------- the list

def _view(c, r) -> Dict[str, Any]:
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
                  "edited": bool(m and m.get("edited")), "window": r["source_via"] in TRUSTED_VIA,
                  "root": None if m is None else m["root_id"] or m["id"]}
    came = r["came_back"] > 0
    return {"id": r["id"], "agent": r["agent"], "kind": r["kind"], "text": r["lesson"], "line": r["line"],
            "state": r["state"], "mark": "CAME_BACK" if came and r["deleted_at"] is not None else r["state"],
            "held": bool(r["held"]), "deleted_at": r["deleted_at"], "confirmed_at": r["confirmed_at"],
            "made_at": r["made_at"], "came_back": r["came_back"], "came_back_deleted_at": r["came_back_deleted_at"],
            "gone_at": r["gone_at"], "gone_why": r["gone_why"], "seen_in": json.loads(r["seen_in"]),
            "source": source, "source_changed": changed, "job": r["job"],
            "trigger": {"id": r["trigger_msg"], "kind": r["trigger_kind"], "author": r["trigger_author"]},
            "acts": [{"act": a["act"], "at": a["at"], "window": bool(a["window"])} for a in c.execute(
                "SELECT act, at, window FROM sources_acts WHERE rule=? ORDER BY id", (r["id"],))]}


def rules(c, args: Dict[str, Any]) -> Dict[str, Any]:
    """The list: every rule of one agent (args agent) or of all, newest first."""
    ensure(c, SCHEMA)
    team = store.agents(c)
    for a in team:
        reconcile(c, a["handle"])
    q, vals = "SELECT * FROM sources_rules", []
    agent = str(args.get("agent") or "").strip().lower()
    if agent:
        q += " WHERE agent IN (?, '')"
        vals.append(agent)
    return {"rules": [_view(c, r) for r in c.execute(q + " ORDER BY id DESC", vals).fetchall()],
            "agents": [{"handle": a["handle"], "name": a["name"]} for a in team]}


def can_make(c, args: Dict[str, Any]) -> Dict[str, Any]:
    """Which of the messages `ids` the human can make a rule of, and which already are one."""
    ensure(c, SCHEMA)
    ids: Set[int] = {int(x) for x in str(args.get("ids") or "").split(",") if x.strip().isdigit()}
    msgs = [_message(c, i) for i in sorted(ids)[:200]]
    ok = [m["id"] for m in msgs if from_human(m) and m["author_kind"] == "human"]
    made = [r[0] for r in c.execute("SELECT DISTINCT source_msg FROM sources_rules WHERE kind='made' "
                                    "AND deleted_at IS NULL")]
    return {"ok": ok, "made": [i for i in ok if i in made]}


def _act(c, rule_id: Any, act: str, args: Dict[str, Any], sql: str, vals: Tuple = ()) -> Dict[str, Any]:
    """One action of the human on one rule; who did it and when is written next to it."""
    ensure(c, SCHEMA)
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
    """The human says: this rule is mine. It becomes HUMAN and is no longer held."""
    return _act(c, args.get("id"), "confirm", args, "state=?, held=0, confirmed_at=?", (HUMAN, _NOW))


def delete(c, args: Dict[str, Any]) -> Dict[str, Any]:
    """The human deletes a rule: it leaves the agent's prompt. The row stays, so the list can say if it comes back."""
    return _act(c, args.get("id"), "delete", args, "deleted_at=COALESCE(deleted_at,?)", (_NOW,))


def undelete(c, args: Dict[str, Any]) -> Dict[str, Any]:
    return _act(c, args.get("id"), "undelete", args, "deleted_at=NULL")


def make(c, args: Dict[str, Any]) -> Dict[str, Any]:
    """The human's click on their own message: its text becomes a rule for one agent or for all ('')."""
    ensure(c, SCHEMA)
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
