"""Ymir as a desktop app: the web server and the worker run in this process, the UI in the system web view.

    ymir-desktop          open the office in YMIR_HOME (default ~/.ymir)

Needs the `desktop` extra (pywebview). The packaged app (packaging/desktop) is this module frozen with PyInstaller,
with the `ymir` command line next to it for the agents.

One app per YMIR_HOME: a second start brings the first window to the front and exits. The port is YMIR_PORT (default
8080) when it is free, else any free port; the choice is in YMIR_HOME/desktop.json. Everything the app logs goes to
YMIR_HOME/desktop.log (a windowed app has no terminal).

POST /desktop/raise and /desktop/quit steer the running app (the second start, an updater, a test). Both need the
X-Ymir-Desktop header with the key from desktop.json, so a web page in a browser cannot call them.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

from . import osdep, store

HOST = "127.0.0.1"
T0 = time.time()
log = logging.getLogger("ymir.desktop")


def info_file() -> Path:
    return store.home() / "desktop.json"


def write_info(d: Dict[str, Any]) -> None:
    tmp = info_file().with_suffix(".tmp")
    tmp.write_text(json.dumps(d), encoding="utf-8")
    os.chmod(tmp, 0o600)                      # it holds the key of /desktop/quit
    osdep.replace(tmp, info_file())


def tell(what: str) -> bool:
    """Send `raise` or `quit` to the app that runs on this YMIR_HOME. False when it does not answer."""
    try:
        info = json.loads(info_file().read_text(encoding="utf-8"))
        req = urllib.request.Request(f"http://{HOST}:{int(info['port'])}/desktop/{what}", data=b"", method="POST",
                                     headers={"X-Ymir-Desktop": info["key"]})
        urllib.request.urlopen(req, timeout=5).read()
        return True
    except (OSError, ValueError, KeyError):
        return False


class Server:
    """The aiohttp app on its own thread and event loop (the web view owns the main thread)."""

    def __init__(self, sock: Any, key: str, do: Dict[str, Any]) -> None:
        self.sock, self.key, self.do = sock, key, do
        self.loop = asyncio.new_event_loop()
        self.up = threading.Event()
        self.thread = threading.Thread(target=self._run, name="server", daemon=True)

    async def _tell(self, req: Any) -> Any:
        from aiohttp import web

        from . import server
        fn = self.do.get(req.match_info["what"])
        if not fn or not server.is_loopback(req) or not secrets.compare_digest(
                req.headers.get("X-Ymir-Desktop", ""), self.key):
            raise web.HTTPNotFound()
        fn()
        return web.json_response({"ok": True})

    def _run(self) -> None:
        from aiohttp import web

        from . import server
        asyncio.set_event_loop(self.loop)
        app = server.make_app()
        app.router.add_post("/desktop/{what}", self._tell)
        self.runner = web.AppRunner(app, access_log=None)
        self.loop.run_until_complete(self.runner.setup())
        self.loop.run_until_complete(web.SockSite(self.runner, self.sock).start())
        self.up.set()
        self.loop.run_forever()
        self.loop.run_until_complete(self.runner.cleanup())

    def start(self) -> None:
        self.thread.start()
        self.up.wait()

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)


def main(argv: Optional[list] = None) -> int:
    home = store.home()
    home.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s",
                        handlers=[logging.FileHandler(home / "desktop.log", encoding="utf-8")])
    lock = osdep.lock_file(home / "desktop.lock")
    if lock is None:
        log.info("second start (pid %d): %s", os.getpid(),
                 "asked the first window to come to the front" if tell("raise") else "the first app did not answer")
        return 0
    try:
        import webview
    except ImportError:
        print("ymir-desktop needs pywebview: pip install 'ymir-office[desktop]'", file=sys.stderr)
        return 2
    from . import demo, llm, server, stream, worker
    osdep.die_with_children()
    port = demo.pick_port(HOST, int(os.environ.get("YMIR_PORT") or server.DEFAULT_PORT))
    os.environ["YMIR_HOST"], os.environ["YMIR_PORT"] = HOST, str(port)   # agents.base_url() reads these
    sock = server.bind(HOST, port)
    store.connect().close()
    w = worker.start_thread()
    url = f"http://{HOST}:{port}/"
    window = webview.create_window("Ymir", url, width=1280, height=832, min_size=(640, 480))

    def show() -> None:
        window.restore()
        window.show()

    key = secrets.token_urlsafe(24)
    srv = Server(sock, key, {"raise": show, "quit": window.destroy})
    srv.start()
    write_info({"pid": os.getpid(), "port": port, "url": url, "started": T0, "key": key})
    log.info("serving %s after %.2f s (pid %d, home %s, driver %s, worker %s, frozen %s, python %s)", url,
             time.time() - T0, os.getpid(), home, llm.driver_name(), "here" if w else "elsewhere",
             bool(getattr(sys, "frozen", False)), sys.executable)
    window.events.loaded += lambda: log.info("window loaded %.2f s after start", time.time() - T0)
    # Not private: drafts, column widths and the read marks live in the web view's local storage.
    webview.start(private_mode=False, storage_path=str(home / "webview"))
    log.info("window closed: stopping")
    if w:
        w.stop.set()
    ended = stream.kill_running()
    if ended:
        log.info("ended %d running turns; the next start runs them again", ended)
    srv.stop()
    info_file().unlink(missing_ok=True)
    lock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
