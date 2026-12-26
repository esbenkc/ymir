"""The claude driver: agent turns as headless `claude -p --output-format stream-json`, so you can watch a turn
while it runs.

run(prompt, ..., on_live) returns the final result text. on_live(live) is called at most every THROTTLE_S with a
dict for the placeholder's meta.live:
  {"steps": [{"kind": "tool"|"think"|"note", "label": str, "done": bool}],   # newest last, at most MAX_STEPS
   "reply": str,       # the part of the JSON "reply" field written so far
   "think": str}       # the tail of the current thinking block
run_bare(prompt, ...) is a text-only call (no tools, no MCP servers, no saved session) for summaries and names.

Env: YMIR_CLAUDE_BIN (default: `claude` on PATH), YMIR_CLAUDE_ARGS (extra arguments, shell-split, for
example "--setting-sources project" to keep your user-level Claude settings and memory out of agent turns).
"""
from __future__ import annotations

import gzip
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import osdep

THROTTLE_S = 0.6
MAX_STEPS = 60
THINK_TAIL = 220
FLAGS = ["--output-format", "stream-json", "--verbose", "--include-partial-messages",
         "--input-format", "stream-json", "--replay-user-messages"]
# Read-only built-in tools every agent gets. Scoped agents get more through their access profile.
READ_TOOLS = ("Read", "Grep", "Glob", "WebSearch", "WebFetch")
# Steering: stdin stays open for the whole turn, so a message you post in the thread while the agent works is
# written in as a new user message. Claude Code injects it at the next tool boundary and replays it on stdout
# ("isReplay"), which tells us it was read.
STEER_PREFIX = "[Ymir: new message in the thread while you work]"
STEER_POLL_S = 1.0


def trace_dir() -> Path:
    from . import store
    return store.home() / "traces"


# ---------------------------------------------------------------- live state

def tool_label(name: str, inp: Dict[str, Any]) -> str:
    """A short line for a tool call, shown in the live trace."""
    inp = inp or {}
    if name == "Read":
        return f"Reading {Path(str(inp.get('file_path', ''))).name or 'a file'}"
    if name == "Grep":
        where = Path(str(inp.get("path", ""))).name
        return f"Searching for “{str(inp.get('pattern', ''))[:50]}”" + (f" in {where}" if where else "")
    if name == "Glob":
        return f"Finding files {str(inp.get('pattern', ''))[:60]}"
    if name == "WebSearch":
        return f"Searching the web: {str(inp.get('query', ''))[:70]}"
    if name == "WebFetch":
        m = re.match(r"https?://([^/]+)(/[^?#]*)?", str(inp.get("url", "")))
        return f"Fetching {m.group(1) + (m.group(2) or '')[:40] if m else 'a page'}"
    if name in ("Edit", "Write"):
        return f"{'Editing' if name == 'Edit' else 'Writing'} {Path(str(inp.get('file_path', ''))).name or 'a file'}"
    if name == "Bash":
        cmd = " ".join(str(inp.get("command", "")).split())
        return f"Running {cmd[:70]}"
    return name


class Live:
    """Folds stream-json events into the meta.live dict."""

    def __init__(self) -> None:
        self.steps: List[Dict[str, Any]] = []
        self.text = ""          # all assistant text so far (the JSON answer is in here)
        self.think = ""
        self.result: Optional[Dict[str, Any]] = None
        self.results = 0        # result events (a steer that came after the answer starts one more round)
        self.steered = 0        # injected messages Claude Code has read (replayed)
        self._tools: Dict[str, int] = {}  # tool_use id -> step index
        self._blocks: Dict[int, Dict[str, Any]] = {}  # stream block index -> {type, json}

    def feed(self, ev: Dict[str, Any]) -> bool:
        """Returns True when the visible state changed."""
        t = ev.get("type")
        if t == "stream_event":
            return self._stream(ev.get("event") or {})
        if t == "assistant":
            changed = False
            for b in (ev.get("message") or {}).get("content") or []:
                if b.get("type") == "tool_use" and b.get("id") not in self._tools:
                    self._add_tool(b.get("id"), b.get("name", ""), b.get("input") or {})
                    changed = True
            return changed
        if t == "user":
            changed = False
            if ev.get("isReplay"):
                body = (ev.get("message") or {}).get("content")
                if isinstance(body, str) and body.startswith(STEER_PREFIX):
                    self.steered += 1
                    self.steps.append({"kind": "steer", "label": "Reading your new message", "done": True})
                    return True
                return False
            for b in (ev.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id") in self._tools:
                    self.steps[self._tools[b["tool_use_id"]]]["done"] = True
                    changed = True
            return changed
        if t == "result":
            self.result = ev
            self.results += 1
        return False

    def _stream(self, e: Dict[str, Any]) -> bool:
        et = e.get("type")
        if et == "content_block_start":
            blk = e.get("content_block") or {}
            self._blocks[e.get("index", 0)] = {"type": blk.get("type"), "json": "", "id": blk.get("id"),
                                               "name": blk.get("name")}
            if blk.get("type") == "thinking":
                self.think = ""
            return False
        if et == "content_block_delta":
            d = e.get("delta") or {}
            if d.get("type") == "text_delta":
                self.text += d.get("text", "")
                return True
            if d.get("type") == "thinking_delta":
                self.think = (self.think + d.get("thinking", ""))[-2000:]
                return True
            if d.get("type") == "input_json_delta":
                b = self._blocks.get(e.get("index", 0))
                if b is not None:
                    b["json"] += d.get("partial_json", "")
            return False
        if et == "content_block_stop":
            b = self._blocks.pop(e.get("index", 0), None)
            if b and b["type"] == "tool_use" and b.get("id") not in self._tools:
                try:
                    inp = json.loads(b["json"] or "{}")
                except ValueError:
                    inp = {}
                self._add_tool(b.get("id"), b.get("name") or "", inp)
                return True
            if b and b["type"] == "thinking":
                self.think = ""
                return True
        return False

    def _add_tool(self, tid: Optional[str], name: str, inp: Dict[str, Any]) -> None:
        self.steps.append({"kind": "tool", "label": tool_label(name, inp), "done": False})
        if tid:
            self._tools[tid] = len(self.steps) - 1

    def view(self) -> Dict[str, Any]:
        steps = self.steps[-MAX_STEPS:]
        return {"steps": steps, "hidden": max(0, len(self.steps) - MAX_STEPS), "reply": partial_reply(self.text),
                "think": " ".join(self.think.split())[-THINK_TAIL:]}


_REPLY_KEY = re.compile(r'"reply"\s*:\s*"')
_ESC = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


def partial_reply(text: str) -> str:
    """The decoded value of the last `"reply": "...` in text, as far as it is written. A half-written escape at the
    end is dropped."""
    m = None
    for m in _REPLY_KEY.finditer(text):
        pass
    if not m:
        return ""
    out, i, s = [], m.end(), text
    while i < len(s):
        ch = s[i]
        if ch == '"':
            break
        if ch == "\\":
            if i + 1 >= len(s):
                break
            nx = s[i + 1]
            if nx == "u":
                hexs = s[i + 2:i + 6]
                if len(hexs) < 4:
                    break
                try:
                    out.append(chr(int(hexs, 16)))
                except ValueError:
                    pass
                i += 6
                continue
            out.append(_ESC.get(nx, nx))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


# ---------------------------------------------------------------- run

def claude_places() -> List[str]:
    """Where Claude Code may be, best first: YMIR_CLAUDE_BIN, the places its installers use, then PATH. An app
    started from the Finder or the Start menu has a short PATH, so PATH alone misses most installs."""
    home = Path.home()
    exe = "claude.exe" if osdep.WINDOWS else "claude"
    places = [os.environ.get("YMIR_CLAUDE_BIN") or "", str(home / ".local" / "bin" / exe)]
    if osdep.WINDOWS:
        places.append(str(Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming") / "npm" / "claude.cmd"))
    else:
        places += [str(home / ".claude" / "local" / "claude"), "/opt/homebrew/bin/claude", "/usr/local/bin/claude"]
    places.append(shutil.which("claude") or "")
    return list(dict.fromkeys(p for p in places if p))


def claude_bin() -> str:
    b = next((p for p in claude_places() if Path(p).is_file()), None)
    if not b:
        raise RuntimeError("the claude driver needs Claude Code: install it and log in (`claude` on PATH), "
                           "or set YMIR_DRIVER=mock")
    return b


def extra_args() -> List[str]:
    return shlex.split(os.environ.get("YMIR_CLAUDE_ARGS", ""))


def _cmd(model: str, extra_tools, full: bool = False) -> List[str]:
    """full=True: the same access as your own terminal Claude (every tool, your MCP servers, no permission
    prompts). Otherwise the read-only set plus extra_tools, and every other tool is denied without asking."""
    if full:
        cmd = [claude_bin(), "-p", "--model", model, "--dangerously-skip-permissions"]
    else:
        allowed = list(READ_TOOLS) + osdep.shell_tools(list(extra_tools))
        cmd = [claude_bin(), "-p", "--model", model, "--permission-mode", "dontAsk", "--allowedTools",
               ",".join(allowed)]
    return cmd + extra_args() + FLAGS


def trace_path(tag: str, now: Optional[float] = None) -> Path:
    t = time.localtime(now or time.time())
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", tag)[:80]
    return trace_dir() / time.strftime("%Y-%m", t) / f"{time.strftime('%Y-%m-%d-%H%M%S', t)}-{safe}.jsonl.gz"


def _open_trace(trace: Optional[Dict[str, Any]], prompt: str, cmd: List[str]):
    """Every raw stream-json line of the turn (full thinking, tool calls, tool results) goes to a gzip JSONL file
    under YMIR_HOME/traces, so you can audit what an agent did. Line 1 is {"type": "ymir_trace", meta,
    prompt}. Never fails a turn."""
    if trace is None:
        return None
    try:
        path = trace_path(str(trace.get("tag") or "turn"))
        path.parent.mkdir(parents=True, exist_ok=True)
        f = gzip.open(path, "wt", encoding="utf-8")
        head = {"type": "ymir_trace", "ts": time.time(), "meta": dict(trace), "prompt": prompt,
                "argv": [a for a in cmd if not a.startswith("/")][:40]}
        f.write(json.dumps(head, ensure_ascii=False) + "\n")
        trace["path"] = str(path)       # the caller's dict: the worker hands the path to the plugins at turn end
        return f
    except Exception:
        return None


def write_trace(trace: Optional[Dict[str, Any]], prompt: str, calls: List[Dict[str, Any]], result: str) -> None:
    """A finished trace in the claude driver's line format, from a list of tool calls: the mock driver's scripted
    turns get the same kind of file as real turns. calls: [{"name", "input", "result", "is_error"?}]."""
    f = _open_trace(trace, prompt, ["mock"])
    if f is None:
        return
    with f:
        for i, call in enumerate(calls):
            tid = f"mock_{i + 1}"
            f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": tid, "name": str(call.get("name") or ""),
                 "input": call.get("input") or {}}]}}, ensure_ascii=False) + "\n")
            f.write(json.dumps({"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tid, "content": str(call.get("result") or ""),
                 "is_error": bool(call.get("is_error"))}]}}, ensure_ascii=False) + "\n")
        f.write(json.dumps({"type": "result", "result": result, "is_error": False,
                            "usage": {"output_tokens": 0}}, ensure_ascii=False) + "\n")
        f.write(json.dumps({"type": "ymir_trace_end", "ts": time.time(), "rc": 0}) + "\n")


def user_line(text: str) -> str:
    return json.dumps({"type": "user", "message": {"role": "user", "content": text}}, ensure_ascii=False) + "\n"


_running: set = set()   # the claude processes of the turns that run now


def kill_running() -> int:
    """End every running turn's claude process (the desktop app quits). Returns how many it ended."""
    live = list(_running)
    for p in live:
        try:
            if not osdep.WINDOWS:   # the turn's own children first (a tool that runs); Windows ends them by the job
                subprocess.run(["pkill", "-KILL", "-P", str(p.pid)], check=False, timeout=5)
            p.kill()
        except (OSError, subprocess.SubprocessError):
            pass
    return len(live)


def _once(cmd: List[str], prompt: str, cwd: str, env: Dict[str, str], timeout: int,
          on_live: Optional[Callable[[Dict[str, Any]], None]], trace: Optional[Dict[str, Any]] = None,
          steer: Optional[Callable[[], List[Dict[str, Any]]]] = None) -> tuple:
    """steer() returns new messages for this turn: [{"text", "sent": callback}]. Each is written to stdin while the
    turn runs; "sent" fires once it is written. stdin closes at the first result with no unread steer, so a steer
    that lands after the answer gets one more round and the LAST result is the answer."""
    live = Live()
    tf = _open_trace(trace, prompt, cmd)
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd,
                         env=env, text=True, encoding="utf-8", errors="replace", bufsize=1, **osdep.QUIET)
    err: List[str] = []
    t_err = threading.Thread(target=lambda: err.append(p.stderr.read()), daemon=True)
    t_err.start()
    killer = threading.Timer(timeout, p.kill)
    killer.start()
    _running.add(p)
    lock = threading.Lock()
    st = {"open": True, "sent": 0}

    def close_stdin() -> None:
        with lock:
            if st["open"]:
                st["open"] = False
                try:
                    p.stdin.close()
                except Exception:
                    pass

    def poll() -> None:
        while p.poll() is None:
            time.sleep(STEER_POLL_S)
            try:
                items = steer() if st["open"] else []
            except Exception:
                items = []
            for it in items:
                with lock:
                    if not st["open"]:
                        return
                    try:
                        p.stdin.write(user_line(STEER_PREFIX + "\n" + it["text"]))
                        p.stdin.flush()
                    except Exception:
                        return
                    st["sent"] += 1
                try:
                    it["sent"]()
                except Exception:
                    pass

    try:
        p.stdin.write(user_line(prompt))
        p.stdin.flush()
        if steer is None:
            close_stdin()
        else:
            threading.Thread(target=poll, daemon=True).start()
        last, dirty = 0.0, False
        for line in p.stdout:
            line = line.strip()
            if not line:
                continue
            if tf is not None:
                try:
                    tf.write(line + "\n")
                except Exception:
                    tf = None
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            dirty = live.feed(ev) or dirty
            if ev.get("type") == "result":
                with lock:
                    done = live.steered >= st["sent"]
                if done:
                    close_stdin()
            now = time.time()
            if on_live and dirty and now - last >= THROTTLE_S:
                try:
                    on_live(live.view())
                except Exception:
                    pass
                last, dirty = now, False
        rc = p.wait()
        if on_live and dirty:
            try:
                on_live(live.view())
            except Exception:
                pass
    finally:
        _running.discard(p)
        killer.cancel()
        close_stdin()
        if tf is not None:
            try:
                tf.write(json.dumps({"type": "ymir_trace_end", "ts": time.time(), "rc": p.poll()}) + "\n")
                tf.close()
            except Exception:
                pass
    t_err.join(timeout=2)
    for pipe in (p.stdout, p.stderr):
        try:
            pipe.close()
        except Exception:
            pass
    return rc, live, "".join(err)


def run(prompt: str, *, tag: str, model: str = "opus", extra_tools=(), timeout: int = 900,
        cwd: Optional[Path] = None, on_live: Optional[Callable[[Dict[str, Any]], None]] = None,
        full: bool = False, trace: Optional[Dict[str, Any]] = None,
        steer: Optional[Callable[[], List[Dict[str, Any]]]] = None) -> str:
    """trace: metadata for the saved trace file (YMIR_HOME/traces); None saves nothing. steer: see _once."""
    cmd = _cmd(model, extra_tools, full)
    wd = str(cwd or Path.home())
    env = os.environ.copy()
    env["YMIR_AGENT"] = str((trace or {}).get("agent") or "")  # the CLI caps what an agent may grant
    # The login token is not handed to an agent. This is no wall: a program of the same OS user can read it from
    # the server's own environment (ps), which is why a token login is never the app window (server.h_login).
    env.pop("YMIR_TOKEN", None)
    # The `ymir` script of this installation (venv, pipx, uv tool, desktop app) comes first on the agent's PATH.
    env["PATH"] = os.pathsep.join([str(osdep.cli_dir() or Path(sys.executable).parent), env.get("PATH", "")])
    rc, live, err = _once(cmd, prompt, wd, env, timeout, on_live, trace, steer)
    res = live.result or {}
    text = str(res.get("result") or "")
    if rc != 0 or res.get("is_error") or not text.strip():
        raise RuntimeError(f"claude rc={rc}: {(err or text)[-400:]}")
    return text.strip()


def run_bare(prompt: str, *, model: str = "sonnet", timeout: int = 900, cwd: Optional[Path] = None) -> str:
    """Text only: no built-in tools, no MCP servers, no saved session."""
    cmd = [claude_bin(), "-p", "--model", model, "--tools", "", "--strict-mcp-config", "--no-session-persistence",
           "--output-format", "text"] + extra_args()
    r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, cwd=str(cwd or Path.home()), **osdep.QUIET)
    if r.returncode != 0 or not r.stdout.strip():
        raise RuntimeError(f"claude rc={r.returncode}: {(r.stderr or r.stdout)[-400:]}")
    return r.stdout.strip()
