"""Does a PUBLISHED Ymir Mac app show the "newer version" notice? Run by .github/workflows/update-notice.yml.

    python packaging/desktop/update_notice.py --app /path/Ymir.app --feed local|real --expect 0.1.1 --out out/update

The app is the file people downloaded (not a build of this checkout). It is started twice with a bare environment
(`env -i` with HOME, PATH and the three YMIR_ variables below: nothing of the runner reaches it, such as its own
list of certificate authorities), on one fresh YMIR_HOME:
    --feed real    the app asks its built-in feed (GitHub's releases/latest) over the network
    --feed local   the app asks a server of this script on 127.0.0.1 that answers with the public feed's own JSON
                   of today, in which every old version number is replaced by --expect (what the feed will say
                   once that version is published)
Result files, in the form of the smoke rows: U1.none (local feed) or U2.none (real feed) for the first start, and
U3.none for the second start (what it shows is reported, not judged), with update-start1.png and update-start2.png.
"""
from __future__ import annotations

import argparse
import http.server
import json
import os
import socketserver
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

FEED = "https://api.github.com/repos/esbenkc/ymir/releases/latest"
RUN = os.environ.get("GITHUB_RUN_ID") or f"local-{int(time.time())}"
IMAGE = " ".join(x for x in (os.environ.get("ImageOS"), os.environ.get("ImageVersion"), os.environ.get("RUNNER_ARCH")) if x)


def wait(what: Callable[[], Any], timeout: float, step: float = 0.3) -> Any:
    end = time.time() + timeout
    while time.time() < end:
        v = what()
        if v:
            return v
        time.sleep(step)
    return what()


class App:
    def __init__(self, app: Path, home: Path, extra: Dict[str, str]) -> None:
        self.bin, self.home = app / "Contents" / "MacOS" / "ymir-desktop", home
        self.env = {"HOME": os.environ["HOME"], "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "YMIR_HOME": str(home),
                    "YMIR_DESKTOP_TEST": "1", **extra}
        self.proc: Optional[subprocess.Popen] = None
        self.steps: Dict[str, str] = {}              # the rows of the first-run screen after office() closed them

    def start(self) -> bool:
        cmd = ["env", "-i"] + [f"{k}={v}" for k, v in self.env.items()] + [str(self.bin)]
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return bool(wait(lambda: self.info().get("port") and "window loaded" in self.log(), 90))

    def info(self) -> Dict[str, Any]:
        try:
            return json.loads((self.home / "desktop.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def log(self) -> str:
        try:
            return (self.home / "desktop.log").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def js(self, code: str, timeout: float = 20) -> Any:
        inbox, out = self.home / "desktop-eval.js", self.home / "desktop-eval.out"
        out.unlink(missing_ok=True)
        tmp = self.home / "desktop-eval.tmp"
        tmp.write_text(code, encoding="utf-8")
        os.replace(tmp, inbox)
        if not wait(out.exists, timeout, 0.1):
            return None
        time.sleep(0.05)
        try:
            return json.loads(out.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def api(self, path: str) -> Any:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.info()['port']}{path}", timeout=15) as r:
            return json.loads(r.read())

    def office(self) -> None:
        """Past the first-run screen (the notice is a line of the office), by its own Skip buttons."""
        if not str(self.js("location.pathname")).endswith("/welcome"):
            return

        def state(step: str) -> str:
            try:
                return str(self.api("/api/onboarding")["steps"][step]["state"])
            except (OSError, KeyError, ValueError, TypeError):
                return "?"
        # The Skip button of a row is there only when the page has drawn it (the model row waits for its probe), and
        # the office opens only when no row is open: click each Skip until the app itself says the row is closed.
        for step in ("demo", "model", "you", "first"):
            for _ in range(30):
                if state(step) != "todo":
                    break
                self.js(f"(function(){{var b=document.querySelector('[data-skip=\"{step}\"]');if(b&&!b.disabled)b.click();return 1}})()")
                time.sleep(1.0)
        self.steps = {step: state(step) for step in ("demo", "model", "you", "first")}
        self.js("location.href = './'")
        wait(lambda: self.js("document.readyState + location.pathname") == "complete/", 20, 0.5)

    def quit(self) -> None:
        i = self.info()
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{i['port']}/desktop/quit", data=b"", method="POST",
                                         headers={"X-Ymir-Desktop": i.get("key", "")})
            urllib.request.urlopen(req, timeout=5).read()
        except (OSError, KeyError):
            pass
        if self.proc is not None:
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def result(out: Path, row: str, checks: List[Dict[str, Any]], shots: List[str], lines: List[str]) -> bool:
    ok = bool(checks) and all(c["want"] == c["got"] for c in checks)
    res = {"row": row, "notch": "none", "target": "mac-arm64", "run": RUN, "status": "PASS" if ok else "FAIL", "image": IMAGE,
           "commit": os.environ.get("GITHUB_SHA", "unknown"), "shots": shots, "checks": checks}
    (out / f"{row}.none.result.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    (out / f"{row}.none.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(("PASS " if ok else "FAIL ") + row + ": " + "; ".join(f"{c['name']}={c['got']!r}" for c in checks)[:900], flush=True)
    return ok


def one_start(app: App, out: Path, name: str, expect: str) -> Dict[str, Any]:
    loaded = app.start()
    app.office()
    bar = wait(lambda: app.js("(document.getElementById('update-bar')||{}).innerText||''"), 60, 1.0)
    time.sleep(1.0)
    shot = out / f"{name}.png"
    subprocess.run(["screencapture", "-x", str(shot)], timeout=60)
    seen = {"loaded": loaded, "page": app.js("location.pathname"), "first_run_rows": app.steps,
            "bar": str(bar or ""), "link": app.js("(document.querySelector('#update-bar a')||{}).href||''"),
            "api": app.api("/api/update") if loaded else {}, "shot": shot.name if shot.exists() else "none",
            "version": (app.log().split("Ymir ", 1)[-1].split(" ", 1)[0] if "Ymir " in app.log() else ""),
            "log": [ln for ln in app.log().splitlines() if "update" in ln.lower()][-4:]}
    try:
        seen["kept"] = json.loads((app.home / "update.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        seen["kept"] = None
    app.quit()
    time.sleep(3)
    print(json.dumps({name: seen}, default=str)[:1500], flush=True)
    return seen


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--app", required=True)
    ap.add_argument("--feed", required=True, choices=["local", "real"])
    ap.add_argument("--expect", required=True, help="the version the notice must name, e.g. 0.1.1")
    ap.add_argument("--from-version", default="0.1.0")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    home = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / f"ymir-update-{a.feed}-{int(time.time())}"
    home.mkdir(parents=True)
    extra: Dict[str, str] = {}
    lines = [f"run={RUN} image={IMAGE} app={a.app} feed={a.feed} expect={a.expect}",
             "the app is started with `env -i` and HOME, PATH, YMIR_HOME, YMIR_DESKTOP_TEST" + (", YMIR_UPDATE_FEED" if a.feed == "local" else "")]
    srv = None
    if a.feed == "local":
        # This script's own read of the public feed carries the job's token when it has one: GitHub's runners share
        # their addresses, and a read without a token is often refused there (403, rate limit). The app under test
        # never gets the token: it is started with `env -i` and asks the server below.
        head = {"User-Agent": "ymir-update-notice-test", "Accept": "application/vnd.github+json"}
        if os.environ.get("GH_TOKEN"):
            head["Authorization"] = "Bearer " + os.environ["GH_TOKEN"]
        with urllib.request.urlopen(urllib.request.Request(FEED, headers=head), timeout=30) as r:
            today = r.read()
        body = today.replace(a.from_version.encode(), a.expect.encode())
        lines.append(f"local feed: the public feed's JSON of today ({len(today)} bytes, tag {json.loads(today).get('tag_name')}) with "
                     f"{today.count(a.from_version.encode())} places '{a.from_version}' replaced by '{a.expect}'")
        (out / "local-feed.json").write_bytes(body)

        class Server(http.server.ThreadingHTTPServer):
            def server_bind(self) -> None:           # not HTTPServer's: it looks the host name up on the local network
                socketserver.TCPServer.server_bind(self)
                self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

        class Feed(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                pass
        srv = Server(("127.0.0.1", 0), Feed)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        extra["YMIR_UPDATE_FEED"] = f"http://127.0.0.1:{srv.server_address[1]}/latest.json"
    if a.feed == "real":
        # The app asks GitHub without a token, as on a user's Mac. GitHub allows 60 such reads an hour per address,
        # and the runners share their addresses: run 51980585251 got "HTTP 403" in the app's own log. So this
        # script first asks the same way itself and waits until this address is allowed again, then starts the app.
        deadline = time.time() + 55 * 60
        while True:
            code, left, reset = 0, "?", 0.0
            try:
                with urllib.request.urlopen(urllib.request.Request(FEED, headers={"User-Agent": "ymir-update-notice-test"}), timeout=30) as r:
                    code, left, reset = r.status, r.headers.get("x-ratelimit-remaining", "?"), float(r.headers.get("x-ratelimit-reset") or 0)
            except urllib.error.HTTPError as e:
                code, left, reset = e.code, e.headers.get("x-ratelimit-remaining", "?"), float(e.headers.get("x-ratelimit-reset") or 0)
            except OSError as e:
                lines.append(f"this script's own read without a token: {type(e).__name__}")
            lines.append(f"{time.strftime('%H:%M:%S', time.gmtime())}Z this script's own read without a token from this address: HTTP {code}, "
                         f"reads left this hour {left}")
            print(lines[-1], flush=True)
            if code == 200 and str(left).isdigit() and int(left) >= 1:
                break
            if time.time() > deadline:
                lines.append("this address was not allowed again within 55 minutes: the app is started all the same")
                break
            time.sleep(min(max(reset - time.time() + 3, 20), 600))
    app = App(Path(a.app), home, extra)
    s1 = one_start(app, out, "update-start1", a.expect)
    s2 = one_start(app, out, "update-start2", a.expect)
    if srv is not None:
        srv.shutdown()
    lines += [f"start 1: {json.dumps(s1, default=str)}", f"start 2: {json.dumps(s2, default=str)}"]
    want_link = f"https://github.com/esbenkc/ymir/releases/tag/v{a.expect}"
    feed_used = (s1.get("kept") or {}).get("feed")
    ok = result(out, "U1" if a.feed == "local" else "U2", [
        {"name": f"the published {a.from_version} app shows the notice with the new version", "want": True,
         "got": a.expect in s1["bar"], "how": "self", "carries": True,
         "control": {"what": f"the same test for the app's own version {a.from_version} in the notice", "want": True,
                     "got": a.from_version in s1["bar"]}},
        {"name": "GET /api/update says newer, and names the version", "want": [True, a.expect],
         "got": [s1["api"].get("newer"), s1["api"].get("latest")], "how": "read"},
        {"name": "the notice links to that version's release page", "want": want_link, "got": s1["link"], "how": "self"},
        {"name": "the app that ran is the published one", "want": a.from_version, "got": s1["version"], "how": "read"},
        {"name": "the feed it asked", "want": "the public feed" if a.feed == "real" else "this script's server",
         "got": "the public feed" if feed_used == FEED else ("this script's server" if str(feed_used).startswith("http://127.0.0.1") else str(feed_used)),
         "how": "read"},
    ], [s1["shot"]], lines)
    result(out, "U3", [
        {"name": "second start of the same app on the same home: what it shows (reported, not judged)", "want": s2["bar"], "got": s2["bar"],
         "how": "self", "carries": True, "control": {"what": "the first start's notice", "want": "", "got": s1["bar"]}},
        {"name": "the window loaded", "want": True, "got": s2["loaded"], "how": "self"},
    ], [s2["shot"]], lines)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
