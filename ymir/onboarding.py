"""The first run of the desktop app: four rows on one screen, each todo, done or skipped.

    demo    open the demo office (a second local server with scripted agents; nothing leaves the machine)
    model   Claude Code found and signed in (a probe with no model turn)
    you     your name, and optionally a few lines about you (settings.json, ABOUT_ME.md)
    first   the first message in the real office

State: YMIR_HOME/onboarding.json (never a secret). The rows have no order, so skip and resume are one mechanism.
Only the desktop app shows it (YMIR_DESKTOP=1): an office served with `ymir serve` behaves as before.

Sign-in: Ymir starts the user's own unmodified `claude auth login` with stdin closed and then asks
`claude auth status --json` again. Nothing typed for the sign-in passes through Ymir: no password, no token, no
code, and nothing token-like is stored under YMIR_HOME.
"""
from __future__ import annotations

import json
import logging
import os
import shlex
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import llm, osdep, store, stream

log = logging.getLogger("ymir.onboarding")
STEPS = ("demo", "model", "you", "first")
STATES = ("todo", "done", "skipped")
V = 1
PROBE_TIMEOUT_S = 10
LOGIN_LIMIT_S = 300
MARKER = ".ymir-demo"
_lock = threading.RLock()
_probe: Dict[str, Any] = {}
_login: Dict[str, Any] = {"proc": None, "started": None, "ended": None}
_demo: Dict[str, Any] = {"proc": None, "url": None, "dir": None}


def enabled() -> bool:
    return bool(os.environ.get("YMIR_DESKTOP"))


def path() -> Path:
    return store.home() / "onboarding.json"


# ---------------------------------------------------------------- the state file

def _office_used(c) -> bool:
    return c.execute("SELECT 1 FROM messages WHERE author_kind='human' LIMIT 1").fetchone() is not None


def _fresh(c) -> Dict[str, Any]:
    """An office that already has your messages (an upgrade from the command line) needs no first run."""
    used = _office_used(c)
    now = time.time()
    return {"v": V, "started": now, "finished": now if used else None,
            "steps": {s: {"state": "done" if used else "todo", "at": now if used else None} for s in STEPS}}


def _valid(d: Any) -> bool:
    return (isinstance(d, dict) and d.get("v") == V and isinstance(d.get("steps"), dict)
            and all(isinstance(d["steps"].get(s), dict) and d["steps"][s].get("state") in STATES for s in STEPS))


def save(d: Dict[str, Any]) -> None:
    tmp = path().with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    osdep.replace(tmp, path())


def load(c) -> Dict[str, Any]:
    with _lock:
        p = path()
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if _valid(d):
                return d
            raise ValueError("not an onboarding file of this version")
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            bak = p.with_name(p.name + ".bak")
            try:
                os.replace(p, bak)
            except OSError:
                pass
            log.warning("onboarding.json is unreadable (%s): kept as %s, starting from the office state", e, bak.name)
        d = _fresh(c)
        save(d)
        return d


def _set(d: Dict[str, Any], step: str, state: str) -> bool:
    if d["steps"][step]["state"] == state:
        return False
    d["steps"][step] = {"state": state, "at": time.time() if state != "todo" else None}
    d["finished"] = time.time() if all(d["steps"][s]["state"] != "todo" for s in STEPS) else None
    return True


def step(c, name: str, action: str) -> Dict[str, Any]:
    """A row's button: done, skip or reopen. The step `office` with `done` notes that the user went on to the
    office with rows still open: the next start then opens the office (with the bar), not the first-run screen."""
    with _lock:
        d = load(c)
        if (name, action) == ("office", "done"):
            d["office"] = d.get("office") or time.time()
            save(d)
        elif name not in STEPS or action not in ("done", "skip", "reopen"):
            raise ValueError("unknown step or action")
        elif _set(d, name, {"done": "done", "skip": "skipped", "reopen": "todo"}[action]):
            save(d)
    return view(c)


# ---------------------------------------------------------------- the model row: a probe with no model turn

def _run(cmd: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          stdin=subprocess.DEVNULL, timeout=PROBE_TIMEOUT_S, **osdep.QUIET)


def probe() -> Dict[str, Any]:
    """Find Claude Code and ask it whether it is signed in. Reads only `loggedIn` and `authMethod` of its answer.
    States: ready | signed_out | missing | error. Every place tried is in the result and in the log."""
    tried: List[Dict[str, str]] = []
    found: Optional[str] = None
    version = ""
    for place in stream.claude_places():
        if not Path(place).is_file():
            tried.append({"path": place, "result": "no file"})
            continue
        try:
            out = _run([place, "--version"]).stdout.strip()
        except (OSError, subprocess.SubprocessError) as e:
            tried.append({"path": place, "result": f"did not run: {type(e).__name__}"})
            continue
        if "Claude Code" not in out:
            tried.append({"path": place, "result": "not Claude Code"})
            continue
        tried.append({"path": place, "result": "found"})
        found, version = place, out.split()[0] if out else ""
        break
    res: Dict[str, Any] = {"state": "missing", "bin": found, "version": version, "auth": None, "tried": tried,
                           "git": bool(shutil.which("git")) if osdep.WINDOWS else None, "at": time.time()}
    if found:
        try:
            r = _run([found, "auth", "status", "--json"])
            ans = json.loads(r.stdout)
            signed = ans.get("loggedIn") is True and r.returncode == 0
            res.update(state="ready" if signed else "signed_out", auth=ans.get("authMethod") if signed else None)
        except (OSError, ValueError, AttributeError, subprocess.SubprocessError) as e:
            res.update(state="error", error=type(e).__name__)
    log.info("model probe: %s (%s); tried %s", res["state"], found or "no Claude Code",
             "; ".join(f"{t['path']} = {t['result']}" for t in tried))
    with _lock:
        _probe.clear()
        _probe.update(res)
    return res


def last_probe() -> Dict[str, Any]:
    return dict(_probe) or probe()


_probing = threading.Lock()


def probe_soon() -> None:
    """The first probe, off the caller's thread: the window must not wait for Claude Code to answer."""
    def run() -> None:
        try:
            if not _probe:
                probe()
        finally:
            _probing.release()
    if _probing.acquire(blocking=False):
        threading.Thread(target=run, name="probe", daemon=True).start()


def model_ready() -> bool:
    """May the worker start a turn? Outside the desktop app and with the mock driver: always. In the app: only when
    the last probe found a signed-in Claude Code, so a message sent before that waits in the queue."""
    if not enabled() or llm.is_mock():
        return True
    return last_probe().get("state") == "ready"


def login(how: str = "browser") -> Dict[str, Any]:
    """Start Claude Code's own sign-in. browser: `claude auth login` with stdin closed (Anthropic's page opens in the
    system browser). terminal: the same command in a terminal window, for the case the browser cannot finish."""
    binary = last_probe().get("bin")
    if not binary:
        raise ValueError("Claude Code is not installed")
    with _lock:
        if _login["proc"] is not None and _login["proc"].poll() is None:
            return {"started": False, "running": True}
        if how == "terminal":
            if osdep.WINDOWS:
                subprocess.Popen(["cmd", "/c", "start", "", "cmd", "/k", binary, "auth", "login"])
            else:
                script = store.home() / "sign-in.command"
                script.write_text(f'#!/bin/sh\nexec "{binary}" auth login\n', encoding="utf-8")
                script.chmod(0o700)
                subprocess.Popen(["open", str(script)])
            return {"started": True, "running": False, "terminal": True}
        # Nothing the sign-in prints is kept (it prints the authorize link): only that it ran, and how it ended.
        p = subprocess.Popen([binary, "auth", "login"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, **osdep.QUIET)
        _login.update(proc=p, started=time.time(), ended=None)
        log.info("sign-in: started Claude Code's own `auth login` (pid %d)", p.pid)

    def watch() -> None:
        try:
            code: Any = p.wait(LOGIN_LIMIT_S)
        except subprocess.TimeoutExpired:
            p.kill()
            code = f"none (stopped after {LOGIN_LIMIT_S} s)"
        _login["ended"] = time.time()
        log.info("sign-in: `auth login` ended after %.0f s, exit %s", _login["ended"] - _login["started"], code)
        probe()
    threading.Thread(target=watch, name="sign-in", daemon=True).start()
    return {"started": True, "running": True}


# ---------------------------------------------------------------- the you row

def about_file() -> Path:
    return store.home() / "ABOUT_ME.md"


def profile(name: str, about: Optional[str] = None) -> None:
    name = " ".join(str(name or "").split())[:40]
    if not name:
        raise ValueError("a name is needed")
    p = store.home() / "settings.json"
    d = dict(store.settings(), user=name)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    osdep.replace(tmp, p)
    if about is not None and about.strip():
        f, text = about_file(), about.strip()[:20000] + "\n"
        old = f.read_text(encoding="utf-8") if f.is_file() else None
        if old is not None and old != text:      # the file may be older than the app and written by hand: keep it
            f.with_name(f"{f.name}.bak-{time.strftime('%Y-%m-%d-%H%M%S')}").write_text(old, encoding="utf-8")
        if old != text:
            f.write_text(text, encoding="utf-8")


# ---------------------------------------------------------------- the demo row

def _demo_dir() -> Path:
    """YMIR_HOME/demo, or demo-2.. when a folder of that name is not ours (no marker file): never touch it."""
    for i in range(1, 50):
        d = store.home() / ("demo" if i == 1 else f"demo-{i}")
        if not d.exists() or (d / MARKER).is_file():
            return d
    raise OSError("no free demo folder")


def demo_stop() -> None:
    with _lock:
        p, d = _demo["proc"], _demo["dir"]
        _demo.update(proc=None, url=None, dir=None)
    if p is not None and p.poll() is None:
        p.terminate()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(5)
    if d is not None and (d / MARKER).is_file():
        shutil.rmtree(d, ignore_errors=True)


def demo_start() -> str:
    """The demo office as a child process on a free port, in its own folder. Returns its URL."""
    with _lock:
        if _demo["proc"] is not None and _demo["proc"].poll() is None:
            return _demo["url"]
    demo_stop()
    d = _demo_dir()
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    (d / MARKER).write_text("the demo office of the Ymir app; deleted when the demo closes\n", encoding="utf-8")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith("YMIR_")}
    env["YMIR_PARENT_PID"] = str(os.getpid())
    out = open(store.home() / "demo.log", "w", encoding="utf-8")
    more = shlex.split(os.environ.get("YMIR_DEMO_ARGS", ""))     # e.g. --fast, or --seed for a test that cannot wait
    p = subprocess.Popen(osdep.cli_cmd() + ["demo", "--home", str(d), "--port", str(port), "--no-open"] + more, env=env,
                         stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, cwd=str(store.home()),
                         **osdep.QUIET)
    out.close()
    url = f"http://127.0.0.1:{port}/"
    end = time.time() + 30
    while time.time() < end and p.poll() is None:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.1)
    if p.poll() is not None:
        raise OSError(f"the demo office did not start (exit {p.returncode}; see demo.log)")
    with _lock:
        _demo.update(proc=p, url=url, dir=d)
    log.info("demo office on %s in %s (pid %d)", url, d, p.pid)
    return url


# ---------------------------------------------------------------- what the page shows

def view(c) -> Dict[str, Any]:
    """The state file plus what can be seen without asking the user: a signed-in model and a first message make
    their rows done by themselves. Outside the desktop app: nothing to show, and no state file is made."""
    if not enabled():
        return {"show": False, "start": "office", "todo": 0, "model_waits": False}
    with _lock:
        d = load(c)
        changed = False
        pr = dict(_probe)
        if not pr:
            pr = {"state": "checking"}
            probe_soon()
        if d["steps"]["model"]["state"] == "todo" and pr.get("state") == "ready":
            changed |= _set(d, "model", "done")
        if d["steps"]["first"]["state"] == "todo" and _office_used(c):
            changed |= _set(d, "first", "done")
        if changed:
            save(d)
    todo = [s for s in STEPS if d["steps"][s]["state"] == "todo"]
    running = _login["proc"] is not None and _login["proc"].poll() is None
    try:
        about = about_file().read_text(encoding="utf-8")[:20000]
    except OSError:
        about = ""
    show = bool(todo)
    return {"show": show, "start": "welcome" if show and not d.get("office") else "office",
            "todo": len(todo), "steps": d["steps"], "finished": d["finished"],
            "probe": {k: pr.get(k) for k in ("state", "bin", "version", "auth", "git", "at")},
            "login": {"running": running, "started": _login["started"], "ended": _login["ended"]},
            "demo": {"url": _demo["url"] if _demo["proc"] is not None and _demo["proc"].poll() is None else None},
            "user": str(store.settings().get("user") or ""), "about": about,
            "model_waits": not llm.is_mock() and pr.get("state") not in ("ready", "checking")}
