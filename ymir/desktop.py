"""Ymir as a desktop app: the web server and the worker run in this process, the UI in the system web view.

    ymir-desktop          open the office in YMIR_HOME (default ~/.ymir)

Needs the `desktop` extra (pywebview). The packaged app (packaging/desktop) is this module frozen with PyInstaller,
with the `ymir` command line next to it for the agents.

One app per YMIR_HOME: a second start brings the first window to the front and exits. The port is YMIR_PORT (default
8080) when it is free, else any free port; the choice is in YMIR_HOME/desktop.json. Everything the app logs goes to
YMIR_HOME/desktop.log (a windowed app has no terminal).

POST /desktop/raise and /desktop/quit steer the running app (the second start, an updater, a test). Both need the
X-Ymir-Desktop header with the key from desktop.json, so a web page in a browser cannot call them.

Drafts, column widths and read marks live in the web view's local storage, which belongs to one origin (the origin
includes the port) and which macOS keeps under ~/Library. So the app keeps a copy in YMIR_HOME/webview-storage.json
and GET /desktop/start puts back what is missing before the office loads: after a port change, and on macOS at
every start, because there the web view runs without a store of its own. That keeps every file of the app in
YMIR_HOME; on quit the app also removes the two cache folders macOS makes for it.

On macOS the office can also live in the notch (ymir/notch.py): a small black island at the top of the screen with
the agents' faces, a peek at each new reply, and the narrow office when you open it. GET and POST /desktop/notch
read and change its settings (YMIR_HOME/notch.json); the page's settings row calls them. Not chosen yet = shown on
a screen with a notch, not shown on a screen without one. The island is there while the app runs.

YMIR_DESKTOP_TEST=1 (the smoke test only): JavaScript written to YMIR_HOME/desktop-eval.js runs in the window and its
result lands in desktop-eval.out, so a test can press the real buttons.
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
BUNDLE_ID = "com.useymir.desktop"             # packaging/desktop/ymir.spec
MAC = sys.platform == "darwin"
T0 = time.time()
log = logging.getLogger("ymir.desktop")


def info_file() -> Path:
    return store.home() / "desktop.json"


def write_info(d: Dict[str, Any]) -> None:
    tmp = info_file().with_suffix(".tmp")
    tmp.write_text(json.dumps(d), encoding="utf-8")
    os.chmod(tmp, 0o600)                      # it holds the key of /desktop/quit
    osdep.replace(tmp, info_file())


def storage_file() -> Path:
    return store.home() / "webview-storage.json"


START_PAGE = """<!doctype html><meta charset="utf-8"><title>Ymir</title><script>
(function () {
  var saved = %s, to = %s;
  try {
    if (saved) for (var k in saved.items) if (localStorage.getItem(k) === null) localStorage.setItem(k, saved.items[k]);
  } catch (e) {}
  location.replace(to);
})();
</script>"""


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

    def __init__(self, sock: Any, key: str, do: Dict[str, Any], notch: Any = None) -> None:
        self.sock, self.key, self.do, self.notch = sock, key, do, notch
        self.loop = asyncio.new_event_loop()
        self.up = threading.Event()
        self.thread = threading.Thread(target=self._run, name="server", daemon=True)

    async def _start(self, req: Any) -> Any:
        """The window's first page: put back what the saved local storage has and this window lacks, then go on."""
        from aiohttp import web

        from . import server
        if not (server.is_loopback(req) and server.is_local_page(req)):
            raise web.HTTPNotFound()
        try:
            saved = json.loads(storage_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = None
        to = "/welcome" if req.query.get("to") == "welcome" else "/"
        return web.Response(text=START_PAGE % (json.dumps(saved).replace("</", "<\\/"), json.dumps(to)),
                            content_type="text/html", charset="utf-8", headers={"Cache-Control": "no-store"})

    async def _notch(self, req: Any) -> Any:
        """The notch settings, for the page of this app only. {"available": false} where there is no notch code
        (Windows, Linux)."""
        from aiohttp import web

        from . import server
        if not (server.is_loopback(req) and server.is_local_page(req)):
            raise web.HTTPNotFound()
        if self.notch is None:
            return web.json_response({"available": False})
        if req.method == "POST":
            if req.content_type != "application/json":         # a form or text/plain post of another page: no
                raise web.HTTPUnsupportedMediaType()
            try:
                body = await req.json()
            except ValueError:
                raise web.HTTPBadRequest() from None
            change = {k: body[k] for k in ("on", "hover", "key") if isinstance(body, dict) and isinstance(body.get(k), bool)}
            return web.json_response(await asyncio.to_thread(self.notch.change, change))
        return web.json_response(self.notch.view())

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
        app.router.add_get("/desktop/notch", self._notch)
        app.router.add_post("/desktop/notch", self._notch)
        app.router.add_post("/desktop/{what}", self._tell)
        app.router.add_get("/desktop/start", self._start)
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


def keep_storage(window: Any, port: int, stop: threading.Event) -> None:
    """Every few seconds: copy the window's local storage to storage_file() (only when it changed)."""
    last = None
    while not stop.wait(2):
        try:
            items = window.evaluate_js("JSON.stringify(Object.assign({}, localStorage))")
        except Exception:  # noqa: BLE001  (the window is closing, or the page is between two loads)
            continue
        if isinstance(items, str) and items != last and "127.0.0.1" in (window.get_current_url() or ""):
            last = items
            tmp = storage_file().with_suffix(".tmp")
            tmp.write_text(json.dumps({"port": port, "items": json.loads(items)}), encoding="utf-8")
            osdep.replace(tmp, storage_file())


def test_driver(window: Any, home: Path, stop: threading.Event) -> None:
    inbox, out = home / "desktop-eval.js", home / "desktop-eval.out"
    while not stop.wait(0.2):
        if inbox.exists():
            try:
                js = inbox.read_text(encoding="utf-8")
                inbox.unlink()
                res = window.evaluate_js(js)
            except Exception as e:  # noqa: BLE001  (the test reads the error)
                res = {"error": repr(e)}
            out.write_text(json.dumps(res, default=str), encoding="utf-8")


def main(argv: Optional[list] = None) -> int:
    os.environ["YMIR_DESKTOP"] = "1"          # the first-run screen and the "no model yet" queue (ymir/onboarding.py)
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
    from . import __version__, llm, onboarding, server, stream, worker
    osdep.die_with_children()
    try:        # the usual port when it is free (also right after the last quit), else any free one
        sock = server.bind(HOST, int(os.environ.get("YMIR_PORT") or server.DEFAULT_PORT))
    except OSError:
        sock = server.bind(HOST, 0)
    port = sock.getsockname()[1]
    os.environ["YMIR_HOST"], os.environ["YMIR_PORT"] = HOST, str(port)   # agents.base_url() reads these
    c = store.connect()
    first_run = onboarding.view(c)["start"] == "welcome"      # also starts the model probe, on its own thread
    c.close()
    w = worker.start_thread()
    url = f"http://{HOST}:{port}/"
    try:
        screen = webview.screens[0]
        size = (min(1280, screen.width - 48), min(832, screen.height - 96))      # fit a small screen
    except Exception:  # noqa: BLE001  (no screen information: the default size)
        size = (1280, 832)
    window = webview.create_window("Ymir", f"{url}desktop/start?to={'welcome' if first_run else 'office'}",
                                   width=size[0], height=size[1], min_size=(640, 480))

    def show() -> None:
        window.restore()
        window.show()

    def open_settings() -> None:
        """The app menu's Settings item (Cmd-comma): the window comes forward with Settings open. From the first-run
        screen it goes to the office first."""
        show()
        threading.Thread(target=lambda: window.evaluate_js(
            "window.ymirSettings ? ymirSettings.open() : (location.href = './#settings')"),
            name="settings", daemon=True).start()

    island = None
    if MAC:
        try:
            from . import notch
            island = notch.Controller(f"{url}?notch=1", home, open_settings)
        except Exception as e:  # noqa: BLE001  (the office must open when the notch code cannot load)
            log.error("the notch is off: %r", e)
    key = secrets.token_urlsafe(24)
    from . import selfupdate
    selfupdate.window = window
    marker = os.environ.pop("YMIR_UPDATE_READY", "")
    if marker:
        def acknowledge():
            dest = Path(marker)
            if (dest.name == "ready" and dest.parent.name.startswith(".ymir-update-")
                    and (window.get_current_url() or "").startswith(url)):
                for _ in range(160):
                    if window.evaluate_js("document.documentElement.dataset.ymirReady === '1' || "
                                          "document.documentElement.dataset.ready === '1'"):
                        with dest.open("x") as f:
                            f.write(__version__)
                        return
                    time.sleep(.25)
        window.events.loaded += acknowledge
    srv = Server(sock, key, {"raise": show, "quit": window.destroy}, island)
    srv.start()
    write_info({"pid": os.getpid(), "port": port, "url": url, "started": T0, "key": key})
    log.info("Ymir %s serving %s after %.2f s (pid %d, home %s, driver %s, worker %s, frozen %s, python %s)",
             __version__, url, time.time() - T0, os.getpid(), home, llm.driver_name(), "here" if w else "elsewhere",
             bool(getattr(sys, "frozen", False)), sys.executable)
    window.events.loaded += lambda: log.info("window loaded %.2f s after start (%s)", time.time() - T0,
                                             (window.get_current_url() or "").split("?")[0])
    stop = threading.Event()

    def helpers() -> None:
        threading.Thread(target=keep_storage, args=(window, port, stop), name="storage", daemon=True).start()
        if os.environ.get("YMIR_DESKTOP_TEST"):
            threading.Thread(target=test_driver, args=(window, home, stop), name="test", daemon=True).start()
            if island:
                threading.Thread(target=island.test_driver, args=(stop,), name="notch-test", daemon=True).start()
        if island:
            # After the window's first real page: the island shares the window's local storage, and the start
            # page (GET /desktop/start) has to put the saved one back first.
            def when_loaded() -> None:
                for _ in range(150):
                    if stop.wait(0.2):
                        return
                    try:
                        at = window.get_current_url() or ""
                    except Exception:  # noqa: BLE001  (between two loads)
                        continue
                    if at.startswith(url) and "/desktop/start" not in at:
                        break
                island.apply()
            threading.Thread(target=when_loaded, name="notch-start", daemon=True).start()

    once = threading.Lock()

    def shutdown() -> None:
        """End what the app started. Runs when the window is about to close, because on macOS a Quit from the menu
        ends the process inside the window toolkit and never comes back to this function; and again after the
        window loop (then it does nothing)."""
        if not once.acquire(blocking=False):
            return
        log.info("window closing: stopping")
        stop.set()
        if island:
            island.close()
        if w:
            w.stop.set()
        ended = stream.kill_running()
        if ended:
            log.info("ended %d running turns; the next start runs them again", ended)
        onboarding.demo_stop()
        if MAC and getattr(sys, "frozen", False):
            # macOS makes cache folders for the app's web view under ~/Library, and the web view's helper
            # processes still write there for a moment after the window is gone. A small shell removes them 3 s
            # from now.
            import subprocess
            import tempfile
            lib, tmp = Path.home() / "Library", Path(tempfile.gettempdir())   # tmp = /var/folders/../T; C = caches
            gone = [str(lib / name / BUNDLE_ID) for name in ("Caches", "WebKit", "HTTPStorages")]
            for d in (tmp, tmp.parent / "C"):                     # the web view's helpers: com.apple.WebKit.X+<id>
                gone += [str(d / BUNDLE_ID)] + [str(p) for p in d.glob(f"*+{BUNDLE_ID}")]
            # ~/Library/WebKit itself goes too when the app's folder was the only thing in it (rmdir: only if empty).
            # A file dialog (attach a file) makes macOS keep a preferences file for the app: `defaults delete` takes
            # it out through the preferences service; nothing of the app's own is kept there.
            subprocess.Popen(["/bin/sh", "-c", f'sleep 3; /usr/bin/defaults delete {BUNDLE_ID} >/dev/null 2>&1; rm -rf "$@"; '
                              'rmdir "$0" 2>/dev/null', str(lib / "WebKit"), *gone, str(lib / "Preferences" / f"{BUNDLE_ID}.plist")],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        info_file().unlink(missing_ok=True)
        log.info("stopped")

    window.events.closing += shutdown
    # Windows: the web view's store is a folder in YMIR_HOME. macOS has no such choice (it would be ~/Library), so
    # there the web view keeps nothing and webview-storage.json is the store.
    webview.start(helpers, private_mode=MAC, storage_path=str(home / "webview"))
    shutdown()
    srv.stop()
    lock.close()
    logging.shutdown()
    # Leave now: a turn thread that still reads from its ended child must not keep a windowless app alive. On
    # Windows the job (osdep.die_with_children) ends whatever the turn had started.
    os._exit(0)


if __name__ == "__main__":
    sys.exit(main())
