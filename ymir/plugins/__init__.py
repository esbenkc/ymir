"""Plugins: behaviour that hangs on general hooks in the core.

A plugin is a Python module. The core never names a plugin: it calls a hook, and every loaded plugin that defines
that name is called. A plugin defines any of these:

    def turn_start(c, turn) -> None     # the worker, just before the model call of one agent turn
    def turn_end(c, turn) -> None       # the worker, after the turn, also after a failed one
    def remembered(c, ctx) -> None      # the core stored one lesson from an agent's reply in its memory file
    def memory_text(text, *, c, agent) -> str      # filter: the memory block of an agent's prompt
    def prompt_parts(c, agent, job, trigger) -> List[str]   # extra blocks for an agent's prompt
    def tick(c) -> None                 # every 20 s on the worker's ticker thread
    ROUTES = [("GET" | "POST", "/api/x/<plugin>/...", fn)]  # fn(c, args) -> JSON; args = path + query + JSON body
    ROUTES = [("POST", "/api/x/<plugin>/...", fn, "human")] # only a request from the app window gets in (403 else)
    STATIC = Path(...)                  # a folder with the plugin's UI files, served at static/plugins/<name>/
    UI = ["name.css", "name.js"]        # files of STATIC that the page loads after the app's own script

`c` is a sqlite3 connection to the office database. A plugin keeps its own tables there: ensure(c, SCHEMA).

`turn` is one dict for both turn hooks: job (id), agent (handle), kind (reply | scheduled | watch | action),
trigger_msg, reply_msg, full_access, started. turn_end adds: ended, ok, error, msg_id (the posted message or None)
and trace (the path of the turn's trace file, or None). A plugin may keep its own keys in it between the two calls.

`ctx` of remembered: agent (handle), job, trigger (the message that started the turn, or None), lesson (the text),
line (the stored line), dropped (lines the core removed because the file was over its size), out (the parsed reply).

Which plugins run: every plugin is off until it is switched on. The list is kept in the office database and only
the app window can change it (POST /api/plugins, see switch()). YMIR_PLUGINS, when set, wins: module names,
comma-separated; a name with no dot is ymir.plugins.<name>; "none" = no plugins; a leading "+" adds to the list
in the database. Every change of what runs is an event (events()), also one that no window made: a plugin that
stops running without the window is said in #general.

A plugin that fails never stops a turn, a request or the worker. The failure is logged and kept (failures()), so
the page can say that a plugin did not run: "no row" must never mean "the plugin was broken".

ask(prompt) is one model call with no tools, for a plugin that needs a rewrite, a summary or a second check.
"""
from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import logging
import os
import pkgutil
import re
import sqlite3
import threading
import time
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Dict, List, Optional, Tuple

log = logging.getLogger("ymir")

DEFAULT: Tuple[str, ...] = ()            # on in an office that never chose: nothing
META_KEY = "plugins"                     # meta row: the names the window switched on, a JSON list
SEEN_KEY = "plugins_running"             # meta row: what ran at the last look, to see a change nobody announced
LIST_TTL_S = 2.0                         # the list in the database is read at most this often
SCHEMA = """
CREATE TABLE IF NOT EXISTS plugin_failures(
  plugin TEXT NOT NULL, hook TEXT NOT NULL, error TEXT NOT NULL,
  first REAL NOT NULL, last REAL NOT NULL, n INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY(plugin, hook, error)
);
CREATE TABLE IF NOT EXISTS plugin_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, plugin TEXT NOT NULL,
  op TEXT NOT NULL,                      -- on | off
  how TEXT NOT NULL                      -- app (the window) | env (YMIR_PLUGINS) | unknown (the list changed and
);                                       -- no window did it)
"""
ROUTE_PREFIX = "/api/x/"                 # every plugin route lives under it, so a plugin cannot shadow a core route
METHODS = ("GET", "POST")

_lock = threading.Lock()
_loaded: Dict[Tuple[str, ...], List[ModuleType]] = {}
_schemas: set = set()
_listed: Dict[str, Any] = {"at": 0.0, "home": "", "names": []}
# What this process itself saw and did, per office folder. A shell can edit the database; it cannot edit this.
_broken: Dict[str, str] = {}             # module name -> the error of its import that failed
_said: set = set()                       # (home, name) of a plugin that did not import and that watch() has said
_same: set = set()                       # the homes whose worker is a thread of the server's process
_ran: Dict[str, Dict[str, Any]] = {}     # home -> {"names": what ran at this process's last look, "at": when}
_mine: Dict[str, set] = {}               # home -> {(name, op)} that the window switched through this process since
_warned: set = set()


def _store():
    from .. import store
    return store


def listed(c: Any = None) -> List[str]:
    """The names switched on in the office database (short names). Read at most every LIST_TTL_S."""
    store = _store()
    home = str(store.home())
    now = time.time()
    if c is None and _listed["home"] == home and now - _listed["at"] < LIST_TTL_S:
        return list(_listed["names"])
    own = c is None
    try:
        if own:
            if not store.db_path().exists():
                return list(DEFAULT)
            c = store.connect()
        r = c.execute("SELECT v FROM meta WHERE k=?", (META_KEY,)).fetchone()
        names = json.loads(r[0]) if r else list(DEFAULT)
        names = [str(n) for n in names] if isinstance(names, list) else list(DEFAULT)
    except (sqlite3.Error, ValueError, OSError):
        names = list(_listed["names"]) if _listed["home"] == home else list(DEFAULT)
    finally:
        if own and c is not None:
            c.close()
    _listed.update(at=now, home=home, names=names)
    return list(names)


def configured() -> List[str]:
    raw = os.environ.get("YMIR_PLUGINS")
    if raw is None:
        names = listed()
    else:
        raw = raw.strip()
        keep = raw.startswith("+")
        names = (listed() if keep else []) + [n.strip() for n in raw.lstrip("+").split(",") if n.strip()]
        if not keep and [n.lower() for n in names] == ["none"]:
            names = []
    out: List[str] = []
    for n in names:
        mod = n if "." in n else f"ymir.plugins.{n}"
        if mod not in out:
            out.append(mod)
    return out


def taken(name: str) -> bool:
    """A module of this package cannot have the name of something this file defines (ask, call, switch, watch,
    broken ...): Python sets an imported submodule as an attribute of its package, so the plugin would replace
    that function for every caller."""
    short_name_ = name.rsplit(".", 1)[-1]
    if "." in name and name.rsplit(".", 1)[0] != __name__:
        return False
    got = globals().get(short_name_)
    return got is not None and not (isinstance(got, ModuleType) and got.__name__ == f"{__name__}.{short_name_}")


def load() -> List[ModuleType]:
    """The configured plugin modules, imported once per list. One that does not import is logged and left out;
    its error is kept in broken() and watch() says it."""
    names = tuple(configured())
    with _lock:
        mods = _loaded.get(names)
        if mods is None:
            mods = []
            for name in names:
                if taken(name):                   # never imported: it would replace a function of this file
                    _broken[name] = "name_taken: a plugin cannot have the name of a function of the plugin layer"
                    continue
                try:
                    mods.append(importlib.import_module(name))
                    _broken.pop(name, None)
                except Exception as e:  # noqa: BLE001
                    log.exception("plugin %s does not import", name)
                    _broken[name] = f"{type(e).__name__}: {' '.join(str(e).split())}"[:300]
            _loaded[names] = mods
        return list(mods)


def broken() -> Dict[str, str]:
    """The configured plugins that did not import: {short name: the error}. They are on the list and do not run."""
    load()
    return {short_name(n): _broken[n] for n in configured() if n in _broken}


def short(mod: ModuleType) -> str:
    """The name a plugin has in URLs: the last part of its module name."""
    return mod.__name__.rsplit(".", 1)[-1]


def _failed(m: ModuleType, hook: str, e: BaseException, args: tuple, kw: dict) -> None:
    """Log one failure of a plugin and keep it for failures(). The same failure again is counted, not added."""
    log.exception("plugin %s: %s failed", m.__name__, hook)
    c = next((a for a in list(args) + list(kw.values()) if isinstance(a, sqlite3.Connection)), None)
    own = c is None
    try:
        if own:
            c = _store().connect()
        ensure(c, SCHEMA)
        now = time.time()
        err = f"{type(e).__name__}: {' '.join(str(e).split())}"[:300]
        c.execute("INSERT INTO plugin_failures(plugin,hook,error,first,last,n) VALUES(?,?,?,?,?,1) "
                  "ON CONFLICT(plugin,hook,error) DO UPDATE SET last=excluded.last, n=n+1",
                  (short(m), hook, err, now, now))
    except Exception:  # noqa: BLE001  (noting a failure must not be the next failure)
        log.exception("plugin failure not kept")
    finally:
        if own and c is not None:
            c.close()


def _each(hook: str, args: tuple, kw: dict):
    for m in load():
        fn = getattr(m, hook, None)
        if not callable(fn):
            continue
        try:
            r = fn(*args, **kw)
        except Exception as e:  # noqa: BLE001
            _failed(m, hook, e, args, kw)
            continue
        if r is not None:
            yield r


def call(hook: str, *args: Any, **kw: Any) -> List[Any]:
    """Call `hook` in every plugin that has it. Returns the results that are not None. Never raises."""
    return list(_each(hook, args, kw))


def first(hook: str, *args: Any, **kw: Any) -> Any:
    """The first answer to `hook` that is not None, or None. Never raises."""
    for r in _each(hook, args, kw):
        return r
    return None


def pipe(hook: str, value: Any, **kw: Any) -> Any:
    """Pass `value` through `hook` of every plugin that has it, in order. A plugin that fails or returns None
    leaves the value as it was."""
    for m in load():
        fn = getattr(m, hook, None)
        if not callable(fn):
            continue
        try:
            r = fn(value, **kw)
        except Exception as e:  # noqa: BLE001
            _failed(m, hook, e, (), kw)
            continue
        if r is not None:
            value = r
    return value


def failures(c: Any, limit: int = 50) -> List[Dict[str, Any]]:
    """The kept failures, newest first: {plugin, hook, error, first, last, n}."""
    ensure(c, SCHEMA)
    return [dict(r) for r in c.execute("SELECT * FROM plugin_failures ORDER BY last DESC LIMIT ?", (int(limit),))]


# ---------------------------------------------------------------- which plugins run

def available(name: str) -> bool:
    """A name the window can switch on: a module in this package (never a dotted name from the request)."""
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", name or "") or taken(name):
        return False
    try:
        return importlib.util.find_spec(f"{__name__}.{name}") is not None
    except (ImportError, ValueError):
        return False


def shipped() -> List[str]:
    """The plugins that ship with the package: its modules that define a hook, a route or a UI file. A new one
    comes with a release, not at run time. The files are READ, never imported: the code of a plugin that is off
    does not run for this list, and a plugin whose file is broken is still on it."""
    out = []
    for m in pkgutil.iter_modules(__path__):
        if m.name.startswith("_") or m.ispkg or taken(m.name):
            continue
        try:
            src = (Path(__file__).parent / f"{m.name}.py").read_text(encoding="utf-8")
        except OSError:
            continue
        try:
            names = set()
            for node in ast.parse(src).body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    names.add(node.name)
                elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                    for t in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                        if isinstance(t, ast.Name):
                            names.add(t.id)
            if names & set(HOOKS):
                out.append(m.name)
        except SyntaxError:                       # it does not parse: listed when its text has a hook's name
            if any(re.search(r"^(?:def\s+)?" + h + r"\b", src, re.M) for h in HOOKS):
                out.append(m.name)
    return sorted(out)


def _event(c: Any, plugin: str, op: str, how: str) -> None:
    c.execute("INSERT INTO plugin_events(ts,plugin,op,how) VALUES(?,?,?,?)", (time.time(), plugin, op, how))


def text(slot: str, **vars: Any) -> str:
    """One sentence that the server itself posts, from strings.json next to this file. {name} parts are filled.
    A slot with no text yet shows as [its id] with the values after it."""
    try:
        got = json.loads((Path(__file__).parent / "strings.json").read_text(encoding="utf-8")).get(slot) or ""
    except (OSError, ValueError):
        got = ""
    if not got:
        return f"[{slot}] " + " ".join(str(v) for v in vars.values())
    for k, v in vars.items():
        got = got.replace("{" + k + "}", str(v))
    return got


def _say(c: Any, plugin: str, how: str) -> None:
    """A plugin stopped running and no window did it: a line in #general, so it is not a silent change. The
    sentence is the slot plugins.off (values: name, how = env | unknown)."""
    store = _store()
    store.post(c, text=text("plugins.off", name=plugin, how=how), author="system", author_kind="system",
               route_jobs=False, meta={"plugin_off": plugin, "how": how})


def switch(c: Any, name: str, on: bool) -> Dict[str, Any]:
    """Switch one plugin on or off in the office database. The server calls this for the app window only."""
    if not available(name):
        raise ValueError("unknown_plugin")
    ensure(c, SCHEMA)
    names = listed(c)
    if on != (name in names):
        names = sorted(set(names) | {name}) if on else [n for n in names if n != name]
        c.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                  (META_KEY, json.dumps(names)))
        _event(c, name, "on" if on else "off", "app")
        _mine.setdefault(str(_store().home()), set()).add((name, "on" if on else "off"))
        _listed["at"] = 0.0
        if os.environ.get("YMIR_PLUGINS") is None:        # what runs changed, and the window did it
            c.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                      (SEEN_KEY, json.dumps(sorted(names))))
    return status(c)


def short_name(mod: str) -> str:
    return mod.rsplit(".", 1)[-1]


def watch(c: Any) -> List[Dict[str, Any]]:
    """Compare what runs now with what ran at the last look. A change that no window made is an event with how =
    env (YMIR_PLUGINS is set) or unknown, and a plugin that went off that way is said in #general. The worker
    calls this at start and on its ticker.

    What RUNS is compared, not what is listed: a plugin that is on the list and whose file does not import does
    not run. That is an off event too (how = unknown), with the line in #general and the import error kept as a
    failure (hook "import"), once per process.

    "The last look" is this process's own memory. The row in the database (SEEN_KEY) is used only for the first
    look of a process: a program that sets both the list and that row cannot make a running worker forget what
    ran. A switch by the window is known from this process's memory. Only when the server is another process
    (`ymir worker` next to `ymir serve`) is an 'app' event that is newer than the last look taken as the window's;
    there a program that writes the database can forge that event (a stated limit)."""
    ensure(c, SCHEMA)
    home = str(_store().home())
    listed(c)                                     # the list as it is NOW, not as it was up to LIST_TTL_S ago
    now_on = sorted(short(m) for m in load())
    bad = broken()
    mem = _ran.get(home)
    if mem is None:
        r = c.execute("SELECT v FROM meta WHERE k=?", (SEEN_KEY,)).fetchone()
        try:
            before, since = (sorted(json.loads(r[0])) if r else None), 0.0
        except ValueError:
            before, since = None, 0.0
    else:
        before, since = mem["names"], mem["at"]
    mine = _mine.pop(home, set())
    _ran[home] = {"names": now_on, "at": time.time()}
    c.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
              (SEEN_KEY, json.dumps(now_on)))
    how = "env" if os.environ.get("YMIR_PLUGINS") is not None else "unknown"
    out = []
    for name in sorted(set(before or []) ^ set(now_on)) if before is not None else []:
        op = "on" if name in now_on else "off"
        if name in bad:
            continue                              # said below, with its own reason
        if (name, op) in mine or (home not in _same and mem is not None and c.execute(
                "SELECT 1 FROM plugin_events WHERE plugin=? AND op=? AND how='app' AND ts>=?",
                (name, op, since)).fetchone()):
            continue                              # the window did it
        _event(c, name, op, how)
        if op == "off":
            _say(c, name, how)
        out.append({"plugin": name, "op": op, "how": how})
    for name, err in sorted(bad.items()):
        if (home, name) in _said:
            continue
        _said.add((home, name))
        now = time.time()
        c.execute("INSERT INTO plugin_failures(plugin,hook,error,first,last,n) VALUES(?,?,?,?,?,1) "
                  "ON CONFLICT(plugin,hook,error) DO UPDATE SET last=excluded.last, n=n+1", (name, "import", err, now, now))
        _event(c, name, "off", "unknown")
        _say(c, name, "unknown")
        out.append({"plugin": name, "op": "off", "how": "unknown", "error": err})
    return out


def events(c: Any, limit: int = 50) -> List[Dict[str, Any]]:
    ensure(c, SCHEMA)
    return [dict(r) for r in c.execute("SELECT * FROM plugin_events ORDER BY id DESC LIMIT ?", (int(limit),))]


def status(c: Any) -> Dict[str, Any]:
    """What the page needs: what runs, what the window switched on, whether the environment decides, the last
    events and the kept failures. broken = on the list and not running: the file does not import ({name: error})."""
    return {"running": sorted(short(m) for m in load()), "listed": listed(c), "shipped": shipped(),
            "broken": broken(), "env": os.environ.get("YMIR_PLUGINS") is not None, "events": events(c),
            "failures": failures(c)}


# ---------------------------------------------------------------- one model call for a plugin

def ask(prompt: str, *, model: str = "", timeout: int = 120, tag: str = "ymir.plugin") -> str:
    """One model call with no tools, no MCP servers and no saved session: the host's own model (the Claude
    driver). tag names the call for logs and for the mock driver in tests."""
    from .. import llm
    return llm.run(prompt, tag=tag, model=model or "sonnet", timeout=timeout, bare=True)


def routes() -> List[Tuple[str, str, Callable[..., Any], bool]]:
    """(method, path, fn, human-only) of every plugin. A route outside /api/x/, with another method, with a mark
    that is not "human", or a path taken twice is logged and left out."""
    out: List[Tuple[str, str, Callable[..., Any], bool]] = []
    seen: set = set()
    for m in load():
        for item in getattr(m, "ROUTES", None) or []:
            try:
                method, path, fn = item[:3]
                mark = item[3] if len(item) > 3 else ""
            except (TypeError, ValueError):
                if (m.__name__, repr(item)) not in _warned:
                    _warned.add((m.__name__, repr(item)))
                    log.error("plugin %s: a route is (method, path, fn), got %r", m.__name__, item)
                continue
            method = str(method).upper()
            if method not in METHODS or not str(path).startswith(ROUTE_PREFIX) or not callable(fn) \
                    or mark not in ("", "human") or len(item) > 4 or (method, path) in seen:
                if (m.__name__, method, path) not in _warned:          # said once, not at every request
                    _warned.add((m.__name__, method, path))
                    log.error("plugin %s: route %s %s left out", m.__name__, method, path)
                continue
            seen.add((method, path))
            out.append((method, str(path), fn, mark == "human"))
    return out


def match(method: str, path: str) -> Optional[Tuple[Callable[..., Any], bool, Dict[str, str]]]:
    """The route of a running plugin for one request: (fn, human-only, the {name} parts of the path) or None."""
    for m, pattern, fn, human in routes():
        if m != method.upper():
            continue
        rx = "".join(f"(?P<{part[1:-1]}>[^/]+)" if part.startswith("{") else re.escape(part)
                     for part in re.split(r"(\{[a-z_]+\})", pattern))
        got = re.fullmatch(rx, path)
        if got:
            return fn, human, got.groupdict()
    return None


SHARED = ("mk.css", "switch.css", "switch.js", "switch.strings.json")
# mk.css: the mark that every plugin's UI draws (one look). switch.*: the page part where the person switches
# plugins on and off; it is on the page always, also when no plugin runs (ALWAYS), or nothing could be switched on.
ALWAYS = ("switch.css", "switch.js")
HOOKS = ("turn_start", "turn_end", "remembered", "memory_text", "prompt_parts", "tick", "ROUTES", "UI")


def shared_file(rel: str) -> Optional[Path]:
    """A shared UI file of the plugins, served at static/plugins/<file>; None for every other name."""
    path = Path(__file__).parent / rel
    return path if rel in SHARED and path.is_file() else None


def ui() -> List[str]:
    """The UI files of every plugin, as URLs relative to the page: static/plugins/<name>/<file>. When a plugin
    has a UI file, the shared files (static/plugins/<file>) come first."""
    out: List[str] = []
    for m in load():
        for f in getattr(m, "UI", None) or []:
            if static_file(short(m), str(f)) is not None:
                out.append(f"static/plugins/{short(m)}/{f}")
            else:
                log.error("plugin %s: UI file %s is not in its STATIC folder", m.__name__, f)
    marks = [f"static/plugins/{f}" for f in SHARED if f not in ALWAYS and f.endswith((".css", ".js")) and out and shared_file(f)]
    return marks + [f"static/plugins/{f}" for f in ALWAYS if shared_file(f)] + out


def static_file(name: str, rel: str) -> Optional[Path]:
    """The file `rel` in the STATIC folder of the plugin called `name`; None when there is no such file there."""
    for m in load():
        root = getattr(m, "STATIC", None)
        if short(m) != name or not root:
            continue
        root = Path(root).resolve()
        path = (root / rel).resolve()
        if root in path.parents and path.is_file() and not any(p.startswith(".") for p in Path(rel).parts):
            return path
    return None


def ui_tags() -> str:
    """The <link> and <script> tags for ui(), for the end of the page's body."""
    tags = []
    for url in ui():
        if url.endswith(".css"):
            tags.append(f'<link rel="stylesheet" href="{url}">')
        elif url.endswith(".js"):
            tags.append(f'<script src="{url}"></script>')
    return "\n".join(tags)


def ensure(c: Any, schema: str) -> None:
    """Create a plugin's tables once per database file and process (CREATE TABLE IF NOT EXISTS ...)."""
    row = c.execute("PRAGMA database_list").fetchone()
    key = (row[2] if row else "", schema)
    if key in _schemas:
        return
    with _lock:
        if key not in _schemas:
            c.executescript(schema)
            _schemas.add(key)


def reset() -> None:
    """Forget what was loaded (tests switch YMIR_PLUGINS and the home folder)."""
    with _lock:
        _loaded.clear()
        _schemas.clear()
        _warned.clear()
        _listed.update(at=0.0, home="", names=[])


def forget() -> None:
    """Forget what this process saw run (tests that play a new process)."""
    _ran.clear()
    _mine.clear()
    _said.clear()
    _same.clear()
    _broken.clear()


def same_process() -> None:
    """The worker runs as a thread of the server's process (`ymir serve`, the desktop app). Then a switch by the
    window is in this process's memory, and watch() takes nothing else as proof of one."""
    _same.add(str(_store().home()))
