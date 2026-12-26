"""Tool use per Ymir agent, read from the turn traces (traces/<yyyy-mm>/<stamp>-<agent>-<msg>.jsonl.gz).

The profile card shows it: which tools and MCP servers an agent called, how many calls failed or were denied, and how
many tokens its turns wrote. A finished trace never changes, so each file is parsed once and its numbers are cached
in tooluse.json next to the traces. Only counts are stored: never command text.
"""
from __future__ import annotations

import gzip
import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

from ymir import osdep, store

_LOCK = threading.Lock()
MEMO_S = 20.0                                             # the index is reused this long: no glob, no file read
_MEMO: Dict[str, Any] = {"at": 0.0, "root": "", "cache": None}
# Plain names for the built-in tools; an MCP tool counts as its server.
BUILTIN = {"Bash": "Shell", "Read": "Read file", "Edit": "Edit file", "Write": "Write file", "Grep": "Search files",
           "Glob": "Search files", "Agent": "Subagent", "Task": "Subagent", "ToolSearch": "Find tool",
           "WebSearch": "Web (search + fetch)", "WebFetch": "Web (search + fetch)", "NotebookEdit": "Edit file"}
TRACE_HEAD = ("ymir_trace",)                          # the first line of a trace (stream.py)
TRACE_END = ("ymir_trace_end",)


def home() -> Path:
    return store.home()


def label(name: str) -> str:
    """What one tool call counts as: 'mcp__<server>__<tool>' counts as '<server> (MCP)', a built-in by its plain
    name, anything else by its own name."""
    if name.startswith("mcp__"):
        server = name[5:].split("__", 1)[0]
        return f"{server} (MCP)" if server else name
    return BUILTIN.get(name, name)


def calls_in(line: dict) -> Iterable[Tuple[str, Any]]:
    """(tool name, input) for every tool call in one assistant line of a trace."""
    msg = line.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(content, list):
        return
    for it in content:
        if isinstance(it, dict) and it.get("type") in ("tool_use", "toolCall") and it.get("name"):
            yield it["name"], it.get("input", it.get("arguments"))


def parse(path: Path) -> Optional[Dict[str, Any]]:
    """One trace -> {agent, kind, ts, done, calls, tools{label: n}, errors, denied, out, cost, s}. None = unreadable."""
    r: Dict[str, Any] = {"agent": "", "kind": "", "ts": 0.0, "done": False, "calls": 0, "tools": {}, "errors": 0,
                         "denied": 0, "out": 0, "cost": 0.0, "s": 0.0, "msg": 0}
    try:
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
            for raw in f:
                if '"stream_event"' in raw[:40]:
                    continue
                try:
                    o = json.loads(raw)
                except ValueError:
                    continue
                t = o.get("type")
                if t in TRACE_HEAD:
                    m = o.get("meta") or {}
                    r["agent"], r["kind"], r["ts"] = str(m.get("agent") or ""), str(m.get("kind") or ""), float(o.get("ts") or 0)
                    r["msg"] = m.get("reply_msg") or m.get("trigger_msg") or 0
                elif t in TRACE_END:
                    r["done"] = True
                elif t == "assistant":
                    for name, _inp in calls_in(o):
                        r["calls"] += 1
                        lb = label(name)
                        r["tools"][lb] = r["tools"].get(lb, 0) + 1
                elif t == "user":
                    content = (o.get("message") or {}).get("content")
                    if isinstance(content, list):
                        r["errors"] += sum(1 for b in content if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error"))
                elif t == "result":
                    u = o.get("usage") or {}
                    r["out"] += int(u.get("output_tokens") or 0)
                    r["cost"] += float(o.get("total_cost_usd") or 0)
                    r["s"] += float(o.get("duration_ms") or 0) / 1000
                    r["denied"] += len(o.get("permission_denials") or [])
    except (OSError, EOFError, gzip.BadGzipFile):
        # A trace cut short (killed turn) still counts with what was read; a file that will not open does not.
        if not r["agent"]:
            return None
    return r if r["agent"] else None


def _sig(root: Path) -> str:
    try:
        return str(root) + "|" + "|".join(f"{d.name}:{d.stat().st_mtime_ns}" for d in sorted(root.iterdir()) if d.is_dir())
    except OSError:
        return str(root) + "|none"


def _index() -> Dict[str, Dict[str, Any]]:
    """{file name: parsed trace}, parsing only files not cached as finished."""
    root = home() / "traces"
    cache_f = root / "tooluse.json"
    with _LOCK:
        sig = _sig(root)                                  # a new trace file changes its month folder's mtime
        if _MEMO["cache"] is not None and _MEMO["root"] == sig and time.time() - _MEMO["at"] < MEMO_S:
            return _MEMO["cache"]
        try:
            cache = json.loads(cache_f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cache = {}
        changed = False
        now = time.time()
        seen = set()
        for p in sorted(root.glob("*/*.jsonl.gz")) if root.exists() else []:
            seen.add(p.name)
            old = cache.get(p.name)
            if old and "msg" not in old:
                old = None                                # cached before channels were tracked: parse again
            if old and old.get("done"):
                continue
            try:
                age = now - p.stat().st_mtime
            except OSError:
                continue
            if old and not old.get("done") and old.get("final"):
                continue
            r = parse(p)
            if not r:
                continue
            r["final"] = r["done"] or age > 3600       # a trace without an end line that is an hour old was killed
            cache[p.name] = r
            changed = True
        for k in [k for k in cache if k not in seen]:
            del cache[k]
            changed = True
        if changed:
            try:
                tmp = cache_f.with_suffix(".tmp")
                tmp.write_text(json.dumps(cache), encoding="utf-8")
                osdep.replace(tmp, cache_f)
            except OSError:
                pass
        _MEMO.update(at=time.time(), root=sig, cache=cache)
        return cache


def warm() -> None:
    """Parse new traces now (server start, and every few minutes), so the first click on an overview never waits."""
    try:
        _MEMO["at"] = 0.0
        _index()
    except Exception:  # noqa: BLE001
        pass


def profile(handle: str, days: int = 7, now: Optional[float] = None) -> Dict[str, Any]:
    """One agent's tool use over the last days: {days, turns, calls, tools: [{name, n}], errors, denied, out, cost}."""
    return _sum(lambda r: r.get("agent") == handle, days, now)


def for_msgs(ids: Iterable[int], days: int = 7, now: Optional[float] = None) -> Dict[str, Any]:
    """Tool use of every turn that answered or was triggered by one of these messages (a channel's messages)."""
    want = set(ids)
    return _sum(lambda r: r.get("msg") in want, days, now)


def _sum(keep: Any, days: int, now: Optional[float]) -> Dict[str, Any]:
    now = now or time.time()
    since = now - days * 86400
    tools: Dict[str, int] = {}
    out = {"days": days, "turns": 0, "calls": 0, "errors": 0, "denied": 0, "out": 0, "cost": 0.0}
    for r in _index().values():
        if not keep(r) or (r.get("ts") or 0) < since:
            continue
        out["turns"] += 1
        for k in ("calls", "errors", "denied", "out"):
            out[k] += int(r.get(k) or 0)
        out["cost"] += float(r.get("cost") or 0)
        for name, n in (r.get("tools") or {}).items():
            tools[name] = tools.get(name, 0) + n
    out["cost"] = round(out["cost"], 2)
    out["tools"] = [{"name": k, "n": v} for k, v in sorted(tools.items(), key=lambda x: (-x[1], x[0]))]
    return out
