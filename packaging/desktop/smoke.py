"""Install a built Ymir desktop app on this machine, drive it like a person, and write the proof: per check one
`<row>.result.json` with `<row>.png`, `<row>.log` and `<row>.json` next to it, plus numbers.json (sizes, start
time, memory). The desktop workflows run it on the GitHub runners (macOS and Windows); standard library only.

    python packaging/desktop/smoke.py --installer out/Ymir-mac-arm64.dmg --target mac-arm64 --out out/proof

How it drives the app:
- It installs from the file a person downloads (the .dmg on macOS, the .zip on Windows) into a fresh folder.
- It starts the app the way a person does: LaunchServices `open` on macOS, the .exe with a bare system PATH on
  Windows (no Python, no Git). YMIR_HOME is under a folder with a space and letters outside ASCII.
- It presses the real buttons: with YMIR_DESKTOP_TEST=1 the app runs JavaScript from YMIR_HOME/desktop-eval.js in
  its window (ymir/desktop.py).
- No model and no network: YMIR_CLAUDE_BIN is stub_claude.py. Rows that a real Claude Code would change carry
  "mode": "STUB".
- macOS: the notch has its own rows (smoke_notch.py; files `<row>.<none|sim-…>.result.json`), run after the
  first-run rows. `--notch-sim 185x32` runs the old rows once more with the notch on in every launch (a test-only
  notch size) and without the notch's own rows: the proof that the notch changes none of them.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

WIN = os.name == "nt"
HERE = Path(__file__).resolve().parent
ODD = "Zo\u00eb \u00d8sterg\u00e5rd"       # a user folder with a space and letters outside ASCII
RUN = os.environ.get("GITHUB_RUN_ID") or f"local-{int(time.time())}"
COMMIT = os.environ.get("YMIR_BUILD_SHA") or os.environ.get("GITHUB_SHA") or "unknown"
IMAGE = " ".join(x for x in (os.environ.get("ImageOS"), os.environ.get("ImageVersion"),
                             os.environ.get("RUNNER_ARCH")) if x) or platform.platform()


def run(cmd: List[str], timeout: float = 60, **kw: Any) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, **kw)


def wait(what: Callable[[], Any], timeout: float, step: float = 0.2) -> Any:
    end = time.time() + timeout
    while time.time() < end:
        v = what()
        if v:
            return v
        time.sleep(step)
    return what()


class Row:
    """One cell of the proof matrix: checks (want, got), log lines and the files the matrix checker reads."""

    def __init__(self, smoke: "Smoke", row: str, mode: Optional[str] = None) -> None:
        self.s, self.row, self.mode = smoke, row, mode
        self.checks: List[Dict[str, Any]] = []
        self.lines = [f"run={RUN} started={time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} row={row} "
                      f"target={smoke.target} image={IMAGE} commit={COMMIT}",
                      "how: buttons are pressed by JavaScript through the app's test hook (YMIR_DESKTOP_TEST), not by "
                      "a mouse; pictures are of the whole screen, taken by the operating system"]

    def check(self, name: str, want: Any, got: Any) -> bool:
        self.checks.append({"name": name, "want": want, "got": got})
        self.log(f"check {name}: want={want!r} got={got!r}")
        return want == got

    def log(self, line: str) -> None:
        self.lines.append(line)

    def shot(self, alert_expected: bool = False) -> None:
        """A picture of the screen. On macOS also: no system alert may be on it (a permission question, a
        Gatekeeper dialog), unless the row is about that alert."""
        self.log(f"screenshot={self.s.shot(self.row)}")
        if not WIN and not alert_expected:
            self.check("system alerts on screen", [], self.s.alerts())

    def keep(self, data: Any) -> None:
        (self.s.out / f"{self.row}.json").write_text(json.dumps(data, indent=1), encoding="utf-8")

    def done(self) -> bool:
        ok = bool(self.checks) and all(c["want"] == c["got"] for c in self.checks)
        res = {"row": self.row, "target": self.s.target, "run": RUN, "status": "PASS" if ok else "FAIL",
               "image": IMAGE, "commit": COMMIT, "checks": self.checks}
        if self.mode:
            res["mode"] = self.mode
        (self.s.out / f"{self.row}.result.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
        (self.s.out / f"{self.row}.log").write_text("\n".join(self.lines) + "\n", encoding="utf-8")
        print(f"{'PASS' if ok else 'FAIL'} {self.row}: " + "; ".join(
            f"{c['name']}={c['got']!r}" + ("" if c["want"] == c["got"] else f" (want {c['want']!r})")
            for c in self.checks)[:900], flush=True)
        self.s.status[self.row] = res["status"]
        return ok


class Home:
    """One YMIR_HOME and the app that runs on it."""

    def __init__(self, smoke: "Smoke", name: str, claude: Optional[Path] = None) -> None:
        self.s = smoke
        self.dir = smoke.work / ODD / name
        self.dir.mkdir(parents=True, exist_ok=True)
        self.claude = claude or smoke.stub
        self.mark = 0

    def env(self, extra: Optional[Dict[str, Optional[str]]] = None) -> Dict[str, str]:
        """The app's environment for this home. A value of None in `extra` drops that variable."""
        e: Dict[str, Optional[str]] = {
            "YMIR_HOME": str(self.dir), "YMIR_DRIVER": "claude", "YMIR_CLAUDE_BIN": str(self.claude),
            "YMIR_NO_WARM": "1", "YMIR_DESKTOP_TEST": "1", "YMIR_DEMO_ARGS": "--seed",
            "YMIR_UPDATE_FEED": "http://127.0.0.1:9/none"}
        if self.s.notch_sim:
            e["YMIR_NOTCH_TEST"] = self.s.notch_sim
        e.update(extra or {})
        return {k: v for k, v in e.items() if v is not None}

    def launch(self, extra: Optional[Dict[str, Optional[str]]] = None) -> float:
        e = self.env(extra)
        self.mark = len(self.log())
        t = time.time()
        if WIN:
            root = os.environ.get("SystemRoot", r"C:\Windows")
            full = dict(os.environ, **e)
            full["PATH"] = f"{root}\\System32;{root};{root}\\System32\\WindowsPowerShell\\v1.0"   # no Python, no Git
            subprocess.Popen([str(self.s.app)], env=full, cwd=str(self.s.work), stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            cmd = ["open", "-n", "--stdout", str(self.dir / "app-stdout.log"), "--stderr", str(self.dir / "app-stderr.log")]
            for k, v in e.items():
                cmd += ["--env", f"{k}={v}"]
            r = run(cmd + [str(self.s.app)])
            if r.returncode:
                print(f"open failed ({r.returncode}): {r.stdout} {r.stderr}", flush=True)
        return t

    def log(self) -> str:
        try:
            return (self.dir / "desktop.log").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def new_log(self) -> str:
        return self.log()[self.mark:]

    def loaded(self, timeout: float = 90) -> Optional[re.Match]:
        """The first real page of this launch (the storage start page does not count)."""
        def find() -> Optional[re.Match]:
            for m in re.finditer(r"window loaded (\d+(?:\.\d+)?)[^\n]*", self.new_log()):
                if "/desktop/start" not in m.group(0):
                    return m
            return None
        return wait(find, timeout)

    def start(self, extra: Optional[Dict[str, Optional[str]]] = None) -> Dict[str, Any]:
        t = self.launch(extra)
        m = self.loaded()
        ready = bool(m) and bool(wait(lambda: self.js("document.readyState") == "complete", 30, 0.5))
        return {"loaded": bool(m) and ready, "wall_s": round(time.time() - t, 2),
                "app_s": float(m.group(1)) if m else None, "page": (m.group(0).split("(")[-1].rstrip(")") if m else "")}

    def info(self) -> Dict[str, Any]:
        try:
            return json.loads((self.dir / "desktop.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def api(self, path: str) -> Any:
        port = self.info().get("port")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=15) as r:
            return json.loads(r.read())

    def js(self, code: str, timeout: float = 20) -> Any:
        """Run JavaScript in the app's window and return its value (None when the app did not answer)."""
        inbox, out = self.dir / "desktop-eval.js", self.dir / "desktop-eval.out"
        out.unlink(missing_ok=True)
        tmp = self.dir / "desktop-eval.tmp"
        tmp.write_text(code, encoding="utf-8")
        os.replace(tmp, inbox)
        if not wait(out.exists, timeout, 0.1):
            return None
        time.sleep(0.05)
        try:
            return json.loads(out.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def click(self, selector: str) -> bool:
        return self.js(f"(function(){{var e=document.querySelector({json.dumps(selector)});"
                       f"if(!e||e.disabled)return false;e.click();return true;}})()") is True

    def until(self, expr: str, timeout: float = 30) -> bool:
        return bool(wait(lambda: self.js(f"!!({expr})") is True, timeout, 0.5))

    def ymir(self, *args: str, timeout: float = 60) -> subprocess.CompletedProcess:
        return run([str(self.s.cli), *args], timeout=timeout, env=dict(os.environ, YMIR_HOME=str(self.dir)),
                   cwd=str(self.s.work))

    def quit(self) -> str:
        """The way a person quits (close the window on Windows, Quit on macOS); else the app's own quit call."""
        info, how = self.info(), "none"
        try:
            if WIN:
                r = run(["taskkill", "/PID", str(info["pid"])], timeout=30)
                how = "window close (taskkill without /F)" if r.returncode == 0 else how
            else:
                r = run(["osascript", "-e", f'tell application id "{self.s.bundle_id}" to quit'], timeout=15)
                how = "Quit (osascript)" if r.returncode == 0 else how
        except (OSError, KeyError, subprocess.SubprocessError):
            pass
        if how == "none" or not wait(lambda: not self.info(), 5):
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{info['port']}/desktop/quit", data=b"",
                                             method="POST", headers={"X-Ymir-Desktop": info.get("key", "")})
                urllib.request.urlopen(req, timeout=5).read()
                how += " + the app's own quit call"
            except (OSError, KeyError):
                how += " + quit call failed"
        return how

    def kill(self) -> None:
        pid = self.info().get("pid")
        if pid:
            if WIN:
                run(["taskkill", "/F", "/PID", str(pid)])
            else:
                os.kill(int(pid), signal.SIGKILL)

    def token_files(self) -> List[str]:
        """Files under this home that look like a sign-in secret (name or content)."""
        hits = []
        for f in self.dir.rglob("*"):
            if not f.is_file() or "webview" in f.parts or f.suffix in (".db", ".db-wal", ".db-shm"):
                continue
            try:
                body = f.read_text(encoding="utf-8", errors="replace")[:200000].lower() if f.stat().st_size < 2e6 else ""
            except OSError:              # a lock file the running app holds (Windows): it has no content to read
                body = ""
            if re.search(r"token|credential|oauth|sign-in\.log", f.name.lower()) \
                    or re.search(r"sk-ant|oauth_token|refresh_token|oauth/authorize", body):
                hits.append(str(f.relative_to(self.dir)))
        return hits


class Smoke:
    def __init__(self, a: argparse.Namespace) -> None:
        self.target, self.bundle_id = a.target, a.bundle_id
        self.installer = Path(a.installer).resolve()
        self.out = Path(a.out).resolve() / a.target
        self.out.mkdir(parents=True, exist_ok=True)
        self.work = Path(a.work).resolve() if a.work else self.out.parent / "work"
        self.work.mkdir(parents=True, exist_ok=True)
        self.status: Dict[str, str] = {}
        self.next_installer = Path(a.next_installer).resolve() if a.next_installer else None
        self.next_version = a.next_version or ""
        self.notch_sim = (a.notch_sim or "") if not WIN else ""
        self.numbers: Dict[str, Any] = {"target": a.target, "image": IMAGE, "commit": COMMIT, "run": RUN,
                                        "wrapper": a.wrapper, "download_file": self.installer.name,
                                        "download_bytes": self.installer.stat().st_size}
        self.app = self.cli = Path()
        self.stub = self.make_stub(self.work / "stub")
        self.before = self.listing()
        self.first_seen: Dict[str, str] = {}      # a new path -> the part of the test after which it was first there
        self.idle_steps: set = set()              # steps of the test itself with no app process before and after
        self.explained: Dict[str, str] = {}       # a new path -> its maker, where a row of the test saw it come
        self.was_idle = False
        self.trace_file = self.out / "fs-trace.txt"
        self.trace_start()

    # ------------------------------------------------------------ plumbing

    def make_stub(self, folder: Path) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        src = HERE / "stub_claude.py"
        if WIN:
            stub = folder / "claude.cmd"
            stub.write_text(f'@"{sys.executable}" "{src}" %*\r\n')
        else:
            stub = folder / "claude"
            stub.write_text(f"#!{sys.executable}\n" + src.read_text(encoding="utf-8"), encoding="utf-8")
            stub.chmod(0o755)
        return stub

    def procs(self) -> List[str]:
        """Processes of the installed app and of the stub (pid, command), without this script."""
        if WIN:
            ps = ("Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId)`t$($_.ExecutablePath)"
                  "`t$($_.CommandLine)\" }")
            out = run(["powershell", "-NoProfile", "-Command", ps]).stdout
        else:
            out = run(["ps", "-axo", "pid=,command="], timeout=30).stdout
        roots = [str(self.app.parent if WIN else self.app).lower(), "stub_claude", str(self.work / "stub").lower(),
                 str(self.work / "late").lower()]
        mine = str(os.getpid())
        return [ln.strip() for ln in out.splitlines()
                if any(r in ln.lower() for r in roots) and ln.split()[:1] != [mine] and "smoke.py" not in ln]

    def shot(self, name: str) -> str:
        path = self.out / f"{name}.png"
        try:
            if WIN:
                ps = ("Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
                      "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen; "
                      "$bmp=New-Object System.Drawing.Bitmap $b.Width,$b.Height; "
                      "$g=[System.Drawing.Graphics]::FromImage($bmp); "
                      "$g.CopyFromScreen($b.Left,$b.Top,0,0,$bmp.Size); "
                      f"$bmp.Save('{path}')")
                subprocess.run(["powershell", "-NoProfile", "-Command", ps], timeout=60, check=True)
            else:
                subprocess.run(["screencapture", "-x", str(path)], timeout=60, check=True)
        except (OSError, subprocess.SubprocessError) as e:
            return f"none ({e!r})"
        return path.name if path.exists() else "none"

    ALERT_OWNERS = ("UserNotificationCenter", "CoreServicesUIAgent", "SecurityAgent", "universalAccessAuthWarn")

    def alerts(self) -> List[str]:
        """macOS: the system processes that show an alert window right now (a permission question comes from
        UserNotificationCenter, a Gatekeeper dialog from CoreServicesUIAgent). Reads the window list, no click."""
        jxa = ("ObjC.import('CoreGraphics');"
               "var l=ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo($.kCGWindowListOptionOnScreenOnly,0)));"
               "JSON.stringify(l.filter(function(w){var b=w.kCGWindowBounds||{};return b.Width>80&&b.Height>60;})"
               ".map(function(w){return w.kCGWindowOwnerName;}))")
        try:
            out = run(["osascript", "-l", "JavaScript", "-e", jxa], timeout=30)
            owners = json.loads(out.stdout)
            return sorted({o for o in owners if o in self.ALERT_OWNERS})
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        # No window list (the scripting bridge refused): the alert helper only runs while it shows something.
        up = run(["pgrep", "-x", "UserNotificationCenter"], timeout=15).stdout.split()
        return ["UserNotificationCenter"] if up else []

    def port_free(self, port: int) -> bool:
        with socket.socket() as s:
            return s.connect_ex(("127.0.0.1", port)) != 0

    def after_quit(self, port: int) -> Dict[str, Any]:
        """Five seconds after quit: the processes of the app and the stub that are left, and whether the port is free."""
        time.sleep(5)
        left = self.procs()
        return {"left": left, "n": len(left), "port_free": self.port_free(port)}

    def sweep(self) -> None:
        for line in self.procs():            # the next row starts clean, and nothing stays on the runner
            run(["taskkill", "/F", "/PID", line.split()[0]] if WIN else ["kill", "-9", line.split()[0]])

    def same_as(self, row: str, source: str) -> None:
        """Two rows of the matrix that are ONE scenario of this test: the second gets the same files, and says so."""
        for name in ("result.json", "log", "json", "png"):
            src = self.out / f"{source}.{name}"
            if not src.exists():
                continue
            data = src.read_bytes()
            if name == "result.json":
                d = json.loads(data)
                d["row"] = row
                data = json.dumps(d, indent=1).encode()
            elif name == "log":
                data += f"note: row {row} and row {source} are one scenario and one set of files in this test\n".encode()
            (self.out / f"{row}.{name}").write_bytes(data)
        self.status[row] = self.status.get(source, "FAIL")

    def row(self, name: str, fn: Callable[[Row], None], mode: Optional[str] = None) -> None:
        r = Row(self, name, mode)
        try:
            fn(r)
        except Exception as e:  # noqa: BLE001  (a row that broke is a FAIL with its reason; the next rows still run)
            r.check("ran without an error", "", repr(e))
        r.done()

    # New paths that are not the app's: the system's own services, and this test's own tools. Every entry has its
    # reason; a new path that matches none of them fails the row.
    NOISE_MAC = [
        (r"/Library/SafariSafeBrowsing(/|$)", "Safari's Safe Browsing data: macOS makes it when a web view first runs "
                                              "on the machine; it is shared by every app with a web view"),
        (r"/Library/Application Support/locationaccessstored", "macOS's location service"),
        (r"/(T|C)/[a-z]+(d|agent)(/TemporaryItems)?$", "temp folders of macOS's own background services (their "
                                                         "names end in d or agent: assistantd, duetexpertd, ...)"),
        (r"/Library/[^/]+/(group\.)?(com\.apple\.|\.?Apple|CloudKit|CrashReporter|DiagnosticReports|Knowledge|Biome|Assistant|"
         r"IdentityServices|Trial|DuetExpertCenter|IntelligencePlatform|DataDeliveryServices|Metadata|PassKit)",
         "macOS's own services write under ~/Library all the time"),
        (r"/Library/(Biome|Trial|Metadata|DuetExpertCenter|IntelligencePlatform|Daemon Containers|Group Containers|"
         r"Containers|Assistants?|Suggestions|Spotlight|Shortcuts|Weather|News|Finance|Mail|Messages|Calendars|"
         r"Accounts|Keychains|Passes|Sharing|StatusKit|SyncedPreferences|UnifiedAssetFramework|HomeKit|Translation|"
         r"PersonalizationPortrait|AppleMediaServices|ResponseKit|Safari|Photos|Reminders|Stickers|LockdownMode|"
         r"FrontBoard|studentd|CoreFollowUp|KeyboardServices|LanguageModeling|IdentityServices|PrivateCloudCompute|"
         r"Cookies|Logs|Autosave Information|ContainerManager|DES|homeenergyd|GameKit|Developer|com\.apple\.[^/]+)(/|$)",
         "folders of macOS's own services and of Xcode on the runner"),
        (r"/Library/[^/]+/(org\.python\.python|Python|pip|com\.github\.|GitHub|actions|Homebrew|Microsoft|com\.microsoft\.)",
         "the runner's tools; org.python.python is the Python that runs this test and the stand-in claude"),
        (r"/(T|C|0|X)/(com\.apple\.|\.com\.apple\.|org\.python\.python|python|pip-|pyi?-?|tmp[a-z0-9_]{6,}|TemporaryItems|"
         r"itunescloudd|studentd|xcrun_db|hsperfdata|homebrew|runner|actions|PSES-|\.dotnet|clr-debug|dotnet|mds|"
         r"lsd|xpc|Cleanup At Startup|\.AddressBookLocks|icloud|powershell|vscode|node-|npm-|yarn|\.dat\.nosync)",
         "the per-user temp and cache folders: system services and the test's own Python"),
        (r"/Library/Caches/(pip|Homebrew|node|yarn|go-build|Yarn|typescript|ms-playwright|com\.github\.)",
         "build-tool caches of the runner"),
    ]
    NOISE_WIN = [
        (r"\\AppData\\Local\\Temp\\~nsu", "the uninstaller's copy of itself (NSIS): it runs from there to remove the "
                                          "program folder, and Windows deletes it at the next restart"),
        (r"HKEY_CURRENT_USER\\Software\\Microsoft\\Edge(WebView|Update)(\\|$)",
         "keys of the WebView2 runtime itself, written when any app first uses the system web view; shared, and no "
         "app's uninstaller removes them"),
        (r"\\AppData\\Local\\Temp\\", "the per-user temp folder: PowerShell, pip, the installer's own unpack folder "
                                       "(ns*.tmp) and the runner write and remove files here all the time (a web view "
                                       "store there would show as ...\\EBWebView and is never excused)"),
        (r"\\AppData\\Local\\(Microsoft|Packages|D3DSCache|ConnectedDevicesPlatform|CrashDumps|Comms|PeerDistRepub|"
         r"Publishers|VirtualStore|PlaceholderTileLogoFolder|IconCache|NuGet|pip|Programs\\Python|GitHub|npm-cache|"
         r"Google|Mozilla|Temp)(\\|$)", "Windows' own services, the WebView2/Edge runtime that Microsoft installs "
                                         "for all apps, and the runner's tools"),
        (r"\\AppData\\Roaming\\(Microsoft|Python|pip|npm|NuGet|GitHub|Code|Mozilla)(\\|$)",
         "Windows' own services and the runner's tools"),
        (r"HKEY_CURRENT_USER\\Software\\(Microsoft|Classes|Policies|Wow6432Node|Google|Mozilla|Python|RegisteredApplications|"
         r"GitForWindows|Chromium)(\\|$)", "registry keys of Windows itself and of other programs on the runner"),
    ]

    def listing(self) -> set:
        """Every path up to 3 levels deep where a desktop app can leave something outside YMIR_HOME, whatever its
        name: ~/Library, the per-user temp and cache folders and the home folder itself (macOS); AppData Local and
        Roaming, the home folder and the keys under HKCU\\Software (Windows)."""
        home = Path.home()
        out: set = set()

        def walk(root: Path, depth: int) -> None:
            try:
                kids = list(root.iterdir())
            except OSError:
                return
            for k in kids:
                out.add(str(k))
                try:         # not through links: AppData\Local\Application Data is a junction back to AppData\Local
                    link = k.is_symlink() or bool(getattr(k, "is_junction", lambda: False)())
                    deeper = depth > 1 and not link and k.is_dir()
                except OSError:              # a folder of another program that this user may not read
                    link, deeper = False, False
                if link:
                    out.discard(str(k))
                if deeper:
                    walk(k, depth - 1)
        if WIN:
            walk(Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local"), 3)
            walk(Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming"), 3)
            walk(home, 1)
            tmp = self.work / "hkcu.reg"
            run(["reg", "export", r"HKCU\Software", str(tmp), "/y"], timeout=300)
            try:
                for ln in tmp.read_text(encoding="utf-16", errors="replace").splitlines():
                    if ln.startswith("[HKEY_CURRENT_USER\\Software\\") and ln.count("\\") <= 5:
                        out.add(ln.strip("[]"))
            except OSError:
                out.add("(registry export failed)")
        else:
            walk(home / "Library", 3)
            walk(home, 1)
            for name in ("DARWIN_USER_TEMP_DIR", "DARWIN_USER_CACHE_DIR"):
                d = run(["getconf", name]).stdout.strip()
                if d:
                    walk(Path(d), 2)
        return {p for p in out if not p.startswith(str(self.work))}

    # A file system trace names the process that made a path; a guess from timing does not. macOS only, and only
    # where the test may use sudo without a password (a CI runner). Kept: lines about the per-user temp folder's
    # .LINKS (a folder that shows up there on macOS 15 and that no name explains).
    TRACED = "/.LINKS"

    def trace_start(self) -> None:
        if WIN or run(["sudo", "-n", "true"], timeout=20).returncode != 0:
            return
        cmd = f"sudo -n fs_usage -w -f filesys 2>&1 | grep --line-buffered -F '{self.TRACED}' > '{self.trace_file}'"
        subprocess.Popen(["/bin/sh", "-c", cmd], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)

    def trace_stop(self) -> List[str]:
        if WIN or not self.trace_file.exists():
            return []
        run(["sudo", "-n", "pkill", "-INT", "-x", "fs_usage"], timeout=20)       # INT: it flushes and leaves
        time.sleep(2)
        return self.trace_file.read_text(encoding="utf-8", errors="replace").splitlines()

    def mark(self, label: str, own_step: bool = False) -> None:
        """Note which new paths exist now, so the uninstall row can say after which part of the test each appeared.
        own_step: the time since the last mark was a step of the test itself (a copy, a system tool). It counts as
        proof that the app did not make a path only when no process of the app, of the stub or of a web view (on a
        runner nothing but the app has one) was alive at the mark before it and at this one."""
        helpers = [] if WIN else run(["pgrep", "-fl", "com.apple.WebKit"], timeout=30).stdout.split("\n")
        alive = self.procs() + [h.strip() for h in helpers if h.strip()]
        idle = not alive
        if own_step and idle and self.was_idle:
            self.idle_steps.add(label)
        elif own_step:
            print(f"step '{label}' is no proof: processes alive around it: {alive[:4]} (before it: "
                  f"{'none' if self.was_idle else 'some'})", flush=True)
        self.was_idle = idle
        for p in self.listing() - self.before:
            self.first_seen.setdefault(p, label)

    def traces(self) -> List[str]:
        """Paths of the listing whose NAME points at this app (the quick look; the row itself uses the full diff)."""
        return sorted(p for p in self.listing() if re.search(r"ymir|pywebview|useymir", Path(p).name, re.I))

    def update(self) -> None:
        """The running version learns of the next one from a feed on this machine, then the next one is installed
        over it. Fills the update row."""
        if not self.next_installer:
            return
        import http.server
        import socketserver
        import threading
        body = json.dumps({"tag_name": f"v{self.next_version}"}).encode()

        class Server(http.server.ThreadingHTTPServer):
            def server_bind(self) -> None:
                # Not HTTPServer.server_bind: its socket.getfqdn() looks the host name up on the local network, and
                # macOS 15 then asks 'Allow "Python" to find devices on local networks?' (seen in run 51833084266:
                # the question named Python, the test's own interpreter, and sat on the update pictures).
                socketserver.TCPServer.server_bind(self)
                self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

        class Feed(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a: Any) -> None:
                pass
        srv = Server(("127.0.0.1", 0), Feed)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        feed = {"YMIR_UPDATE_FEED": f"http://127.0.0.1:{srv.server_address[1]}/latest.json"}
        h = Home(self, "p4")                                             # the office that already has messages

        def row(r: Row) -> None:
            st = h.start(feed)
            before = {m["id"] for m in h.api("/api/children?parent=general")["messages"]}
            old = re.search(r"Ymir (\S+) serving", h.new_log())
            r.check("the window loaded", True, st["loaded"])
            r.check("the bar with the new version is in the window", True,
                    h.until("document.getElementById('update-bar')", 40))
            link = h.js("document.querySelector('#update-bar a').href")
            r.check("the bar links to the release page of that version",
                    f"https://github.com/esbenkc/ymir/releases/tag/v{self.next_version}", link)
            r.log("app log: " + " | ".join(ln for ln in h.new_log().splitlines() if "update check" in ln))
            r.log(f"feed=local (a server of this test on 127.0.0.1): tag_name v{self.next_version}; "
                  f"the public feed is untested until a release is published")
            self.shot("update-notice")
            if not WIN:
                r.check("system alerts on screen with the notice", [], self.alerts())
            port = h.info().get("port") or 0
            h.quit()
            self.after_quit(port)
            if not WIN:      # the two steps below are the test's own; the marks tell the uninstall row what they made
                wait(lambda: not run(["pgrep", "-f", "com.apple.WebKit"], timeout=30).stdout.strip(), 20, 1)
                time.sleep(5)                                # the app's cleaner runs 3 s after the quit
                self.mark("update: the app has quit")
                tcc = run(["log", "show", "--last", "15m", "--style", "compact", "--predicate",
                           'eventMessage CONTAINS[c] "local network"'], timeout=120).stdout.strip().splitlines()
                r.log(f"system log lines about 'local network' in the last 15 min: {max(0, len(tcc) - 1)}; last: "
                      + " | ".join(ln[:240] for ln in tcc[-3:]))
                self.mark("update: the test reads the system log (log show)", own_step=True)
            r.log(self.put_in_place(self.next_installer))
            self.mark("update: the test copies the new version over the old one (hdiutil, ditto)", own_step=not WIN)
            st2 = h.start(feed)
            new = re.search(r"Ymir (\S+) serving", h.new_log())
            r.check("version before", self.numbers.get("version", ""), old.group(1) if old else "")
            r.check("version after installing the new file over the old one", self.next_version, new.group(1) if new else "")
            r.check("the window loaded again", True, st2["loaded"])
            after = {m["id"] for m in h.api("/api/children?parent=general")["messages"]}
            r.log(f"messages before the update: {sorted(before)}; after: {sorted(after)}")
            r.check("every message from before the update is still there", True, bool(before) and before <= after)
            time.sleep(6)
            r.check("no update bar any more", True, h.js("!document.getElementById('update-bar')"))
            r.shot()
            port = h.info().get("port") or 0
            h.quit()
            self.after_quit(port)
        self.row("update", row)
        srv.shutdown()

    def unsigned(self) -> None:
        """What the system shows when the download carries the 'from the internet' mark. Fills first-open-unsigned.
        Runs after the uninstall row: macOS starts such an app from a translocated copy in the temp folder, and
        that must not land in the uninstall row's list of new paths."""
        def row(r: Row) -> None:
            self.sweep()
            if WIN:
                copy = self.work / "Downloads" / self.installer.name
                copy.parent.mkdir(exist_ok=True)
                shutil.copy(self.installer, copy)
                run(["powershell", "-NoProfile", "-Command",
                     f"Set-Content -LiteralPath '{copy}' -Stream Zone.Identifier -Value \"[ZoneTransfer]`r`nZoneId=3\""])
                mark = run(["powershell", "-NoProfile", "-Command",
                            f"Get-Content -LiteralPath '{copy}' -Stream Zone.Identifier"]).stdout
                r.log("this is the dialog of the runner's Windows edition (see image=); Windows 11 SmartScreen and "
                      "Smart App Control are other dialogs and are not on any hosted runner")
                r.check("the file carries the internet mark (Zone.Identifier 3)", True, "ZoneId=3" in mark)
                sig = run(["powershell", "-NoProfile", "-Command",
                           f"(Get-AuthenticodeSignature -LiteralPath '{copy}').Status"]).stdout.strip()
                # A double click (ShellExecute). Windows may hold it behind its own dialog, so do not wait for it.
                # /S: if Windows lets it through, the installer shows no window and starts no app.
                click = subprocess.Popen(["powershell", "-NoProfile", "-Command",
                                          f"Start-Process -FilePath '{copy}' -ArgumentList '/S'"])
                time.sleep(12)
                titles = run(["powershell", "-NoProfile", "-Command",
                              "Get-Process | Where-Object {$_.MainWindowTitle} | ForEach-Object "
                              "{ \"$($_.ProcessName): $($_.MainWindowTitle)\" }"]).stdout.strip().splitlines()
                r.shot()
                r.log(f"dialog=windows on screen 10 s after the double click: {titles}")
                r.log(f"signature status of the file: {sig}")
                r.log(f"the double click returned by itself within 12 s: {click.poll() is not None}")
                r.check("signature status", "Valid" if os.environ.get("HAS_WINDOWS_CERT") == "true" else "NotSigned", sig)
                click.kill()
                run(["taskkill", "/F", "/IM", copy.name])
                run(["taskkill", "/F", "/IM", "smartscreen.exe"])
            else:
                copy, mnt = self.work / "Downloads" / "Ymir.app", self.work / "mnt2"
                shutil.rmtree(copy.parent, ignore_errors=True)
                copy.parent.mkdir()
                run(["hdiutil", "attach", str(self.installer), "-nobrowse", "-readonly", "-mountpoint", str(mnt)], timeout=120)
                run(["ditto", str(mnt / "Ymir.app"), str(copy)], timeout=120)
                run(["hdiutil", "detach", str(mnt)], timeout=60)
                stamp = f"0083;{int(time.time()):x};Safari;{os.urandom(16).hex()}"
                run(["xattr", "-r", "-w", "com.apple.quarantine", stamp, str(copy)], timeout=120)
                got = run(["xattr", "-p", "com.apple.quarantine", str(copy)]).stdout.strip()
                r.check("the app carries the internet mark (quarantine)", True, got.startswith("0083"))
                verdict = run(["spctl", "-a", "-vv", str(copy)])
                click = subprocess.Popen(["open", str(copy)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(12)                                           # a double click in the Finder; it may wait
                r.shot(alert_expected=True)
                r.log(f"system processes with an alert window on screen: {self.alerts()}")
                r.log(f"`open` returned by itself within 12 s: {click.poll() is not None}")
                click.kill()
                started = [p for p in run(["ps", "-axo", "pid=,command="]).stdout.splitlines() if str(copy) in p]
                r.log(f"dialog=see the picture; Gatekeeper's own verdict (spctl): {(verdict.stdout + verdict.stderr).strip()}")
                r.log(f"the app started by itself: {bool(started)}")
                signed = os.environ.get("HAS_APPLE_NOTARY") == "true"
                r.check("Gatekeeper's verdict on this build" + ("" if signed else " (unsigned)"),
                        "accepted" if signed else "rejected", "accepted" if verdict.returncode == 0 else "rejected")
                for p in started:
                    run(["kill", "-9", p.split()[0]])
                run(["killall", "CoreServicesUIAgent"])                  # closes the system's dialog
                shutil.rmtree(copy.parent, ignore_errors=True)
        self.row("first-open-unsigned", row)

    def uninstall(self) -> None:
        """Remove the app the way its user does, then look for what is left outside YMIR_HOME. Fills uninstall, B11."""
        def scan(r: Row) -> None:
            self.sweep()
            time.sleep(6)                                             # macOS: the app removes its caches 3 s after quit
            root = self.app if self.app.is_dir() else self.app.parent
            named = [p for p in self.before if re.search(r"ymir|pywebview|useymir", Path(p).name, re.I)]
            r.log(f"listing before this run installed anything: {len(self.before)} paths, {len(named)} of them named "
                  f"after the app {named}")
            un = root / "Uninstall Ymir.exe"
            if WIN and un.exists():
                subprocess.run([str(un), "/S"], timeout=120)           # the uninstaller, without its window
                wait(lambda: not root.exists(), 60, 0.5)
                r.log("removed with the app's own uninstaller")
            else:
                shutil.rmtree(root)                                     # macOS: the app goes to the Trash
                r.log("removed by deleting the app")
            r.check("the app folder is gone", False, root.exists())
            new = sorted(self.listing() - self.before)
            noise = self.NOISE_WIN if WIN else self.NOISE_MAC
            ours, other = [], {}
            # Never excused, wherever it sits: a path named after the app, and a WebView2 store (its EBWebView folder)
            mine = re.compile(r"ymir|pywebview|useymir|\\Temp\\[^\\]+\\EBWebView", re.I)
            r.log(f"steps of the test itself with no process of the app or of a web view alive: {sorted(self.idle_steps)}")
            trace = self.trace_stop()
            r.log(f"file system trace of this whole run (sudo fs_usage, lines with {self.TRACED}): {len(trace)} lines"
                  + ("" if trace or WIN else " (no trace: no sudo here, or the tool gave nothing)"))
            for ln in trace[:12]:
                r.log(f"trace: {' '.join(ln.split())[:300]}")
            for p in new:
                why = self.explained.get(p) or next((reason for pattern, reason in noise if re.search(pattern, p)), None)
                made = [ln for ln in trace if Path(p).name in ln and re.search(r"\bmkdir", ln)]
                # the last column of a trace line is the process: name.thread
                makers = sorted({re.sub(r"\.\d+$", "", ln.split()[-1]) for ln in made})
                if why is None and makers and not any(re.match(r"ymir|com\.apple\.WebKit", m, re.I) for m in makers):
                    why = f"made by {makers}, not by the app (the trace names the process)"
                if why is None and self.first_seen.get(p) in self.idle_steps:
                    why = (f"first there after a step of the test itself, while no process of the app or of a web "
                           f"view was alive: '{self.first_seen[p]}'")
                if why is None or mine.search(p):
                    ours.append(p)
                else:
                    other.setdefault(why, []).append(p)
            r.log(f"new paths since before the install (any name, 3 levels deep): {len(new)}")
            for why, paths in other.items():
                r.log(f"not the app's ({len(paths)}): {why}. E.g. {paths[:4]}")
            r.log(f"leftover_paths={len(ours)}")
            for p in ours:
                try:
                    st = Path(p).stat()
                    kids = sorted(k.name for k in Path(p).iterdir())[:6] if Path(p).is_dir() else []
                    more = f"changed {time.strftime('%H:%M:%SZ', time.gmtime(st.st_mtime))}, holds {kids}"
                except OSError as e:
                    more = f"cannot read it: {type(e).__name__}"
                r.log(f"left: {p} (first there after: {self.first_seen.get(p, 'the uninstall itself')}; {more})")
            r.check("new paths outside YMIR_HOME that are the app's or that nobody can explain", [], ours[:40])
            homes = [str(p.parent) for p in (self.work / ODD).glob("*/ymir.db")]
            r.check("the office data is still there", True, len(homes) >= 3)
            r.log(f"data kept in {len(homes)} YMIR_HOME folders, e.g. {homes[:1]}")
        self.row("uninstall", scan)
        self.same_as("B11", "uninstall")

    def diagnose(self, h: Home) -> None:
        """The app did not come up: print what the machine says about it (runner log only)."""
        print(f"--- diagnose: no window for {h.dir}", flush=True)
        print("desktop.log:", h.log()[-3000:] or "(none)", flush=True)
        for f in ("app-stdout.log", "app-stderr.log"):
            if (h.dir / f).exists():
                print(f"{f}:", (h.dir / f).read_text(encoding="utf-8", errors="replace")[-3000:] or "(empty)", flush=True)
        for p in sorted((self.work / ODD).parent.rglob("desktop.log")):
            print("found log:", p, flush=True)
        print("processes:", self.procs(), flush=True)
        if WIN:
            return
        for cmd in (["codesign", "--verify", "--deep", "--strict", "--verbose=2", str(self.app)],
                    ["spctl", "-a", "-vv", str(self.app)], ["xattr", "-lr", str(self.app / "Contents" / "Info.plist")],
                    ["log", "show", "--last", "3m", "--style", "compact", "--predicate",
                     'process == "ymir-desktop" OR composedMessage CONTAINS[c] "ymir"']):
            try:
                out = run(cmd, timeout=90)
                print("$", " ".join(cmd[:4]), "->", out.returncode, (out.stdout + out.stderr)[-2500:], flush=True)
            except (OSError, subprocess.SubprocessError) as e:
                print("$", cmd[0], "failed:", repr(e), flush=True)
        try:                                                           # the same program, started directly: its stderr
            p = subprocess.run([str(self.app / "Contents" / "MacOS" / "ymir-desktop")], capture_output=True, text=True,
                               env={**os.environ, **h.env(), "YMIR_HOME": str(self.work / "direct-home")}, timeout=25)
            print("direct start: exit", p.returncode, (p.stdout + p.stderr)[-3000:], flush=True)
        except subprocess.TimeoutExpired as e:
            print("direct start: still running after 25 s (so it starts when not opened by LaunchServices)",
                  ((e.stderr or b"").decode(errors="replace"))[-2000:], flush=True)
            self.sweep()
        except OSError as e:
            print("direct start failed:", repr(e), flush=True)

    # ------------------------------------------------------------ install

    def put_in_place(self, installer: Path) -> str:
        """Install (or install over) from the downloaded file, the way its user does. Returns what was done."""
        if WIN:
            if installer.suffix.lower() == ".zip":                       # the early spike builds were a zip
                dest = self.work / "Installed Apps"
                shutil.rmtree(dest, ignore_errors=True)
                run(["powershell", "-NoProfile", "-Command",
                     f"Expand-Archive -LiteralPath '{installer}' -DestinationPath '{dest}'"], timeout=300)
                root = dest / "Ymir"
            else:
                r = subprocess.run([str(installer), "/S"], timeout=300)     # the installer, without its window
                root = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Ymir"
                if r.returncode:
                    return f"installer exit {r.returncode}"
            self.app, self.cli = root / "ymir-desktop.exe", root / "ymir.exe"
            return f"ran {installer.name}; program folder {root}"
        dest, mnt = self.work / "Installed Apps", self.work / "mnt"
        dest.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(dest / "Ymir.app", ignore_errors=True)             # drag to Applications, replace the old one
        run(["hdiutil", "attach", str(installer), "-nobrowse", "-readonly", "-mountpoint", str(mnt)], timeout=120)
        run(["ditto", str(mnt / "Ymir.app"), str(dest / "Ymir.app")], timeout=120)
        run(["hdiutil", "detach", str(mnt)], timeout=60)
        self.app, self.cli = dest / "Ymir.app", dest / "Ymir.app" / "Contents" / "MacOS" / "ymir"
        return f"copied Ymir.app from {installer.name} to {dest}"

    def install(self, r: Row) -> None:
        r.log(self.put_in_place(self.installer))
        root = self.app if self.app.is_dir() else self.app.parent
        size = sum(f.stat().st_size for f in root.rglob("*") if f.is_file() and not f.is_symlink())
        self.numbers.update(installed_bytes=size)
        r.check("the app is in the install folder", True, self.app.exists() and self.cli.exists())
        h = Home(self, "install")
        st = h.start()
        if not st["loaded"]:
            self.diagnose(h)
        self.numbers.update(first_start_wall_s=st["wall_s"], first_start_app_s=st["app_s"])
        r.check("the window loaded", True, st["loaded"])
        m = re.search(r"frozen (\w+), python (.+?)\)", h.new_log())
        py = m.group(2) if m else ""
        ver = re.search(r"Ymir (\S+) serving", h.new_log())
        self.numbers["version"] = ver.group(1) if ver else ""
        r.log(f"sys.executable={py}")
        r.check("the app runs its own Python (frozen)", "True", m.group(1) if m else "")
        r.check("that Python is inside the installed app", True, str(root).lower() in py.lower())
        r.check("first page is the first-run screen", True, st["page"].endswith("/welcome"))
        time.sleep(1.5)
        r.shot()
        pid = h.info().get("pid")
        if pid:
            if WIN:
                out = run(["powershell", "-NoProfile", "-Command", f"(Get-Process -Id {pid}).WorkingSet64"]).stdout
                self.numbers["app_rss_mb"] = round(int(out.strip() or 0) / 1e6, 1)
            else:
                out = run(["ps", "-o", "rss=", "-p", str(pid)]).stdout
                self.numbers["app_rss_mb"] = round(int(out.strip() or 0) / 1e3, 1)
        r.log(f"download={self.installer.name} bytes={self.installer.stat().st_size} installed_bytes={size} "
              f"wall_s_to_loaded={st['wall_s']} app_s_to_loaded={st['app_s']}")
        port = h.info().get("port") or 0
        r.log(f"quit: {h.quit()}")
        r.check("processes left 5 s after quit", 0, self.after_quit(port)["n"])

    # ------------------------------------------------------------ the first run

    def p1(self) -> None:
        """Signed out, demo only, skip the rest, quit, reopen. Fills B5, demo, B7, B10, reopen and onb-p1."""
        h = Home(self, "p1")
        (h.dir / "stub-signed-out").write_text("")
        st = h.start()
        ob = h.api("/api/onboarding")

        def b5(r: Row) -> None:
            r.check("the window loaded on the first-run screen", True, st["loaded"] and st["page"].endswith("/welcome"))
            r.check("model state", "signed_out", wait(lambda: h.api("/api/onboarding")["probe"]["state"]
                                                      not in ("checking",) and h.api("/api/onboarding")["probe"]["state"], 20))
            r.check("sign-in button on screen", True, h.until("document.querySelector('#model-signin')"))
            r.check("model turns spent", False, (h.dir / "stub-turn.pid").exists())
            files = h.token_files()
            r.log(f"token_files={len(files)} {files}")
            r.check("token-like files under the home", 0, len(files))
            r.shot()
        self.row("B5", b5)

        def demo(r: Row) -> None:
            r.check("demo button pressed", True, h.click("#demo-open"))
            r.check("the demo office is in the window", True, h.until("!document.querySelector('#demo').hidden", 60))
            seeded = wait(lambda: "Seeded" in (h.dir / "demo.log").read_text(encoding="utf-8", errors="replace"), 180, 1)
            r.log("demo.log: " + " | ".join((h.dir / "demo.log").read_text(encoding="utf-8", errors="replace").splitlines()[-3:]))
            r.check("the whole story is in the demo office", True, bool(seeded))
            url = h.api("/api/onboarding")["demo"]["url"]
            with urllib.request.urlopen(url + "api/state", timeout=15) as resp:
                dst = json.loads(resp.read())
            r.check("the demo office has its scripted agents", True, len(dst["agents"]) > 3)
            r.check("the real office is still empty", 0, len(h.api("/api/children?parent=general")["messages"]))
            h.js("document.querySelector('#demo-frame').src = document.querySelector('#demo-frame').src")
            time.sleep(4)
            r.shot()
            r.check("back pressed", True, h.click("#demo-back"))
            r.check("the first-run screen is back", True, h.until("document.querySelector('#demo').hidden"))
            gone = wait(lambda: not (h.dir / "demo").exists(), 15)
            r.check("the demo folder is deleted", True, bool(gone))
            r.check("demo row is done", "done", h.api("/api/onboarding")["steps"]["demo"]["state"])
        self.row("demo", demo)

        def b7_place(r: Row) -> Dict[str, Any]:
            """The program itself in a folder with a space and letters outside ASCII: started once from there."""
            keep_app, keep_cli = self.app, self.cli
            odd = self.work / ODD / "Program here"
            try:
                if WIN:      # NSIS: /D= is the last argument and takes the rest of the line, spaces and all
                    subprocess.run(f'"{self.installer}" /S /D={odd}', timeout=300)
                    self.app, self.cli = odd / "ymir-desktop.exe", odd / "ymir.exe"
                else:
                    odd.mkdir(parents=True, exist_ok=True)
                    run(["ditto", str(keep_app), str(odd / "Ymir.app")], timeout=120)
                    self.app, self.cli = odd / "Ymir.app", odd / "Ymir.app" / "Contents" / "MacOS" / "ymir"
                h7 = Home(self, "b7")
                st7 = h7.start()
                py = re.search(r"python (.+?)\)", h7.new_log())
                turn = h7.ymir("agents")
                res = {"loaded": st7["loaded"], "python": py.group(1) if py else "", "cli_exit": turn.returncode,
                       "folder": str(odd)}
                time.sleep(1.5)
                r.shot()
                port7 = h7.info().get("port") or 0
                h7.quit()
                res["left"] = self.after_quit(port7)["n"]
                self.sweep()
                if WIN:      # remove that copy with its own uninstaller, then put the normal install back
                    subprocess.run([str(odd / "Uninstall Ymir.exe"), "/S"], timeout=120)
                    wait(lambda: not odd.exists(), 60, 0.5)
                    subprocess.run([str(self.installer), "/S"], timeout=300)
                else:
                    shutil.rmtree(odd, ignore_errors=True)
                res["removed"] = not odd.exists()
                return res
            finally:
                self.app, self.cli = keep_app, keep_cli

        port = h.info().get("port") or 0
        for step in ("model", "you", "first"):
            h.click(f'[data-skip="{step}"]')
            time.sleep(0.6)
        before = h.api("/api/onboarding")
        how = h.quit()
        after = self.after_quit(port)

        def b10(r: Row) -> None:
            r.log(f"quit: {how}")
            r.log(f"processes_after_quit={after['n']} {after['left']}")
            r.check("quit was a window close or the menu Quit", True, "window close" in how or "osascript" in how)
            r.check("processes left 5 s after quit", 0, after["n"])
            r.check("the port is free", True, after["port_free"])
        self.row("B10", b10)

        def p1(r: Row) -> None:
            r.check("rows before quit", ["done", "skipped", "skipped", "skipped"],
                    [before["steps"][s]["state"] for s in ("demo", "model", "you", "first")])
            # This start has no way out to the network: every proxy variable points at a dead port, and the update
            # feed is the real public one. Row B6 reads what the app did with that.
            dead = "http://127.0.0.1:9"
            st2 = h.start({"YMIR_UPDATE_FEED": None, "HTTPS_PROXY": dead, "HTTP_PROXY": dead, "ALL_PROXY": dead,
                           "https_proxy": dead, "http_proxy": dead, "NO_PROXY": None, "no_proxy": None})
            r.check("the window loaded again", True, st2["loaded"])
            r.check("no row is open, so the office opens", False, st2["page"].endswith("/welcome"))
            saved = json.loads((h.dir / "onboarding.json").read_text(encoding="utf-8"))
            r.keep(saved)
            r.check("rows after reopen", ["done", "skipped", "skipped", "skipped"],
                    [saved["steps"][s]["state"] for s in ("demo", "model", "you", "first")])
            r.check("same port as before", port, h.info().get("port"))
            r.shot()
            r.log(f"first open showed {ob['todo']} open rows; quit: {how}; processes_after_quit={after['n']}")
        self.row("onb-p1", p1)

        def b7(r: Row) -> None:
            r.log(f"home={h.dir}")
            r.check("the home has a space and letters outside ASCII", True, " " in ODD and not ODD.isascii())
            r.check("first run worked there", "PASS", self.status.get("B5"))
            r.check("the demo worked there", "PASS", self.status.get("demo"))
            r.check("quit and reopen worked there", "PASS", self.status.get("reopen"))
            r.check("the log names the folder", True, ODD in h.log())
            res = b7_place(r)
            r.log(f"program folder={res['folder']}")
            r.log(f"sys.executable={res['python']}")
            r.check("the window loaded from that folder", True, res["loaded"])
            r.check("the app's Python is inside that folder", True, ODD in res["python"])
            r.check("the command line runs from that folder (ymir agents)", 0, res["cli_exit"])
            r.check("processes left 5 s after quit", 0, res["left"])
            r.check("that copy is removed again", True, res["removed"])
            r.log("NOT covered: a user profile (C:\\Users\\<name>, /Users/<name>) with such a name; a runner cannot have one")

        def reopen(r: Row) -> None:
            r.log(f"processes_after_quit={after['n']} {after['left']}")
            r.check("processes left 5 s after quit", 0, after["n"])
            r.check("the app is open again on the same data", True, bool(h.api("/api/state").get("ceo")))
            r.check("the first-run state is still there", "done", h.api("/api/onboarding")["steps"]["demo"]["state"])
            r.shot()
        self.row("reopen", reopen)

        def b6(r: Row) -> None:                                         # the office page asks for the update notice
            wait(lambda: "update check" in h.new_log(), 60, 0.5)
            lines = [ln for ln in h.new_log().splitlines() if "update check" in ln]
            r.log("offline here means: the app was started with HTTP(S)_PROXY and ALL_PROXY on a dead port and with "
                  "the public update feed; the runner's own network stays on. The update feed is the only address "
                  "outside this machine that the app calls; the pages in the window come from 127.0.0.1")
            r.log("app log: " + " | ".join(lines))
            r.check("the update check failed with one log line", 1, sum("update check failed" in ln for ln in lines))
            r.check("it was the public feed that could not be reached", True, any("feed=remote" in ln for ln in lines))
            r.check("no update bar in the window", True, h.js("!document.getElementById('update-bar')"))
            r.check("the office opened all the same", "PASS", self.status.get("reopen"))
            r.check("the demo works without the network", "PASS", self.status.get("demo"))
            r.check("nothing on the app's stderr", "", (h.dir / "app-stderr.log").read_text(encoding="utf-8", errors="replace")[-400:]
                    if (h.dir / "app-stderr.log").exists() else "")
            r.shot()
        self.row("B6", b6)
        h.quit()
        self.after_quit(port)
        self.sweep()

        def live(r: Row) -> None:
            """The packaged app asks the PUBLIC feed over TLS. The other update rows use a feed on this machine over
            plain http, so they never made a TLS call; a packaged Python with no list of certificate authorities
            passed them and failed every real check.

            macOS: the packaged Python looks for its certificate list where the Python that BUILT it keeps one. On
            this runner that Python is installed and has such a file, so the app would find it here and on no user's
            Mac. The file and the folder are moved aside for this row and put back after it."""
            import ssl
            hidden: List[tuple] = []
            if not WIN:
                # Never the system's own files: a Python whose list IS the system's file behaves the same on every Mac.
                own = ("/etc/", "/private/etc/", "/System/", "/usr/")
                paths = ssl.get_default_verify_paths()
                for p in dict.fromkeys(x for x in (paths.openssl_cafile, paths.cafile, paths.openssl_capath, paths.capath) if x):
                    if os.path.lexists(p) and not p.startswith(own):
                        aside = p + ".aside-for-smoke"
                        if run(["mv", p, aside]).returncode != 0:
                            run(["sudo", "-n", "mv", p, aside])
                        if not os.path.lexists(p):
                            hidden.append((p, aside))
                paths = ssl.get_default_verify_paths()
                left = [p for p in (paths.openssl_cafile, paths.openssl_capath) if p and os.path.lexists(p) and not p.startswith(own)]
                r.log("hidden for this row: " + (", ".join(p for p, _ in hidden) or "(nothing was there)"))
                r.check("Python's own certificate file is absent, as on a user's Mac", [], left)
            try:
                (h.dir / "update.json").unlink(missing_ok=True)      # the answer kept from the offline start says nothing here
                st3 = h.start({"YMIR_UPDATE_FEED": None, "SSL_CERT_FILE": None, "SSL_CERT_DIR": None})
                r.check("the window loaded", True, st3["loaded"])
                wait(lambda: "update check" in h.new_log(), 60, 0.5)
            finally:
                for p, aside in hidden:
                    if run(["mv", aside, p]).returncode != 0:
                        run(["sudo", "-n", "mv", aside, p])
            lines = [ln for ln in h.new_log().splitlines() if "update check" in ln]
            try:
                kept = json.loads((h.dir / "update.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                kept = {}
            answer = str(kept.get("latest") or kept.get("error") or "")
            r.log("app log: " + " | ".join(lines))
            r.log(f"update.json: feed={kept.get('feed')} latest={kept.get('latest')} error={kept.get('error')}")
            r.log("a version, 'no release (404)' or an HTTP status all mean that the TLS connection to GitHub worked; "
                  "a certificate error or a connection error fails this row")
            r.check("the app asked the public feed", "https://api.github.com/repos/esbenkc/ymir/releases/latest", kept.get("feed"))
            r.check("the answer came over TLS", True,
                    bool(kept.get("latest")) or answer.startswith("no release (404)") or answer.startswith("HTTP "))
            r.check("no certificate error in the log", 0, sum("CERTIFICATE" in ln or "SSL" in ln for ln in lines))
        self.row("update-live", live)
        h.quit()
        self.after_quit(port)
        self.sweep()
        self.row("B7", b7)                    # last: it installs a second copy, and no app may run while it does
        self.sweep()

    def p3(self) -> None:
        """Found and signed out -> sign in (the stub's `auth login`), then a kill in the middle. Fills onb-p3, onb-p6, B8."""
        h = Home(self, "p3")
        (h.dir / "stub-signed-out").write_text("")
        st = h.start()

        def p3(r: Row) -> None:
            r.check("the window loaded on the first-run screen", True, st["loaded"] and st["page"].endswith("/welcome"))
            r.check("sign-in button on screen", True, h.until("document.querySelector('#model-signin')"))
            r.check("sign-in pressed", True, h.click("#model-signin"))
            ready = wait(lambda: h.api("/api/onboarding")["probe"]["state"] == "ready", 30, 0.5)
            r.check("the model is ready after the sign-in process ended", True, bool(ready))
            h.js("window.dispatchEvent(new Event('focus'))")
            r.check("the row turned green by itself", True,
                    h.until("document.querySelector('#row-model').dataset.state === 'done'", 20))
            files = h.token_files()
            r.log(f"token_files={len(files)} {files}")
            r.check("token-like files under the home", 0, len(files))
            r.check("the sign-in's own output is not kept", False, (h.dir / "sign-in.log").exists())
            r.log("app log: " + " | ".join(ln for ln in h.log().splitlines() if "sign-in:" in ln))
            r.shot()
        self.row("onb-p3", p3, "STUB")

        def killed(r: Row) -> None:
            h.js("document.querySelector('#you-name').value = 'Zoe'")
            r.check("name saved", True, h.click("#you-save"))
            r.check("you row is done", True, h.until("document.querySelector('#row-you').dataset.state === 'done'"))
            h.js("document.querySelector('#you-about').value = 'typed but not saved'")
            r.check("demo opened", True, h.click("#demo-open") and h.until("!document.querySelector('#demo').hidden", 60))
            port = h.info().get("port") or 0
            h.kill()                                                   # kill -9 / taskkill /F in the middle
            time.sleep(4)
            left = self.procs()
            r.log(f"processes 4 s after the kill: {len(left)} {left}")
            r.check("the demo office did not outlive the killed app", 0, len(left))
            st2 = h.start()
            r.check("the app starts again on the first-run screen", True, st2["loaded"] and st2["page"].endswith("/welcome"))
            saved = json.loads((h.dir / "onboarding.json").read_text(encoding="utf-8"))
            r.keep(saved)
            r.check("rows after the kill", ["done", "done", "done", "todo"],
                    [saved["steps"][s]["state"] for s in ("demo", "model", "you", "first")])
            r.check("the saved name is still there", "Zoe", h.api("/api/onboarding")["user"])
            r.check("demo opened again", True, h.click("#demo-open") and h.until("!document.querySelector('#demo').hidden", 60))
            demos = sorted(p.name for p in h.dir.glob("demo*") if p.is_dir())
            r.check("one demo office, not two", ["demo"], demos)
            r.shot()
            h.click("#demo-back")
            r.log(f"port before the kill {port}, after {h.info().get('port')}")
        self.row("onb-p6", killed)
        self.same_as("B8", "onb-p6")
        port = h.info().get("port") or 0
        h.quit()
        self.after_quit(port)
        self.sweep()

    def p4(self) -> None:
        """Claude Code missing -> installed -> 'check again' -> first message -> draft -> quit during a turn.
        Fills B4, onb-p4, onb-p2, first-message, B13, B14."""
        late = self.work / "late" / ("claude.cmd" if WIN else "claude")
        h = Home(self, "p4", claude=late)
        st = h.start()

        def b4(r: Row) -> None:
            r.check("the window loaded on the first-run screen", True, st["loaded"] and st["page"].endswith("/welcome"))
            r.check("model state", "missing", wait(lambda: h.api("/api/onboarding")["probe"]["state"] != "checking"
                                                   and h.api("/api/onboarding")["probe"]["state"], 20))
            line = next((ln for ln in h.log().splitlines() if "model probe:" in ln), "")
            r.log("probe tried=" + line.split("tried", 1)[-1].strip())
            r.check("the log lists every place tried", True, str(late) in line)
            r.check("the install button is on screen", True, h.until("document.querySelector('#model-get')"))
            r.check("the first-message row is locked", True, h.until("document.querySelector('[data-try=\"1\"]').disabled"))
            r.shot()
            r.check("the demo still opens", True, h.click("#demo-open") and h.until("!document.querySelector('#demo').hidden", 60))
            h.click("#demo-back")
            h.until("document.querySelector('#demo').hidden")
        self.row("B4", b4)

        def p4(r: Row) -> None:
            self.make_stub(late.parent)                                  # "the user installed Claude Code"
            r.check("check again pressed", True, h.click("#model-check"))
            r.check("the model is ready", True, bool(wait(lambda: h.api("/api/onboarding")["probe"]["state"] == "ready", 30, 0.5)))
            line = [ln for ln in h.log().splitlines() if "model probe:" in ln][-1]
            r.log("probe tried=" + line.split("tried", 1)[-1].strip())
            r.check("the row turned green", True, h.until("document.querySelector('#row-model').dataset.state === 'done'", 20))
            r.shot()
        self.row("onb-p4", p4, "STUB")

        def p2(r: Row) -> None:
            ob = h.api("/api/onboarding")
            r.check("model state", "ready", ob["probe"]["state"])
            r.check("the screen names what was found", True, h.until(
                f"document.querySelector('#row-model').textContent.indexOf({json.dumps(str(ob['probe']['version']))}) >= 0"))
            r.check("no model turn was spent on the check", False, (h.dir / "stub-turn.pid").exists())
            r.log(f"probe: bin={ob['probe']['bin']} version={ob['probe']['version']} auth={ob['probe']['auth']}")
            r.shot()
        self.row("onb-p2", p2, "STUB")

        def first(r: Row) -> None:
            ask = str(h.js("document.querySelector('[data-try=\"1\"]').textContent") or "")
            r.log(f"the first suggested ask on the screen: {ask!r}")
            r.check("the first suggested ask has a text", True, len(ask) > 5 and not ask.startswith("["))
            r.check("a suggested ask pressed", True, h.click('[data-try="1"]'))
            r.check("the office opened with the ask in the box", True,
                    h.until(f"location.pathname === '/' && document.querySelector('#main-compose textarea') && "
                            f"document.querySelector('#main-compose textarea').value === {json.dumps(ask)}", 30))
            r.check("send pressed", True, h.click("#main-compose .c-send"))

            def reply() -> Optional[str]:
                top = h.api("/api/children?parent=general")["messages"]
                mine = next((m for m in top if m.get("text") == ask), None)
                if not mine:
                    return None
                for m in h.api(f"/api/children?parent={mine['id']}")["messages"]:
                    if "stub turn: ymir =" in (m.get("text") or ""):
                        return m["text"]
                return None
            text = wait(reply, 90, 0.5) or ""
            code = re.search(r"post exit (\d+)", text)
            r.log(f"agent answer: {text}")
            r.log(f"ymir post --as odin (from the turn's shell, bare name) exit={code.group(1) if code else '?'}")
            r.check("the turn's `ymir post` exit code", "0", code.group(1) if code else "")
            r.check("the turn's `ymir` is the one inside the installed app", True,
                    str(self.cli.parent).lower() in text.lower())
            r.check("the first-message row closed by itself", "done", h.api("/api/onboarding")["steps"]["first"]["state"])
            time.sleep(1.5)
            r.shot()
        self.row("first-message", first, "STUB")

        def draft(r: Row) -> None:
            words = "a half written message"
            h.js("(function(){var t=document.querySelector('#main-compose textarea');t.focus();"
                 f"t.value={json.dumps(words)};t.dispatchEvent(new Event('input',{{bubbles:true}}));return true;}})()")
            saved = wait(lambda: words in (h.dir / "webview-storage.json").read_text(encoding="utf-8", errors="replace")
                         if (h.dir / "webview-storage.json").exists() else False, 30, 0.5)
            r.check("the app kept a copy of the draft", True, bool(saved))
            port = h.info().get("port") or 0
            h.quit()
            self.after_quit(port)
            st2 = h.start()
            same = h.until(f"document.querySelector('#main-compose textarea') && "
                           f"document.querySelector('#main-compose textarea').value === {json.dumps(words)}", 30)
            r.check("draft after reopen on the same port", True, st2["loaded"] and same)
            self.shot("B13-same-port")
            h.quit()
            self.after_quit(port)
            with socket.socket() as s:                                   # the old port is now taken
                if not WIN:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)     # bind right after the app let go of it
                s.bind(("127.0.0.1", port))
                s.listen(1)
                st3 = h.start()
                new = h.info().get("port")
                moved = h.until(f"document.querySelector('#main-compose textarea') && "
                                f"document.querySelector('#main-compose textarea').value === {json.dumps(words)}", 30)
                r.log(f"port={port} then port={new}")
                r.check("the app took another port", True, st3["loaded"] and new not in (None, port))
                r.log(f"draft_present={'true' if moved else 'false'}")
                r.check("draft after reopen on another port", True, moved)
                r.shot()
        self.row("B13", draft)

        def mid_turn(r: Row) -> None:
            (h.dir / "stub-sleep").write_text("120")
            (h.dir / "stub-turn.pid").unlink(missing_ok=True)
            h.ymir("post", "--as", "you", "smoke: a turn that hangs")
            started = wait(lambda: (h.dir / "stub-turn.pid").exists(), 60)
            running = self.procs()
            turn = [p for p in running if "stub" in p.lower() or str(self.work / "late").lower() in p.lower()]
            r.check("a turn was running", True, bool(started) and bool(turn))
            port = h.info().get("port") or 0
            how = h.quit()
            after = self.after_quit(port)
            r.log(f"quit: {how}; running before quit: {len(running)}")
            r.log(f"processes_after_quit={after['n']} {after['left']}")
            r.check("processes left 5 s after quit (app and the turn)", 0, after["n"])
            r.check("the port is free", True, after["port_free"])
        self.row("B14", mid_turn)
        self.sweep()

    def breaks(self) -> None:
        """B1 port taken, B2 second start, B3 a terminal `ymir serve` on the same home, B9 broken state files."""
        h = Home(self, "b1")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen(1)
            taken = s.getsockname()[1]

            def b1(r: Row) -> None:
                st = h.start({"YMIR_PORT": str(taken)})
                port = h.info().get("port")
                r.log(f"wanted port={taken} (taken by another program); the app chose port={port}")
                r.check("the window loaded", True, st["loaded"])
                r.check("the app chose another port", True, port not in (None, taken))
                r.check("the office answers there", True, bool(h.api("/api/state").get("ceo")))
                r.shot()
            self.row("B1", b1)

        def b2(r: Row) -> None:
            before = h.info().get("pid")
            h.launch()
            said = wait(lambda: "second start" in h.log(), 30)
            time.sleep(2)
            apps = [p for p in self.procs() if "ymir-desktop" in p.lower() or "ymir-shell" in p.lower()]
            r.log(f"server_processes={len(apps)} {apps}")
            r.log("app log: " + " | ".join(ln for ln in h.log().splitlines() if "second start" in ln))
            r.check("the second start said it handed over", True, bool(said))
            r.check("app processes", 1, len(apps))
            r.check("the first app still owns the home", before, h.info().get("pid"))
        self.row("B2", b2)
        port = h.info().get("port") or 0
        h.quit()
        self.after_quit(port)
        self.sweep()

        h3 = Home(self, "b3")

        def b3(r: Row) -> None:
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                free = s.getsockname()[1]
            env = dict(os.environ, YMIR_HOME=str(h3.dir), YMIR_DRIVER="mock")
            serve = subprocess.Popen([str(self.cli), "serve", "--port", str(free)], env=env, cwd=str(self.work),
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                wait(lambda: not self.port_free(free), 30)
                st = h3.start({"YMIR_PORT": str(free)})
                line = next((ln for ln in h3.log().splitlines() if "worker.lock" in ln or "another worker" in ln), "")
                r.log(f"app log: {line}")
                r.check("the window loaded", True, st["loaded"])
                r.check("the app did not start a second worker (lock held)", True, "another worker holds" in line)
                r.check("the app took its own port", True, h3.info().get("port") not in (None, free))
                r.shot()
            finally:
                port = h3.info().get("port") or 0
                h3.quit()
                self.after_quit(port)
                serve.kill()
                serve.wait(10)
        self.row("B3", b3)
        self.sweep()

        h9 = Home(self, "b9")
        (h9.dir / "onboarding.json").write_text('{"v": 1, "s')
        (h9.dir / "ymir.db").write_bytes(b"")

        def b9(r: Row) -> None:
            st = h9.start()
            r.check("the window loaded", True, st["loaded"])
            bak = h9.dir / "onboarding.json.bak"
            r.log(f"kept: {bak.name} = {bak.read_text(encoding='utf-8') if bak.exists() else '(missing)'}")
            r.check("the cut file is kept as .bak", '{"v": 1, "s', bak.read_text(encoding="utf-8") if bak.exists() else "")
            ob = h9.api("/api/onboarding")
            r.check("the first run starts over: demo, you and first are open", ["todo", "todo", "todo"],
                    [ob["steps"][s]["state"] for s in ("demo", "you", "first")])
            r.check("no error page in the window", True, h9.until("document.querySelectorAll('.row').length === 4"))
            r.log("app log: " + " | ".join(ln for ln in h9.log().splitlines() if "unreadable" in ln))
            r.shot()
        self.row("B9", b9)
        port = h9.info().get("port") or 0
        h9.quit()
        self.after_quit(port)
        self.sweep()

    def notch(self) -> None:
        """The notch of the Mac app: its own rows (smoke_notch.py). Not on Windows, and not in a --notch-sim run."""
        if WIN or self.notch_sim:
            return
        import smoke_notch
        smoke_notch.rows(self, sys.modules[__name__])

    def main(self) -> int:
        self.row("install", self.install)
        self.sweep()
        self.mark("install + first start")
        if self.status.get("install") != "PASS":
            print("the installed app did not come up: the other rows are not run (they would only time out)", flush=True)
        else:
            for part in (self.p1, self.p3, self.p4, self.breaks, self.notch, self.update, self.uninstall, self.unsigned):
                try:
                    part()
                except Exception as e:  # noqa: BLE001  (one scenario that broke must not hide the others)
                    print(f"scenario {part.__name__} stopped: {e!r}", flush=True)
                self.sweep()
                self.mark(part.__name__)
        logs = self.out / "app-logs"
        logs.mkdir(exist_ok=True)
        for f in (self.work / ODD).glob("*/*.log"):
            shutil.copy(f, logs / f"{f.parent.name}-{f.name}")
        self.numbers["rows"] = self.status
        (self.out / "numbers.json").write_text(json.dumps(self.numbers, indent=1), encoding="utf-8")
        print(json.dumps(self.numbers, indent=1), flush=True)
        failed = sorted(k for k, v in self.status.items() if v != "PASS")
        print(f"{len(self.status) - len(failed)} of {len(self.status)} rows passed"
              + (f"; failed: {', '.join(failed)}" if failed else ""), flush=True)
        return 1 if failed else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--installer", required=True, help="the file a person downloads (.dmg, or the Windows setup .exe)")
    ap.add_argument("--next-installer", help="the same app built as the next version (for the update row)")
    ap.add_argument("--next-version", help="the version number of --next-installer")
    ap.add_argument("--target", required=True, help="mac-arm64 | mac-x64 | win-x64 (the proof matrix column)")
    ap.add_argument("--out", required=True, help="folder for the proof files (a subfolder per target)")
    ap.add_argument("--work", help="scratch folder (default: next to --out)")
    ap.add_argument("--notch-sim", help="macOS: run the old rows with the notch on, laid out for a notch of this size (e.g. 185x32)")
    ap.add_argument("--wrapper", default="pywebview")
    ap.add_argument("--bundle-id", default="com.useymir.desktop")
    sys.exit(Smoke(ap.parse_args()).main())
