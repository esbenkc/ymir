"""Ledger: a change to a watched file is a row a person can read, with who and which turn, and the old version
can be put back.

How it sees a change: it does not listen to tool calls. An agent with a shell changes a file with sed, python or rm,
and none of that passes a hook. So the worker (outside the agent) compares every watched file at the start and at
the end of each turn, and every 20 s between turns, by content (sha256). The bytes of each version it has seen are
kept under YMIR_HOME/ledger/blobs/<sha256>, so an old version can be restored.

What it compares: each file at the start and the end of a turn. A change that is made and undone inside one turn
is not seen. A path that was never watched has no old copy.

Always watched: each agent's memory.md and charter, ABOUT_ME.md, RULES.md and the access profiles. The human adds
files, folders and patterns (POST /api/x/ledger/watch, app window only). A pattern is a path with * ? or **, for
folders that come and go: /work/rooms/*/results.json. Files that match later are watched from then on.

A seal: a watch entry can say "sealed_by": a name or pattern next to each watched file (gate.json, data/*). From
the look at which such a file exists, the watched file is sealed: every later change of it is a row marked
sealed. A seal does not open again when the sealing file is deleted. A change in the same look in which the seal
starts is not marked (the seal starts with the content of that look). The human can lift a seal in the app window
(a row); it stays lifted until the sealing file was gone at one look and is there again at a later one.

Who: a row names the turns that RAN between the last look and this one ("who"). That is when, not proof of who
wrote the file: a process that an earlier turn left running can write during another agent's turn. No turn ran =
"outside" (nobody is named). Two turns ran = both are named. Other plugins can say who else was at work then
(hook ledger_who(c, path, since, until) -> [{who, where}]; the answers are kept in the row as "active").
A memory line that the core dropped for size is marked as trimmed by the system, but only the plain case: one old
line pushed out by a lesson of normal size. A lesson that pushes out more than one line, or that has more than
300 words, is a loss, and the row says how many words the lesson had (an agent can else empty its own memory with
one long lesson).

Another plugin that writes a watched file for the human or the system says so just before: hook
file_written(c, path, by, why, sha256). And a host names files that are watched always and that nobody can take
off the list, with the hook ledger_always(c) -> [full paths]: the files that say who the human is (a list of paired
devices, a logins file). The change is filed under that origin only when the content the ledger
finds has that sha256; an edit by someone else in the same window is not.

Between turns the worker looks every 20 s. A file that is made and deleted between two looks is never seen.

A watched folder is walked without its folders named .git, node_modules, __pycache__ and .venv: a file in one of
them is not seen.

Limits, stated: a file over the size cap keeps its hash and line count only (the row says that no old copy was
kept). The ledger's own files sit under the same OS user as the agents: when a kept copy or a row is gone, the next
look writes a "damaged" row (each look also reads back up to 32 MB of kept copies and compares their hash). The
worker also keeps the last seen version of each file in its own memory: a state row that was changed in the
database between two looks of the same worker is a "damaged" row, and the change is still shown. An agent that
rewrites the database while no worker runs, or that rewrites it in every place at once, is not stopped.

An error is a code, not a sentence (the page has the words): not_full_path, not_found, own_files,
too_many_files, not_watched, bad_side, bad_seal, bad_pattern, not_sealed, changed_again, no_version, no_copy (never kept), copy_gone (kept and lost).

Tables: ledger_watch, ledger_state (the last seen version of each file), ledger_seals, ledger_turns, ledger_trims,
ledger_announced, ledger_blobs, ledger_rows (the stream, hash-chained), ledger_meta. This plugin reads no other plugin's tables.
"""
from __future__ import annotations

import difflib
import functools
import glob
import hashlib
import json
import os
import re
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .. import store
from . import call, ensure

SCHEMA = """
CREATE TABLE IF NOT EXISTS ledger_watch(
  path TEXT PRIMARY KEY,                -- a file, a folder, or a pattern with * ? **
  added REAL NOT NULL,
  sealed_by TEXT NOT NULL DEFAULT ''    -- a name or pattern next to each watched file; '' = no seal
);
CREATE TABLE IF NOT EXISTS ledger_seals(
  path TEXT PRIMARY KEY, since REAL NOT NULL, by TEXT NOT NULL,
  lifted REAL                           -- when the human lifted it; NULL = the seal holds
);
CREATE TABLE IF NOT EXISTS ledger_state(
  path TEXT PRIMARY KEY,
  sha TEXT NOT NULL,                    -- '' = the file is not there
  size INTEGER NOT NULL DEFAULT 0,
  lines INTEGER,                        -- NULL = not text
  kept INTEGER NOT NULL DEFAULT 0,      -- 1 = the bytes of this version are in the blob folder
  stat TEXT NOT NULL DEFAULT '',        -- size:mtime:ctime:inode at the last read (same = not read again)
  seen REAL NOT NULL,
  look INTEGER NOT NULL DEFAULT 0       -- the number of the look that wrote this row
);
CREATE TABLE IF NOT EXISTS ledger_turns(
  job INTEGER PRIMARY KEY, agent TEXT NOT NULL, kind TEXT NOT NULL DEFAULT '', trigger_msg INTEGER, msg INTEGER,
  started REAL NOT NULL, ended REAL, trace TEXT
);
CREATE TABLE IF NOT EXISTS ledger_trims(
  job INTEGER NOT NULL, path TEXT NOT NULL, line TEXT NOT NULL,
  words INTEGER NOT NULL DEFAULT 0      -- the words of the lesson whose storing dropped this line
);
CREATE TABLE IF NOT EXISTS ledger_announced(
  path TEXT NOT NULL, sha TEXT NOT NULL, by TEXT NOT NULL, why TEXT NOT NULL DEFAULT '', ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS ledger_blobs(sha TEXT PRIMARY KEY, size INTEGER NOT NULL, gone INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS ledger_rows(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  path TEXT NOT NULL,
  op TEXT NOT NULL,       -- new | changed | deleted | restored | sealed | unsealed | watch_added | watch_removed |
                          -- damaged | limit
  origin TEXT NOT NULL,   -- turn | outside | human | system
  since REAL,             -- the look before this one: the change happened between since and ts
  jobs TEXT NOT NULL DEFAULT '[]',      -- the turns that ran in the window of this change (job ids)
  old_sha TEXT NOT NULL DEFAULT '', new_sha TEXT NOT NULL DEFAULT '',
  old_size INTEGER, new_size INTEGER, old_lines INTEGER, new_lines INTEGER,
  added INTEGER, removed INTEGER,       -- lines; NULL = not counted (not text, or no old copy)
  old_kept INTEGER NOT NULL DEFAULT 0, new_kept INTEGER NOT NULL DEFAULT 0,
  note TEXT NOT NULL DEFAULT '{}',
  prev TEXT NOT NULL DEFAULT '', hash TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ledger_rows_path ON ledger_rows(path, id);
CREATE TABLE IF NOT EXISTS ledger_meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""

STATIC = Path(__file__).parent / "ledger_ui"
UI = ["ledger.css", "ledger.js"]

MB = 1024 * 1024
SKIP_DIRS = (".git", "node_modules", "__pycache__", ".venv")
TEXT_MAX = 8 * MB            # larger files are not line-counted against their old version
DIFF_LINES = 20000           # above this many lines the diff lists lost and new lines without their order
VIEW_LINES = 400             # lines of one diff sent to the page
VIRTUAL = "charter:"         # charter:<handle> is the charter text of an agent, kept in the database
STALE_TURN_S = 6 * 3600
HOLD_BYTES = 256 * MB        # bytes of changed files held in memory during one look; above it they are read again
CHAIN_TAIL = 500             # rows whose hashes each look checks (status with deep=1 checks all)
VERIFY_BYTES = 32 * MB       # kept copies read back and compared with their hash at each look, in rotation
TICK_S = 20                  # the worker's ticker: the longest time between two looks while it runs
TRIM_WORDS = 300             # a lesson with more words than this that pushes old lines out is a loss, not a trim
ANNOUNCE_S = 600             # a write another plugin announced is waited for this long

# What this process itself wrote at its last look, per office folder: {"look": n, "state": {path: row}}. A shell
# can edit the database; it cannot edit this.
_mem: Dict[str, Dict[str, Any]] = {}

_lock = threading.Lock()


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default


def file_cap() -> int:
    """Bytes. The old copy of a larger file is not kept: its rows carry the hash and the line count only."""
    return _env_int("YMIR_LEDGER_FILE_MB", 20) * MB


def store_cap() -> int:
    """Bytes of kept copies in total. When the folder is full, new versions are noted without a copy."""
    return _env_int("YMIR_LEDGER_STORE_MB", 2000) * MB


def max_files() -> int:
    """Files looked at under one watched folder."""
    return _env_int("YMIR_LEDGER_MAX_FILES", 5000)


def root() -> Path:
    return store.home() / "ledger"


def blob_path(sha: str) -> Path:
    return root() / "blobs" / sha[:2] / sha


def head_file() -> Path:
    return root() / "head.json"


def _meta(c, k: str, default: str = "") -> str:
    r = c.execute("SELECT v FROM ledger_meta WHERE k=?", (k,)).fetchone()
    return r[0] if r else default


def _set_meta(c, k: str, v: Any) -> None:
    c.execute("INSERT INTO ledger_meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))


# ---------------------------------------------------------------- what is watched

def norm(path: str) -> str:
    if str(path).startswith(VIRTUAL):
        return str(path)
    return os.path.abspath(os.path.expanduser(str(path)))


def always(c) -> List[str]:
    """Watched without asking: what steers the agents (rules, access, charters) and what they keep (memory)."""
    home = store.home()
    out = [str(home / "ABOUT_ME.md"), str(home / "RULES.md"), str(home / "access")]
    for (h,) in c.execute("SELECT handle FROM agents ORDER BY handle"):
        out.append(str(store.agent_dir(h) / "memory.md"))
        out.append(VIRTUAL + h)
    # the host names more: the files that say who the human is (hook ledger_always(c) -> [full paths])
    for got in call("ledger_always", c):
        for path in got if isinstance(got, (list, tuple)) else []:
            if isinstance(path, str) and os.path.isabs(path) and path not in out:
                out.append(os.path.normpath(path))
    return out


def watched(c) -> List[str]:
    return [r[0] for r in c.execute("SELECT path FROM ledger_watch ORDER BY path")]


def _inside(path: str, parent: str) -> bool:
    return path == parent or path.startswith(parent.rstrip(os.sep) + os.sep)


def is_pattern(path: str) -> bool:
    return "*" in path or "?" in path


@functools.lru_cache(maxsize=256)
def _pattern_rx(pattern: str) -> "re.Pattern[str]":
    """A glob as a regular expression: * and ? stay inside one folder name, ** crosses folders."""
    out, i = "", 0
    while i < len(pattern):
        ch = pattern[i]
        if pattern.startswith("**", i):
            out += ".*"
            i += 2
            continue
        out += "[^/\\\\]*" if ch == "*" else "[^/\\\\]" if ch == "?" else re.escape(ch)
        i += 1
    return re.compile(out + r"([/\\].*)?")


def _covers(entry: str, path: str) -> bool:
    """A watch entry (file, folder or pattern) covers this path."""
    return bool(_pattern_rx(entry).fullmatch(path)) if is_pattern(entry) else _inside(path, entry)


def _walk(top: str, known: Iterable[str]) -> Tuple[List[str], List[str], int]:
    """Files of one watch entry: (files, folder links that are not followed, files left out by the limit).
    A folder is walked; a pattern is expanded now (a folder that matches is walked). A file that is a link is read
    through the link. Files the ledger already knows are never left out."""
    files: List[str] = []
    links: List[str] = []
    if is_pattern(top):
        tops = sorted(glob.glob(top, recursive=True))
        files += [t for t in tops if os.path.isfile(t)]
        tops = [t for t in tops if os.path.isdir(t)]
    else:
        tops = [top]
    for one in tops:
        for d, dirs, names in os.walk(one, followlinks=False):
            for n in list(dirs):
                if os.path.islink(os.path.join(d, n)):
                    links.append(os.path.join(d, n))
            dirs[:] = sorted(n for n in dirs if n not in SKIP_DIRS)
            files += [os.path.join(d, n) for n in sorted(names)]
    files = list(dict.fromkeys(files))
    cap = max_files()
    if len(files) <= cap:
        return files, links, 0
    keep = set(known)
    first = [f for f in files if f in keep]
    rest = [f for f in files if f not in keep]
    room = max(0, cap - len(first))
    return first + rest[:room], links, len(rest) - room


def _stat_key(st: os.stat_result) -> str:
    return f"{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}:{st.st_ino}"


def _count_lines(data: bytes) -> Optional[int]:
    if len(data) > TEXT_MAX or b"\x00" in data[:8192]:
        return None
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def _read(c, path: str, old: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The version of one path now: {sha, size, lines, stat, data (bytes or None when over the cap)}. None = it is
    not there. A file whose size, times and inode are what they were at the last read is not read again (the
    change time cannot be set back with touch)."""
    if path.startswith(VIRTUAL):
        r = c.execute("SELECT charter FROM agents WHERE handle=?", (path[len(VIRTUAL):],)).fetchone()
        if r is None:
            return None
        data = str(r[0] or "").encode("utf-8")
        return {"sha": hashlib.sha256(data).hexdigest(), "size": len(data), "lines": _count_lines(data),
                "stat": "", "data": data}
    try:
        st = os.stat(path)
        if not os.path.isfile(path):
            return None
        key = _stat_key(st)
        if old and old["sha"] and old["stat"] == key and os.name != "nt":
            return {"sha": old["sha"], "size": old["size"], "lines": old["lines"], "stat": key, "data": None,
                    "same": True}
        if st.st_size > file_cap():
            h, lines, text = hashlib.sha256(), 0, True
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(MB), b""):
                    h.update(chunk)
                    lines += chunk.count(b"\n")
                    text = text and b"\x00" not in chunk
            return {"sha": h.hexdigest(), "size": st.st_size, "lines": lines if text else None, "stat": key,
                    "data": None}
        with open(path, "rb") as f:
            data = f.read()
        return {"sha": hashlib.sha256(data).hexdigest(), "size": len(data), "lines": _count_lines(data),
                "stat": key, "data": data}
    except OSError:
        return None


def scan(c, state: Dict[str, Dict[str, Any]]) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
    """Every watched path that is there now -> its version. info: not_followed (folder links), left_out {entry: n},
    gates {watched file: the file that seals it, when one is there now}."""
    seen: Dict[str, Dict[str, Any]] = {}
    info: Dict[str, Any] = {"not_followed": [], "left_out": {}, "gates": {}}
    own = str(root())
    held = 0
    seals = {r[0]: r[1] for r in c.execute("SELECT path,sealed_by FROM ledger_watch WHERE sealed_by<>''")}
    for top in always(c) + watched(c):
        if not top.startswith(VIRTUAL) and (is_pattern(top) or os.path.isdir(top)):
            files, links, left = _walk(top, state)
            info["not_followed"] += links
            if left:
                info["left_out"][top] = left
        else:
            files = [top]
        if top in seals:                              # also for a file that is gone now: its seal may start late
            for p in set(files) | {sp for sp in state if _covers(top, sp)}:
                gate = sorted(glob.glob(os.path.join(os.path.dirname(p), seals[top])))
                gate = [g for g in gate if g != p]
                if gate:
                    info["gates"][p] = gate[0]
        for p in files:
            if p in seen or _inside(p, own):
                continue
            v = _read(c, p, state.get(p))
            if v is not None:
                held += len(v["data"] or b"")
                if held > HOLD_BYTES:
                    v["data"] = None                  # _version reads it again and checks the hash
                seen[p] = v
    return seen, info


# ---------------------------------------------------------------- kept copies

def _keep(c, sha: str, data: Optional[bytes]) -> int:
    """Put one version's bytes in the blob folder (once per content). Returns 1 when a copy is there."""
    r = c.execute("SELECT gone FROM ledger_blobs WHERE sha=?", (sha,)).fetchone()
    if r is not None and not r[0] and blob_path(sha).is_file():
        return 1
    if data is None:
        return 0
    total = c.execute("SELECT COALESCE(SUM(size),0) FROM ledger_blobs WHERE gone=0").fetchone()[0]
    if total + len(data) > store_cap():
        return 0
    p = blob_path(sha)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        _replace(str(p), data)
    except OSError:
        return 0
    c.execute("INSERT INTO ledger_blobs(sha,size,gone) VALUES(?,?,0) ON CONFLICT(sha) DO UPDATE SET gone=0, size=?",
              (sha, len(data), len(data)))
    return 1


def _replace(path: str, data: bytes) -> None:
    """Put data at path in one step. The temp file gets a new random name and is made with O_EXCL (mkstemp): a
    link that someone planted under a name they could guess is never written through."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".ledger-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def blob(sha: str) -> Optional[bytes]:
    """The kept bytes of one version; None when the copy is gone or is not what its name says."""
    try:
        data = blob_path(sha).read_bytes()
    except OSError:
        return None
    return data if hashlib.sha256(data).hexdigest() == sha else None


# ---------------------------------------------------------------- the stream

def _row_hash(prev: str, r: Dict[str, Any]) -> str:
    body = json.dumps([r["ts"], r["path"], r["op"], r["origin"], r["jobs"], r["old_sha"], r["new_sha"], r["note"]],
                      ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256((prev + body).encode("utf-8")).hexdigest()


def _add_row(c, *, ts: float, path: str, op: str, origin: str, jobs: List[int] = (), old: Optional[Dict] = None,
             new: Optional[Dict] = None, added: Optional[int] = None, removed: Optional[int] = None,
             note: Optional[Dict[str, Any]] = None, since: Optional[float] = None) -> int:
    old, new = old or {}, new or {}
    r = {"ts": ts, "path": path, "op": op, "origin": origin, "jobs": json.dumps(list(jobs)),
         "old_sha": old.get("sha") or "", "new_sha": new.get("sha") or "",
         "note": json.dumps(note or {}, ensure_ascii=False, sort_keys=True)}
    prev = _meta(c, "head")
    h = _row_hash(prev, r)
    cur = c.execute(
        "INSERT INTO ledger_rows(ts,since,path,op,origin,jobs,old_sha,new_sha,old_size,new_size,old_lines,new_lines,"
        "added,removed,old_kept,new_kept,note,prev,hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ts, since, path, op, origin, r["jobs"], r["old_sha"], r["new_sha"], old.get("size"), new.get("size"),
         old.get("lines"), new.get("lines"), added, removed, int(old.get("kept") or 0), int(new.get("kept") or 0),
         r["note"], prev, h))
    _set_meta(c, "head", h)
    _set_meta(c, "count", int(_meta(c, "count", "0")) + 1)
    return int(cur.lastrowid)


def _write_head(c) -> None:
    """The newest row's hash and the row count, in a file next to the copies: a second place to compare with."""
    try:
        root().mkdir(parents=True, exist_ok=True)
        tmp = head_file().with_suffix(".tmp")
        tmp.write_text(json.dumps({"head": _meta(c, "head"), "count": int(_meta(c, "count", "0"))}))
        os.replace(tmp, head_file())
    except OSError:
        pass


def _damage(c, now: float) -> List[int]:
    """Rows for what is missing in the ledger itself: a kept copy that is gone, rows that are gone or changed."""
    out: List[int] = []
    for sha, size in c.execute("SELECT sha,size FROM ledger_blobs WHERE gone=0").fetchall():
        p = blob_path(sha)
        try:
            ok = p.stat().st_size == size
        except OSError:
            ok = False
        if ok:
            continue
        c.execute("UPDATE ledger_blobs SET gone=1 WHERE sha=?", (sha,))
        c.execute("UPDATE ledger_state SET kept=0 WHERE sha=?", (sha,))
        paths = sorted({r[0] for r in c.execute(
            "SELECT path FROM ledger_rows WHERE old_sha=? OR new_sha=? UNION SELECT path FROM ledger_state WHERE sha=?",
            (sha, sha, sha))})
        out.append(_add_row(c, ts=now, path=paths[0] if paths else str(p), op="damaged", origin="system",
                            note={"what": "copy", "sha": sha, "paths": paths}))
    # read back kept copies and compare with their hash, up to VERIFY_BYTES per look, in rotation through all
    at, read = _meta(c, "verify_at"), 0
    todo = c.execute("SELECT sha,size FROM ledger_blobs WHERE gone=0 AND sha>? ORDER BY sha", (at,)).fetchall()
    for sha, size in todo:
        if read and read + size > VERIFY_BYTES:
            break
        read += size
        at = sha
        if blob(sha) is None:
            c.execute("UPDATE ledger_blobs SET gone=1 WHERE sha=?", (sha,))
            c.execute("UPDATE ledger_state SET kept=0 WHERE sha=?", (sha,))
            paths = sorted({r[0] for r in c.execute(
                "SELECT path FROM ledger_rows WHERE old_sha=? OR new_sha=? UNION SELECT path FROM ledger_state "
                "WHERE sha=?", (sha, sha, sha))})
            out.append(_add_row(c, ts=now, path=paths[0] if paths else str(blob_path(sha)), op="damaged",
                                origin="system", note={"what": "copy", "sha": sha, "paths": paths, "changed": True}))
    _set_meta(c, "verify_at", "" if not todo or at == todo[-1][0] else at)
    n = c.execute("SELECT COUNT(*) FROM ledger_rows").fetchone()[0]
    last = c.execute("SELECT hash FROM ledger_rows ORDER BY id DESC LIMIT 1").fetchone()
    want_n, want_head = int(_meta(c, "count", "0")), _meta(c, "head")
    try:
        f = json.loads(head_file().read_text())
        file_n, file_head = int(f.get("count", 0)), str(f.get("head", ""))
    except (OSError, ValueError, AttributeError):
        file_n, file_head = (want_n, want_head) if not want_n else (-1, "")
    bad = []
    if n != want_n or (last[0] if last else "") != want_head:
        bad.append("rows")
    if file_n > want_n or file_n < 0 or (file_n == want_n and file_head != want_head):
        bad.append("head file")       # the file is written after the rows: behind them = a stop between the two
    if not bad and not chain_ok(c, CHAIN_TAIL, int(_meta(c, "chain_from", "0"))):
        bad.append("chain")
    if bad:
        # start again from what is there, so the damage is one row and not one row per look
        _set_meta(c, "head", last[0] if last else "")
        _set_meta(c, "count", n)
        rid = _add_row(c, ts=now, path=str(root()), op="damaged", origin="system",
                       note={"what": "rows", "found": bad, "rows_now": n, "rows_noted": want_n})
        _set_meta(c, "chain_from", rid)
        out.append(rid)
    return out


def chain_ok(c, last: int = 0, start: int = 0) -> bool:
    """Every row's hash is the hash of the row before it plus its own content. last = only the newest N rows;
    start = only rows from this id on (the row that noted the last damage)."""
    prev = None
    got = c.execute("SELECT * FROM (SELECT * FROM ledger_rows WHERE id>=? ORDER BY id DESC LIMIT ?) ORDER BY id",
                    (start, last or -1)).fetchall()
    for r in got:
        r = dict(r)
        if prev is not None and r["prev"] != prev:
            return False
        if _row_hash(r["prev"], r) != r["hash"]:
            return False
        prev = r["hash"]
    return True


def _line_counts(old: bytes, new: bytes) -> Tuple[int, int]:
    """(lines added, lines removed) as a multiset difference: fast, and right for rows that moved."""
    a, b = Counter(old.splitlines()), Counter(new.splitlines())
    return sum((b - a).values()), sum((a - b).values())


def _version(c, v: Optional[Dict[str, Any]], path: str = "") -> Dict[str, Any]:
    """A scanned version or a state row as {sha, size, lines, kept}; the bytes go to the blob folder."""
    if not v or not v.get("sha"):
        return {}
    if "data" not in v:                                   # a state row
        return {"sha": v["sha"], "size": v["size"], "lines": v["lines"], "kept": int(v["kept"])}
    data = v["data"]
    if data is None and path and not path.startswith(VIRTUAL) and v["size"] <= file_cap():
        try:
            again = Path(path).read_bytes()
            data = again if hashlib.sha256(again).hexdigest() == v["sha"] else None
        except OSError:
            data = None
    return {"sha": v["sha"], "size": v["size"], "lines": v["lines"], "kept": _keep(c, v["sha"], data)}


def _state(c) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """The last seen version of each path, and the paths whose row in the database is not what THIS process wrote
    at its last look (when no other look happened since). For those the row from memory is used."""
    state = {r["path"]: dict(r) for r in c.execute("SELECT * FROM ledger_state")}
    mem = _mem.get(str(store.home()))
    odd: List[str] = []
    if mem and mem["look"] == int(_meta(c, "look", "0")):
        for p in set(mem["state"]) | set(state):
            mine, theirs = mem["state"].get(p), state.get(p)
            if (mine or {}).get("sha", "") != (theirs or {}).get("sha", ""):
                odd.append(p)
                if mine is None:
                    state.pop(p, None)
                else:
                    state[p] = dict(mine, stat="")        # read the file again
    return state, sorted(odd)


def sync(c, now: Optional[float] = None) -> Dict[str, Any]:
    """Look at every watched path and write a row for each one that is not what it was at the last look.
    Returns {"now", "rows": [ids]}."""
    ensure(c, SCHEMA)
    with _lock:
        look0 = int(_meta(c, "look", "0"))            # looks are counted: a clock can stand still or jump
        state, _odd = _state(c)
        seen, info = scan(c, state)
        ids: List[int] = []
        with store.tx(c):
            now = max(now or time.time(), float(_meta(c, "last_sync", "0")) + 1e-6)
            last = float(_meta(c, "last_sync", "0"))
            first = not _meta(c, "installed")
            look = int(_meta(c, "look", "0")) + 1
            ids += _damage(c, now)
            state, odd = _state(c)
            if odd:                                   # the state rows were changed from outside between two looks
                ids.append(_add_row(c, ts=now, path=odd[0], op="damaged", origin="system",
                                    note={"what": "state", "paths": odd[:50]}))
            base = set(json.loads(_meta(c, "baseline", "[]")))        # folders added since the last look
            jobs = [r[0] for r in c.execute(
                "SELECT job FROM ledger_turns WHERE started<? AND (ended IS NULL OR ended>?) ORDER BY job",
                (now, last))]
            who = "turn" if jobs else "outside"
            changes: List[Dict[str, Any]] = []
            for p in sorted(set(state) | set(seen)):
                old, new = state.get(p), seen.get(p)
                if old and old["look"] > look0:       # another look (or a restore) wrote it after this one read
                    continue
                if new and new.get("same"):
                    continue
                old_sha, new_sha = (old or {}).get("sha", ""), (new or {}).get("sha", "")
                if old_sha == new_sha:
                    if new and old and old["stat"] != new["stat"]:
                        c.execute("UPDATE ledger_state SET stat=?, seen=?, look=? WHERE path=?",
                                  (new["stat"], now, look, p))
                    continue
                nv = _version(c, new, p)
                c.execute("INSERT INTO ledger_state(path,sha,size,lines,kept,stat,seen,look) VALUES(?,?,?,?,?,?,?,?) "
                          "ON CONFLICT(path) DO UPDATE SET sha=excluded.sha, size=excluded.size, lines=excluded.lines,"
                          " kept=excluded.kept, stat=excluded.stat, seen=excluded.seen, look=excluded.look",
                          (p, new_sha, nv.get("size", 0), nv.get("lines"), nv.get("kept", 0),
                           (new or {}).get("stat", ""), now, look))
                if first or (old is None and any(_covers(b, p) for b in base)):
                    continue                          # the first look at a path is where it starts, not a change
                changes.append({"path": p, "old": _version(c, old), "new": nv,
                                "data": (new or {}).get("data")})
            sealed = {r[0]: (r[1], r[2]) for r in c.execute(
                "SELECT path,since,by FROM ledger_seals WHERE lifted IS NULL")}
            lifted = {r[0] for r in c.execute("SELECT path FROM ledger_seals WHERE lifted IS NOT NULL")}
            lost = {ch["old"]["sha"]: ch["path"] for ch in changes if ch["old"].get("sha")}
            for ch in changes:
                old, new, p = ch["old"], ch["new"], ch["path"]
                op = "changed" if old and new else "new" if new else "deleted"
                n: Dict[str, Any] = {}
                said = c.execute("SELECT rowid, by, why FROM ledger_announced WHERE path=? AND sha=? AND ts>? "
                                 "ORDER BY ts DESC LIMIT 1", (p, new.get("sha", ""), now - ANNOUNCE_S)).fetchone()
                mine = said is not None               # another plugin said it would write exactly these bytes
                if mine:
                    n["announced"] = {"by": said["by"], "why": said["why"]}
                    c.execute("DELETE FROM ledger_announced WHERE path=?", (p,))
                added = removed = None
                if op == "new" and lost.get(new["sha"], p) != p:
                    n["same_as"] = lost[new["sha"]]             # a moved or copied file
                if op == "changed" and old["kept"] and old["lines"] is not None and new["lines"] is not None:
                    before = blob(old["sha"])
                    after = ch["data"] if ch["data"] is not None else blob(new["sha"]) if new["kept"] else None
                    if before is not None and after is not None:
                        added, removed = _line_counts(before, after)
                elif op == "new" and new["lines"] is not None:
                    added, removed = new["lines"], 0
                elif op == "deleted" and old["lines"] is not None:
                    added, removed = 0, old["lines"]
                trims = c.execute(
                    f"SELECT line, words FROM ledger_trims WHERE path=? AND job IN ({','.join('?' * len(jobs)) or 'NULL'})",
                    (p, *jobs)).fetchall()
                if trims:
                    words = max(r[1] for r in trims)
                    n["trimmed"] = [r[0] for r in trims]
                    n["trim_words"] = words
                    # one long lesson that pushes the old lines out is a way to empty a memory: that is a loss
                    n["trim_loss"] = len(trims) > 1 or words > TRIM_WORDS
                    c.execute("DELETE FROM ledger_trims WHERE path=?", (p,))
                if p in sealed:                       # the seal was there before this look
                    n["sealed"] = {"since": sealed[p][0], "by": sealed[p][1]}
                if not mine:                          # who else was at work then, from plugins that know
                    active = [a for got in call("ledger_who", c, p, last, now)
                              for a in (got if isinstance(got, list) else [got]) if isinstance(a, dict)]
                    if active:
                        n["active"] = [{"who": str(a.get("who") or ""), "where": str(a.get("where") or "")}
                                       for a in active[:20]]
                ids.append(_add_row(c, ts=now, since=last or None, path=p, op=op,
                                    origin=said["by"] if mine and said["by"] in ("human", "system") else who,
                                    jobs=[] if mine else jobs, old=old, new=new, added=added, removed=removed, note=n))
            for p in lifted - set(info["gates"]):      # the sealing file is gone: its return seals again
                c.execute("DELETE FROM ledger_seals WHERE path=?", (p,))
            for p, gate in sorted(info["gates"].items()):
                if p not in sealed and p not in lifted and (p in seen or p in state):
                    c.execute("INSERT INTO ledger_seals(path,since,by) VALUES(?,?,?)", (p, now, gate))
                    if not first and not any(_covers(b, p) for b in base):   # sealed at an entry's first look: no news
                        ids.append(_add_row(c, ts=now, since=last or None, path=p, op="sealed", origin="system",
                                            note={"by": gate}))
            for top, left in info["left_out"].items():
                if _meta(c, "limit:" + top) != str(left):
                    _set_meta(c, "limit:" + top, left)
                    ids.append(_add_row(c, ts=now, path=top, op="limit", origin="system",
                                        note={"left_out": left, "max_files": max_files()}))
            # a turn whose worker died never ends: stop naming it once its job is no longer running
            for job, started in c.execute("SELECT job,started FROM ledger_turns WHERE ended IS NULL").fetchall():
                r = c.execute("SELECT status FROM jobs WHERE id=?", (job,)).fetchone()
                if r is None or r[0] != "running" or now - started > STALE_TURN_S:
                    c.execute("UPDATE ledger_turns SET ended=? WHERE job=?", (now, job))
            _set_meta(c, "last_sync", repr(now))
            _set_meta(c, "look", look)
            _set_meta(c, "installed", "1")
            _set_meta(c, "baseline", "[]")
            _set_meta(c, "not_followed", json.dumps(sorted(set(info["not_followed"]))))
            c.execute("DELETE FROM ledger_announced WHERE ts<?", (now - ANNOUNCE_S,))
        _remember(c)
        if ids or not head_file().exists():
            _write_head(c)
        return {"now": now, "rows": ids}


def _remember(c) -> None:
    """Keep what the database holds now as this process's own copy (call right after this process wrote it)."""
    _mem[str(store.home())] = {"look": int(_meta(c, "look", "0")),
                               "state": {r["path"]: dict(r) for r in c.execute("SELECT * FROM ledger_state")}}


def file_written(c, path: str, by: str, why: str, sha256: str) -> None:
    """Hook for other plugins: "I am about to write these bytes to this watched file, for the human or the system".
    The ledger files the change under that origin only when the content it then finds has this sha256."""
    ensure(c, SCHEMA)
    c.execute("INSERT INTO ledger_announced(path,sha,by,why,ts) VALUES(?,?,?,?,?)",
              (norm(str(path)), str(sha256), str(by), str(why)[:60], time.time()))


# ---------------------------------------------------------------- hooks

def turn_start(c, turn: Dict[str, Any]) -> None:
    now = sync(c)["now"]          # what changed before this turn is not this turn's
    with store.tx(c):
        c.execute("INSERT OR REPLACE INTO ledger_turns(job,agent,kind,trigger_msg,msg,started,ended,trace) "
                  "VALUES(?,?,?,?,?,?,NULL,NULL)",
                  (turn["job"], turn["agent"], turn.get("kind") or "", turn.get("trigger_msg"),
                   turn.get("reply_msg"), now))


def turn_end(c, turn: Dict[str, Any]) -> None:
    ensure(c, SCHEMA)
    c.execute("UPDATE ledger_turns SET msg=COALESCE(?,msg), trace=? WHERE job=?",
              (turn.get("msg_id") or turn.get("reply_msg"), turn.get("trace"), turn["job"]))
    now = sync(c)["now"]
    c.execute("UPDATE ledger_turns SET ended=? WHERE job=?", (now, turn["job"]))


def remembered(c, ctx: Dict[str, Any]) -> None:
    """Lines the core dropped from a memory file for size: noted, so the diff can say that the system did it."""
    ensure(c, SCHEMA)
    path = str(store.agent_dir(ctx["agent"]) / "memory.md")
    words = len(str(ctx.get("lesson") or ctx.get("line") or "").split())
    for line in ctx.get("dropped") or []:
        c.execute("INSERT INTO ledger_trims(job,path,line,words) VALUES(?,?,?,?)", (ctx["job"]["id"], path, line, words))


def tick(c) -> None:
    sync(c)


# ---------------------------------------------------------------- watch list

def _fixed(entry: str) -> str:
    """The folder part of a pattern before its first * ? or [ (the entry itself when it is no pattern)."""
    if not is_pattern(entry):
        return entry
    cut = min(i for i in (entry.find(ch) for ch in "*?") if i >= 0)
    return os.path.dirname(entry[:cut])


def watch_add(c, path: str, sealed_by: str = "") -> Dict[str, Any]:
    ensure(c, SCHEMA)
    p = norm(path)
    home = str(store.home())
    top = _fixed(p)
    sealed_by = str(sealed_by or "").strip()
    if p.startswith(VIRTUAL) or not os.path.isabs(p):
        raise ValueError("not_full_path")
    if is_pattern(p) and "[" in p:
        raise ValueError("bad_pattern")       # * ? and ** only: a [ in a pattern would be read two ways
    if not os.path.exists(top) or (is_pattern(p) and not os.path.isdir(top)):
        raise ValueError("not_found")
    if _inside(top, str(root())) or _inside(home, top) or (is_pattern(p) and len(Path(top).parts) < 3):
        raise ValueError("own_files")         # the office's own files, or a pattern that starts too near the root
    if sealed_by and (os.path.isabs(sealed_by) or ".." in Path(sealed_by).parts):
        raise ValueError("bad_seal")          # a seal is a name or pattern next to the watched file
    if is_pattern(p) or os.path.isdir(p):
        _files, _links, left = _walk(p, ())
        if left:
            raise ValueError("too_many_files")
    sync(c)
    with store.tx(c):
        if c.execute("SELECT 1 FROM ledger_watch WHERE path=?", (p,)).fetchone():
            return watch_list(c)
        now = time.time()
        c.execute("INSERT INTO ledger_watch(path,added,sealed_by) VALUES(?,?,?)", (p, now, sealed_by))
        _set_meta(c, "baseline", json.dumps(json.loads(_meta(c, "baseline", "[]")) + [p]))
        _add_row(c, ts=now, path=p, op="watch_added", origin="human", note={"sealed_by": sealed_by} if sealed_by else {})
    _write_head(c)
    sync(c)                                   # the first look: where each file starts
    return watch_list(c)


def watch_remove(c, path: str) -> Dict[str, Any]:
    ensure(c, SCHEMA)
    p = norm(path)
    sync(c)                                   # what changed up to now is still shown
    with store.tx(c):
        was = c.execute("SELECT sealed_by FROM ledger_watch WHERE path=?", (p,)).fetchone()
        if was is None:
            raise ValueError("not_watched")
        c.execute("DELETE FROM ledger_watch WHERE path=?", (p,))
        keep = always(c) + watched(c)
        for (sp,) in c.execute("SELECT path FROM ledger_state").fetchall():
            if _covers(p, sp) and not any(_covers(k, sp) for k in keep):
                c.execute("DELETE FROM ledger_state WHERE path=?", (sp,))
                c.execute("DELETE FROM ledger_seals WHERE path=?", (sp,))
        _add_row(c, ts=time.time(), path=p, op="watch_removed", origin="human",
                 note={"sealed_by": was[0]} if was[0] else {})
    _remember(c)                              # this process took those rows out itself
    _write_head(c)
    return watch_list(c)


def unseal(c, path: str) -> Dict[str, Any]:
    """The human lifts the seal of one file, for a planned new run. A row says so."""
    ensure(c, SCHEMA)
    p = norm(path)
    sync(c)
    with store.tx(c):
        r = c.execute("SELECT since,by FROM ledger_seals WHERE path=? AND lifted IS NULL", (p,)).fetchone()
        if r is None:
            raise ValueError("not_sealed")
        now = time.time()
        c.execute("UPDATE ledger_seals SET lifted=? WHERE path=?", (now, p))
        _add_row(c, ts=now, path=p, op="unsealed", origin="human", note={"since": r[0], "by": r[1]})
    _write_head(c)
    return {"ok": True, "path": p}


def watch_list(c) -> Dict[str, Any]:
    ensure(c, SCHEMA)
    counts: Dict[str, Dict[str, int]] = {}
    tops = [(p, True) for p in always(c)] + [(p, False) for p in watched(c)]
    seal_of = {r[0]: r[1] for r in c.execute("SELECT path,sealed_by FROM ledger_watch")}
    sealed = {r[0] for r in c.execute("SELECT path FROM ledger_seals WHERE lifted IS NULL")}
    for path, size, kept, sha in c.execute("SELECT path,size,kept,sha FROM ledger_state WHERE sha<>''"):
        for top, _ in tops:
            if _covers(top, path):
                d = counts.setdefault(top, {"files": 0, "bytes": 0, "no_copy": 0, "sealed": 0})
                d["files"] += 1
                d["bytes"] += size
                d["no_copy"] += 0 if kept else 1
                d["sealed"] += 1 if path in sealed else 0
    def name(p: str) -> str:
        if p.startswith(VIRTUAL) or _inside(p, str(store.home())):
            return _short(p)
        top = _fixed(p)
        return os.path.join(os.path.basename(top.rstrip(os.sep)), p[len(top.rstrip(os.sep)) + 1:]).rstrip(os.sep)
    return {"paths": [{"path": p, "name": name(p), "always": a, "pattern": is_pattern(p),
                       "sealed_by": seal_of.get(p, ""),
                       "there": p.startswith(VIRTUAL) or os.path.exists(_fixed(p)),
                       **counts.get(p, {"files": 0, "bytes": 0, "no_copy": 0, "sealed": 0})} for p, a in tops],
            "not_followed": json.loads(_meta(c, "not_followed", "[]")),
            "file_cap_mb": file_cap() // MB, "store_cap_mb": store_cap() // MB, "max_files": max_files(),
            "skipped_folders": list(SKIP_DIRS), "look_every_s": TICK_S, "trim_words": TRIM_WORDS}


# ---------------------------------------------------------------- restore

def restore(c, row_id: int, side: str = "old") -> Dict[str, Any]:
    """Put the version a row names back at its path. The version that is there now stays in the ledger, so a
    restore can be undone. The file is replaced in one step."""
    ensure(c, SCHEMA)
    if side not in ("old", "new"):
        raise ValueError("bad_side")
    r = c.execute("SELECT * FROM ledger_rows WHERE id=?", (int(row_id),)).fetchone()
    if r is None or r["op"] not in ("new", "changed", "deleted", "restored"):
        raise ValueError("no_version")        # a seal, a watch or a damage row names no version
    sha, path = r[f"{side}_sha"], r["path"]
    if not sha:
        raise ValueError("no_version")
    data = blob(sha)
    if data is None and not c.execute("SELECT 1 FROM ledger_blobs WHERE sha=?", (sha,)).fetchone():
        raise ValueError("no_copy")           # over the size cap, or the store was full: only the hash was kept
    if data is None:
        with store.tx(c):
            if c.execute("UPDATE ledger_blobs SET gone=1 WHERE sha=? AND gone=0", (sha,)).rowcount:
                _add_row(c, ts=time.time(), path=path, op="damaged", origin="system",
                         note={"what": "copy", "sha": sha, "paths": [path]})
        _write_head(c)
        raise ValueError("copy_gone")
    sync(c)                                   # keep what is there now before it is replaced
    now = time.time()
    with _lock:
        if path.startswith(VIRTUAL):
            store.update_agent(c, path[len(VIRTUAL):], charter=data.decode("utf-8"))
        else:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            _replace(path, data)
        # The row of the restore is written here, from the two versions this function knows: the one the last look
        # kept and the one it just wrote. It does not wait for a look, which another writer could beat.
        with store.tx(c):
            was = c.execute("SELECT * FROM ledger_state WHERE path=?", (path,)).fetchone()
            old = _version(c, dict(was)) if was is not None else {}
            new = {"sha": sha, "size": len(data), "lines": _count_lines(data), "kept": 1}
            made = None
            if old.get("sha") != sha:
                added = removed = None
                before = blob(old["sha"]) if old.get("sha") and old.get("kept") and old.get("lines") is not None else None
                if before is not None and new["lines"] is not None:
                    added, removed = _line_counts(before, data)
                elif not old.get("sha") and new["lines"] is not None:
                    added, removed = new["lines"], 0
                look = int(_meta(c, "look", "0")) + 1
                made = _add_row(c, ts=now, since=float(_meta(c, "last_sync", "0")) or None, path=path, op="restored",
                                origin="human", old=old, new=new, added=added, removed=removed,
                                note={"restored_from": int(row_id), "side": side})
                c.execute("INSERT INTO ledger_state(path,sha,size,lines,kept,stat,seen,look) VALUES(?,?,?,?,1,'',?,?) "
                          "ON CONFLICT(path) DO UPDATE SET sha=excluded.sha, size=excluded.size, lines=excluded.lines, "
                          "kept=1, stat='', seen=excluded.seen, look=excluded.look",
                          (path, sha, new["size"], new["lines"], now, look))
                _set_meta(c, "look", look)
        _remember(c)
        _write_head(c)
    # Read it back: when someone put another version there at once, say so. The next look shows that change.
    back = _read(c, path, None)
    if back is None or back["sha"] != sha:
        sync(c)
        return {"ok": False, "error": "changed_again", "path": path, "sha": sha, "row": made}
    return {"ok": True, "path": path, "sha": sha, "row": made}


# ---------------------------------------------------------------- views

def _short(path: str, tops: Iterable[str] = ()) -> str:
    """A path as a person reads it: inside the office folder from that folder, inside a watched folder from that
    folder's name. The full path stays in the row."""
    home = str(store.home())
    if _inside(path, home) and path != home:
        return path[len(home) + 1:]
    for top in sorted((_fixed(t) for t in tops), key=len):
        if _inside(path, top) and path != top:
            return os.path.join(os.path.basename(top.rstrip(os.sep)), path[len(top.rstrip(os.sep)) + 1:])
    return path


def _who(c, jobs: List[int]) -> List[Dict[str, Any]]:
    out = []
    for j in jobs:
        t = c.execute("SELECT * FROM ledger_turns WHERE job=?", (j,)).fetchone()
        if t is None:
            continue
        a = c.execute("SELECT name FROM agents WHERE handle=?", (t["agent"],)).fetchone()
        out.append({"job": j, "agent": t["agent"], "name": a[0] if a else t["agent"], "kind": t["kind"],
                    "msg": t["msg"], "trigger_msg": t["trigger_msg"], "started": t["started"], "ended": t["ended"]})
    return out


def _view(c, r, tops: Iterable[str] = ()) -> Dict[str, Any]:
    gone = {x[0] for x in c.execute("SELECT sha FROM ledger_blobs WHERE gone=1 AND sha IN (?,?)",
                                    (r["old_sha"], r["new_sha"]))}
    side = lambda s: {"sha": r[f"{s}_sha"], "size": r[f"{s}_size"], "lines": r[f"{s}_lines"],     # noqa: E731
                      "kept": bool(r[f"{s}_kept"]) and r[f"{s}_sha"] not in gone,
                      "gone": bool(r[f"{s}_kept"]) and r[f"{s}_sha"] in gone}     # a copy was kept and is lost
    return {"id": r["id"], "ts": r["ts"], "since": r["since"], "path": r["path"], "name": _short(r["path"], tops),
            "op": r["op"],
            "origin": r["origin"], "who": _who(c, json.loads(r["jobs"])), "old": side("old"), "new": side("new"),
            "added": r["added"], "removed": r["removed"], "note": json.loads(r["note"])}


def rows(c, args: Dict[str, Any]) -> Dict[str, Any]:
    """The stream, newest first. args: before (row id), limit, path (a file or a folder), msg (a reply's id)."""
    ensure(c, SCHEMA)
    q, vals = "SELECT * FROM ledger_rows WHERE 1=1", []
    if args.get("before"):
        q += " AND id<?"
        vals.append(int(args["before"]))
    if args.get("path"):
        p = norm(str(args["path"]))
        q += " AND (path=? OR path LIKE ? ESCAPE '\\')"
        vals += [p, p.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").rstrip(os.sep) + os.sep + "%"]
    if args.get("msg"):
        jobs = [r[0] for r in c.execute("SELECT job FROM ledger_turns WHERE msg=?", (int(args["msg"]),))]
        q += " AND EXISTS (SELECT 1 FROM json_each(ledger_rows.jobs) WHERE value IN (%s))" % (
            ",".join(str(int(j)) for j in jobs) or "NULL")
    limit = max(1, min(int(args.get("limit") or 50), 200))
    got = c.execute(q + " ORDER BY id DESC LIMIT ?", (*vals, limit + 1)).fetchall()
    tops = watched(c)
    return {"rows": [_view(c, r, tops) for r in got[:limit]], "more": len(got) > limit, "status": status(c)}


def status(c, deep: bool = False) -> Dict[str, Any]:
    ensure(c, SCHEMA)
    n = c.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM ledger_blobs WHERE gone=0").fetchone()
    dmg = c.execute("SELECT COUNT(*), MAX(ts) FROM ledger_rows WHERE op='damaged'").fetchone()
    return {"last_look": float(_meta(c, "last_sync", "0")), "files": c.execute(
                "SELECT COUNT(*) FROM ledger_state WHERE sha<>''").fetchone()[0],
            "copies": n[0], "copy_bytes": n[1], "store_cap_mb": store_cap() // MB, "file_cap_mb": file_cap() // MB,
            "damaged": dmg[0], "damaged_last": dmg[1], "rows": c.execute(
                "SELECT COUNT(*) FROM ledger_rows").fetchone()[0],
            "failed": _failed(c), "look_every_s": TICK_S,
            **({"chain_whole": chain_ok(c)} if deep else {})}


def _failed(c) -> List[Dict[str, Any]]:
    """Looks that did not happen because this plugin failed (kept by the host): no row then is not "no change"."""
    try:
        from . import failures
    except ImportError:
        return []
    return [f for f in failures(c) if f["plugin"] == "ledger"]


def marks(c, args: Dict[str, Any]) -> Dict[str, Any]:
    """Per reply id: what its turn changed, for the small mark on an agent message. args: ids = "12,15"."""
    ensure(c, SCHEMA)
    out: Dict[str, Any] = {}
    for raw in str(args.get("ids") or "").split(",")[:200]:
        if not raw.strip().isdigit():
            continue
        got = rows(c, {"msg": int(raw), "limit": 200})["rows"]
        if got:
            out[raw.strip()] = {"rows": len(got), "removed": sum(r["removed"] or 0 for r in got),
                                "added": sum(r["added"] or 0 for r in got),
                                "deleted": sum(r["op"] == "deleted" for r in got),
                                "shared": any(len(r["who"]) > 1 for r in got),
                                "sealed": any(bool(r["note"].get("sealed")) for r in got)}
    return {"marks": out}


def _text(data: bytes, path: str) -> Optional[List[str]]:
    if _count_lines(data) is None:
        return None
    s = data.decode("utf-8")
    if path.endswith(".json") and s.count("\n") < 3:     # a result written on one line: show it key by key
        try:
            s = json.dumps(json.loads(s), ensure_ascii=False, indent=1)
        except ValueError:
            pass
    return s.splitlines()


def diff(c, args: Dict[str, Any]) -> Dict[str, Any]:
    """One row's change as lines: [["-", text], ["+", text], [" ", text], ["@", range]]. kind: text | binary |
    no_copy (a version was over the cap, or its copy is gone)."""
    ensure(c, SCHEMA)
    r = c.execute("SELECT * FROM ledger_rows WHERE id=?", (int(args.get("id") or 0),)).fetchone()
    if r is None:
        raise store.NotFound()
    v = _view(c, r, watched(c))
    if r["op"] not in ("new", "changed", "deleted", "restored"):
        return {"row": v, "kind": "none", "lines": [], "more": 0}
    out: Dict[str, Any] = {"row": v, "kind": "text", "lines": [], "more": 0}
    sides = []
    for s in ("old", "new"):
        sha = r[f"{s}_sha"]
        data = b"" if not sha else blob(sha) if v[s]["kept"] else None
        if data is None:
            out["kind"] = "no_copy"
            return out
        sides.append(_text(data, r["path"]))
    if sides[0] is None or sides[1] is None:
        out["kind"] = "binary"
        return out
    a, b = sides
    if max(len(a), len(b)) > DIFF_LINES:
        ca, cb = Counter(a), Counter(b)
        lines = [["-", x] for x in (ca - cb).elements()] + [["+", x] for x in (cb - ca).elements()]
        out["unordered"] = True
    else:
        lines = []
        for x in difflib.unified_diff(a, b, lineterm="", n=2):
            if x.startswith(("---", "+++")):
                continue
            lines.append(["@", x] if x.startswith("@@") else [x[0], x[1:]])
    trimmed = set() if v["note"].get("trim_loss") else set(v["note"].get("trimmed") or [])
    for ln in lines:
        if ln[0] == "-" and ln[1] in trimmed:
            ln[0] = "t"                                   # dropped by the system for size, not by the agent
    out["lines"], out["more"] = lines[:VIEW_LINES], max(0, len(lines) - VIEW_LINES)
    return out


def _check(c, args: Dict[str, Any]) -> Dict[str, Any]:
    return {"rows": sync(c)["rows"], "status": status(c)}


ROUTES = [
    ("GET", "/api/x/ledger/rows", rows),
    ("GET", "/api/x/ledger/diff", diff),
    ("GET", "/api/x/ledger/marks", marks),
    ("GET", "/api/x/ledger/watch", lambda c, a: watch_list(c)),
    ("GET", "/api/x/ledger/status", lambda c, a: status(c, deep=str(a.get("deep") or "") == "1")),
    ("POST", "/api/x/ledger/check", _check),
    ("POST", "/api/x/ledger/watch",
     lambda c, a: watch_add(c, str(a.get("path") or ""), str(a.get("sealed_by") or "")), "human"),
    ("POST", "/api/x/ledger/unwatch", lambda c, a: watch_remove(c, str(a.get("path") or "")), "human"),
    ("POST", "/api/x/ledger/unseal", lambda c, a: unseal(c, str(a.get("path") or "")), "human"),
    ("POST", "/api/x/ledger/restore", lambda c, a: restore(c, int(a.get("id") or 0), str(a.get("side") or "old")),
     "human"),
]
