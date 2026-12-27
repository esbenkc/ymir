"""A "new version" notice for the desktop app. Installation requires a separate request (selfupdate.py).

    GET /api/update -> {"on": true, "current": "0.1.0", "latest": "0.1.1", "newer": true, "url": "https://github.com/..."}

The feed is one JSON document with `tag_name` (the shape of GitHub's releases/latest). Default:
https://api.github.com/repos/esbenkc/ymir/releases/latest. YMIR_UPDATE_FEED points at another feed (a test, a mirror).

- On in the desktop app (YMIR_DESKTOP), off for `ymir serve`. Off for good: "update_check": false in
  YMIR_HOME/settings.json. YMIR_UPDATE_CHECK=1 turns it on, =0 turns it off, whatever the file says.
- The request carries nothing but the version in the User-Agent. One check per 6 hours; the answer is kept in
  YMIR_HOME/update.json, so a restart asks nobody. The check runs in the background: the first answer may say "not
  checked yet", and a start never waits for the network.
- No release yet (404), no network, a broken feed: no notice and one log line. Nothing is shown to the user.
- The feed can say that a version exists. It cannot send the user anywhere: the app reads only the tag and builds
  the link itself, github.com/esbenkc/ymir/releases/tag/<tag>. The feed's own "html_url" is not read.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlsplit

from . import osdep, store

FEED = "https://api.github.com/repos/esbenkc/ymir/releases/latest"
RELEASES = "https://github.com/esbenkc/ymir/releases"
EVERY_S = 6 * 3600
TIMEOUT_S = 5
MAX_BYTES = 256 * 1024
LOCAL = ("127.0.0.1", "localhost", "::1")
log = logging.getLogger("ymir.update")
_lock = threading.Lock()
_running = False


def enabled() -> bool:
    v = (os.environ.get("YMIR_UPDATE_CHECK") or "").strip()
    if v in ("0", "1"):
        return v == "1"
    if store.settings().get("update_check") is False:
        return False
    return bool(os.environ.get("YMIR_DESKTOP"))


def feed_url() -> str:
    return (os.environ.get("YMIR_UPDATE_FEED") or FEED).strip()


def current() -> str:
    from .cli import version
    return version()


def parse(v: Any) -> Optional[Tuple[int, ...]]:
    """'v0.1.1' -> (0, 1, 1). None for anything that is not plain dotted numbers (a pre-release never counts as newer)."""
    m = re.fullmatch(r"v?(\d+(?:\.\d+){0,3})", v.strip(), re.ASCII) if isinstance(v, str) else None
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def newer(latest: str, now: str) -> bool:
    a, b = parse(latest), parse(now)
    if a is None or b is None:
        return False
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def page(tag: Any) -> str:
    """The release page of a tag. Built here from the checked tag (digits, dots, an optional v), never taken from the
    feed: a link in a feed can hide '..' or an encoded path that a browser resolves to another place."""
    if parse(tag) is None:
        raise ValueError("not a plain version tag")
    return f"{RELEASES}/tag/{tag.strip()}"


def _file():
    return store.home() / "update.json"


def _read() -> Dict[str, Any]:
    try:
        d = json.loads(_file().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(d: Dict[str, Any]) -> None:
    tmp = _file().with_suffix(".tmp")
    tmp.write_text(json.dumps(d), encoding="utf-8")
    osdep.replace(tmp, _file())


def fetch(url: str) -> Dict[str, Any]:
    """One request. Returns {"latest", "url"} or {"error"}; never raises."""
    u = urlsplit(url)
    if u.scheme != "https" and not (u.scheme == "http" and u.hostname in LOCAL):
        return {"error": "feed must be https (http only on this machine)"}
    req = urllib.request.Request(url, headers={"User-Agent": f"ymir/{current()}", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S, context=osdep.tls_context()) as r:
            body = r.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"error": "no release (404)", "none": True}
        return {"error": f"HTTP {e.code}"}
    except (OSError, ValueError) as e:                    # URLError, timeouts, refused, DNS
        return {"error": f"{type(e).__name__}: {getattr(e, 'reason', e)}"}
    if len(body) > MAX_BYTES:
        return {"error": "feed larger than 256 kB"}
    try:
        d = json.loads(body.decode("utf-8"))
        tag = d["tag_name"]
    except (ValueError, KeyError, TypeError):
        return {"error": "feed is not a JSON object with tag_name"}
    if not isinstance(tag, str):
        return {"error": "feed is not a JSON object with tag_name"}
    if d.get("draft") or d.get("prerelease") or parse(tag) is None:
        return {"error": f"feed names no plain release ({tag[:40]!r})", "none": True}
    return {"latest": tag.strip().lstrip("v"), "tag": tag.strip()}


def check_now() -> Dict[str, Any]:
    """Ask the feed and keep the answer. One log line per outcome that is not a plain answer."""
    got = fetch(feed_url())
    feed = "local" if urlsplit(feed_url()).hostname in LOCAL else "remote"
    d = {"checked": time.time(), "for": current(), "feed": feed_url(), **got}
    if "error" in got:
        if got.get("none"):
            log.info("update check: %s (feed=%s)", got["error"], feed)
        else:
            log.warning("update check failed: %s (feed=%s)", got["error"], feed)
    else:
        log.info("update check: latest %s, this is %s (feed=%s)", got["latest"], current(), feed)
    _write(d)
    return d


def _fresh(d: Dict[str, Any]) -> bool:
    return (d.get("for") == current() and d.get("feed") == feed_url()
            and isinstance(d.get("checked"), (int, float)) and 0 <= time.time() - d["checked"] < EVERY_S)


def _background() -> None:
    global _running
    try:
        check_now()
    except Exception:  # a notice is never worth a crash
        log.exception("update check failed: unexpected error")
    finally:
        with _lock:
            _running = False


def view() -> Dict[str, Any]:
    """What the UI asks for. Starts a background check when the kept answer is older than 6 hours."""
    global _running
    if not enabled():
        return {"on": False, "newer": False}
    d = _read()
    if not _fresh(d):
        with _lock:
            start = not _running
            _running = _running or start
        if start:
            threading.Thread(target=_background, name="update-check", daemon=True).start()
        if d.get("for") != current() or d.get("feed") != feed_url():
            d = {}                                         # an answer for another version or feed says nothing now
    latest, tag = d.get("latest"), d.get("tag")
    is_newer = isinstance(latest, str) and parse(tag) is not None and newer(latest, current())
    return {"on": True, "current": current(), "latest": latest if is_newer else None, "newer": is_newer,
            "url": page(tag) if is_newer else None, "checked": d.get("checked")}
