"""Is there a newer Ymir? The desktop app asks the public release feed once at start and once a day, and shows a
notice with a link. It never downloads or installs anything by itself.

The request carries nothing about you or your office: one GET with the app's version as the user agent.
Switch it off with YMIR_NO_UPDATE_CHECK=1 or "update_check": false in YMIR_HOME/settings.json.
YMIR_UPDATE_URL names another feed (a test, a mirror); the feed is JSON with "tag_name", the shape of GitHub's
releases/latest. A feed is https; plain http only on this machine.

The feed can say that a version exists. It cannot send you anywhere: the app reads only the tag from the feed and
builds the link itself, github.com/esbenkc/ymir/releases/tag/<tag>. "html_url" is ignored. A draft, a pre-release or
a tag that is not plain dotted numbers is never offered.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import urllib.error
import urllib.request
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlsplit

from . import __version__, store

log = logging.getLogger("ymir.update")
FEED = "https://api.github.com/repos/esbenkc/ymir/releases/latest"
RELEASES = "https://github.com/esbenkc/ymir/releases"
DAY_S = 24 * 3600
MAX_BYTES = 256 * 1024
LOCAL = ("127.0.0.1", "localhost", "::1")
_found: Dict[str, Any] = {}


def enabled() -> bool:
    return not os.environ.get("YMIR_NO_UPDATE_CHECK") and store.settings().get("update_check") is not False


def parse(version: Any) -> Optional[Tuple[int, ...]]:
    """'v0.1.1' -> (0, 1, 1). None for anything that is not plain dotted numbers."""
    m = re.fullmatch(r"v?(\d+(?:\.\d+){0,3})", version.strip()) if isinstance(version, str) else None
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def newer(latest: Any, now: str) -> bool:
    a, b = parse(latest), parse(now)
    if a is None or b is None:
        return False
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def page(tag: str) -> str:
    """The release page of a tag. Built here from the checked tag (digits, dots, an optional v), never taken from the
    feed: a link in a feed can hide '..' or an encoded path that a browser resolves to another place."""
    if parse(tag) is None:
        raise ValueError("not a plain version tag")
    return f"{RELEASES}/tag/{tag.strip()}"


def check() -> Optional[Dict[str, str]]:
    """Ask the feed once. Returns {version, url} when it names a newer version, else None. Never raises: no
    network, no release yet (404) and a feed that makes no sense are one log line each."""
    url = (os.environ.get("YMIR_UPDATE_URL") or FEED).strip()
    try:
        u = urlsplit(url)
        local = u.hostname in LOCAL
    except ValueError:
        u, local = None, False
    kind = "local" if local else "public"
    _found.clear()
    if u is None or not (u.scheme == "https" or (u.scheme == "http" and local)):
        log.warning("update check failed: the feed must be https (feed=%s)", kind)
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": f"Ymir/{__version__}",
                                                   "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            body = r.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError("feed larger than 256 kB")
        d = json.loads(body.decode("utf-8"))
        tag = d["tag_name"]
        if not isinstance(tag, str):
            raise TypeError("tag_name is not text")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            log.info("update check: no release is published yet (feed=%s)", kind)
        else:
            log.warning("update check failed: HTTP %s (feed=%s)", e.code, kind)
        return None
    except (OSError, ValueError, KeyError, TypeError) as e:
        log.warning("update check failed: %s (feed=%s)", type(e).__name__, kind)
        return None
    if d.get("draft") or d.get("prerelease") or not newer(tag, __version__):
        log.info("update check: this is %s, the feed has %s: nothing newer (feed=%s)", __version__, tag[:40], kind)
        return None
    _found.update(version=tag.strip().lstrip("v"), url=page(tag))
    log.info("update check: %s is available, this is %s (feed=%s)", tag.strip(), __version__, kind)
    return dict(_found)


def found() -> Optional[Dict[str, str]]:
    return dict(_found) or None


def watch(stop: threading.Event) -> None:
    """The desktop app's update thread: check now, then once a day, until stop is set."""
    while enabled():
        check()
        if stop.wait(DAY_S):
            return
