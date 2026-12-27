"""The notch rows of the desktop smoke test (macOS only; smoke.py calls rows() after its own first-run rows).

One result file per function of the notch: `<row>.<notch>.result.json`, where <notch> says on which kind of screen
the row ran: `none` = the runner's screen as it is (no notch: the black tab), `sim-185x32` = the same screen with a
test-only notch size (YMIR_NOTCH_TEST), so the island lays out as on a MacBook. No row runs on a real notch.

Every check says HOW it knows:
    real    a real pointer move, click or key press (Quartz events from this script) reached the app
    driver  the app's test hook called the function (YMIR_HOME/notch-eval.txt)
    read    read from outside the app: the system's window list, a file, an HTTP answer, the process list
    self    the app reports on itself through its test hook (its state, or JavaScript in its page)
The check that carries the row's claim has "carries": true and, where one exists, a "control": the same check where
it must come out differently, with what it gave. Pictures are of the whole screen, taken by the operating system.

The office in every picture is the demo story (`ymir demo --seed`), built by the app's own command line. New
messages that a row needs are copies of lines that the story already holds, posted with `ymir post`. A stop flag
(YMIR_HOME/flags/stop) keeps the stand-in model from answering in these rows.
"""
from __future__ import annotations

import json
import os
import plistlib
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

try:
    import Quartz
except ImportError:                                    # the rows then fail with this reason
    Quartz = None

SIM = "185x32"
ESC, SPACE, COMMA, RETURN = 0x35, 0x31, 0x2B, 0x24
K = {"j": 0x26, "q": 0x0C, "w": 0x0D, "h": 0x04, "m": 0x2E, "v": 0x09, "a": 0x00, "x": 0x07, "[": 0x21,
     "1": 0x12, "2": 0x13, "3": 0x14, "s": 0x01}
BUNDLE = "com.useymir.desktop"


def wait(what: Callable[[], Any], timeout: float, step: float = 0.15) -> Any:
    end = time.time() + timeout
    while time.time() < end:
        v = what()
        if v:
            return v
        time.sleep(step)
    return what()


# ---- real input (Quartz events; the runner lets this script post them) ----

def mouse_to(x: float, y: float) -> None:
    """Move the pointer; y from the top of the screen. A move event follows, so apps see the new place."""
    Quartz.CGWarpMouseCursorPosition((x, y))
    Quartz.CGAssociateMouseAndMouseCursorPosition(True)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved, (x, y), 0))


def click(x: float, y: float, right: bool = False) -> None:
    mouse_to(x, y)
    time.sleep(0.25)
    down, up, button = ((Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp, Quartz.kCGMouseButtonRight) if right
                        else (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp, Quartz.kCGMouseButtonLeft))
    for kind in (down, up):
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateMouseEvent(None, kind, (x, y), button))
        time.sleep(0.06)


def key(code: int, cmd: bool = False, opt: bool = False, shift: bool = False) -> None:
    flags = ((Quartz.kCGEventFlagMaskCommand if cmd else 0) | (Quartz.kCGEventFlagMaskAlternate if opt else 0)
             | (Quartz.kCGEventFlagMaskShift if shift else 0))
    for down in (True, False):
        e = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        Quartz.CGEventSetFlags(e, flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, e)
        time.sleep(0.06)


def windows(pid: Optional[int] = None) -> List[Dict[str, Any]]:
    """The on-screen windows, as the system lists them: owner, pid, layer, bounds (x, y from the top, w, h)."""
    out = []
    for w in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID) or []:
        b = w.get("kCGWindowBounds", {})
        d = {"number": int(w["kCGWindowNumber"]), "owner": str(w.get("kCGWindowOwnerName", "")), "pid": int(w.get("kCGWindowOwnerPID", 0)),
             "layer": int(w.get("kCGWindowLayer", 0)),
             "bounds": [float(b.get("X", 0)), float(b.get("Y", 0)), float(b.get("Width", 0)), float(b.get("Height", 0))]}
        if pid is None or d["pid"] == pid:
            out.append(d)
    return out


def cancel_sheet(pid: int, ids: set[int]) -> bool:
    """A1 can lose Escape during sheet animation. Never send it to another app."""
    def gone() -> bool:
        return ids.isdisjoint(w["number"] for w in windows(pid))

    if not ids:
        return False
    for _ in range(2):
        if front_app() != BUNDLE:
            front(BUNDLE)
        if front_app() != BUNDLE or gone():
            return False
        key(ESC)
        if wait(gone, 3):
            return True
    return False


def osa(script: str) -> str:
    try:
        return subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def finder() -> None:
    """Finder in front (it has no window in these tests): a clean screen for a picture."""
    osa('tell application "Finder" to activate')
    time.sleep(0.7)


def front(bundle: str) -> None:
    """Bring a running app to the front, as a click on its Dock icon does (LaunchServices, no Apple event)."""
    subprocess.run(["open", "-b", bundle], capture_output=True, timeout=30)
    wait(lambda: front_app() == bundle, 6, 0.3)
    time.sleep(0.4)


def display_modes() -> List[List[Any]]:
    """Every mode the main screen offers: [points wide, points high, pixels wide, pixels high]."""
    main = Quartz.CGMainDisplayID()
    modes = Quartz.CGDisplayCopyAllDisplayModes(main, {Quartz.kCGDisplayShowDuplicateLowResolutionModes: True}) or []
    return sorted({(int(Quartz.CGDisplayModeGetWidth(m)), int(Quartz.CGDisplayModeGetHeight(m)),
                    int(Quartz.CGDisplayModeGetPixelWidth(m)), int(Quartz.CGDisplayModeGetPixelHeight(m))) for m in modes})


def big_screen() -> Any:
    """Switch the main screen to its largest mode up to 1920 points wide: room for the island drawn twice as large
    (the runner's screens have 1 pixel per point, in every mode). Returns the mode to go back to, or None."""
    main = Quartz.CGMainDisplayID()
    old = Quartz.CGDisplayCopyDisplayMode(main)
    best = None
    for m in Quartz.CGDisplayCopyAllDisplayModes(main, None) or []:
        w, h = Quartz.CGDisplayModeGetWidth(m), Quartz.CGDisplayModeGetHeight(m)
        if w <= 1920 and Quartz.CGDisplayModeIsUsableForDesktopGUI(m) and (
                best is None or (w, h) > (Quartz.CGDisplayModeGetWidth(best), Quartz.CGDisplayModeGetHeight(best))):
            best = m
    if best is None or Quartz.CGDisplayModeGetWidth(best) <= Quartz.CGDisplayModeGetWidth(old) \
            or Quartz.CGDisplaySetDisplayMode(main, best, None) != 0:
        return None
    time.sleep(4)
    return old


def screen_now() -> List[float]:
    """[points wide, points high, pixels per point] of the main screen."""
    main = Quartz.CGMainDisplayID()
    b = Quartz.CGDisplayBounds(main)
    m = Quartz.CGDisplayCopyDisplayMode(main)
    return [float(b.size.width), float(b.size.height), round(Quartz.CGDisplayModeGetPixelWidth(m) / max(1.0, b.size.width), 2)]


# The "other app" of the rows about the front and the keyboard: TextEdit with one plain text file. It is started and
# brought to the front through LaunchServices (`open`), a key lands in its document, Cmd-S writes the document to
# the file, and this script reads the file. No Apple event goes to it (the system would ask for a permission, and
# that question would sit on every later picture).
OTHER = "com.apple.TextEdit"
OTHER_FILE = Path(os.environ.get("RUNNER_TEMP") or "/tmp") / "ymir-other-app.txt"


def calm() -> None:
    """The other app in front (its document has the keyboard)."""
    if not OTHER_FILE.exists():
        OTHER_FILE.write_text("", encoding="utf-8")
    subprocess.run(["open", "-a", "TextEdit", str(OTHER_FILE)], timeout=30)
    wait(lambda: front_app() == OTHER, 8, 0.3)
    time.sleep(0.5)


def other_window() -> List[float]:
    """The other app's document window: [x, y from the top, w, h]."""
    ws = [w for w in windows() if w["owner"] == "TextEdit" and w["layer"] == 0 and w["bounds"][2] > 200]
    return ws[0]["bounds"] if ws else [0.0, 0.0, 0.0, 0.0]


def other_text(empty_after: bool = True) -> str:
    """What the other app's document holds now (Cmd-S, then the file). Then the document is emptied again."""
    calm()
    key(K["s"], cmd=True)
    time.sleep(1.0)
    try:
        text = OTHER_FILE.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = "?"
    if empty_after and text:
        key(K["a"], cmd=True)
        key(0x33)                                         # delete
        key(K["s"], cmd=True)
        time.sleep(0.6)
    return text.strip().lower()


def front_app() -> str:
    """The bundle id of the app in front, from LaunchServices (no Apple event)."""
    try:
        asn = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True, timeout=15).stdout.strip()
        out = subprocess.run(["lsappinfo", "info", "-only", "bundleid", asn], capture_output=True, text=True, timeout=15).stdout
        return out.split("=", 1)[1].strip().strip('"') if "=" in out else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def usage_keys(plist: Dict[str, Any]) -> List[str]:
    """The Info.plist keys with which an app asks for a macOS permission."""
    return sorted(k for k in plist if "UsageDescription" in k)


class NRow:
    """One cell of the proof matrix for the notch (same files as smoke.Row, plus notch, how, control, shots)."""

    def __init__(self, ctx: "Ctx", row: str) -> None:
        self.c, self.id, self.name = ctx, row, f"{row}.{ctx.notch}"
        self.checks: List[Dict[str, Any]] = []
        self.shots: List[str] = []
        m = ctx.m
        self.lines = [f"run={m.RUN} started={time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} row={row} "
                      f"notch={ctx.notch} target={ctx.s.target} image={m.IMAGE} commit={m.COMMIT}",
                      "how per check: real = a pointer move, click or key press posted by this script as a system "
                      "event; driver = the app's test hook called the function; read = read from outside the app; "
                      "self = the app reports on itself. Pictures are of the whole screen, taken by the system."]

    def log(self, line: str) -> None:
        self.lines.append(line)

    def check(self, name: str, want: Any, got: Any, how: str = "self", carries: bool = False,
              control: Optional[Dict[str, Any]] = None) -> bool:
        c: Dict[str, Any] = {"name": name, "want": want, "got": got, "how": how}
        if carries:
            c["carries"] = True
        if control is not None:
            c["control"] = control
        self.checks.append(c)
        self.log(f"check {name} [{how}]: want={want!r} got={got!r}" + (f" control={control!r}" if control else ""))
        return want == got

    def shot(self, tag: str = "", alerts: bool = True) -> str:
        name = self.name + (f"-{tag}" if tag else "")
        got = self.c.s.shot(name)
        self.log(f"screenshot={got}")
        if got != "none":
            self.shots.append(got)
        if alerts:
            self.check(f"system alerts on screen{' (' + tag + ')' if tag else ''}", [], self.c.s.alerts(), how="read")
        return got

    def done(self) -> bool:
        m, s = self.c.m, self.c.s
        ok = bool(self.checks) and all(c["want"] == c["got"] for c in self.checks)
        res = {"row": self.id, "notch": self.c.notch.replace("sim-", "sim:"), "target": s.target, "run": m.RUN,
               "status": "PASS" if ok else "FAIL", "image": m.IMAGE, "commit": m.COMMIT, "shots": self.shots,
               "checks": self.checks}
        prefs = Path.home() / "Library" / "Preferences" / f"{BUNDLE}.plist"
        self.log(f"macOS preferences file of the app after this row ({prefs.name}): {'there' if prefs.exists() else 'not there'}")
        if not ok:                                   # what the island did last, for the reader of a failed row
            try:
                self.log("the island's last steps: " + json.dumps((self.c.st() or {}).get("events") or [])[:6000])
            except Exception as e:  # noqa: BLE001
                self.log(f"no state: {e}")
        (s.out / f"{self.name}.result.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
        (s.out / f"{self.name}.log").write_text("\n".join(self.lines) + "\n", encoding="utf-8")
        print(f"{'PASS' if ok else 'FAIL'} {self.name}: " + "; ".join(
            f"{c['name']}={c['got']!r}" + ("" if c["want"] == c["got"] else f" (want {c['want']!r})")
            for c in self.checks)[:900], flush=True)
        s.status[self.name] = res["status"]
        return ok


class Ctx:
    """One launch of the app on one home, with the hands the rows use."""

    def __init__(self, smoke: Any, module: Any, name: str, notch: str, template: Optional[Path], zoom: int = 1) -> None:
        self.s, self.m, self.notch, self.zoom = smoke, module, notch, zoom
        self.h = module.Home(smoke, name)
        if template is not None:
            shutil.rmtree(self.h.dir)
            shutil.copytree(template, self.h.dir)
        (self.h.dir / "flags").mkdir(exist_ok=True)
        (self.h.dir / "flags" / "stop").write_text("")          # no agent turn: no stand-in text in a picture
        self.env: Dict[str, Optional[str]] = {"YMIR_NOTCH_TEST": SIM} if notch != "none" else {}
        if zoom != 1:
            self.env["YMIR_NOTCH_SCALE"] = str(zoom)       # the island drawn larger: more pixels per point in the picture
        self.W, self.H, self.scale = screen_now()
        self.pid = 0

    # -- the app --

    def start(self, office: bool = True, extra: Optional[Dict[str, Optional[str]]] = None) -> Dict[str, Any]:
        st = self.h.start({**self.env, **(extra or {})})
        self.pid = int(self.h.info().get("pid") or 0)
        if office and st["loaded"] and st["page"].endswith("/welcome"):
            for step in ("demo", "model", "you", "first"):      # the first-run rows are not what these rows test
                self.h.click(f'[data-skip="{step}"]')
                time.sleep(0.4)
            self.h.js("location.href = './'")
            wait(lambda: self.h.js("document.readyState + location.pathname") == "complete/", 20, 0.5)
            time.sleep(1.0)
        return st

    def quit(self) -> Dict[str, Any]:
        port = int(self.h.info().get("port") or 0)
        how = self.h.quit()
        after = self.s.after_quit(port)
        after["how"] = how
        return after

    def nx(self, line: str, timeout: float = 15) -> Any:
        """One line to the notch's test hook; its JSON answer (None when the app did not answer)."""
        inbox, out = self.h.dir / "notch-eval.txt", self.h.dir / "notch-eval.out"
        out.unlink(missing_ok=True)
        tmp = self.h.dir / "notch-eval.tmp"
        tmp.write_text(line, encoding="utf-8")
        os.replace(tmp, inbox)
        if not wait(out.exists, timeout, 0.05):
            return None
        time.sleep(0.05)
        try:
            return json.loads(out.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def st(self) -> Dict[str, Any]:
        return self.nx("state") or {}

    def mode(self) -> str:
        return str(self.st().get("mode") or "")

    def until(self, mode: str, timeout: float = 5) -> bool:
        return bool(wait(lambda: self.mode() == mode, timeout))

    def njs(self, code: str) -> Any:
        """JavaScript in the notch's page (a string, a number or a boolean comes back)."""
        return (self.nx("js " + code) or {}).get("result")

    def http(self, path: str, body: Any = None, headers: Optional[Dict[str, str]] = None, raw: Optional[bytes] = None,
             method: Optional[str] = None) -> Any:
        """(status, JSON or text) of a call to the app's own server."""
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        hd = {"Content-Type": "application/json"} if body is not None else {}
        hd.update(headers or {})
        req = urllib.request.Request(f"http://127.0.0.1:{self.h.info().get('port')}{path}", data=data, headers=hd,
                                     method=method or ("GET" if data is None else "POST"))
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                text = r.read().decode("utf-8", "replace")
                code = r.status
        except urllib.error.HTTPError as e:
            text, code = e.read().decode("utf-8", "replace"), e.code
        try:
            return code, json.loads(text)
        except ValueError:
            return code, text[:200]

    def setting(self, **change: bool) -> Any:
        return self.http("/desktop/notch", change)[1]

    def prefs(self) -> Any:
        p = self.h.dir / "notch.json"
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    # -- where things are on the screen (y from the top) --

    def top_mid(self) -> List[float]:
        s = self.st().get("shape") or [0, 0, 0, 0]
        return [s[0] + s[2] / 2, 10.0]

    def away(self) -> None:
        mouse_to(40.0, self.H - 140)

    def spot(self, selector: str) -> Optional[List[float]]:
        """The middle of an element of the notch's page, in screen points."""
        r = self.njs(f"(function(){{var e=document.querySelector({json.dumps(selector)});if(!e)return '';"
                     f"var b=e.getBoundingClientRect();return JSON.stringify([b.x+b.width/2,b.y+b.height/2,b.width])}})()")
        web = self.st().get("web")
        if not r or not web:
            return None
        x, y, w = json.loads(r)
        return [web[0] + x * self.zoom, self.H - (web[1] + web[3]) + y * self.zoom] if w > 0 else None

    def bspot(self, selector: str) -> Optional[List[float]]:
        """The middle of an element of the big window's page, in screen points (the page is not zoomed)."""
        r = self.h.js(f"(function(){{var e=document.querySelector({json.dumps(selector)});if(!e)return '';"
                      f"var b=e.getBoundingClientRect();return JSON.stringify([b.x+b.width/2,b.y+b.height/2,window.innerHeight,b.width])}})()")
        big = self.big_windows()
        if not r or not big:
            return None
        x, y, inner, w = json.loads(r)
        b = big[0]["bounds"]
        return [b[0] + x, b[1] + b[3] - inner + y] if w > 0 else None

    def nclick(self, selector: str, right: bool = False) -> bool:
        p = self.spot(selector)
        if p is None:
            return False
        click(p[0], p[1], right)
        return True

    def notch_windows(self) -> List[Dict[str, Any]]:
        return [w for w in windows(self.pid) if w["layer"] == 101]

    def big_windows(self) -> List[Dict[str, Any]]:
        return [w for w in windows(self.pid) if w["layer"] == 0 and w["bounds"][2] > 300]

    def raise_big(self) -> None:
        """The app's own call that brings the big window back (also from the Dock)."""
        i = self.h.info()
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{i['port']}/desktop/raise", data=b"", method="POST",
                                         headers={"X-Ymir-Desktop": i.get("key", "")})
            urllib.request.urlopen(req, timeout=5).read()
        except (OSError, KeyError):
            pass
        time.sleep(1.0)

    def calm_spot(self) -> List[float]:
        """A point of the big window where a click does nothing: its title bar, left of the notch."""
        b = (self.big_windows() or [{"bounds": [0.0, 0.0, self.W, self.H]}])[0]["bounds"]
        return [b[0] + 150, b[1] + 12]

    def fold(self) -> None:
        """Back to the closed notch, the pointer away, nothing held."""
        self.away()
        if not self.h.info():
            return
        if self.mode() not in ("pill", ""):
            self.nx("collapse")
            self.until("pill", 3)
        time.sleep(0.3)

    def open_by_click(self) -> bool:
        """A real click on the closed notch: it opens and has the keyboard."""
        p = self.top_mid()
        click(p[0], p[1])
        return bool(wait(lambda: self.st().get("key") is True and self.mode() in ("strip", "full"), 4))

    # -- the demo office --

    def ymir(self, *args: str) -> subprocess.CompletedProcess:
        return self.h.ymir(*args)

    def threads(self) -> Dict[str, Any]:
        """The thread on the row (the story's own focus thread), one more thread of #general, and lines to reuse."""
        focus = self.h.api("/api/state").get("focus") or []
        gen = self.h.api("/api/children?parent=general&limit=50").get("messages") or []
        chans = {c["msg_id"] for c in self.h.api("/api/state").get("channels") or []}
        t1 = focus[0]["id"] if focus else None
        other = next((m["id"] for m in gen if m["id"] != t1 and m["id"] not in chans and (m.get("reply_count") or m.get("replies") or 1)), None)
        kids = self.h.api(f"/api/children?parent={t1}&limit=50").get("messages") or [] if t1 else []
        agent = next((m for m in kids if m.get("author_kind") == "agent" and m.get("text")), None)
        mine = next((m for m in gen if m.get("author_kind") != "agent" and m.get("text")), None)
        return {"t1": t1, "t1_name": focus[0]["name"] if focus else "", "other": other,
                "who": agent["author"] if agent else "odin", "who_name": agent.get("author_name") if agent else "",
                "line": agent["text"] if agent else "", "my_line": mine["text"] if mine else ""}

    def post(self, who: str, parent: int, text: str, status: str = "") -> Optional[int]:
        r = self.ymir("post", "--as", who, "--parent", str(parent), *(["--status", status] if status else []), "--json", text)
        try:
            return int(json.loads(r.stdout).get("id"))
        except (ValueError, AttributeError, TypeError):
            return None

    def delete(self, mid: Optional[int]) -> None:
        """Take back a message of your own (the office lets you delete only those)."""
        if mid:
            self.http(f"/api/messages/{mid}", method="DELETE")


def seed(smoke: Any, module: Any) -> Optional[Path]:
    """The demo story as an office folder, built once by the installed app's own command line."""
    home = smoke.work / module.ODD / "notch-template"
    shutil.rmtree(home, ignore_errors=True)
    home.mkdir(parents=True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    log = smoke.out / "notch-seed.log"
    with open(log, "w", encoding="utf-8") as f:
        p = subprocess.Popen([str(smoke.cli), "demo", "--seed", "--home", str(home), "--port", str(port), "--no-open"],
                             stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=str(smoke.work))
        ok = wait(lambda: "Seeded" in log.read_text(encoding="utf-8", errors="replace") or p.poll() is not None, 240, 1)
        p.terminate()
        try:
            p.wait(15)
        except subprocess.TimeoutExpired:
            p.kill()
    seeded = bool(ok) and "Seeded" in log.read_text(encoding="utf-8", errors="replace")
    for junk in ("desktop.json", "desktop.lock", "notch.json", "demo.log"):
        (home / junk).unlink(missing_ok=True)
    return home if seeded else None


def rows(smoke: Any, module: Any) -> None:
    def row(ctx: Ctx, rid: str, fn: Callable[[NRow], None], also: Optional[List[str]] = None) -> None:
        """Run one row. `also`: other row ids that the same run proves; they get a copy of the result file."""
        r = NRow(ctx, rid)
        try:
            fn(r)
        except Exception as e:  # noqa: BLE001  (a row that broke is a FAIL with its reason; the next rows still run)
            r.check("ran without an error", "", repr(e))
        if not r.shots and rid not in LOG_ONLY:      # every function row holds a picture: here the screen at its end
            try:
                r.shot("end", alerts=False)
            except Exception:  # noqa: BLE001
                pass
        r.done()
        src = smoke.out / f"{r.name}.result.json"
        for other in also or []:
            d = json.loads(src.read_text(encoding="utf-8"))
            d["row"], d["same_run_as"] = other, rid
            (smoke.out / f"{other}.{ctx.notch}.result.json").write_text(json.dumps(d, indent=1, default=str), encoding="utf-8")
            shutil.copyfile(smoke.out / f"{r.name}.log", smoke.out / f"{other}.{ctx.notch}.log")
            smoke.status[f"{other}.{ctx.notch}"] = d["status"]
        try:
            ctx.fold()
        except Exception:  # noqa: BLE001
            pass

    if Quartz is None:
        ctx0 = type("C", (), {"s": smoke, "m": module, "notch": "none"})()
        r = NRow(ctx0, "N19")                                                           # type: ignore[arg-type]
        r.check("the test can post system events (Quartz)", True, False, how="read")
        r.done()
        return
    template = seed(smoke, module)
    for part in (lambda: plain(smoke, module, template, row), lambda: defaults(smoke, module, template, row),
                 lambda: sim(smoke, module, template, row), lambda: outside(smoke, module, row)):
        try:
            part()
        except Exception as e:  # noqa: BLE001  (one launch that broke must not hide the others)
            print(f"notch scenario stopped: {e!r}", flush=True)
        smoke.sweep()


# ---------------------------------------------------------------- launch 1: the runner as it is (the tab), switched on

def plain(smoke: Any, module: Any, template: Optional[Path], row: Callable) -> None:
    c = Ctx(smoke, module, "notch-none", "none", template)
    (c.h.dir / "notch.json").write_text(json.dumps({"on": True}), encoding="utf-8")     # turned on by hand
    st = c.start()
    wait(lambda: c.mode() == "pill", 30, 0.5)
    t = c.threads()
    c.away()
    calm()

    def p1(r: NRow) -> None:
        plist = plistlib.loads((smoke.app / "Contents" / "Info.plist").read_bytes())
        with_key = dict(plist, NSMicrophoneUsageDescription="x")
        r.check("Info.plist keys that ask for a permission", [], usage_keys(plist), how="read", carries=True,
                control={"what": "the same reader on a copy of the plist with a microphone key added",
                         "want": ["NSMicrophoneUsageDescription"], "got": usage_keys(with_key)})
        r.check("the seeded demo office is in the app", True, bool(template) and bool(t["t1"]), how="read")
        r.check("the window loaded", True, st["loaded"], how="self")
        r.log(f"screen now [points wide, points high, pixels per point]: {screen_now()}; modes it offers "
              f"[points w, h, pixels w, h]: {display_modes()}")
        r.shot()
    row(c, "P1", p1)

    def n19(r: NRow) -> None:
        s = c.st()
        r.log(f"state={json.dumps({k: s.get(k) for k in ('mode', 'shape', 'frame', 'screen', 'level')})}")
        r.check("this screen has no notch", 0.0, (s.get("screen") or {}).get("top"), how="self")
        bar = (s.get("screen") or {}).get("bar")
        ws = c.notch_windows()
        c.setting(on=False)                                          # the control: the same reader with the switch off
        wait(lambda: len(c.notch_windows()) == 0, 5)
        off_n = len(c.notch_windows())
        c.setting(on=True)
        wait(lambda: len(c.notch_windows()) == 1 and c.mode() == "pill", 8)
        r.check("a window of the app above the menu bar (layer 101)", 1, len(ws), how="read", carries=True,
                control={"what": "the same reader with the switch off", "want": 1, "got": off_n})
        r.check("the closed tab: 150 pt and two ears wide, as high as the menu bar", [150 + 2 * 76, bar],
                [round(s["shape"][2]), s["shape"][3] - 2], how="self")
        r.shot()
    row(c, "N19", n19)

    def n20(r: NRow) -> None:
        s, ws = c.st(), c.notch_windows()
        b = ws[0]["bounds"] if ws else [0, 0, 0, 0]
        r.check("the panel hangs from the top edge, centred", [0.0, True], [b[1], abs(b[0] + b[2] / 2 - c.W / 2) <= 1],
                how="read", carries=True, control={"what": "the office window's top edge", "want": "not 0",
                                                   "got": (c.big_windows() or [{"bounds": [0, -1]}])[0]["bounds"][1]})
        r.shot()
        r.check("level above the menu bar", 101, s.get("level"), how="self")
        r.check("on every Space, over a full-screen app, not in window cycling (1 | 16 | 64 | 256)", 337, s.get("behavior"), how="self")
        r.check("Cmd-H does not hide it", False, s.get("can_hide"), how="self")
        r.log("not tested here: a second screen, a real full-screen app, a window tiler")
    row(c, "N20", n20)

    def n16(r: NRow) -> None:
        def loads(tid: Any) -> float:
            return c.njs("performance.getEntriesByType('resource').filter(function(e){return /children\\?parent=" + str(int(tid or 0))
                         + "(\\D|$)/.test(e.name)}).length") or 0
        n, off_row = loads(t["t1"]), loads(t["other"]) if t["other"] else 0
        r.check("the thread on the row was loaded before it was opened", True, n >= 1, how="self", carries=True,
                control={"what": "loads of a thread that is not on the row", "want": True, "got": off_row >= 1})
        r.log(f"loads of the thread on the row: {n}; of a thread that is not on the row: {off_row}; the notch has opened no thread yet")
    row(c, "N16", n16)

    def n1(r: NRow) -> None:
        before = c.njs("document.querySelectorAll('#notchpill .ear.l .ear-av').length")
        mid = c.post(t["who"], t["other"] or t["t1"], t["line"], "working")
        got = wait(lambda: c.njs("document.querySelectorAll('#notchpill .ear.l .ear-av').length") == 1, 8)
        r.check("one agent works: one face in the left ear", 1, c.njs("document.querySelectorAll('#notchpill .ear.l .ear-av').length"),
                how="self", carries=True, control={"what": "before the working message", "want": 0, "got": before})
        r.log(f"working message id={mid} by {t['who']} shown={bool(got)}; it stays 'working' for the rest of this launch "
              "(only the worker ends a turn), so the face is in the later pictures too")
        r.shot()
    row(c, "N1", n1)

    reply: Dict[str, Any] = {}

    def n3(r: NRow) -> None:
        time.sleep(1.0)
        calm = c.mode()
        t0 = time.time()
        reply["id"] = c.post(t["who"], t["t1"], t["line"])
        came = c.until("peek", 8)
        up = time.time()
        r.check("a new reply from an agent shows the card", True, came, how="self", carries=True,
                control={"what": "the mode before the reply", "want": "peek", "got": calm})
        text = str(c.njs("document.querySelector('#notchpill .pk').innerText") or "")
        r.log(f"card text: {text!r}; {up - t0:.1f} s after the post")
        r.check("the card names the agent, the thread and the first words", [True, True, True],
                [bool(t["who_name"]) and t["who_name"] in text, t["t1_name"] in text, t["line"][:30] in text], how="self")
        s = c.st()
        r.check("the card is 48 pt under the notch and at least 440 pt wide", [True, 48.0],
                [s["shape"][2] >= 440, s["shape"][3] - 2 - s["screen"]["bar"]], how="self")
        r.shot()
        gone = c.until("pill", 14)
        shown = time.time() - up
        r.log(f"the card stayed {shown:.1f} s")
        r.check("it folds by itself after about 8 s", True, gone and 6.0 <= shown <= 11.0, how="self")
    row(c, "N3", n3)

    def n2(r: NRow) -> None:
        count = "document.querySelector('#notchpill .ear.r b').textContent"
        front(BUNDLE)                                   # the control first: the thread open and read in the big window
        c.h.js(f"location.hash = '#t{t['t1']}'")
        wait(lambda: c.njs(count) == "", 6)
        read = c.njs(count)
        c.h.js("location.hash = '#general'")
        calm()
        time.sleep(0.8)
        c.post(t["who"], t["t1"], t["line"])             # a new reply while you are in another app
        c.until("peek", 8)
        c.until("pill", 14)
        got = c.njs(count)
        r.check("one thread holds a reply you have not opened: the right ear says 1", "1", got, how="self", carries=True,
                control={"what": "the right ear while that thread stood open and read in the big window", "want": "1", "got": read})
        r.shot()
    row(c, "N2", n2)

    def n2b(r: NRow) -> None:
        before = c.njs("document.querySelector('#notchpill .ear.r b').textContent")
        front(BUNDLE)                                   # you read it: the big window is in front with the keyboard
        c.h.js(f"location.hash = '#t{t['t1']}'")
        t0 = time.time()
        ok = wait(lambda: c.njs("document.querySelector('#notchpill .ear.r b').textContent") == "", 6)
        r.log(f"the count fell {time.time() - t0:.1f} s after the big window opened the thread")
        r.shot("read", alerts=False)                    # the thread is open in the big window; the right ear has no number
        r.check("reading the reply in the big window clears the count in the notch", "", "" if ok else "still 1", how="self", carries=True,
                control={"what": "the count before the big window opened the thread", "want": "1", "got": before})
        r.check("within 3 s", True, time.time() - t0 <= 3.5, how="self")
    row(c, "N2b", n2b)

    def n3b(r: NRow) -> None:
        front(BUNDLE)                                   # the thread is open in the big window, and Ymir is in front
        mid = c.post(t["who"], t["t1"], t["line"])
        time.sleep(4)
        seen = [c.mode(), c.njs("document.querySelector('#notchpill .ear.r b').textContent")]
        r.shot("no-card", alerts=False)                 # the reply stands in the big window's thread; the notch shows no card
        calm()                       # the same thread still open there, but another app is in front
        time.sleep(1.0)
        mid2 = c.post(t["who"], t["t1"], t["line"])
        card = c.until("peek", 8)
        r.check("a reply in the thread that the big window shows, Ymir in front: no card, no count", ["pill", ""], seen, how="self", carries=True,
                control={"what": "the same reply with another app in front", "want": "pill", "got": "peek" if card else c.mode()})
        r.check("with another app in front the card comes", True, card, how="self")
        r.log(f"reply ids={mid}, {mid2}")
        c.until("pill", 14)
        front(BUNDLE)
        c.h.js("location.hash = '#general'")
        wait(lambda: c.njs("document.querySelector('#notchpill .ear.r b').textContent") == "", 5)
        calm()
    row(c, "N3b", n3b)

    def n4(r: NRow) -> None:
        p = c.top_mid()
        c.away()
        time.sleep(1.0)
        rest = c.mode()
        mouse_to(*p)
        t0 = time.time()
        opened = c.until("strip", 3)
        r.log(f"opened {time.time() - t0:.2f} s after the pointer came to rest (the app waits 0.12 s)")
        r.check("the pointer rests on the notch: it opens", True, opened, how="real", carries=True,
                control={"what": "the pointer far from the notch for 1 s", "want": "strip", "got": rest})
        r.check("opened by the pointer, the notch does not take the keyboard", False, c.st().get("key"), how="self")
        r.shot()
        c.nx("collapse")
        time.sleep(1.5)
        r.check("closed with the pointer still on it: it stays closed", "pill", c.mode(), how="real")
        c.away()
        time.sleep(0.5)
        mouse_to(*p)
        r.check("the pointer left and came back: it opens again", True, c.until("strip", 3), how="real")
    row(c, "N4", n4)

    def n5(r: NRow) -> None:
        mouse_to(*c.top_mid())
        c.until("strip", 3)
        time.sleep(0.6)
        names = json.loads(c.njs("JSON.stringify([].map.call(document.querySelectorAll('.barrow .fx:not([hidden]) .fx-n'),function(e){return e.textContent}))") or "[]")
        s = c.st()
        big_row = json.loads(c.h.js("JSON.stringify([].map.call(document.querySelectorAll('.barrow .fx'),function(e){"
                                    "return getComputedStyle(e).display==='none'?'':e.querySelector('.fx-n').textContent}).filter(Boolean))") or "[]")
        r.check("the row starts with #general, then the threads", ["#general", t["t1_name"]], names[:2], how="self", carries=True,
                control={"what": "the same row in the big window (it has no #general)", "want": ["#general", t["t1_name"]], "got": big_row[:2]})
        r.check("one input line", True, c.njs("!!document.querySelector('#main-compose textarea')"), how="self")
        h = s["shape"][3] - 2 - s["screen"]["bar"]
        r.check("540 pt wide, 60 to 340 pt under the notch", [540.0, True], [s["shape"][2], 60 <= h <= 340], how="self")
        r.log(f"row={names} height under the notch={h}")
        r.shot()
    row(c, "N5", n5)

    def n6(r: NRow) -> None:
        mouse_to(*c.top_mid())
        c.until("strip", 3)
        time.sleep(0.5)
        c.away()
        t0 = time.time()
        folded = c.until("pill", 4)
        dt = time.time() - t0
        c.open_by_click()
        c.away()
        time.sleep(2.0)
        held = c.mode()
        r.shot("stays-with-keyboard", alerts=False)                  # 2 s after the pointer left: open, because it has the keyboard
        r.check("it folds by itself after the pointer leaves", True, folded and dt <= 2.5, how="real", carries=True,
                control={"what": "the same with the keyboard in the notch (opened by a click), 2 s after the pointer left",
                         "want": "pill", "got": held})
        r.log(f"folded {dt:.2f} s after the pointer left (the app waits 0.6 s)")
        r.check("with the keyboard it stays open", "strip", held, how="real")
    row(c, "N6", n6)

    def n7(r: NRow) -> None:
        c.open_by_click()
        ok = c.nclick(".barrow .focus .fx .fx-b")
        full = c.until("full", 4)
        time.sleep(0.8)
        s = c.st()
        r.check("a click on a thread of the row opens the column", True, ok and full, how="real", carries=True,
                control={"what": "the mode before the click", "want": "full", "got": "strip"})
        r.check("540 pt wide and as tall as the screen allows (at most 900)", [540.0, min(c.H - 60, 900.0)],
                [s["shape"][2], s["shape"][3] - 2], how="self")
        r.check("the thread is on the page", f"#t{t['t1']}", c.njs("location.hash"), how="self")
        r.shot()
    row(c, "N7", n7)

    def n8(r: NRow) -> None:
        c.open_by_click()
        key(K["j"], cmd=True)
        a = c.until("full", 3)
        time.sleep(0.8)
        r.shot("after-cmd-j", alerts=False)                          # the narrow window, opened by the key
        key(K["j"], cmd=True)
        b = c.until("strip", 3)
        c.fold()
        calm()
        mouse_to(*c.top_mid())
        c.until("strip", 3)
        key(K["j"], cmd=True)
        time.sleep(1.0)
        other = c.mode()
        r.check("Cmd-J: line to column and back", [True, True], [a, b], how="real", carries=True,
                control={"what": "Cmd-J while the notch is open by the pointer but another app has the keyboard",
                         "want": "full", "got": other})
    row(c, "N8", n8)

    def n9(r: NRow) -> None:
        front(BUNDLE)
        big = (c.big_windows() or [{"bounds": [0, 0, c.W, c.H]}])[0]["bounds"]
        f = c.st()["frame"]
        px, py = f[0] + f[2] / 2, big[1] + 56                       # inside the panel's frame, under the tab: the office's head line
        c.h.js("window.__clicks = 0; document.addEventListener('mousedown', function () { window.__clicks++ }, true); 1")
        click(px, py)
        time.sleep(0.5)
        through = c.h.js("window.__clicks")
        p = c.top_mid()
        click(p[0], p[1])                                            # ON the black shape
        time.sleep(0.6)
        on_shape = c.h.js("window.__clicks")
        r.check("a click beside the black shape reaches the app below", 1, through, how="real", carries=True,
                control={"what": "a click ON the shape: the office's click count", "want": 2, "got": on_shape})
        r.check("the click on the shape opened the notch instead", True, c.mode() in ("strip", "full"), how="real")
        r.log(f"panel frame={f} click at ({px}, {py}) office window={big}")
        c.h.js("location.hash = '#general'")
        c.fold()
        # The same with another app: a window of a second app (other_app.py: it writes down every click it gets) lies
        # under the panel's frame, beside the shape. Ymir is in front, its big window parked in a corner (test hook).
        c.nx("park")
        f = c.st()["frame"]
        wx, wy = f[0] + 16, 70.0                                     # inside the panel's frame, left of the parked window
        seen = smoke.out / "N9-other-app.jsonl"
        for old in (seen, Path(str(seen) + ".stop")):
            old.unlink(missing_ok=True)
        helper = subprocess.Popen([sys.executable, str(Path(__file__).with_name("other_app.py")), str(seen), str(wx), str(wy), "110", "110",
                                   str(c.H)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def got(kind: str) -> List[Dict[str, Any]]:
            try:
                rows = [json.loads(ln) for ln in seen.read_text(encoding="utf-8").splitlines() if ln.strip()]
            except (OSError, ValueError):
                rows = []
            return [x for x in rows if x.get("kind") == kind]
        ready = bool(wait(lambda: got("ready"), 20, 0.3))
        front(BUNDLE)
        ox, oy = wx + 55, wy + 55
        mouse_to(ox, oy)
        time.sleep(0.5)
        s0 = c.st()
        under = [f"{w['owner']}/layer {w['layer']}/{w['bounds']}" for w in windows()
                 if w["bounds"][0] <= ox <= w["bounds"][0] + w["bounds"][2] and w["bounds"][1] <= oy <= w["bounds"][1] + w["bounds"][3]]
        n0 = len(got("click"))
        click(ox, oy)                                                # beside the shape, on the other app's window
        wait(lambda: len(got("click")) > n0, 3, 0.2)
        n1 = len(got("click"))
        r.shot("other-app")
        calm()                                                       # now with TextEdit in front: a click ON the shape
        p = c.top_mid()
        click(p[0], p[1])
        time.sleep(1.0)
        key(K["x"])                                                  # the notch has the keyboard now: the key lands in its line
        time.sleep(0.5)
        in_line = str(c.njs("document.querySelector('#main-compose textarea').value") or "")
        stayed, opened2, n2 = front_app(), c.mode() in ("strip", "full"), len(got("click"))
        c.njs("(function(){var t=document.querySelector('#main-compose textarea');t.value='';t.dispatchEvent(new Event('input',{bubbles:true}));return 1})()")
        c.fold()
        r.check("a click beside the shape, on another app's window under the panel's frame, reaches that app: clicks it counted", 1, n1 - n0,
                how="real", carries=True, control={"what": "clicks that app counted for the click ON the shape", "want": 1, "got": n2 - n1})
        r.check("a click ON the shape opens the notch, a key lands in its line, and the other app is still the front app "
                "(the notch takes the keyboard, never the front)", [OTHER, True, "x"], [stayed, opened2, in_line.lower()], how="real")
        r.log(f"other app ready={ready} window at ({wx}, {wy}) 110x110, click at ({ox}, {oy}), panel frame={f}; before the click the panel let "
              f"clicks fall through: {s0.get('ignores_mouse')}, mode {s0.get('mode')}; windows at that point, front first: {under[:6]}; "
              f"what the other app wrote: {(got('click') + got('active'))[:6]}")
        Path(str(seen) + ".stop").write_text("", encoding="utf-8")
        try:
            helper.wait(timeout=6)
        except subprocess.TimeoutExpired:
            helper.kill()
        c.nx("big 1")
    row(c, "N9", n9)

    def n10(r: NRow) -> None:
        front(BUNDLE)
        opened = c.open_by_click()
        click(*c.calm_spot())                                        # the office window's title bar
        folded = c.until("pill", 3)
        s = c.st()
        r.shot("after-click-outside", alerts=False)
        r.check("a click outside the open notch folds it", True, opened and folded, how="real", carries=True,
                control={"what": "the mode before the click outside", "want": "pill", "got": "strip" if opened else "not opened"})
        r.check("the app you clicked has the keyboard, not the notch", [False, BUNDLE], [s.get("key"), front_app()], how="read")
        calm()
        ow = other_window()
        c.open_by_click()
        click(ow[0] + ow[2] / 2, ow[1] + ow[3] - 60)                 # the other app's document
        folded2 = c.until("pill", 3)
        key(K["x"])
        time.sleep(0.6)
        r.check("the same on another app: the notch folds and the next key lands in that app", [True, "x"], [folded2, other_text()], how="real")
    row(c, "N10", n10)

    def n11(r: NRow) -> None:
        calm()
        mouse_to(*c.top_mid())                                       # the control: open by the pointer only, then Esc
        c.until("strip", 3)
        key(ESC)
        time.sleep(0.8)
        by_pointer = c.mode()
        c.away()
        c.until("pill", 4)
        other_text()                                                 # (that Esc went to the other app; its document is emptied)
        opened = c.open_by_click()
        keys_held = c.st().get("hot_keys")
        key(ESC)
        a = c.until("pill", 3)
        time.sleep(0.6)
        s = c.st()
        r.check("Esc folds the notch", "pill", "pill" if opened and a else c.mode(), how="real", carries=True,
                control={"what": "Esc while the notch is open by the pointer only (it does not have the keyboard)", "want": "pill", "got": by_pointer})
        r.check("the keyboard is back with the app you came from", [False, OTHER], [s.get("key"), front_app()], how="read")
        r.check("the notch's keys are free again", [True, []], [bool(keys_held), s.get("hot_keys")], how="self")
        time.sleep(1.2)
        r.check("it stays closed while the pointer still rests on it", "pill", c.mode(), how="real")
        c.away()
        calm()                                                       # the proof with text: a key after Esc lands in the other app
        c.open_by_click()
        typed_in = c.st().get("key")
        key(ESC)
        c.until("pill", 3)
        time.sleep(0.6)
        key(K["x"])
        time.sleep(0.6)
        was_front = front_app()
        r.check("after Esc the next key lands in the app you came from", [True, OTHER, "x"], [typed_in, was_front, other_text()], how="real")
        time.sleep(0.4)
        c.open_by_click()
        c.nclick(".barrow .focus .fx .fx-b")
        c.until("full", 4)
        time.sleep(0.6)
        c.njs("(function(){var d=document.querySelector('#pane-menu');d.hidden=false;d.open=true;return 1})()")
        time.sleep(0.4)
        r.shot("thread-with-menu", alerts=False)                     # an open thread with its menu open, before the two Esc
        key(ESC)
        time.sleep(0.8)
        r.check("with a menu open, Esc closes the menu first", ["full", False], [c.mode(), c.njs("document.querySelector('#pane-menu').open")], how="real")
        key(ESC)
        r.check("from inside an open thread, Esc folds the whole notch", True, c.until("pill", 3), how="real")
    row(c, "N11", n11)

    def n12(r: NRow) -> None:
        calm()
        c.open_by_click()
        key(K["1"], cmd=True)
        a = c.until("full", 3) and c.njs("document.body.classList.contains('pane-open')") is False
        key(K["2"], cmd=True)
        b = bool(wait(lambda: c.njs("location.hash") == f"#t{t['t1']}", 3)) and c.mode() == "full"
        time.sleep(0.8)
        r.shot("after-cmd-2", alerts=False)                          # the thread of the row's second name, opened by the key
        key(K["2"], cmd=True)
        d = c.until("strip", 3)
        key(K["2"], cmd=True)
        wait(lambda: c.njs("location.hash") == f"#t{t['t1']}", 3)
        key(K["["], cmd=True)
        e = bool(wait(lambda: c.njs("document.body.classList.contains('pane-open')") is False, 3))
        key(K["1"], cmd=True)
        c.until("full", 3)
        time.sleep(0.5)
        key(K["1"], cmd=True)
        f = c.until("pill", 3)
        c.away()
        time.sleep(0.5)
        mouse_to(*c.top_mid())                                       # open by the pointer: no keyboard
        c.until("strip", 3)
        held = c.st().get("hot_keys")
        key(ESC)
        time.sleep(1.0)
        hover = c.mode()
        r.check("Cmd-1 #general in the column; Cmd-2 the thread; Cmd-2 again the line; Cmd-[ back; Cmd-1 in #general closes",
                [True, True, True, True, True], [a, b, d, e, f], how="real", carries=True,
                control={"what": "Esc while the notch is open by the pointer and another app has the keyboard", "want": "pill", "got": hover})
        r.check("open by the pointer, the notch holds no key", [], held, how="self")
    row(c, "N12", n12)

    def n13(r: NRow) -> None:
        on_row = "document.querySelectorAll('.barrow .focus:not([hidden]) .fx').length"
        c.open_by_click()
        n0 = c.njs(on_row)
        ok = c.nclick(".barrow .focus .fx")                          # the pointer on the thread: its cross shows
        time.sleep(0.4)
        c.away()
        c.open_by_click() if c.mode() == "pill" else None
        c.njs("(function(){var b=document.querySelector('.barrow .focus .fx .fx-x');b.click();return 1})()")
        gone = wait(lambda: c.njs(on_row) == n0 - 1, 4)
        time.sleep(0.4)
        r.shot("thread-off-the-row", alerts=False)
        r.check("the cross on a thread takes it off the row", n0 - 1, c.njs(on_row), how="self", carries=True,
                control={"what": "threads on the row before", "want": n0 - 1, "got": n0})
        r.log(f"gone={bool(gone)} hovered={ok}")
        c.http(f"/api/focus/{t['t1']}", {"state": ""})              # the Undo of the office: back on the row
        back = wait(lambda: c.njs(on_row) == n0, 4)
        r.check("and Undo puts it back", n0, c.njs(on_row) if back else -1, how="self")
        if c.njs("location.hash") != "#general":
            c.njs("location.hash = '#general'")
    row(c, "N13", n13)

    def n14(r: NRow) -> None:
        c.open_by_click()
        before = c.njs("!!document.querySelector('.notchsent')")
        c.nclick("#main-compose textarea")
        c.njs("(function(){var t=document.querySelector('#main-compose textarea');t.focus();t.value=" + json.dumps(t["my_line"])
              + ";t.dispatchEvent(new Event('input',{bubbles:true}));return 1})()")
        h0 = c.st()["shape"][3]
        key(RETURN)
        came = wait(lambda: c.njs("(document.querySelector('.notchsent')||{}).innerText||''"), 3)
        r.shot()
        text = str(came or "")
        r.check("after a send from the line: the mark and your text", [True, True], ["Sent" in text, t["my_line"][:20] in text],
                how="real", carries=True, control={"what": "the mark before the send", "want": True, "got": before})
        gone = wait(lambda: c.njs("!!document.querySelector('.notchsent')") is False, 4)
        r.check("it leaves by itself (the app shows it 1.4 s)", True, bool(gone), how="self")
        r.check("the line did not change its height", h0, c.st()["shape"][3], how="self")
        r.check("the field is empty again", "", c.njs("document.querySelector('#main-compose textarea').value"), how="self")
    row(c, "N14", n14)

    def n15(r: NRow) -> None:
        before = c.njs("document.querySelectorAll('#notch-recent .fx').length")
        c.h.js(f"location.hash = '#t{t['other']}'")
        got = wait(lambda: c.njs("document.querySelectorAll('#notch-recent .fx').length") == 1, 6)
        c.open_by_click()
        time.sleep(0.5)
        r.check("a thread you opened in the big window is on the notch's row", 1, c.njs("document.querySelectorAll('#notch-recent .fx').length"),
                how="self", carries=True, control={"what": "before the big window opened it", "want": 1, "got": before})
        chip = c.njs("(document.querySelector('#notch-recent .fx-n')||{}).textContent")
        r.log(f"chip: {chip!r} shown={bool(got)}")
        r.shot()
        c.h.js("location.hash = '#general'")
    row(c, "N15", n15)

    def n23(r: NRow) -> None:
        text = t["my_line"][:40]
        subprocess.run(["pbcopy"], input=text.encode(), timeout=15)
        c.open_by_click()
        c.nclick("#main-compose textarea")
        time.sleep(0.4)
        empty = c.njs("document.querySelector('#main-compose textarea').value")
        key(K["v"], cmd=True)
        pasted = wait(lambda: c.njs("document.querySelector('#main-compose textarea').value") == text, 3)
        r.shot("pasted", alerts=False)
        r.check("Cmd-V pastes into the input line", text, c.njs("document.querySelector('#main-compose textarea').value"), how="real",
                carries=True, control={"what": "the field before the key", "want": text, "got": empty})
        key(K["a"], cmd=True)
        key(K["x"], cmd=True)
        cut = wait(lambda: c.njs("document.querySelector('#main-compose textarea').value") == "", 3)
        r.check("Cmd-A and Cmd-X cut it out again", [True, True], [bool(pasted), bool(cut)], how="real")
    row(c, "N23", n23)

    def n24(r: NRow) -> None:
        c.open_by_click()
        c.njs("(function(){window.__ctx=0;document.addEventListener('contextmenu',function(){window.__ctx++},true);return 1})()")
        n0 = len(windows(c.pid))
        c.nclick("#main-compose textarea", right=True)
        time.sleep(1.0)
        n1 = len(windows(c.pid))
        r.shot()
        r.check("a right click in the notch opens no menu window: the app's windows after it, less those before", 0, n1 - n0, how="real", carries=True,
                control={"what": "right clicks the page saw for that click (so the click arrived)", "want": 0, "got": c.njs("window.__ctx")})
        r.check("the web view is the notch's own class (it empties every context menu)", True, "YmirNotchWeb" in str(c.st().get("web_class")), how="self")
        key(ESC)
    row(c, "N24", n24)

    def a1(r: NRow) -> None:
        # Where the app's macOS preferences file comes from. This row runs BEFORE the first file dialog of the notch
        # (row N17), with the notch switched off: the dialog here is the big window's own, as in 0.1.0.
        prefs = Path.home() / "Library" / "Preferences" / f"{BUNDLE}.plist"
        c.fold()
        c.setting(on=False)
        wait(lambda: len(c.notch_windows()) == 0, 5)
        time.sleep(0.5)
        before = prefs.exists()
        front(BUNDLE)
        box = json.loads(c.h.js("(function(){var b=document.querySelector('#main-compose .c-bar .cs-btn.icon').getBoundingClientRect();"
                                "return JSON.stringify([b.x+b.width/2,b.y+b.height/2,window.innerHeight])})()") or "[0,0,0]")
        big = (c.big_windows() or [{"bounds": [0, 0, 0, 0]}])[0]["bounds"]
        before_ids = {w["number"] for w in windows(c.pid)}
        click(big[0] + box[0], big[1] + big[3] - box[2] + box[1])
        new = wait(lambda: {w["number"] for w in windows(c.pid)
                            if w["number"] not in before_ids and w["bounds"][2] > 200}, 6) or set()
        during = bool(wait(prefs.exists, 8))                         # the preferences service writes a moment later
        off_windows = len(c.notch_windows())
        r.shot("dialog", alerts=False)
        closed = cancel_sheet(c.pid, new)
        r.check("Cancel dismissed the file dialog before N17", True, closed, how="real")
        after = prefs.exists()
        r.check("notch off: the big window's attach button opens the file dialog", [0, True], [off_windows, bool(new)], how="real")
        r.check("the app's macOS preferences file is there after that dialog", True, during or after, how="read", carries=True,
                control={"what": "the same file right before the dialog (no file dialog of the notch has run yet in this test)", "want": True, "got": before})
        r.log(f"new windows with the dialog: {new}; file before: {before}; while the dialog was open: {during}; after Cancel: {after}; "
              f"the app removes it at quit (rows B11 and uninstall read that)")
        c.setting(on=True)
        wait(lambda: len(c.notch_windows()) == 1 and c.mode() == "pill", 8)
        calm()
    row(c, "A1", a1)

    def n17(r: NRow) -> None:
        c.open_by_click()
        w0 = {(w["owner"], w["layer"], tuple(w["bounds"])) for w in windows()}
        ok = c.nclick("#main-compose .c-bar .cs-btn.icon")
        up = wait(lambda: c.st().get("picking") is True, 5)
        time.sleep(1.5)
        new = sorted({w["owner"] for w in windows() if (w["owner"], w["layer"], tuple(w["bounds"])) not in w0 and w["bounds"][2] > 200})
        r.shot(alerts=False)
        open_mode = c.mode()
        key(ESC)
        time.sleep(1.5)
        r.check("the attach button opens the file dialog and the notch stays open", [True, True, "strip"], [ok, bool(up), open_mode],
                how="real", carries=True, control={"what": "the notch's file-dialog flag before the click", "want": True, "got": False})
        r.log(f"new windows while the dialog was up: {new}")
        r.check("after Cancel the notch is still open and the flag is off", ["strip", False], [c.mode(), c.st().get("picking")], how="self")
    row(c, "N17", n17)

    def p2(r: NRow) -> None:
        c.open_by_click()
        mic = c.njs("(function(){var b=document.querySelector('#main-compose .c-mic');return b?getComputedStyle(b).display:'absent'})()")
        r.check("no microphone button in the notch", True, mic in ("none", "absent"), how="self")
        c.njs("(function(){window.__gum='wait';try{navigator.mediaDevices.getUserMedia({audio:true}).then(function(){window.__gum='granted'},"
              "function(e){window.__gum=e.name})}catch(e){window.__gum='no api: '+e.name}return 1})()")
        got = wait(lambda: c.njs("window.__gum") != "wait" and c.njs("window.__gum"), 6)
        r.check("the page asks for the microphone: refused, with no question on screen", [True, []],
                [isinstance(got, str) and got != "granted", smoke.alerts()], how="self", carries=True,
                control={"what": "what a granted request would give", "want": "granted", "got": got})
        key(K["m"], opt=True)
        time.sleep(1.0)
        r.check("Option-M starts nothing", [False, []], [c.njs("!!document.querySelector('.cbox.recording')"), smoke.alerts()], how="real")
        r.shot()
    row(c, "P2", p2)

    def x2(r: NRow) -> None:
        c.fold()
        n0 = c.st().get("refused")
        c.njs("(function(){var f=document.createElement('iframe');f.id='x2';f.style.display='none';"
              "f.srcdoc='<script>try{webkit.messageHandlers.ymirNotch.postMessage({open:true})}catch(e){}<\\/script>';"
              "document.body.appendChild(f);return 1})()")
        time.sleep(1.5)
        s = c.st()
        refused, stayed = (s.get("refused") or 0) - (n0 or 0), s.get("mode")
        c.njs("(function(){var f=document.querySelector('#x2');if(f)f.remove();webkit.messageHandlers.ymirNotch.postMessage({open:true});return 1})()")
        own = c.until("strip", 3)
        r.check("a message from a frame that is not the app's own page does nothing", "pill", stayed, how="driver", carries=True,
                control={"what": "the same message from the app's own page", "want": "pill", "got": "strip" if own else c.mode()})
        r.log(f"refused messages counted by the app: {refused} (0 = the frame could not post at all)")
    row(c, "X2", x2)

    def x3(r: NRow) -> None:
        port = c.h.info().get("port")
        before = c.prefs()
        bad_origin = c.http("/desktop/notch", {"hover": False}, {"Origin": "http://example.invalid"})[0]
        bad_host = c.http("/desktop/notch", {"hover": False}, {"Host": f"example.invalid:{port}"})[0]
        plain_post = c.http("/desktop/notch", raw=b'{"hover": false}', headers={"Content-Type": "text/plain", "Origin": "http://example.invalid"})[0]
        form = c.http("/desktop/notch", raw=b'{"hover": false}', headers={"Content-Type": "text/plain"})[0]
        r.check("another site's page, another host name, a text/plain post: none changes a setting", [404, 404, 404, 415, before],
                [bad_origin, bad_host, plain_post, form, c.prefs()], how="read", carries=True,
                control={"what": "the app's own call (GET /desktop/notch)", "want": 404, "got": c.http("/desktop/notch")[0]})
        api = c.http("/api/state", headers={"Origin": "http://example.invalid"})[0]
        r.check("the office's own calls refuse another site's page as before", 401, api, how="read")
    row(c, "X3", x3)

    def s1(r: NRow) -> None:
        front(BUNDLE)
        before = c.h.js("location.hash")
        key(COMMA, cmd=True)
        at = wait(lambda: c.h.js("location.hash") == "#settings", 4)
        wait(lambda: c.h.js("!!document.querySelector('#settings:not([hidden]) [data-set]')"), 4)
        time.sleep(0.6)
        sw = c.h.js("JSON.stringify([].map.call(document.querySelectorAll('#settings [data-set]'),function(b){return b.dataset.set+'='+b.getAttribute('aria-checked')}))")
        r.check("Cmd-comma opens Settings in the big window", True, bool(at), how="real", carries=True,
                control={"what": "the place before the key", "want": "#settings", "got": before})
        r.check("the notch switch and its two rows", ["on=true", "hover=true", "key=false"], json.loads(sw or "[]"), how="self")
        menu = osa('tell application "System Events" to tell (first process whose bundle identifier is "' + BUNDLE + '") to get name of every menu item of menu 1 of menu bar item 2 of menu bar 1')
        r.log(f"app menu: {menu}")
        r.check("the app menu has the item", True, "Settings" in menu, how="read")
        r.check("no word is a bare slot id", False, "[" in str(c.h.js("document.querySelector('#settings').innerText")), how="self")
        r.shot()
        c.h.click("#settings [data-set=hover]")
        time.sleep(0.8)
        r.check("a click on a switch acts at once and lands in the settings file", {"on": True, "hover": False}, c.prefs(), how="read")
        c.h.click("#settings [data-set=hover]")
        time.sleep(0.8)
        key(ESC)
        r.check("Esc closes Settings", True, bool(wait(lambda: c.h.js("location.hash") != "#settings", 3)), how="real")
        calm()
    row(c, "S1", s1)

    def s3(r: NRow) -> None:
        c.setting(hover=False)
        time.sleep(0.6)
        mouse_to(*c.top_mid())
        time.sleep(1.5)
        rest = c.mode()
        r.shot("pointer-rests-hover-off", alerts=False)              # the pointer rests on the notch; it stays closed
        opened = c.open_by_click()
        c.fold()
        c.setting(hover=True)
        key(SPACE, opt=True)
        time.sleep(1.0)
        off = c.mode()
        c.away()
        time.sleep(0.8)
        mouse_to(*c.top_mid())                                       # the control: the same rest with the switch on again
        c.until("strip", 3)
        with_hover = c.mode()
        c.fold()
        r.check("open on hover off: the pointer does not open the notch, a click does", ["pill", True], [rest, opened], how="real", carries=True,
                control={"what": "the same pointer rest with the switch on again", "want": "pill", "got": with_hover})
        r.check("keys from any app off: Option-Space does nothing", "pill", off, how="real")
    row(c, "S3", s3)

    def n22(r: NRow) -> None:
        calm()
        c.setting(key=True)
        time.sleep(0.8)
        held = c.st().get("hot_keys")
        key(SPACE, opt=True)
        a = bool(wait(lambda: c.mode() == "strip" and c.st().get("key") is True, 3))
        key(SPACE, opt=True)
        b = c.until("pill", 3)
        c.away()
        time.sleep(0.4)
        key(SPACE, opt=True, shift=True)
        d = bool(wait(lambda: c.mode() == "full" and str(c.njs("location.hash")).startswith("#t"), 4))
        r.shot()
        c.fold()
        c.setting(key=False)
        time.sleep(0.6)
        key(SPACE, opt=True)
        time.sleep(1.0)
        r.check("Option-Space opens the notch with the keyboard and closes it; Option-Shift-Space opens a thread", [True, True, True],
                [a, b, d], how="real", carries=True, control={"what": "Option-Space with the switch off again", "want": "strip", "got": c.mode()})
        r.check("the two keys are held only while the switch is on", [[1, 3], []], [held, c.st().get("hot_keys")], how="self")
    row(c, "N22", n22)

    def h1(r: NRow) -> None:
        front(BUNDLE)
        big0 = len(c.big_windows())
        key(K["h"], cmd=True)
        time.sleep(1.5)
        hidden = [len(c.big_windows()), len(c.notch_windows())]
        r.shot()
        front(BUNDLE)
        wait(lambda: len(c.big_windows()) == 1, 5)
        b = (c.big_windows() or [{"bounds": [0.0, 0.0, 0.0, 0.0]}])[0]["bounds"]
        click(b[0] + 35, b[1] + 14)                                  # the yellow button of the big window
        wait(lambda: len(c.big_windows()) == 0, 4)
        time.sleep(1.0)
        mini = [len(c.big_windows()), len(c.notch_windows())]
        c.raise_big()
        front(BUNDLE)
        r.check("Cmd-H hides the big window and the notch stays", [0, 1], hidden, how="real", carries=True,
                control={"what": "big windows on screen before Cmd-H", "want": 0, "got": big0})
        r.check("minimised: the notch stays", [0, 1], mini, how="real")
        r.log(f"big windows back after reopen: {len(wait(c.big_windows, 5) or [])}")
        calm()
    row(c, "H1", h1)

    def k1(r: NRow) -> None:
        calm()
        got = []
        for name in ("q", "w", "h"):
            c.open_by_click()
            key(K[name], cmd=True)
            folded = c.until("pill", 3)
            time.sleep(1.0)
            alive = bool(c.h.info().get("pid")) and bool(smoke.procs())
            got.append([name, folded, alive, len(c.big_windows())])
            if name == "q":
                r.shot("after-cmd-q")                                # the notch is closed, and Ymir still runs with its window
            c.away()
            time.sleep(0.4)
        r.check("Cmd-Q, Cmd-W and Cmd-H in the notch fold it; Ymir keeps running with its window", [["q", True, True, 1], ["w", True, True, 1], ["h", True, True, 1]],
                got, how="real", carries=True, control={"what": "Cmd-H with the big window in front (row H1): big windows left", "want": 1, "got": 0})
    row(c, "K1", k1)

    def p3(r: NRow) -> None:
        on = len(c.notch_windows())
        c.setting(key=True)
        time.sleep(0.6)
        c.setting(on=False)
        gone = wait(lambda: len(c.notch_windows()) == 0, 5)
        time.sleep(0.5)
        left = c.nx("gone") or {}
        r.check("switch off: no window of the notch is on screen", 0, len(c.notch_windows()), how="read", carries=True,
                control={"what": "the same reader with the switch on", "want": 0, "got": on})
        r.check("no timer, no pointer monitor, no observer, no hot key is left", {"stopped": True, "panel": False, "timer": False, "monitors": 0, "observers": 0, "hot_keys": False, "shown": False},
                left, how="self")
        key(SPACE, opt=True)
        time.sleep(1.0)
        r.check("Option-Space (its switch is still on) opens nothing", 0, len(c.notch_windows()), how="real")
        r.check("the file holds the choice", {"on": False, "key": True}, c.prefs(), how="read")
        r.log(f"gone={bool(gone)}")
        r.shot()
    row(c, "P3", p3, also=["S5"])


    def p4(r: NRow) -> None:
        # The main switch, moved by a real click in the open Settings, with a quit and a start between.
        def settings_open() -> bool:
            front(BUNDLE)
            if c.h.js("location.hash") != "#settings":
                key(COMMA, cmd=True)
            ok = bool(wait(lambda: c.h.js("!!document.querySelector('#settings:not([hidden]) [data-set=on]')"), 5))
            time.sleep(0.8)
            return ok

        def says() -> Any:                                           # what the switch in Settings shows
            return c.h.js("document.querySelector('#settings [data-set=on]').getAttribute('aria-checked')")

        def press() -> bool:                                         # a real click on the switch
            p = c.bspot("#settings [data-set=on]")
            if not p:
                return False
            click(p[0], p[1])
            return True
        c.quit()
        c.start()
        time.sleep(2.5)
        off = [(c.nx("view") or {}).get("on"), len(c.notch_windows()), c.prefs()]
        off_look = [settings_open(), says(), len(c.notch_windows())]
        r.shot("off-after-restart")                                  # Settings open: the switch is off, no shape at the top
        hit1 = press()
        back_now = bool(wait(lambda: len(c.notch_windows()) == 1, 5))
        wait(lambda: says() == "true", 3)
        on_click = [says(), (c.prefs() or {}).get("on")]
        time.sleep(0.8)
        r.shot("on-by-click")
        hit2 = press()
        gone = bool(wait(lambda: len(c.notch_windows()) == 0, 5))
        wait(lambda: says() == "false", 3)
        off_click = [says(), (c.prefs() or {}).get("on"), len(c.notch_windows())]
        r.shot("off-by-click")
        c.quit()
        c.start()
        time.sleep(2.5)
        held_off = [settings_open(), says(), len(c.notch_windows()), (c.prefs() or {}).get("on")]
        press()                                                      # on again, by a real click
        wait(lambda: len(c.notch_windows()) == 1, 5)
        c.setting(key=False)                                         # (the keys' switch back to its default: the app's settings call)
        key(ESC)
        c.quit()
        c.start()
        on = [bool(wait(lambda: len(c.notch_windows()) == 1, 15)), c.prefs()]
        r.check("off holds after quit and start", [False, 0, {"on": False, "key": True}], off, how="read", carries=True,
                control={"what": "on holds after quit and start: notch windows", "want": 0, "got": 1 if on[0] else 0})
        r.check("Settings after that start, opened with Cmd-comma: the switch says off, and no notch is on screen", [True, "false", 0], off_look, how="real")
        r.check("a real click on the switch: the notch is back at once, the switch says on, the file says on", [True, True, ["true", True]],
                [hit1, back_now, on_click], how="real")
        r.check("a real click again: the notch is gone, the switch says off, the file says off", [True, True, ["false", False, 0]],
                [hit2, gone, off_click], how="real")
        r.check("off by the click holds after quit and start", [True, "false", 0, False], held_off, how="real")
        r.check("switched on by a click, it holds after quit and start", [True, {"on": True}], on, how="read")
        r.check("no first-time card after a switch-on by hand", False, bool((c.prefs() or {}).get("intro")), how="read")
    row(c, "P4", p4)

    def n18(r: NRow) -> None:
        wait(lambda: c.mode() == "pill", 15, 0.5)

        def browser() -> bool:
            out = subprocess.run(["pgrep", "-x", "Safari"], capture_output=True, text=True, timeout=15).stdout.strip()
            return bool(out)
        before = browser()
        paths0 = smoke.listing()
        c.open_by_click()                                            # the link is clicked in the open notch (the shape is at rest)
        c.njs("(function(){var a=document.createElement('a');a.id='x1';a.href='https://example.com/';a.textContent='example.com';"
              "a.style.cssText='position:fixed;left:40px;top:calc(var(--notch-top) + 8px);z-index:999;color:#fff;font-size:11px';"
              "document.body.appendChild(a);return 1})()")
        time.sleep(0.4)
        ok = c.nclick("#x1")
        opened = wait(browser, 12, 0.5)
        r.check("a link clicked in the notch opens the browser", True, ok and bool(opened), how="real", carries=True,
                control={"what": "the browser was running before the click", "want": True, "got": before})
        r.check("the notch still shows the office", True, str(c.njs("location.href")).split("#")[0].endswith("/?notch=1"), how="self")
        r.shot(alerts=False)
        for pid in subprocess.run(["pgrep", "-x", "Safari"], capture_output=True, text=True, timeout=15).stdout.split():
            subprocess.run(["kill", pid], timeout=15)
        c.njs("(function(){var a=document.querySelector('#x1');if(a)a.remove();return 1})()")
        time.sleep(5.0)
        came = sorted(smoke.listing() - paths0)
        for p in came:              # (a path named after the app is never excused: smoke.py checks the name first)
            smoke.explained[p] = ("first there in the seconds in which the browser started: row N18 clicked a link in the notch and the "
                                  "system opened Safari (the listing before that click against the one after Safari was stopped)")
        r.log(f"new paths outside YMIR_HOME while the browser started ({len(came)}): {came[:12]}")
        c.fold()
    row(c, "N18", n18, also=["X1"])

    def q1(r: NRow) -> None:
        c.fold()                                        # (with the keyboard in the notch, Cmd-Q folds the notch: row K1)
        calm()
        front(BUNDLE)                                   # Ymir comes back to the front (the notch had the keyboard in row N18)
        time.sleep(0.6)
        early = c.st().get("key")
        time.sleep(1.6)
        s = c.st()
        r.check("Ymir comes back to the front: the closed notch does not have the keyboard", ["pill", False], [s.get("mode"), s.get("key")], how="self")
        r.log(f"the notch had the keyboard 0.6 s after Ymir came to the front: {early}")
        port, pid = int(c.h.info().get("port") or 0), c.pid
        before = [len(c.notch_windows()), len(smoke.procs()) > 0]
        t0 = time.time()
        key(K["q"], cmd=True)
        gone = wait(lambda: not smoke.procs(), 15, 0.25)
        dt = round(time.time() - t0, 1)
        r.check("Cmd-Q in the big window with the notch on: no process, no window, the port is free", [True, 0, True],
                [bool(gone), len(windows(pid)), smoke.port_free(port)], how="real", carries=True,
                control={"what": "before the key: a notch window, a process", "want": [0, False], "got": before})
        r.log(f"the last process was gone {dt} s after the key (rows install and B10 are the same check without the notch: "
              "0 processes 5 s after quit)")
        r.check("gone within 5 s, as without the notch", True, bool(gone) and dt <= 5.0, how="read")
    row(c, "Q1", q1)
    for pid in subprocess.run(["pgrep", "-x", "TextEdit"], capture_output=True, text=True, timeout=15).stdout.split():
        subprocess.run(["kill", pid], timeout=15)
    smoke.sweep()


# ---------------------------------------------------------------- launch 2: no choice saved

def defaults(smoke: Any, module: Any, template: Optional[Path], row: Callable) -> None:
    c = Ctx(smoke, module, "notch-default", "none", template)
    c.start()
    time.sleep(3.0)
    seen: Dict[str, Any] = {"off": [(c.nx("view") or {}).get("on"), (c.nx("view") or {}).get("chosen"), len(c.notch_windows()), c.prefs()]}
    c.quit()
    seen["file_after_quit"] = c.prefs()                 # a start and a quit without a choice: is there a file?
    c.start()
    time.sleep(2.0)

    def s2b(r: NRow) -> None:
        c.nx("fake " + SIM)
        came = wait(lambda: len(c.notch_windows()) == 1, 6)
        r.shot("came-on", alerts=False)
        r.check("the screens change to one with a notch: the notch comes on without a restart", True, bool(came), how="driver", carries=True,
                control={"what": "notch windows before the change", "want": 1, "got": seen["off"][2]})
        card = c.until("peek", 12)
        r.check("that is its first show by itself: the first-time card comes", True, card, how="self")
        c.nx("fake none")
        r.check("the screens change back: it goes again", True, bool(wait(lambda: len(c.notch_windows()) == 0, 6)), how="driver")
        r.check("nothing but the card mark was saved", {"intro": True}, c.prefs(), how="read")
    row(c, "S2b", s2b)
    c.quit()
    (c.h.dir / "notch.json").unlink(missing_ok=True)   # the card mark of S2b goes: row S4 starts as a first start

    c2 = Ctx(smoke, module, "notch-default", "sim-" + SIM, None, zoom=2)   # the same home, now a screen with a notch (drawn at twice its size)
    c2.h.dir = c.h.dir
    c2.start(office=False)
    card = wait(lambda: c2.mode() == "peek", 25, 0.3)
    time.sleep(0.8)

    def s4(r: NRow) -> None:
        text = str(c2.njs("document.querySelector('#notchpill .pk').innerText") or "")
        s = c2.st()
        r.log(f"card text: {text!r}")
        still(c2, r, "first")
        mark = c2.prefs()
        c2.until("pill", 14)
        c2.quit()
        c2.start(office=False)
        wait(lambda: c2.mode() == "pill", 20, 0.3)
        again = bool(wait(lambda: c2.mode() == "peek", 7, 0.3))
        r.check("first start with the notch on by itself: the card shows", True, bool(card), how="self", carries=True,
                control={"what": "the second start of the same office: the card shows", "want": True, "got": again})
        r.check("it holds its two texts and no slot id", [True, False], [len(text.strip().splitlines()) >= 2, "[" in text], how="self")
        r.check("the card is 66 pt under the notch", 66.0, (s["shape"][3] - 2) / 2 - 32, how="self")
        r.check("the mark is in the settings file, and no choice", {"intro": True}, mark, how="read")
        r.check("second start: no card", False, again, how="self")
    row(c2, "S4", s4, also=["P6"])

    def s2(r: NRow) -> None:
        v = c2.nx("view") or {}
        r.check("no choice saved, a screen without a notch: off, no window, no file", [False, None, 0, None], seen["off"], how="read", carries=True,
                control={"what": "the same home on a screen with a notch (test size): notch windows", "want": 0, "got": len(c2.notch_windows())})
        r.check("no choice saved, a screen with a notch: on", [True, None, 1], [v.get("on"), v.get("chosen"), len(c2.notch_windows())], how="read")
        r.check("the first start saved nothing: the default is worked out at every start", None, seen["file_after_quit"], how="read")
    row(c2, "S2", s2, also=["P5"])
    c2.quit()
    smoke.sweep()


# ---------------------------------------------------------------- launch 3: the layout of a screen with a notch

LOG_ONLY = {"C1", "M2", "N16", "X2", "X3", "X4"}      # rows about a number or a refused call: their log is the artifact
STILLS: List[Dict[str, Any]] = []       # the pictures for the web page: which part of which screenshot is the black shape


def still(c: Ctx, r: NRow, state: str, tag: str = "") -> None:
    """A screenshot, and a note of where the black shape is in it (the page shows only that part). Written to
    notch-stills.json: per state the file, the box in pixels (x, y from the top, w, h) and its size in points."""
    name = r.shot(tag)
    s = c.st()
    z = float(s.get("zoom") or 1)
    x, _y, w, h = s["shape"]
    STILLS.append({"state": state, "file": name, "box": [round(x), 0, round(w), round(h - 2)], "w": round(w / z), "h": round((h - 2) / z),
                   "zoom": z, "notch": c.notch, "row": r.name, "screen": screen_now(), "shoulder": s.get("shoulder"), "radius": s.get("radius"),
                   "notch_h": (s.get("screen") or {}).get("top") or (s.get("screen") or {}).get("bar")})
    (c.s.out / "notch-stills.json").write_text(json.dumps(STILLS, indent=1), encoding="utf-8")


def sim(smoke: Any, module: Any, template: Optional[Path], row: Callable) -> None:
    back = big_screen()                # room for the island at twice its size
    try:
        sim_rows(smoke, module, template, row)
        tab_still(smoke, module, template)
    finally:
        if back is not None:
            Quartz.CGDisplaySetDisplayMode(Quartz.CGMainDisplayID(), back, None)
            time.sleep(4)


def tab_still(smoke: Any, module: Any, template: Optional[Path]) -> None:
    """The picture of the tab (a screen without a notch) at twice its size, for the web page. No row: rows P1 and N2
    prove the tab at its own size."""
    c = Ctx(smoke, module, "notch-tab", "none", template, zoom=2)
    (c.h.dir / "notch.json").write_text(json.dumps({"on": True, "intro": True}), encoding="utf-8")
    try:
        c.start()
        wait(lambda: c.mode() == "pill", 30, 0.5)
        t = c.threads()
        c.away()
        finder()
        c.post(t["who"], t["other"] or t["t1"], t["line"], "working")
        c.post(t["who"], t["t1"], t["line"])
        c.until("peek", 8)
        c.until("pill", 14)
        time.sleep(1.0)
        s = c.st()
        name = smoke.shot("tab-2x")
        x, _y, w, h = s["shape"]
        STILLS.append({"state": "tab", "file": name, "box": [round(x), 0, round(w), round(h - 2)], "w": round(w / 2), "h": round((h - 2) / 2),
                       "zoom": 2.0, "notch": "none", "row": "P1", "screen": screen_now(), "shoulder": s.get("shoulder"), "radius": s.get("radius"),
                       "notch_h": (s.get("screen") or {}).get("bar")})
        (smoke.out / "notch-stills.json").write_text(json.dumps(STILLS, indent=1), encoding="utf-8")
    except Exception as e:  # noqa: BLE001  (a picture for the page; no row depends on it)
        print(f"tab still: {type(e).__name__}: {e}", flush=True)
    finally:
        c.quit()
        smoke.sweep()


def sim_rows(smoke: Any, module: Any, template: Optional[Path], row: Callable) -> None:
    # The island twice as large, its page zoomed twice (YMIR_NOTCH_SCALE): the pictures of this launch hold 2
    # pixels per point of the island. The sizes below are the island's own points (pixels / 2).
    Z = 2
    c = Ctx(smoke, module, "notch-sim", "sim-" + SIM, template, zoom=Z)
    (c.h.dir / "notch.json").write_text(json.dumps({"intro": True}), encoding="utf-8")     # the card is row S4's
    c.start()
    wait(lambda: c.mode() == "pill", 30, 0.5)
    t = c.threads()
    c.away()
    finder()
    held: Dict[str, Any] = {}

    def pt(s: Dict[str, Any]) -> List[float]:
        """The shape's width and height in the island's own points."""
        return [s["shape"][2] / Z, (s["shape"][3] - 2) / Z]

    def cost(seconds: float, work: Optional[Callable[[], None]] = None) -> List[float]:
        """[% of one core, MB] of the app and every WebKit helper process (the web views live there), over `seconds`."""
        def read() -> List[float]:
            out = subprocess.run(["ps", "-axo", "pid=,rss=,time=,command="], capture_output=True, text=True, timeout=30).stdout
            cpu = rss = n = 0.0
            for ln in out.splitlines():
                f = ln.split(None, 3)
                if len(f) < 4 or not (f[0] == str(c.pid) or "com.apple.WebKit" in f[3]):
                    continue
                m, sec = f[2].rsplit(":", 1)
                cpu += sum(int(x) * 60 ** (i + 1) for i, x in enumerate(reversed(m.split(":")))) + float(sec)
                rss += int(f[1]) / 1024
                n += 1
            return [cpu, rss, n]
        a, t0 = read(), time.time()
        while work is not None and time.time() - t0 < seconds:
            work()
        time.sleep(max(0.0, seconds - (time.time() - t0)))
        b = read()
        return [round(100 * (b[0] - a[0]) / (time.time() - t0), 2), round(b[1], 1), int(b[2])]

    def c1(r: NRow) -> None:
        # First row of this launch: nobody works yet, so no face moves in the ear. The mouse is far from the top edge.
        def open_close() -> None:
            c.nx("mode strip")
            time.sleep(0.5)
            c.nx("mode pill")
            time.sleep(0.5)
        c.fold()
        time.sleep(6)
        faces = c.njs("document.querySelectorAll('#notchpill .ear.l .ear-av').length")
        on = cost(30)
        c.setting(on=False)
        time.sleep(3)
        off = cost(30)
        c.setting(on=True)
        wait(lambda: c.mode() == "pill", 10, 0.5)
        c.nx("scripted on")
        moving = cost(10, open_close)                                # the control: the reader sees work when there is work
        c.nx("mode pill")
        c.nx("scripted off")
        held["off"] = off
        added = [round(on[0] - off[0], 2), round(on[1] - off[1], 1)]
        r.log(f"30 s each, the app and every WebKit helper process: notch closed and idle ({int(faces or 0)} faces in the ear) = {on[0]} % of one core, "
              f"{on[1]} MB in {on[2]} processes; switch off = {off[0]} %, {off[1]} MB in {off[2]} processes "
              "(the system may keep the notch's helper process for a while after the switch goes off)")
        r.check("idle cost of the closed notch against the switch off [% of one core, MB]: under 2 % and under 150 MB", True,
                added[0] < 2.0 and added[1] < 150.0, how="read", carries=True,
                control={"what": "the same reader and the same limit while the notch opens and closes once a second for 10 s",
                         "want": True, "got": round(moving[0] - off[0], 2) < 2.0})
        r.log(f"opening and closing once a second: {moving[0]} % of one core")
        r.check("added [% of one core, MB]", added, added, how="read")
    row(c, "C1", c1)

    def n1(r: NRow) -> None:
        s = c.st()
        r.log(f"screen of this launch [wide, high, pixels per point]: {screen_now()}; the island is drawn {Z} times as large "
              f"(test setting), so its pictures hold {Z} pixels per point")
        r.check("the closed notch: the notch's width and two ears, as high as the notch", [185.0 + 2 * 76, 32.0], pt(s), how="self")
        before = c.njs("document.querySelectorAll('#notchpill .ear.l .ear-av').length")
        held["work"] = c.post(t["who"], t["other"] or t["t1"], t["line"], "working")
        wait(lambda: c.njs("document.querySelectorAll('#notchpill .ear.l .ear-av').length") == 1, 8)
        r.check("one agent works: one face in the left ear", 1, c.njs("document.querySelectorAll('#notchpill .ear.l .ear-av').length"), how="self",
                carries=True, control={"what": "before the working message", "want": 0, "got": before})
        r.shot()
        c.away()
        time.sleep(3)
        busy = cost(30)                                              # one agent works: the notch on (its face moves in the ear)
        c.setting(on=False)
        time.sleep(3)
        busy_off = cost(30)                                          # the same with the notch off: the office itself shows the work
        c.setting(on=True)
        wait(lambda: c.mode() == "pill" and c.njs("document.querySelectorAll('#notchpill .ear.l .ear-av').length") == 1, 10, 0.5)
        idle_off = held.get("off") or [0.0, 0.0, 0]
        r.log(f"30 s each while one agent works: notch on = {busy[0]} % of one core, notch off = {busy_off[0]} %; with nobody working and the "
              f"notch off (row C1) = {idle_off[0]} %. The office window itself moves while an agent works; the notch adds the difference of the first two.")
        r.check("the closed notch adds, while one agent works [% of one core] (a number for the reader, no limit set)",
                round(busy[0] - busy_off[0], 2), round(busy[0] - busy_off[0], 2), how="read")
    row(c, "N1", n1)

    def n3(r: NRow) -> None:
        c.post(t["who"], t["t1"], t["line"])
        came = c.until("peek", 8)
        time.sleep(0.5)
        s = c.st()
        r.check("a new reply shows the card under the notch", True, came, how="self", carries=True,
                control={"what": "the mode before the reply", "want": "peek", "got": "pill"})
        r.check("the card: 48 pt under the notch, 440 pt wide", [440.0, 48.0], [pt(s)[0], pt(s)[1] - 32], how="self")
        still(c, r, "peek")
        c.until("pill", 14)
    row(c, "N3", n3)

    def n2(r: NRow) -> None:
        r.check("the right ear says 1, the left ear holds the face", ["1", 1],
                [c.njs("document.querySelector('#notchpill .ear.r b').textContent"), c.njs("document.querySelectorAll('#notchpill .ear.l .ear-av').length")],
                how="self", carries=True, control={"what": "the count before the reply (row N1's picture)", "want": "1", "got": ""})
        still(c, r, "closed")
    row(c, "N2", n2)

    def n5(r: NRow) -> None:
        c.h.js(f"location.hash = '#t{t['other']}'")
        time.sleep(1.5)
        c.h.js("location.hash = '#general'")
        mouse_to(*c.top_mid())
        opened = c.until("strip", 3)
        time.sleep(0.8)
        s = c.st()
        r.check("the line under the notch: the row and one input line", True, opened, how="real", carries=True,
                control={"what": "the mode with the pointer away", "want": "strip", "got": "pill"})
        r.check("540 pt wide", 540.0, pt(s)[0], how="self")
        r.check("a recent thread from the big window is on the row", 1, c.njs("document.querySelectorAll('#notch-recent .fx').length"), how="self")
        cross = "document.querySelector('.barrow .focus .fx .fx-x').getBoundingClientRect().width"
        sp = c.spot(".barrow .focus .fx .fx-b")                     # the pointer on a thread of the row: its small cross shows
        if sp:
            mouse_to(sp[0], sp[1])
            time.sleep(0.6)
        by_hover = (c.njs(cross) or 0) >= 10
        if not by_hover:                                             # a page in a window without the keyboard may not see the pointer
            c.nclick("#main-compose textarea")
            time.sleep(0.4)
            mouse_to(sp[0], sp[1] + 1) if sp else None
            time.sleep(0.6)
        r.check("with the pointer on a thread, its cross shows", True, (c.njs(cross) or 0) >= 10, how="real")
        r.log(f"the cross showed while the notch was open by the pointer only (no keyboard): {by_hover}")
        still(c, r, "line")
    row(c, "N5", n5, also=["N15"])

    def n14(r: NRow) -> None:
        c.open_by_click()
        c.nclick("#main-compose textarea")
        c.njs("(function(){var t=document.querySelector('#main-compose textarea');t.focus();t.value=" + json.dumps(t["my_line"])
              + ";t.dispatchEvent(new Event('input',{bubbles:true}));return 1})()")
        key(RETURN)
        came = wait(lambda: c.njs("(document.querySelector('.notchsent')||{}).innerText||''"), 3)
        still(c, r, "sent")
        later = not wait(lambda: c.njs("!!document.querySelector('.notchsent')") is False, 4)
        r.check("after a send: the mark and your text in the line", True, "Sent" in str(came or ""), how="real", carries=True,
                control={"what": "the mark 4 s later", "want": True, "got": later})
    row(c, "N14", n14)

    def n7(r: NRow) -> None:
        c.open_by_click()
        c.nclick(".barrow .focus .fx .fx-b")
        full = c.until("full", 4)
        s = c.st()
        mouse_to(s["shape"][0] + s["shape"][2] * 0.62, 102.0 * Z)    # off the thread's name (its tooltip would be in the picture)
        time.sleep(2.0)
        r.check("the column with a thread", True, full, how="real", carries=True, control={"what": "the mode before the click", "want": "full", "got": "strip"})
        r.check("540 pt wide, as tall as the screen allows (at most 900)", [540.0, min(c.H / Z - 60, 900.0)], pt(s), how="self")
        still(c, r, "column")
        key(K["1"], cmd=True)
        time.sleep(1.2)
        still(c, r, "general", "general")
        key(ESC)
        c.until("pill", 3)
    row(c, "N7", n7)

    def s1(r: NRow) -> None:
        # The Settings pane for the page: the big window as large as the screen allows, its page zoomed 1.5 times.
        got = c.nx("big 1.5") or {}
        front(BUNDLE)
        was = c.h.js("location.hash")
        key(COMMA, cmd=True)
        at = wait(lambda: c.h.js("location.hash") == "#settings", 4)
        wait(lambda: c.h.js("!!document.querySelector('#settings:not([hidden]) [data-set]')"), 4)
        time.sleep(0.8)
        box = json.loads(c.h.js("(function(){var b=document.querySelector('#settings').getBoundingClientRect();"
                                "return JSON.stringify([b.x,b.y,b.width,b.height,window.innerWidth,window.innerHeight])})()") or "[]")
        big = (c.big_windows() or [{"bounds": [0, 0, 0, 0]}])[0]["bounds"]
        r.check("Cmd-comma opens Settings in the big window (here zoomed 1.5 times for the picture)", True, bool(at) and bool(got.get("ok")),
                how="real", carries=True, control={"what": "Settings was open before the key", "want": True, "got": was == "#settings"})
        name = r.shot("setting")
        if len(box) == 6 and box[4]:
            k = big[2] / box[4]                                     # screen points per page unit (the zoom)
            top = big[1] + big[3] - box[5] * k                     # the page starts under the title bar
            STILLS.append({"state": "setting", "file": name, "box": [round(big[0] + box[0] * k), round(top + box[1] * k), round(box[2] * k), round(box[3] * k)],
                           "w": round(box[2]), "h": round(box[3]), "zoom": round(k, 3), "notch": c.notch, "row": r.name, "screen": screen_now()})
            (c.s.out / "notch-stills.json").write_text(json.dumps(STILLS, indent=1), encoding="utf-8")
        r.log(f"pane box in the page={box} big window={big}")
        key(ESC)
        c.nx("big 1")
        finder()
    row(c, "S1", s1)

    def m2(r: NRow) -> None:
        front(BUNDLE)
        c.h.js("(function(){var t=document.querySelector('#main-compose textarea');t.focus();t.value='';return 1})()")
        subprocess.run(["pbcopy"], input=t["my_line"][:30].encode(), timeout=15)
        key(K["v"], cmd=True)
        time.sleep(0.8)
        big = c.h.js("document.querySelector('#main-compose textarea').value")
        in_notch = c.njs("document.querySelector('#main-compose textarea').value")
        r.check("with the notch on, typing in the big window lands in the big window", t["my_line"][:30], big, how="real", carries=True,
                control={"what": "the notch's own input line", "want": t["my_line"][:30], "got": in_notch})
        c.h.js("(function(){var t=document.querySelector('#main-compose textarea');t.value='';t.dispatchEvent(new Event('input',{bubbles:true}));return 1})()")
        finder()
    row(c, "M2", m2)


    def n21(r: NRow) -> None:
        c.quit()
        c.start(extra={"YMIR_NOTCH_SLOW": "6"})
        wait(lambda: c.mode() == "pill", 30, 0.5)
        c.nx("scripted on")
        c.nx("mode strip")
        time.sleep(4)
        a = c.st()["shape"]
        c.nx("mode full")
        mid = []
        for i in range(3):
            time.sleep(0.25)
            mid.append(bool(c.st().get("busy")))
            r.shot(f"frame{i + 1}", alerts=False)
        time.sleep(5)
        b = c.st()
        r.check("the shape is on its way between two states (slowed 6 times for the pictures)", True, any(mid), how="driver", carries=True,
                control={"what": "at rest, 5 s later", "want": True, "got": bool(b.get("busy"))})
        r.check("it ends at the column's size", [540.0, min(c.H / Z - 60, 900.0)], pt(b), how="self")
        r.log(f"line shape {a}, column shape {b['shape']}, moving at the three pictures: {mid}")
        c.nx("mode pill")
        c.nx("scripted off")
    row(c, "N21", n21)
    c.quit()
    smoke.sweep()


# ---------------------------------------------------------------- outside the app with a notch

def outside(smoke: Any, module: Any, row: Callable) -> None:
    c = Ctx(smoke, module, "notch-throw", "none", None)
    (c.h.dir / "notch.json").write_text(json.dumps({"on": True}), encoding="utf-8")

    def r1(r: NRow) -> None:
        st = c.start(office=False, extra={"YMIR_NOTCH_TEST": "throw"})
        time.sleep(4)
        lines = [ln for ln in c.h.new_log().splitlines() if "the notch could not start" in ln]
        r.check("the notch fails at its start: the big window still opens", [True, 1], [st["loaded"], len(c.big_windows())], how="read", carries=True,
                control={"what": "notch windows in a normal start (row N19)", "want": 0, "got": 1})
        r.check("the notch is off: no window, one line in the log", [0, 1], [len(c.notch_windows()), len(lines)], how="read")
        r.check("no error text reaches the page", True, c.h.js("document.readyState") == "complete", how="self")
        r.log(f"log line: {lines[:1]}")
        r.shot()
        c.quit()
    row(c, "R1", r1)

    def x4(r: NRow) -> None:
        home = smoke.work / module.ODD / "notch-serve"
        home.mkdir(parents=True, exist_ok=True)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        p = subprocess.Popen([str(smoke.cli), "serve", "--port", str(port), "--no-worker"], env=dict(os.environ, YMIR_HOME=str(home), YMIR_DRIVER="mock"),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, cwd=str(smoke.work))
        try:
            def get(path: str) -> int:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as resp:
                        return resp.status
                except urllib.error.HTTPError as e:
                    return e.code
                except OSError:
                    return 0
            up = wait(lambda: get("/api/state") == 200, 30, 0.5)
            r.check("`ymir serve` (a browser's office) has no settings call: Settings cannot open there", [True, 404], [bool(up), get("/desktop/notch")],
                    how="read", carries=True, control={"what": "the office's own call on the same server", "want": 404, "got": get("/api/state")})
        finally:
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
    row(c, "X4", x4)
    smoke.sweep()
