"""Ymir web server: storage + HTTP only (no LLM, no sending).

aiohttp on YMIR_HOST:YMIR_PORT (default 127.0.0.1:8080). Every route is at the root and the UI uses relative
URLs, so the app also works under a path prefix, e.g. `tailscale serve --bg --set-path /ymir http://127.0.0.1:8080`.

Auth: without YMIR_TOKEN only loopback clients get in (401 otherwise). With it, a request passes with
`Authorization: Bearer <token>` or the `ymir` cookie (sha256 of the token); GET /login?token=<token> sets the
cookie. Requests that came through a proxy (X-Forwarded-For) do not count as loopback.

  ymir serve [--host H] [--port N]

Env: YMIR_HOME, YMIR_HOST, YMIR_PORT, YMIR_TOKEN, YMIR_STATIC (tests), YMIR_NO_WARM.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import socket
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from urllib.parse import quote, unquote

from aiohttp import web

from ymir import cards, focus, hooks, onboarding, plugins, recent, store, update

log = logging.getLogger("ymir.server")

HERE = Path(__file__).resolve().parent
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8080
COOKIE = "ymir"
COOKIE_MAX_AGE = 365 * 86400
LOOPBACK = ("127.0.0.1", "::1")
CLIENT_MAX = 30 * 1024 * 1024
MAX_UPLOAD = 25 * 1024 * 1024
MAX_TEXT = 40000
WAIT_S = 25.0
POLL_S = 0.4
PAGE_LIMIT, MAX_LIMIT = 50, 200
CHANGES_LIMIT = 500
REPLIERS_MAX = 4
WORKING_WINDOW_S = 3600
ATT_TYPES = ("image", "file", "link", "embed")
# ?v=1 shows these inline (PDF viewer, <video>, <audio>); everything else downloads.
VIEW_TYPES = {"pdf": "application/pdf", "mp4": "video/mp4", "webm": "video/webm", "mov": "video/quicktime",
              "mp3": "audio/mpeg", "m4a": "audio/mp4", "wav": "audio/wav", "ogg": "audio/ogg"}
MEDIA_NAME = re.compile(r"^[0-9a-f]{16}\.[a-z0-9]{1,8}$")
MEDIA_URL = re.compile(r"^media/([0-9a-f]{16}\.[a-z0-9]{1,8})$")
NODE = re.compile(r"^(general|m:\d+)$")
HEIC_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis"}

PLACEHOLDER = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Ymir</title></head>
<body style="font-family:-apple-system,system-ui,sans-serif;max-width:32rem;margin:3rem auto;padding:0 1rem">
<h1>Ymir</h1><p>The web UI files are missing (static/index.html). Reinstall the package.</p></body></html>"""


class ApiError(Exception):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.msg, self.status = msg, status


# ---------------------------------------------------------------- config (read at call time, so tests can set env)

def static_dir() -> Path:
    return Path(os.environ.get("YMIR_STATIC") or (HERE / "static"))


def token() -> str:
    return os.environ.get("YMIR_TOKEN") or ""


def cookie_value(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()


# ---------------------------------------------------------------- auth

def is_loopback(req: web.Request) -> bool:
    """A direct request from this machine. A proxied one (X-Forwarded-For, e.g. tailscale serve) is not."""
    return req.remote in LOOPBACK and not req.headers.get("X-Forwarded-For")


def is_local_page(req: web.Request) -> bool:
    """The request names this server by a loopback name and, when a page sent it, that page came from this server.
    A page on another site that posts to 127.0.0.1 carries its own Origin; a DNS name rebound to 127.0.0.1 carries
    its own Host. Neither gets in."""
    host = req.headers.get("Host", "")
    name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    if name.strip("[]").lower() not in LOOPBACK + ("localhost",):
        return False
    origin = req.headers.get("Origin")
    return origin is None or origin.lower() in (f"http://{host.lower()}", f"https://{host.lower()}")


def auth_ok(req: web.Request) -> bool:
    """No YMIR_TOKEN: this machine only (loopback, and not a page of another site). With it: a Bearer token or
    the cookie, from anywhere."""
    tok = token()
    if not tok:
        return is_loopback(req) and is_local_page(req)
    auth = req.headers.get("Authorization", "")
    if auth.startswith("Bearer ") and hmac.compare_digest(auth[7:].strip().encode(), tok.encode()):
        return True
    return hmac.compare_digest(req.cookies.get(COOKIE, "").encode(), cookie_value(tok).encode())


# The app window: on loopback an agent with a shell can call every route, so "it came from this machine" does not
# say "the human did it". A window key does: it is made at start and lives in this process only. The window gets it
# through a one-time code (the desktop app's start URL, or the link `ymir serve` prints on a terminal), keeps it in
# the page's own session storage and sends it as a request header. A request with the header came from the window.
# Not a cookie: a browser sends a cookie of 127.0.0.1 to every port of 127.0.0.1, so a page that an agent serves on
# another port would be handed the key. Session storage is split by port, and the page's script adds the header to
# requests to its own origin only.
# Limit: an agent that reads the browser's own files, or that writes the database file itself, is not stopped by this.
WINDOW_HEADER = "X-Ymir-Window"
WINDOW_STORE = "ymir-window"             # the name in the page's sessionStorage
CODE_LIFE = 300.0                        # seconds a code can be spent: a link nobody opened is dead after that
_window: Dict[str, Any] = {"key": "", "codes": {}}

WINDOW_PAGE = """<!doctype html><meta charset="utf-8"><meta name="referrer" content="no-referrer"><title>Ymir</title>
<script>
try { sessionStorage.setItem(%s, %s); } catch (e) {}
location.replace(%s);
</script>"""

# In the head of the app's page, before its own script: every request of the page to its own origin carries the key.
WINDOW_SCRIPT = """<script>
(function () {
  var key = null;
  try { key = sessionStorage.getItem(%s); } catch (e) {}
  if (!key || !window.fetch) return;
  var plain = window.fetch;
  window.fetch = function (input, init) {
    try {
      var url = typeof input === "string" ? input : (input && input.url) || "";
      if (new URL(url, location.href).origin === location.origin) {
        init = Object.assign({}, init);
        var h = new Headers(init.headers || (typeof input !== "string" && input && input.headers) || {});
        h.set(%s, key);
        init.headers = h;
      }
    } catch (e) {}
    return plain.call(this, input, init);
  };
})();
</script>"""


def window_code(life: float = CODE_LIFE) -> str:
    """Arm the window check (first call) and return a new one-time code for GET /window?code=. The code can be
    spent for `life` seconds."""
    if not _window["key"]:
        _window["key"] = secrets.token_urlsafe(32)
    now = time.time()
    _window["codes"] = {c: t for c, t in _window["codes"].items() if t > now}
    code = secrets.token_urlsafe(24)
    _window["codes"][code] = now + life
    return code


def window_armed() -> bool:
    return bool(_window["key"])


def window_reset() -> None:
    """Forget the key and the codes (tests)."""
    _window.update(key="", codes={})


def from_window(req: web.Request) -> bool:
    key = _window["key"]
    return bool(key) and hmac.compare_digest(req.headers.get(WINDOW_HEADER, "").encode(), key.encode())


def via(req: web.Request) -> str:
    """How a request of the user reached the server (store.VIA): "app" = from the app window, "api" = any other
    program that may call this server. Where no window link was made (window_armed() is false), every request is
    "api": the server cannot tell the user from another program then, and it says so."""
    return "app" if from_window(req) else "api"


def window_key(code: str) -> str:
    """Spend a one-time code: the window key when the code was handed out, is not used yet and is not too old.
    Else "". The caller gives the key to the window's own page and to nothing else."""
    until = _window["codes"].pop(code, 0) if code else 0
    return _window["key"] if until > time.time() else ""


def window_page(key: str, to: str = "./") -> web.Response:
    """The page that puts the key into the window's session storage and goes on to the app."""
    return web.Response(text=WINDOW_PAGE % (json.dumps(WINDOW_STORE), json.dumps(key), json.dumps(to)),
                        content_type="text/html", charset="utf-8", headers={"Cache-Control": "no-store"})


def window_terminal() -> bool:
    """`ymir serve` may print a window link here and read Enter for a new one: only on a real terminal of the user.
    Not when the output goes to a file (an agent can read a file), and not inside tmux or screen: there another
    program of the same user can read the pane and send it keys (tmux capture-pane, tmux send-keys)."""
    return (sys.stdout.isatty() and sys.stdin.isatty()
            and not any(os.environ.get(k) for k in ("TMUX", "TMUX_PANE", "STY")))


async def h_window_code(req: web.Request) -> web.Response:
    """POST /api/window/code, from the app window only: a new one-time code, so the user can make another tab or
    device the window (open /window?code=C there)."""
    if not from_window(req):
        return jresp({"error": "window only"}, 403)
    return jresp({"code": window_code(), "life": int(CODE_LIFE)})


async def h_window(req: web.Request) -> web.StreamResponse:
    """GET /window?code=C: a code that was handed out, is not used and is not too old makes this tab the app window."""
    key = window_key(req.query.get("code", ""))
    if not key:
        return jresp({"error": "forbidden"}, 403)
    return window_page(key)


def authed(handler: Callable) -> Callable:
    async def wrapped(req: web.Request) -> web.StreamResponse:
        if not auth_ok(req):
            return jresp({"error": "unauthorized"}, 401)
        return await handler(req)
    return wrapped


async def h_login(req: web.Request) -> web.StreamResponse:
    """GET /login?token=T: with the right token, set the cookie and go to the app."""
    tok, given = token(), req.query.get("token", "")
    if not tok or not given or not hmac.compare_digest(given.encode(), tok.encode()):
        return jresp({"error": "forbidden"}, 403)
    # A login with the token is not the app window: a program of the same OS user can read the token from this
    # process's environment (ps), so the token says "may come in", not "is the user". Another device or tab becomes
    # the window through a code that a window makes (POST /api/window/code).
    resp = web.HTTPFound("./")
    resp.set_cookie(COOKIE, cookie_value(tok), max_age=COOKIE_MAX_AGE, httponly=True, samesite="Lax", path="/")
    raise resp


# ---------------------------------------------------------------- helpers

def _dumps(o: Any) -> str:
    return json.dumps(o, ensure_ascii=False, separators=(",", ":"))


def jresp(data: Any, status: int = 200) -> web.Response:
    return web.json_response(data, status=status, dumps=_dumps)


async def db(fn: Callable, *args: Any, **kw: Any) -> Any:
    """Run fn(conn, ...) on a fresh store connection in a worker thread."""
    def run() -> Any:
        c = store.connect()
        try:
            return fn(c, *args, **kw)
        finally:
            c.close()
    return await asyncio.to_thread(run)


@contextmanager
def snapshot(c: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """A read transaction: every SELECT inside sees the same committed state (WAL)."""
    c.execute("BEGIN")
    try:
        yield c
    finally:
        c.execute("COMMIT")


async def jbody(req: web.Request) -> Dict[str, Any]:
    try:
        b = await req.json()
    except (ValueError, UnicodeDecodeError):
        raise ApiError("bad json")
    if not isinstance(b, dict):
        raise ApiError("bad json")
    return b


def as_int(v: Any, what: str, default: Optional[int] = None) -> Optional[int]:
    if v is None or v == "":
        if default is None:
            raise ApiError(f"{what} required")
        return default
    if isinstance(v, bool):
        raise ApiError(f"bad {what}")
    if isinstance(v, int):
        return v
    if isinstance(v, str) and re.fullmatch(r"-?\d{1,18}", v.strip()):
        return int(v)
    raise ApiError(f"bad {what}")


def path_id(req: web.Request, key: str = "id") -> int:
    v = req.match_info[key]
    if not v.isdigit() or len(v) > 18:
        raise web.HTTPNotFound()
    return int(v)


def with_repliers(c: sqlite3.Connection, msgs: List[Optional[Dict[str, Any]]]) -> None:
    """Add `repliers`: distinct author_names of each message's children, newest first, max REPLIERS_MAX."""
    cards.attach_views(msgs)
    ids = sorted({m["id"] for m in msgs if m and m.get("reply_count")})
    rep: Dict[int, List[str]] = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = ("SELECT parent_id, author_name, MAX(id) AS last FROM messages WHERE parent_id IN "
             f"({','.join('?' * len(chunk))}) AND deleted=0 GROUP BY parent_id, author_name ORDER BY last DESC")
        for r in c.execute(q, chunk):
            lst = rep.setdefault(r["parent_id"], [])
            if r["author_name"] and len(lst) < REPLIERS_MAX:
                lst.append(r["author_name"])
    prev: Dict[int, Dict[str, Any]] = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = ("SELECT parent_id, author_name, text, status, meta FROM messages WHERE id IN (SELECT MAX(id) FROM messages "
             f"WHERE parent_id IN ({','.join('?' * len(chunk))}) AND deleted=0 AND author_kind NOT IN ('human','system') "
             "GROUP BY parent_id)")
        for r in c.execute(q, chunk):
            prev[r["parent_id"]] = preview_of(r)
    for m in msgs:
        if m:
            m["repliers"] = rep.get(m["id"], [])
            m["preview"] = prev.get(m["id"])


PREVIEW_CHARS = 160
PREVIEW_FULL_CHARS = 340  # a reply up to this long shows in full under the post (quick back and forth)


def preview_of(r: sqlite3.Row) -> Dict[str, Any]:
    """The newest reply not by the user, as one plain line: what the UI shows under a post ('Odin: ...')."""
    text, working = r["text"] or "", r["status"] == "working"
    if working and not text.strip():
        try:
            text = ((json.loads(r["meta"] or "{}").get("live") or {}).get("reply")) or ""
        except ValueError:
            text = ""
    for fence, label in (("secret", "(key box)"), ("chart", "(chart)"), ("widget", "(widget)"), ("paste", "(pasted text)")):
        text = re.sub(rf"(`{{3,}}){fence}\b.*?(\1`*|\Z)", label, text, flags=re.S)
    plain = re.sub(r"[*`>\[\]]+", "", text)                  # markdown marks, but keep #channel and snake_case
    plain = re.sub(r"(?<!\w)_+|_+(?!\w)", "", plain)
    plain = re.sub(r"(?m)^\s*#+\s+", "", plain)
    flat = " ".join(plain.split())
    if len(flat) <= PREVIEW_FULL_CHARS:
        lines = [" ".join(ln.split()) for ln in plain.splitlines()]
        full = "\n".join(ln for ln in lines if ln)
        return {"author": r["author_name"], "text": full, "working": working, "full": True}
    return {"author": r["author_name"], "text": flat[:PREVIEW_CHARS], "working": working, "full": False}


def mark_working(c: sqlite3.Connection, agents: List[Dict[str, Any]]) -> None:
    """agents[].working: a running job, or a recent message by it still in status 'working'."""
    busy = {r[0] for r in c.execute("SELECT DISTINCT agent FROM jobs WHERE status='running'")}
    busy |= {r[0] for r in c.execute(
        "SELECT DISTINCT author FROM messages WHERE author_kind='agent' AND status='working' AND deleted=0 "
        "AND created>strftime('%s','now')-?", (WORKING_WINDOW_S,))}
    for a in agents:
        a["working"] = a["handle"] in busy


def with_avatars(agents: List[Dict[str, Any]]) -> None:
    """agents[].avatar: 0, or the version of its profile picture (GET /avatar/<handle>?v=<version>)."""
    for a in agents:
        a["avatar"] = store.avatar_ver(a["handle"])


def sniff_image(head: bytes) -> Optional[Tuple[str, str]]:
    """(ext, mime) when the bytes are png/jpg/gif/webp/heic, else None."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif", "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp", "image/webp"
    if head[4:8] == b"ftyp":
        size = int.from_bytes(head[:4], "big")
        brands = {head[i:i + 4] for i in range(16, min(max(size, 16), len(head)) - 3, 4)}
        major = head[8:12]
        if major in HEIC_BRANDS or (major in (b"mif1", b"msf1") and brands & HEIC_BRANDS):
            return "heic", "image/heic"
    return None


def safe_filename(raw: str) -> str:
    name = re.split(r"[\\/]", unquote(raw or ""))[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip().lstrip(".")
    return name[:200]


# ---------------------------------------------------------------- store-backed views

def state_view(c: sqlite3.Connection) -> Dict[str, Any]:
    with snapshot(c):
        ags = store.agents(c)
        mark_working(c, ags)
        with_avatars(ags)
        return {"cards": {k: p.VIEW for k, p in cards.plugins().items()},
                "me": store.USER, "user_name": store.user_name(), "ceo": store.ODIN, "ceo_name": store.ceo_name(),
                "rev": store.rev(c),
                "agents": ags, "channels": store.channels(c), "unread": store.unread(c),
                "me_avatar": store.avatar_ver(store.USER), "focus": focus.view(c), "recent": recent.view(c),
                "voice": bool(os.environ.get("YMIR_WHISPER_URL"))}


def changes_view(c: sqlite3.Connection, since: int) -> Dict[str, Any]:
    with snapshot(c):
        d = store.changes(c, since, limit=CHANGES_LIMIT)
        msgs = d["messages"]
        if len(msgs) >= CHANGES_LIMIT:  # more to come: resume below the last rev so a split rev group is re-sent
            last = msgs[-1]["rev"]
            d["rev"] = last - 1 if last - 1 > since else last
            d["more"] = True
        with_repliers(c, msgs)
        mark_working(c, d["agents"])
        with_avatars(d["agents"])
        d["unread"] = store.unread(c)
        d["focus"] = focus.view(c)
        d["recent"] = recent.view(c)
        return d


def children_view(c: sqlite3.Connection, parent: Optional[int], before: Optional[int],
                  limit: int) -> Dict[str, Any]:
    with snapshot(c):
        node, path = None, []
        if parent is not None:
            chain = store.ancestors(c, parent)
            node, path = chain[-1], chain[:-1]
        msgs = store.children(c, parent, limit=limit, before=before)
        with_repliers(c, [node] + path + msgs)
        return {"node": node, "path": path, "messages": msgs}


def clean_attachments(v: Any) -> List[Dict[str, Any]]:
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > 20:
        raise ApiError("bad attachments")
    out = []
    for a in v:
        if not isinstance(a, dict) or a.get("type") not in ATT_TYPES:
            raise ApiError("bad attachment")
        t = a["type"]
        d: Dict[str, Any] = {"type": t}
        if isinstance(a.get("name"), str) and a["name"].strip():
            d["name"] = a["name"].strip()[:200]
        if t in ("image", "file"):
            m = MEDIA_URL.match(a.get("url") or "") if isinstance(a.get("url"), str) else None
            if not m or not (store.media_dir() / m.group(1)).is_file():
                raise ApiError("unknown media")
            d["url"] = a["url"]
            if isinstance(a.get("mime"), str):
                d["mime"] = a["mime"][:100]
            if isinstance(a.get("size"), int) and not isinstance(a.get("size"), bool):
                d["size"] = a["size"]
        else:
            url = a.get("url")
            if not isinstance(url, str) or not re.match(r"^https?://\S+$", url) or len(url) > 2000:
                raise ApiError("bad link")
            d["url"] = url
        out.append(d)
    return out


def clean_mentions(v: Any) -> List[Dict[str, Any]]:
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > 50:
        raise ApiError("bad mentions")
    out: List[Dict[str, Any]] = []
    for m in v:
        if not isinstance(m, dict):
            raise ApiError("bad mention")
        k = m.get("kind")
        if k == "agent" and isinstance(m.get("handle"), str) and m["handle"].strip():
            out.append({"kind": "agent", "handle": m["handle"].strip().lower()[:40]})
        elif k == "user":
            out.append({"kind": "user"})
    return out


def own_message(c: sqlite3.Connection, mid: int) -> Dict[str, Any]:
    m = store.get(c, mid)
    if m["author"] != store.USER or m["author_kind"] != "human":
        raise ApiError("only your own messages", 403)
    if m["deleted"]:
        raise ApiError("deleted", 409)
    return m


def edit_own(c: sqlite3.Connection, mid: int, text: str, how: str = "") -> Dict[str, Any]:
    """how (store.VIA): the words of a message are the user's only as far as its last edit is. An edit that did not
    come from the user's window takes the "app" mark off the message."""
    with store.tx(c):
        m = own_message(c, mid)
        if not text.strip() and not m["attachments"]:
            raise ApiError("empty message")
        return store.edit(c, mid, text=text, **({"meta": {"via": how}} if how else {}))


def delete_own(c: sqlite3.Connection, mid: int, how: str = "") -> None:
    with store.tx(c):
        own_message(c, mid)
        if how:
            store.edit(c, mid, meta={"deleted_via": how})
        store.delete(c, mid)


def demote_channel(c: sqlite3.Connection, mid: int) -> Dict[str, Any]:
    if not store.channel_of(c, mid):
        raise store.NotFound(mid)
    store.demote(c, mid)
    return store.channel_of(c, mid)


def mark_read(c: sqlite3.Connection, node: str) -> Dict[str, Any]:
    store.mark_read(c, node)
    return {"ok": True, "unread": store.unread(c)}


# ---------------------------------------------------------------- handlers

TEXT_TYPES = {".js": "text/javascript", ".css": "text/css", ".html": "text/html", ".svg": "image/svg+xml",
              ".webmanifest": "application/manifest+json", ".json": "application/json"}


def text_file(req: web.Request, path: Path) -> Optional[web.Response]:
    """A text asset as a plain Response, so the guard can gzip it (app.js is 200 KB raw, about 55 KB gzipped, which
    matters on a phone). An ETag keeps the 304 that FileResponse gave. None = not a text file."""
    ctype = TEXT_TYPES.get(path.suffix.lower())
    if not ctype:
        return None
    st = path.stat()
    etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
    if req.headers.get("If-None-Match") == etag:
        return web.Response(status=304, headers={"ETag": etag})
    return web.Response(body=path.read_bytes(), headers={"ETag": etag, "Content-Type": ctype + "; charset=utf-8"})


async def h_index(req: web.Request) -> web.StreamResponse:
    p = static_dir() / ("welcome.html" if req.path.endswith("/welcome") else "index.html")
    app_page = p.name == "index.html" and p.is_file()
    tags = plugins.ui_tags() if app_page else ""
    head = WINDOW_SCRIPT % (json.dumps(WINDOW_STORE), json.dumps(WINDOW_HEADER)) if app_page and window_armed() else ""
    if tags or head:
        html = p.read_text(encoding="utf-8")
        cut = html.rfind("</body>")          # the plugins' UI files load after the app's own script
        cut = len(html) if cut < 0 else cut
        html = html[:cut] + tags + ("\n" if tags else "") + html[cut:]
        cut = html.find("<head>")            # the window script runs before every other script of the page
        cut = 0 if cut < 0 or not head else cut + len("<head>")
        resp: web.StreamResponse = web.Response(text=html[:cut] + head + html[cut:], content_type="text/html",
                                                charset="utf-8")
    elif p.is_file():
        resp = text_file(req, p) or web.FileResponse(p)
        resp.headers["Content-Type"] = "text/html; charset=utf-8"
    else:
        resp = web.Response(text=PLACEHOLDER, content_type="text/html", charset="utf-8")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


async def h_static(req: web.Request) -> web.StreamResponse:
    root = static_dir().resolve()
    rel = req.match_info.get("path", "")
    parts = rel.split("/", 2)
    if parts[0] == "plugins":                # static/plugins/<name>/<file>: a file of that plugin's STATIC folder
        found = (plugins.static_file(parts[1], parts[2]) if len(parts) == 3    # static/plugins/<file>: a shared one
                 else plugins.shared_file(parts[1]) if len(parts) == 2 else None)
        if found is None:
            raise web.HTTPNotFound()
        resp = text_file(req, found) or web.FileResponse(found)
        resp.headers["Cache-Control"] = "no-cache"
        return resp
    path = (root / rel).resolve()
    if root not in path.parents or not path.is_file() or any(part.startswith(".") for part in Path(rel).parts):
        raise web.HTTPNotFound()
    resp = text_file(req, path) or web.FileResponse(path)
    resp.headers["Cache-Control"] = "no-cache"
    if rel == "sw.js":                       # the service worker may control the app root (static/'s parent)
        resp.headers["Service-Worker-Allowed"] = "../"
        resp.headers["Content-Type"] = "text/javascript; charset=utf-8"
    elif rel.endswith(".webmanifest"):
        resp.headers["Content-Type"] = "application/manifest+json"
    return resp


THUMB_WIDTHS = (256, 800)                    # ?w= on an image: 256 for #general's 72 px row, 800 for the thread pane
_thumb_locks: Dict[str, asyncio.Lock] = {}


def thumb_dir() -> Path:
    d = store.media_dir().parent / "media-thumbs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _make_thumb(src: Path, dest: Path, w: int) -> bool:
    """A JPEG at most w px on its long side, made with macOS sips (no image library dependency). False = serve the
    original (also on systems without sips)."""
    import subprocess
    sips = shutil.which("sips")
    if not sips:
        return False
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp.jpg")
    try:
        r = subprocess.run([sips, "-Z", str(w), "-s", "format", "jpeg", "-s", "formatOptions", "72",
                            str(src), "--out", str(tmp)], capture_output=True, timeout=30)
        if r.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
            return False
        if tmp.stat().st_size >= src.stat().st_size:      # already small: the original is the better file
            dest.write_bytes(b"")                         # empty marker = "use the original", so we do not retry
            return False
        os.replace(tmp, dest)
        return True
    except Exception:
        return False
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


async def thumb_for(path: Path, kind: str, w: int) -> Optional[Path]:
    """The cached small JPEG for a png/jpg/webp/heic/gif, or None (small files stay as they are).
    A gif gives its first frame: the page shows it as the preview and loads the animation behind it."""
    if w not in THUMB_WIDTHS or path.stat().st_size < 40_000:
        return None
    dest = thumb_dir() / f"{path.name}.w{w}.jpg"
    if dest.is_file():
        return dest if dest.stat().st_size else None
    lock = _thumb_locks.setdefault(dest.name, asyncio.Lock())
    async with lock:
        if not dest.is_file():
            await asyncio.get_running_loop().run_in_executor(None, _make_thumb, path, dest, w)
    _thumb_locks.pop(dest.name, None)
    return dest if dest.is_file() and dest.stat().st_size else None


async def h_media(req: web.Request) -> web.StreamResponse:
    name = req.match_info["name"]
    if not MEDIA_NAME.match(name):
        raise web.HTTPNotFound()
    path = store.media_dir() / name
    if not path.is_file():
        raise web.HTTPNotFound()
    with open(path, "rb") as f:
        head = f.read(64)
    img = sniff_image(head)
    small = None
    if img and req.query.get("w", "").isdigit():
        small = await thumb_for(path, img[0], int(req.query["w"]))
    resp = web.FileResponse(small or path)
    if small:
        resp.headers["Content-Type"] = "image/jpeg"
        resp.headers["Content-Disposition"] = "inline"
    elif img:
        resp.headers["Content-Type"] = img[1]
        resp.headers["Content-Disposition"] = "inline"
    elif req.query.get("v") == "1" and VIEW_TYPES.get(name.rsplit(".", 1)[-1]):
        resp.headers["Content-Type"] = VIEW_TYPES[name.rsplit(".", 1)[-1]]
        resp.headers["Content-Disposition"] = "inline"
        resp.headers["Cache-Control"] = "private, max-age=31536000, immutable"
        if not name.endswith(".pdf"):                           # the browser PDF viewer breaks under a sandbox CSP
            resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
        return resp
    else:
        dl = safe_filename(req.query.get("n", "")) or name
        ext = name.rsplit(".", 1)[-1]                           # the label may lack the extension ("App v0.6 (zip)")
        if not dl.lower().endswith("." + ext):
            dl = f"{dl}.{ext}"
        resp.headers["Content-Type"] = "application/octet-stream"
        resp.headers["Content-Disposition"] = (f"attachment; filename=\"{name}\"; "
                                               f"filename*=UTF-8''{quote(dl, safe='')}")
    resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    resp.headers["Cache-Control"] = "private, max-age=31536000, immutable"
    return resp


async def h_avatar(req: web.Request) -> web.StreamResponse:
    path = store.avatar_path(req.match_info["handle"])
    if not path:
        raise web.HTTPNotFound()
    with open(path, "rb") as f:
        img = sniff_image(f.read(64))
    if not img:
        raise web.HTTPNotFound()
    resp = web.FileResponse(path)
    resp.headers["Content-Type"] = img[1]
    resp.headers["Content-Disposition"] = "inline"
    resp.headers["Cache-Control"] = "private, max-age=31536000, immutable" if req.query.get("v") else "private, no-cache"
    return resp


async def h_set_avatar(req: web.Request) -> web.Response:
    """The user's own profile picture (raw image bytes in the body). Agents set theirs with `ymir avatar`."""
    if req.content_length is not None and req.content_length > store.AVATAR_MAX:
        raise ApiError("The image is too large (max 2 MB)", 413)
    buf = bytearray()
    async for chunk in req.content.iter_chunked(1 << 16):
        buf += chunk
        if len(buf) > store.AVATAR_MAX:
            raise ApiError("The image is too large (max 2 MB)", 413)
    data = bytes(buf)
    try:
        await asyncio.to_thread(store.set_avatar, store.USER, data)
    except ValueError:
        raise ApiError("Use png, jpg, webp or gif")
    return jresp({"ok": True, "me_avatar": store.avatar_ver(store.USER)})


async def h_card(req: web.Request) -> web.Response:
    def load(c):
        with snapshot(c):
            return cards.read(c, name, mid, part, after)

    name = req.match_info["plugin"]
    mid = path_id(req)
    part = req.match_info.get("part", "card")
    after = as_int(req.query.get("after"), "after", 0)
    data = await db(load)
    if data is None:
        raise web.HTTPNotFound()
    return jresp(data)


async def h_state(req: web.Request) -> web.Response:
    return jresp(dict(await db(state_view), window=from_window(req)))


async def h_children(req: web.Request) -> web.Response:
    p = req.query.get("parent", "general")
    parent = None if p in ("", "general") else as_int(p, "parent")
    before = as_int(req.query.get("before"), "before", 0) or None
    limit = max(1, min(MAX_LIMIT, as_int(req.query.get("limit"), "limit", PAGE_LIMIT)))
    return jresp(await db(children_view, parent, before, limit))


async def h_hook(req: web.Request) -> web.Response:
    if req.headers.get("Content-Encoding", "identity") != "identity":
        raise web.HTTPUnsupportedMediaType()
    raw = bytearray()
    async for chunk in req.content.iter_chunked(8192):
        if len(raw) + len(chunk) > hooks.MAX_BYTES:
            raise web.HTTPRequestEntityTooLarge(max_size=hooks.MAX_BYTES, actual_size=len(raw) + len(chunk))
        raw.extend(chunk)
    status = await db(hooks.deliver, req.match_info["token"], raw,
                      req.content_type == "application/x-www-form-urlencoded")
    headers = {"Retry-After": "60"} if status == 429 else {}
    return web.Response(status=status, text="ok" if status == 200 else "error", headers=headers)


async def h_post(req: web.Request) -> web.Response:
    b = await jbody(req)
    text = b.get("text", "")
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        raise ApiError("bad text")
    pid = b.get("parent_id")
    parent_id = None if pid in (None, "", "general") else as_int(pid, "parent_id")
    atts = clean_attachments(b.get("attachments"))
    ments = clean_mentions(b.get("mentions"))
    if not text.strip() and not atts:
        raise ApiError("empty message")
    # Every message of the user says how it came (store.VIA). Only "app" is known to be the user's own window.
    meta = {"via": via(req)}
    msg = await db(lambda c: store.post(c, text=text, author=store.USER, author_kind="human",
                                       parent_id=parent_id, attachments=atts, mentions=ments, meta=meta))
    cards.attach_views([msg])
    return jresp(msg)


async def h_patch(req: web.Request) -> web.Response:
    mid = path_id(req)
    b = await jbody(req)
    text = b.get("text")
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        raise ApiError("bad text")
    return jresp(await db(edit_own, mid, text, via(req)))


async def h_delete(req: web.Request) -> web.Response:
    mid = path_id(req)
    await db(delete_own, mid, via(req))
    return jresp({"ok": True, "id": mid})


async def h_click(req: web.Request) -> web.Response:
    mid = path_id(req)
    b = await jbody(req)
    aid, note = b.get("action_id"), b.get("note") or ""
    if not isinstance(aid, str) or not aid or not isinstance(note, str) or len(note) > MAX_TEXT:
        raise ApiError("bad click")
    how = via(req)
    return jresp(await db(lambda c: store.click(c, mid, aid, by=store.USER, note=note, via=how)))


async def h_secret(req: web.Request) -> web.Response:
    """The user's Save on a ```secret box: the value goes to its file (keybox.py). Never logged or stored in the db."""
    from ymir import keybox
    mid = path_id(req)
    b = await jbody(req)
    idx, value = b.get("idx"), b.get("value")
    if not isinstance(idx, int) or isinstance(idx, bool) or not isinstance(value, str):
        raise ApiError("bad secret")
    try:
        how = via(req)                        # a key box saved by another program says so, like a post
        return jresp(await db(lambda c: keybox.save(c, mid, idx, value, via=how)))
    except ValueError as e:
        raise ApiError(str(e))
    except OSError as e:
        raise ApiError(f"could not write the file ({e.__class__.__name__})", 500)


async def h_upload(req: web.Request) -> web.Response:
    name = safe_filename(req.headers.get("X-Filename", "")) or "file"
    if req.content_length is not None and req.content_length > MAX_UPLOAD:
        raise ApiError("The file is too large (max 25 MB)", 413)
    buf = bytearray()
    async for chunk in req.content.iter_chunked(1 << 16):
        buf += chunk
        if len(buf) > MAX_UPLOAD:
            raise ApiError("The file is too large (max 25 MB)", 413)
    if not buf:
        raise ApiError("empty file")
    data = bytes(buf)
    img = sniff_image(data[:64])
    if img:
        kind, (ext, mime) = "image", img
    else:
        kind = "file"
        ext = re.sub(r"[^a-z0-9]", "", Path(name).suffix.lower())[:8] or "bin"
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    fname = f"{hashlib.sha256(data).hexdigest()[:16]}.{ext}"

    def save() -> None:
        dest = store.media_dir() / fname
        if dest.is_file():
            return
        tmp = dest.with_name(f".{fname}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, dest)
    await asyncio.to_thread(save)
    return jresp({"type": kind, "url": f"media/{fname}", "name": name, "mime": mime, "size": len(data)})


def _gone(req: web.Request) -> bool:
    t = req.transport
    return t is None or t.is_closing()


async def h_wait(req: web.Request) -> web.Response:
    since = as_int(req.query.get("rev"), "rev")
    if since < 0:
        raise ApiError("bad rev")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + WAIT_S
    c = await asyncio.to_thread(store.connect)
    try:
        while True:
            cur = await asyncio.to_thread(store.rev, c)
            if cur > since:
                return jresp(await asyncio.to_thread(changes_view, c, since))
            if cur < since:  # the store was reset under the client: tell it to reload
                return jresp({"rev": cur, "reset": True, "messages": [], "channels": [], "agents": [],
                              "unread": await asyncio.to_thread(store.unread, c)})
            if loop.time() >= deadline or _gone(req):
                break
            await asyncio.sleep(POLL_S)
        return jresp({"rev": since, "messages": [], "channels": [], "agents": [],
                      "unread": await asyncio.to_thread(store.unread, c)})
    finally:
        await asyncio.to_thread(c.close)


async def h_search(req: web.Request) -> web.Response:
    q = req.query.get("q", "")[:200]
    return jresp({"messages": await db(store.search, q)})


_VOICE_LOCK = asyncio.Semaphore(1)


async def h_voice_status(req: web.Request) -> web.Response:
    """Whether dictation is on (YMIR_WHISPER_URL set). The UI hides the microphone when it is off."""
    from ymir import voice
    return jresp({"enabled": voice.enabled()})


async def h_voice(req: web.Request) -> web.Response:
    """Dictation: the recording goes to the whisper server at YMIR_WHISPER_URL and the text comes back with the
    thread the user named at the start, if any. The client puts it in the composer. 404 when voice is off."""
    from ymir import voice
    if not voice.enabled():
        return jresp({"error": "voice is disabled", "enabled": False}, 404)
    buf = bytearray()
    async for chunk in req.content.iter_chunked(1 << 16):
        buf += chunk
        if len(buf) > voice.MAX_AUDIO:
            raise ApiError("The recording is too long", 413)
    if len(buf) < 800:
        raise ApiError("No sound recorded")
    async with _VOICE_LOCK:
        try:
            # ?clean=0: the raw text comes back at once; the client asks /api/voice/clean afterwards.
            r = await asyncio.to_thread(voice.transcribe, store.connect, bytes(buf), req.query.get("clean") != "0")
        except voice.Silent as e:
            log.warning("voice silent: %s", e)
            raise ApiError("The microphone gave only silence. Check the browser's microphone permission, or whether "
                           "another app is using the microphone.", 422)
        except Exception as e:  # noqa: BLE001
            log.warning("voice failed: %s", e)
            raise ApiError("Transcription failed", 500)
    return jresp(r)


_CLEAN_LOCK = asyncio.Semaphore(1)


async def h_voice_clean(req: web.Request) -> web.Response:
    """Second step of a dictation: an optional local model cleans the raw text while it already stands in the field."""
    from ymir import voice
    if not voice.enabled():
        return jresp({"error": "voice is disabled", "enabled": False}, 404)
    b = await jbody(req)
    text = b.get("text")
    if not isinstance(text, str) or len(text) > 20000:
        raise ApiError("bad text")
    async with _CLEAN_LOCK:
        out = await asyncio.to_thread(voice.clean, text)
    return jresp({"text": out, "cleaned": out != text})


async def h_threads(req: web.Request) -> web.Response:
    """Cmd+K: threads by title, name or content; an empty q gives the newest activity."""
    from ymir import find
    q = req.query.get("q", "")[:200]
    return jresp({"q": q, "threads": await db(find.threads, q)})


async def h_react(req: web.Request) -> web.Response:
    """The user's reaction on an agent message; the same emoji again takes it off, a note keeps it on."""
    mid = path_id(req)
    b = await jbody(req)
    emoji, note = b.get("emoji"), b.get("note")
    if emoji not in store.REACTIONS or not (note is None or (isinstance(note, str) and len(note) <= 2000)):
        raise ApiError("bad reaction")
    try:
        return jresp(await db(lambda c: store.react(c, mid, emoji, by=store.USER, note=note)))
    except ValueError as e:
        raise ApiError(str(e))


async def h_read(req: web.Request) -> web.Response:
    b = await jbody(req)
    node = b.get("node")
    if not isinstance(node, str) or not NODE.match(node):
        raise ApiError("bad node")
    return jresp(await db(mark_read, node))


def set_focus(c: sqlite3.Connection, mid: int, state: str) -> Dict[str, Any]:
    focus.set_state(c, mid, state)
    return {"ok": True, "focus": focus.view(c)}


async def h_focus(req: web.Request) -> web.Response:
    """Pin, hide or reset (state '') a focus thread: the short names above the composer."""
    b = await jbody(req)
    state = b.get("state")
    if state not in ("pin", "hide", ""):
        raise ApiError("bad state")
    return jresp(await db(set_focus, path_id(req), state))


async def h_opened(req: web.Request) -> web.Response:
    """The user opened a thread in the pane: the recent chips show the newest few (ymir/recent.py)."""
    b = await jbody(req)
    if b.get("forget"):                                  # the x on a recent chip
        return jresp({"ok": True, "recent": await db(recent.forget, path_id(req))})
    return jresp({"ok": True, "recent": await db(recent.mark, path_id(req))})


async def h_shelf(req: web.Request) -> web.Response:
    """A thread's files and links (ymir/shelf.py): the pills at the top of the thread pane."""
    from ymir import shelf
    return jresp(await db(shelf.view, path_id(req)))


async def h_shelf_mark(req: web.Request) -> web.Response:
    """The user opened an item (click), took its pill away (hide) or put it back (show)."""
    from ymir import shelf
    b = await jbody(req)
    op = b.get("op")
    if op not in ("click", "hide", "show"):
        raise ApiError("bad op")
    return jresp(await db(shelf.mark, path_id(req), op, str(b.get("key") or "")[:600], str(b.get("url") or "")[:2000]))


async def h_demote(req: web.Request) -> web.Response:
    mid = path_id(req, "msg_id")
    return jresp({"ok": True, "channel": await db(demote_channel, mid)})


async def h_channel_info(req: web.Request) -> web.Response:
    from ymir import tooluse
    mid = path_id(req, "msg_id")
    d = await db(store.channel_info, mid)
    ids = await db(store.channel_msg_ids, mid, time.time() - 7 * 86400)
    d["tooluse"] = await asyncio.get_running_loop().run_in_executor(None, tooluse.for_msgs, ids)   # this channel's turns, 7 days
    d["takeaway"] = store.channel_takeaway(d["channel"]["name"])
    return jresp(d)


async def h_profile(req: web.Request) -> web.Response:
    """The profile card behind a profile picture: an agent's, or the user's own (handle store.USER)."""
    from ymir import agents as _agents
    hd = req.match_info["handle"].lower()[:60]
    if hd == store.USER:
        return jresp(await db(store.user_profile))
    try:
        d = await db(store.agent_profile, hd)
    except store.NotFound:
        raise web.HTTPNotFound()
    acc = _agents.access(hd)
    d["access"] = {"level": acc["level"], "can": acc["can"], "ask_first": acc["ask_first"], "tools": len(acc["tools"]),
                   "tool_list": acc["tools"]}
    from ymir import tooluse
    d["tooluse"] = await asyncio.get_running_loop().run_in_executor(None, tooluse.profile, hd)   # traces, 7 days
    return jresp(d)


async def h_keep_alive(req: web.Request) -> web.Response:
    return jresp({"ok": True, "agent": await db(store.keep_alive, req.match_info["handle"].lower())})


async def h_retire(req: web.Request) -> web.Response:
    return jresp({"ok": True, "agent": await db(store.retire, req.match_info["handle"].lower())})


async def h_onboarding(req: web.Request) -> web.Response:
    return jresp(await db(onboarding.view))


async def h_update(req: web.Request) -> web.Response:
    """Is there a newer version (ymir/update.py)? Never waits for the network."""
    return jresp(update.view())


async def h_onboarding_do(req: web.Request) -> web.Response:
    """The buttons of the first-run screen (ymir/onboarding.py): step, probe, login, profile, demo."""
    what, b = req.match_info["what"], await jbody(req)
    run = asyncio.get_running_loop().run_in_executor
    if what == "step":
        return jresp(await db(onboarding.step, str(b.get("step")), str(b.get("action"))))
    if what == "probe":
        await run(None, onboarding.probe)
    elif what == "login":
        await run(None, onboarding.login, "terminal" if b.get("action") == "terminal" else "browser")
    elif what == "profile":
        await run(None, onboarding.profile, b.get("name"), b.get("about"))
        await db(onboarding.step, "you", "done")
    elif what == "demo":
        if b.get("action") == "stop":
            await run(None, onboarding.demo_stop)
        else:
            try:
                await run(None, onboarding.demo_start)
            except OSError as e:
                raise ApiError(str(e), 500)
            await db(onboarding.step, "demo", "done")
    else:
        raise ApiError("unknown onboarding call", 404)
    return jresp(await db(onboarding.view))


async def h_plugin(req: web.Request) -> web.Response:
    """Every route under /api/x/: found among the routes of the plugins that run NOW, so a plugin that the window
    just switched on answers without a restart. The route function fn(c, args) gets the path parts, the query and,
    for a POST, the JSON body (the body wins), plus "_window": the request came from the app window. A human-only
    route answers 403 to every other request. fn runs on its own store connection in a worker thread."""
    found = plugins.match(req.method, req.path[req.path.index(plugins.ROUTE_PREFIX):])
    if found is None:
        raise web.HTTPNotFound()
    fn, human, parts = found
    window = from_window(req)
    if human and not window:
        return jresp({"error": "window only"}, 403)
    args: Dict[str, Any] = {**req.query, **parts}
    if req.method == "POST" and req.can_read_body:
        args.update(await jbody(req))
    args["_window"] = window
    return jresp(await db(fn, args))


async def h_plugins(req: web.Request) -> web.Response:
    """GET /api/plugins: what runs, the last on/off events and the kept failures of plugins."""
    return jresp(await db(plugins.status))


async def h_plugin_switch(req: web.Request) -> web.Response:
    """POST /api/plugins {name, on}, from the app window only: switch one plugin on or off."""
    if not from_window(req):
        return jresp({"error": "window only"}, 403)
    b = await jbody(req)
    return jresp(await db(plugins.switch, str(b.get("name") or ""), b.get("on") is True))


@web.middleware
async def guard(req: web.Request, handler: Callable) -> web.StreamResponse:
    """Public internet traffic through Tailscale Funnel gets nothing. Store errors become JSON."""
    if req.headers.get("Tailscale-Funnel-Request"):
        raise web.HTTPNotFound()
    try:
        resp = await handler(req)
    except ApiError as e:
        resp = jresp({"error": e.msg}, e.status)
    except store.TooDeep as e:
        resp = jresp({"error": str(e) or "too deep"}, 400)
    except store.NotFound:
        resp = jresp({"error": "not found"}, 404)
    except web.HTTPException:
        raise
    except ValueError as e:
        resp = jresp({"error": str(e)}, 400)
    except Exception:
        log.exception("%s %s", req.method, "/hooks/" if req.path.startswith("/hooks/") else req.path)
        resp = jresp({"error": "server error"}, 500)
    if not resp.prepared:
        if isinstance(resp, web.Response) and resp.body is not None and len(resp.body) > 1024 \
                and "Content-Encoding" not in resp.headers:
            resp.enable_compression()                 # gzip JSON and text assets when the browser accepts it
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        if "/api/" in req.path:
            resp.headers.setdefault("Cache-Control", "no-store")
    return resp


GETS = [
    ("/api/cards/{plugin}/{id}", h_card, True), ("/api/cards/{plugin}/{id}/{part}", h_card, True),
    ("/", h_index, False), ("/welcome", h_index, False), ("/login", h_login, False), ("/window", h_window, True),
    ("/static/{path:.+}", h_static, False), ("/api/onboarding", h_onboarding, True), ("/api/update", h_update, True),
    ("/media/{name}", h_media, True), ("/avatar/{handle}", h_avatar, True),
    ("/api/state", h_state, True), ("/api/children", h_children, True), ("/api/wait", h_wait, True),
    ("/api/search", h_search, True), ("/api/threads", h_threads, True),
    ("/api/channels/{msg_id}/info", h_channel_info, True),
    ("/api/agents/{handle}/profile", h_profile, True),
    ("/api/shelf/{id}", h_shelf, True),
    ("/api/voice", h_voice_status, True), ("/api/plugins", h_plugins, True),
]
POSTS = [
    ("/api/onboarding/{what}", h_onboarding_do),
    ("/api/window/code", h_window_code), ("/api/plugins", h_plugin_switch),
    ("/api/messages", h_post), ("/api/messages/{id}/click", h_click), ("/api/messages/{id}/react", h_react),
    ("/api/messages/{id}/secret", h_secret), ("/api/upload", h_upload), ("/api/voice", h_voice),
    ("/api/voice/clean", h_voice_clean), ("/api/avatar", h_set_avatar),
    ("/api/read", h_read), ("/api/focus/{id}", h_focus), ("/api/opened/{id}", h_opened),
    ("/api/shelf/{id}", h_shelf_mark), ("/api/channels/{msg_id}/demote", h_demote),
    ("/api/agents/{handle}/keep_alive", h_keep_alive), ("/api/agents/{handle}/retire", h_retire),
]


async def _warm_tooluse(app: web.Application) -> None:
    """Keep the tool-use index warm: a cold index parses every trace (about 1 s per 150), which would otherwise be
    the wait on the first channel overview."""
    from ymir import tooluse

    async def loop() -> None:
        while True:
            await asyncio.get_running_loop().run_in_executor(None, tooluse.warm)
            await asyncio.sleep(120)
    app["warm_tooluse"] = asyncio.create_task(loop())


def make_app() -> web.Application:
    app = web.Application(middlewares=[guard], client_max_size=CLIENT_MAX)
    if not os.environ.get("YMIR_NO_WARM"):
        app.on_startup.append(_warm_tooluse)
    r = app.router
    r.add_post("/hooks/{token}", h_hook)
    for path, h, auth in GETS:
        r.add_get(path, authed(h) if auth else h)
    for path, h in POSTS:
        r.add_post(path, authed(h))
    for method in plugins.METHODS:
        r.add_route(method, plugins.ROUTE_PREFIX + "{tail:.+}", authed(h_plugin))
    r.add_patch("/api/messages/{id}", authed(h_patch))
    r.add_delete("/api/messages/{id}", authed(h_delete))
    return app


def bind(host: str, port: int) -> socket.socket:
    """A bound socket on host:port; OSError when another program has the port."""
    sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    # On Windows SO_REUSEADDR lets a second program bind the same port; SO_EXCLUSIVEADDRUSE is the "one owner" option.
    sock.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR), 1)
    try:
        sock.bind((host, port))
    except OSError:
        sock.close()
        raise
    return sock


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="ymir serve", description="Ymir web server")
    ap.add_argument("--host", default=os.environ.get("YMIR_HOST") or DEFAULT_HOST)
    ap.add_argument("--port", type=int, default=int(os.environ.get("YMIR_PORT") or DEFAULT_PORT))
    ap.add_argument("--no-worker", action="store_true", help="serve the web app only (run `ymir worker` apart)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # Bind first: a busy port is a one-line error, before the worker starts or a URL is printed.
    try:
        sock = bind(args.host, args.port)
    except OSError as e:
        print(f"ymir: cannot listen on {args.host}:{args.port} ({e.strerror or e}). Another Ymir or another "
              f"program uses it; pick a free port with --port N.", file=sys.stderr)
        return 2
    store.connect().close()  # create the schema (and the CEO agent) before the first request
    from ymir import llm
    if not args.no_worker:
        from ymir import worker
        worker.start_thread()
    if not token() and args.host not in LOOPBACK + ("localhost",):
        log.warning("listening on %s without YMIR_TOKEN: only loopback clients get in", args.host)
    url = f"http://{args.host}:{args.port}/"
    line = f"Ymir on {url} (driver {llm.driver_name()}, home {store.home()})"
    if token():
        line += f"\nLogin link: {url}login?token={quote(token(), safe='')}"
    print(line, flush=True)
    if window_terminal():
        # Never into a log file: an agent can read a file, and the code is the human's. A code dies after CODE_LIFE,
        # so Enter in this terminal prints a new link.
        def link() -> None:      # the words are the slot window.link (values: minutes, url)
            print(plugins.text("window.link", minutes=int(CODE_LIFE / 60), url=f"{url}window?code={window_code()}"),
                  flush=True)

        def links() -> None:
            for _ in sys.stdin:
                link()
        link()
        threading.Thread(target=links, name="window-links", daemon=True).start()
    else:                        # no link is printed here; the slot window.none says where a person gets one
        print(plugins.text("window.none"), flush=True)
    web.run_app(make_app(), sock=sock, access_log=None, print=None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
