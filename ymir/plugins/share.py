"""Share: who steers a thread or a channel. The part of its text that people wrote, the part that agents wrote,
and when a person last wrote there.

The token rule, one for every author: tokens = characters / 3.5. The characters are those of the text a message
shows now (the `text` column): no thinking, no tool output, no attachments. The characters of a bucket are summed
first and divided once. An edited message counts with its current text. A deleted message does not count.

Buckets, by who the author is and how the message came in, never by what the text says:
    human       author_kind human (or person, where a host has other people), meta.via "app" or "bridge", or no
                via and made before the host began to mark messages (see Older messages)
    unverified  the same author kinds with any other via ("api", "cli"), or with no via after that time: another
                program on this machine posted it, or a path that does not say how the message came in.
                That may be the person's own script or an agent's shell. It is NOT counted as human.
    agent       author_kind agent. A quote of a person inside an agent's message is agent text.
    other       every other author kind (hook, system, and a kind this plugin does not know)

Percent human = human / (human + unverified + agent + other), a whole number. 0 and 100 are exact: a mixed thread
shows 1 to 99. Last human = the newest `created` time of a message in the human bucket (not unverified).

Linked sources: text of a thread that lives in another store (a swarm room). Another plugin answers two hooks:
    def share_source_names(c, node) -> ["room-a", ...]     # the sources it has for this thread; cheap, no reading
    def share_sources(c, node) -> {"name": str, "ok": True, "rows": [{"kind", "chars", "ts"}, ...]}
                                  # or {"name": str, "ok": False} when its store cannot be read; or a list of these
`node` = {"thread": the top message id of the thread, "root": its depth-0 message id}. A row's kind is human,
agent, other or unverified (any other word counts as other), chars is a whole number, ts is a time in seconds.
The rows are added to the thread's buckets; a human row also moves the last-human time.
A source is NOT counted when it answers ok: False, when its answer is not in this form, when a hook raises, or when
a name was declared and no answer came. Then the state is PART_NOT_COUNTED and `percent` is None.
The hooks are called here plugin by plugin (not through plugins.call), so that one that raises is seen.

States: OK (percent is a number), PART_NOT_COUNTED, NO_MESSAGES (nothing to count; percent is None).

What is a thread: in #general, a depth-0 message with everything under it. In a channel, a depth-1 message with its
replies. A depth-0 number holds the sources of its own node and of every depth-1 thread under it. A channel's
number = its first post + its threads. #general = every depth-0 thread that is not an active channel.

Older messages: the host writes the time from which it marks every human message, once (meta row `via_since`). A
human message with no via that was made BEFORE that time counts as human, and that is shown: `older` is true when a
thread or channel holds such text, `unmarked_chars` is how much, and `percent_marked` is the percent with that text
left out of the human side (the total stays the same). A human message with no via made AFTER that time is
unverified: some path posted it as the human without saying how it came in. Where the host has no such row, no
message is older.

Limits, stated: a program that writes the database file itself, with a via of its choice or with none, is not told
from the person here. This plugin has no tables.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .. import store
from . import load, short

log = logging.getLogger("ymir")

STATIC = Path(__file__).parent / "share_ui"
UI = ["share.css", "share.js"]

CHARS_PER_TOKEN = 3.5
BUCKETS = ("human", "unverified", "agent", "other")
# The ways in that are known to be the person: the host says which (store.VIA_HUMAN); a host that does not say
# has these two.
HUMAN_VIA = tuple(v for v in getattr(store, "VIA_HUMAN", ("app", "bridge")) if str(v).isidentifier())
OK, PART, EMPTY = "OK", "PART_NOT_COUNTED", "NO_MESSAGES"
MAX_IDS = 500

_VIA = "json_extract(meta, '$.via')"
_HUMAN_VIA_SQL = ", ".join(f"'{v}'" for v in HUMAN_VIA)
PEOPLE = ("human", "person")            # author kinds of people; a host may have only the first
_PEOPLE_SQL = ", ".join(f"'{k}'" for k in PEOPLE)
# The time from which the host marks every human message (the meta row `via_since`, written once by the host). A
# message with no via is "older" only when it was made before that time. With no such row nothing is older.
_SINCE = "COALESCE((SELECT CAST(v AS REAL) FROM meta WHERE k = 'via_since'), 0)"
_OLDER = f"({_VIA} IS NULL AND created < {_SINCE})"
BUCKET_SQL = (f"CASE WHEN author_kind IN ({_PEOPLE_SQL}) AND ({_OLDER} OR {_VIA} IN ({_HUMAN_VIA_SQL})) "
              "THEN 'human' "
              f"WHEN author_kind IN ({_PEOPLE_SQL}) THEN 'unverified' "
              "WHEN author_kind = 'agent' THEN 'agent' "
              "ELSE 'other' END")
SUMS_SQL = (f"{BUCKET_SQL} AS bucket, SUM(length(text)) AS chars, COUNT(*) AS n, MAX(created) AS last, "
            f"SUM(CASE WHEN {_OLDER} THEN length(text) ELSE 0 END) AS unmarked")
LIVE_SQL = "deleted = 0"


class Tally:
    """The sums of one thread or one board."""

    def __init__(self) -> None:
        self.chars: Dict[str, int] = dict.fromkeys(BUCKETS, 0)
        self.msgs: Dict[str, int] = dict.fromkeys(BUCKETS, 0)
        self.unmarked = 0                   # characters of the human bucket that have no via
        self.last_human: Optional[float] = None
        self.counted: List[str] = []
        self.not_counted: List[str] = []

    def add(self, bucket: str, chars: int, n: int = 1, last: Optional[float] = None, unmarked: int = 0) -> None:
        self.chars[bucket] += chars
        self.msgs[bucket] += n
        if bucket == "human":
            self.unmarked += unmarked
            if last is not None and (self.last_human is None or last > self.last_human):
                self.last_human = last

    def merge(self, other: "Tally") -> None:
        for b in BUCKETS:
            self.add(b, other.chars[b], other.msgs[b], other.last_human)
        self.unmarked += other.unmarked
        self.counted += [n for n in other.counted if n not in self.counted]
        self.not_counted += [n for n in other.not_counted if n not in self.not_counted]

    def link(self, c: Any, node: Dict[str, int]) -> None:
        """Add the linked sources of one thread."""
        counted, missing = sources(c, node)
        for name, rows in counted:
            for kind, chars, ts in rows:
                self.add(kind, chars, 1, ts)
            if name not in self.counted:
                self.counted.append(name)
        self.not_counted += [n for n in missing if n not in self.not_counted]

    def view(self) -> Dict[str, Any]:
        total = sum(self.chars.values())
        msgs = sum(self.msgs.values())
        state = PART if self.not_counted else OK if msgs else EMPTY
        pct = percent(self.chars["human"], total) if msgs else None
        return {
            "state": state,
            "percent": pct if state == OK else None,
            "percent_counted": pct,          # of what was counted; the same as percent when the state is OK
            "chars": dict(self.chars),
            "tokens": {b: tokens(n) for b, n in self.chars.items()},
            "messages": dict(self.msgs),
            "total_chars": total,
            "total_tokens": tokens(total),
            "unmarked_chars": self.unmarked,
            "older": self.unmarked > 0,     # some human text has no via: it is counted as human, and it is shown
            "percent_marked": percent(self.chars["human"] - self.unmarked, total) if msgs else None,
            "last_human": self.last_human,
            "sources": {"counted": list(self.counted), "not_counted": list(self.not_counted)},
        }


def tokens(chars: int) -> float:
    """The token estimate of a number of characters, one decimal."""
    return round(chars / CHARS_PER_TOKEN, 1)


def percent(human: int, total: int) -> int:
    """Whole percent of `total` that is `human`. 0 when there is no human text. 0 and 100 only when exact."""
    if total <= 0 or human <= 0:
        return 0
    if human >= total:
        return 100
    return min(99, max(1, int(human * 100 / total + 0.5)))


# ---------------------------------------------------------------- linked sources

def _has_sources() -> bool:
    return any(callable(getattr(m, "share_sources", None)) or callable(getattr(m, "share_source_names", None))
               for m in load())


def _rows(answer: Any) -> Optional[List[Tuple[str, int, Optional[float]]]]:
    """The rows of one answer as (bucket, chars, ts). None when the answer is not ok or not in the agreed form."""
    if not isinstance(answer, dict) or answer.get("ok") is not True or not isinstance(answer.get("rows"), list):
        return None
    out: List[Tuple[str, int, Optional[float]]] = []
    for r in answer["rows"]:
        if not isinstance(r, dict):
            return None
        chars, ts = r.get("chars"), r.get("ts")
        if type(chars) is not int or chars < 0 or isinstance(ts, bool) or not isinstance(ts, (int, float, type(None))):
            return None
        kind = r.get("kind")
        out.append((kind if kind in BUCKETS else "other", chars, ts))
    return out


def sources(c: Any, node: Dict[str, int]) -> Tuple[List[Tuple[str, list]], List[str]]:
    """Ask every plugin for the linked sources of one thread: (counted [(name, rows)], names not counted)."""
    counted: List[Tuple[str, list]] = []
    missing: List[str] = []
    for m in load():
        names_fn, rows_fn = getattr(m, "share_source_names", None), getattr(m, "share_sources", None)
        if not callable(names_fn) and not callable(rows_fn):
            continue
        declared: List[str] = []
        answers: Any = None
        try:
            if callable(names_fn):
                declared = [str(n) for n in names_fn(c, dict(node)) or []]
            if callable(rows_fn):
                answers = rows_fn(c, dict(node))
        except Exception:  # noqa: BLE001
            log.exception("plugin %s: a share source hook failed", m.__name__)
            missing += declared or [short(m)]
            continue
        if answers is None:
            answers = []
        elif not isinstance(answers, list):
            answers = [answers]
        seen = set()
        for a in answers:
            name = str(a.get("name") or short(m)) if isinstance(a, dict) else short(m)
            seen.add(name)
            rows = _rows(a)
            if rows is None:
                missing.append(name)
            else:
                counted.append((name, rows))
        missing += [n for n in declared if n not in seen]
    return counted, missing


# ---------------------------------------------------------------- sums

def _ids(raw: Any) -> List[int]:
    out = []
    for part in str(raw or "").split(","):
        if part.strip().isdigit():
            out.append(int(part))
    return out[:MAX_IDS]


def _marks(ids: Iterable[int]) -> str:
    return ",".join("?" for _ in ids)


def _grouped(c: Any, key: str, where: str, args: Iterable[Any]) -> Dict[int, Tally]:
    """One pass over the messages that match: a Tally per value of `key`."""
    out: Dict[int, Tally] = {}
    q = f"SELECT {key} AS k, {SUMS_SQL} FROM messages WHERE {LIVE_SQL} AND {where} GROUP BY k, bucket"
    for r in c.execute(q, tuple(args)):
        out.setdefault(r["k"], Tally()).add(r["bucket"], r["chars"] or 0, r["n"], r["last"], r["unmarked"] or 0)
    return out


def _link_roots(c: Any, tallies: Dict[int, Tally], roots: List[int]) -> None:
    """Add the linked sources of each depth-0 thread in `roots`: its own node and every depth-1 thread under it."""
    if not roots or not _has_sources():
        return
    for root in roots:
        tallies.setdefault(root, Tally()).link(c, {"thread": root, "root": root})
    for lo in range(0, len(roots), MAX_IDS):
        part = roots[lo:lo + MAX_IDS]
        for r in c.execute(f"SELECT id, root_id FROM messages WHERE depth = 1 AND root_id IN ({_marks(part)})", part):
            tallies[r["root_id"]].link(c, {"thread": r["id"], "root": r["root_id"]})


def _channel_ids(c: Any) -> List[int]:
    return [r[0] for r in c.execute("SELECT msg_id FROM channels WHERE status = 'active'")]


def root_shares(c: Any, ids: Optional[List[int]] = None) -> Dict[int, Tally]:
    """The share of each depth-0 thread (all of them, or those in `ids`), with linked sources."""
    if ids is None:
        out = _grouped(c, "root_id", "1", ())
        roots = [r[0] for r in c.execute("SELECT id FROM messages WHERE depth = 0")] if _has_sources() else []
    else:
        out = _grouped(c, "root_id", f"root_id IN ({_marks(ids)})", ids) if ids else {}
        roots = [r[0] for r in c.execute(f"SELECT id FROM messages WHERE depth = 0 AND id IN ({_marks(ids)})", ids)] \
            if ids and _has_sources() else []
    _link_roots(c, out, roots)
    return out


def sub_shares(c: Any, root: int, ids: Optional[List[int]] = None) -> Tuple[Dict[int, Tally], Tally]:
    """The share of each depth-1 thread under the depth-0 message `root`, and of the first post alone."""
    where, args = "root_id = ?", [root]
    if ids is not None:
        marks = _marks(ids)
        where += f" AND (id IN ({marks}) OR parent_id IN ({marks}))"
        args += [*ids, *ids]
    both = _grouped(c, "CASE depth WHEN 0 THEN 0 WHEN 1 THEN id ELSE parent_id END", where, args)
    head = both.pop(0, Tally())
    if _has_sources():
        q, a = "SELECT id FROM messages WHERE depth = 1 AND root_id = ?", [root]
        if ids is None:
            head.link(c, {"thread": root, "root": root})
        else:
            q, a = q + f" AND id IN ({_marks(ids)})", a + ids
        for r in c.execute(q, a):
            both.setdefault(r[0], Tally()).link(c, {"thread": r[0], "root": root})
    return both, head


def _sum(parts: Iterable[Tally]) -> Tally:
    out = Tally()
    for p in parts:
        out.merge(p)
    return out


# ---------------------------------------------------------------- routes

def shares_of(c: Any, ids: List[int]) -> Dict[int, Tally]:
    """The share of each message in `ids` as a thread (the message and everything under it). One pass for the
    depth-0 ones, one pass per depth-0 message that holds the others."""
    roots: List[int] = []
    under: Dict[int, List[int]] = {}
    leaves: List[int] = []
    for r in c.execute(f"SELECT id, depth, root_id FROM messages WHERE id IN ({_marks(ids)})", ids) if ids else ():
        if r["depth"] == 0:
            roots.append(r["id"])
        elif r["depth"] == 1:
            under.setdefault(r["root_id"], []).append(r["id"])
        else:
            leaves.append(r["id"])
    out = root_shares(c, roots)
    for root, kids in under.items():
        out.update(sub_shares(c, root, kids)[0])
    if leaves:
        out.update(_grouped(c, "id", f"id IN ({_marks(leaves)})", leaves))
    return out


def _views(shares: Dict[int, Tally]) -> List[Dict[str, Any]]:
    """The answers for a list, by id. A thread with nothing in it (every message deleted, no source) is left out."""
    return [dict(id=k, **v.view()) for k, v in sorted(shares.items())
            if sum(v.msgs.values()) or v.counted or v.not_counted]


def r_threads(c: Any, args: Dict[str, Any]) -> Dict[str, Any]:
    """GET threads?parent=general|m:<depth-0 id>[&ids=1,2]: the threads listed under that board. `total` (and
    `head`, the first post of a channel) come only when no ids are given.
    GET threads?ids=1,2 with no parent: each id as a thread, whatever its depth (what the page asks for its rows)."""
    ids = _ids(args["ids"]) if "ids" in args else None
    if ids is not None and not args.get("parent"):
        return {"parent": None, "threads": _views(shares_of(c, ids))}
    parent = str(args.get("parent") or "general")
    if parent == "general":
        shares = root_shares(c, ids)
        out: Dict[str, Any] = {"parent": parent, "threads": _views(shares)}
        if ids is None:
            chans = set(_channel_ids(c))
            out["total"] = _sum(v for k, v in shares.items() if k not in chans).view()
        return out
    if not parent.startswith("m:") or not parent[2:].isdigit():
        raise ValueError("parent is general or m:<id>")
    root = store.get(c, int(parent[2:]))
    if root["depth"] != 0:
        raise ValueError("parent is a depth-0 message")
    shares, head = sub_shares(c, root["id"], ids)
    out = {"parent": parent, "threads": _views(shares)}
    if ids is None:
        out["head"] = head.view()
        out["total"] = _sum([head, *shares.values()]).view()
    return out


def thread_share(c: Any, mid: int) -> Tally:
    """One thread: the message `mid` and everything under it, with linked sources."""
    store.get(c, mid)                       # NotFound when there is no such message
    return shares_of(c, [mid]).get(mid, Tally())


def r_thread(c: Any, args: Dict[str, Any]) -> Dict[str, Any]:
    """GET thread/{id}: one thread with its buckets, last human time, state and source names."""
    if not str(args.get("id", "")).isdigit():
        raise ValueError("id")
    mid = int(args["id"])
    return dict(id=mid, **thread_share(c, mid).view())


def r_channels(c: Any, args: Dict[str, Any]) -> Dict[str, Any]:
    """GET channels: every active channel and #general. A channel = its first post + its threads."""
    shares = root_shares(c)
    chans = store.channels(c)
    ids = {ch["msg_id"] for ch in chans}
    return {"general": _sum(v for k, v in shares.items() if k not in ids).view(),
            "channels": [dict(id=ch["msg_id"], name=ch["name"], **shares.get(ch["msg_id"], Tally()).view())
                         for ch in chans]}


ROUTES = [
    ("GET", "/api/x/share/threads", r_threads),
    ("GET", "/api/x/share/thread/{id}", r_thread),
    ("GET", "/api/x/share/channels", r_channels),
]
