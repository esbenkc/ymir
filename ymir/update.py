"""Is there a newer Ymir? The desktop app asks the public release feed once at start and once a day, and shows a
notice with a link. It never downloads or installs anything by itself.

The request carries nothing about you or your office: one GET with the app's version as the user agent.
Switch it off with YMIR_NO_UPDATE_CHECK=1 or "update_check": false in YMIR_HOME/settings.json.
YMIR_UPDATE_URL names another feed (a test, a mirror); the feed is JSON with "tag_name" and "html_url", the shape of
GitHub's releases/latest.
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

from . import __version__, store

log = logging.getLogger("ymir.update")
FEED = "https://api.github.com/repos/esbenkc/ymir/releases/latest"
DAY_S = 24 * 3600
_found: Dict[str, Any] = {}


def enabled() -> bool:
    return not os.environ.get("YMIR_NO_UPDATE_CHECK") and store.settings().get("update_check") is not False


def _key(version: str) -> Tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version)[:4])


def check() -> Optional[Dict[str, str]]:
    """Ask the feed once. Returns {version, url} when it names a newer version, else None. Never raises: no
    network, no release yet (404) and a feed that makes no sense are one log line each."""
    url = os.environ.get("YMIR_UPDATE_URL") or FEED
    kind = "local" if re.match(r"https?://(127\.0\.0\.1|localhost)[:/]", url) else "public"
    _found.clear()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": f"Ymir/{__version__}",
                                                   "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            d = json.loads(r.read(200_000))
        tag, page = str(d["tag_name"]), str(d.get("html_url") or "")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            log.info("update check: no release is published yet (feed=%s)", kind)
        else:
            log.warning("update check failed: HTTP %s (feed=%s)", e.code, kind)
        return None
    except (OSError, ValueError, KeyError, TypeError) as e:
        log.warning("update check failed: %s (feed=%s)", type(e).__name__, kind)
        return None
    if _key(tag) <= _key(__version__) or not page.startswith("https://"):
        log.info("update check: this is %s, the feed has %s: nothing newer (feed=%s)", __version__, tag, kind)
        return None
    _found.update(version=tag.lstrip("v"), url=page)
    log.info("update check: %s is available, this is %s (feed=%s)", tag, __version__, kind)
    return dict(_found)


def found() -> Optional[Dict[str, str]]:
    return dict(_found) or None


def watch(stop: threading.Event) -> None:
    """The desktop app's update thread: check now, then once a day, until stop is set."""
    while enabled():
        check()
        if stop.wait(DAY_S):
            return
