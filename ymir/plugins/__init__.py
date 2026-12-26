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

Plugins are listed as module names in YMIR_PLUGINS, comma-separated. A name with no dot is ymir.plugins.<name>.
Not set = DEFAULT. "none" = no plugins. A leading "+" keeps DEFAULT and adds the names after it.
A plugin that fails is logged and never stops a turn, a request or the worker.
"""
from __future__ import annotations

import importlib
import logging
import os
import threading
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Dict, List, Optional, Tuple

log = logging.getLogger("ymir")

DEFAULT: Tuple[str, ...] = ()
ROUTE_PREFIX = "/api/x/"                 # every plugin route lives under it, so a plugin cannot shadow a core route
METHODS = ("GET", "POST")

_lock = threading.Lock()
_loaded: Dict[Tuple[str, ...], List[ModuleType]] = {}
_schemas: set = set()


def configured() -> List[str]:
    raw = os.environ.get("YMIR_PLUGINS")
    if raw is None:
        names = list(DEFAULT)
    else:
        raw = raw.strip()
        keep = raw.startswith("+")
        names = (list(DEFAULT) if keep else []) + [n.strip() for n in raw.lstrip("+").split(",") if n.strip()]
        if not keep and [n.lower() for n in names] == ["none"]:
            names = []
    out: List[str] = []
    for n in names:
        mod = n if "." in n else f"ymir.plugins.{n}"
        if mod not in out:
            out.append(mod)
    return out


def load() -> List[ModuleType]:
    """The configured plugin modules, imported once per list. One that does not import is logged and left out."""
    names = tuple(configured())
    with _lock:
        mods = _loaded.get(names)
        if mods is None:
            mods = []
            for name in names:
                try:
                    mods.append(importlib.import_module(name))
                except Exception:  # noqa: BLE001
                    log.exception("plugin %s does not import", name)
            _loaded[names] = mods
        return list(mods)


def short(mod: ModuleType) -> str:
    """The name a plugin has in URLs: the last part of its module name."""
    return mod.__name__.rsplit(".", 1)[-1]


def _each(hook: str, args: tuple, kw: dict):
    for m in load():
        fn = getattr(m, hook, None)
        if not callable(fn):
            continue
        try:
            r = fn(*args, **kw)
        except Exception:  # noqa: BLE001
            log.exception("plugin %s: %s failed", m.__name__, hook)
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
        except Exception:  # noqa: BLE001
            log.exception("plugin %s: %s failed", m.__name__, hook)
            continue
        if r is not None:
            value = r
    return value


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
                log.error("plugin %s: a route is (method, path, fn), got %r", m.__name__, item)
                continue
            method = str(method).upper()
            if method not in METHODS or not str(path).startswith(ROUTE_PREFIX) or not callable(fn) \
                    or mark not in ("", "human") or len(item) > 4 or (method, path) in seen:
                log.error("plugin %s: route %s %s left out", m.__name__, method, path)
                continue
            seen.add((method, path))
            out.append((method, str(path), fn, mark == "human"))
    return out


def ui() -> List[str]:
    """The UI files of every plugin, as URLs relative to the page: static/plugins/<name>/<file>."""
    out: List[str] = []
    for m in load():
        for f in getattr(m, "UI", None) or []:
            if static_file(short(m), str(f)) is not None:
                out.append(f"static/plugins/{short(m)}/{f}")
            else:
                log.error("plugin %s: UI file %s is not in its STATIC folder", m.__name__, f)
    return out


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
