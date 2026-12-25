"""Drive a built Ymir desktop app on this machine and write down what happened: one entry per check in
results.json, with screenshots and the app's own log next to it. The desktop workflows run it on the GitHub
runners (macOS and Windows); it needs only the standard library.

    python packaging/desktop/smoke.py --app build/dist/Ymir.app --cli build/dist/Ymir.app/Contents/MacOS/ymir \
        --out smoke-out --label mac-arm64

The app starts the way a person starts it (LaunchServices `open` on macOS, the .exe with a bare system PATH on
Windows), with YMIR_HOME in a folder whose name has a space and letters outside ASCII. No model and no network:
YMIR_CLAUDE_BIN is stub_claude.py, which runs `ymir post` by its bare name like a real agent turn does.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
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


class Run:
    def __init__(self, a: argparse.Namespace) -> None:
        self.app = Path(a.app).resolve()
        self.cli = Path(a.cli).resolve()
        self.bundle_id = a.bundle_id
        self.installer = Path(a.installer).resolve() if a.installer else None
        self.out = Path(a.out).resolve()
        self.out.mkdir(parents=True, exist_ok=True)
        self.work = self.out / "work"
        self.results: Dict[str, Any] = {"label": a.label, "app": str(self.app), "platform": platform.platform(),
                                        "machine": platform.machine(), "cells": {}}
        self.stub = self.make_stub()

    # ------------------------------------------------------------ plumbing

    def make_stub(self) -> Path:
        self.work.mkdir(parents=True, exist_ok=True)
        src = HERE / "stub_claude.py"
        if WIN:
            stub = self.work / "claude.cmd"
            stub.write_text(f'@"{sys.executable}" "{src}" %*\r\n')
        else:
            stub = self.work / "claude"
            stub.write_text(f"#!{sys.executable}\n" + src.read_text(encoding="utf-8"), encoding="utf-8")
            stub.chmod(0o755)
        return stub

    def env(self, home: Path, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        e = {"YMIR_HOME": str(home), "YMIR_DRIVER": "claude", "YMIR_CLAUDE_BIN": str(self.stub),
             "YMIR_NO_WARM": "1"}
        e.update(extra or {})
        return e

    def launch(self, home: Path, extra: Optional[Dict[str, str]] = None) -> float:
        home.mkdir(parents=True, exist_ok=True)
        e = self.env(home, extra)
        t = time.time()
        if WIN:
            root = os.environ.get("SystemRoot", r"C:\Windows")
            full = dict(os.environ, **e)
            full["PATH"] = f"{root}\\System32;{root};{root}\\System32\\WindowsPowerShell\\v1.0"   # no Python, no Git
            subprocess.Popen([str(self.app)], env=full, cwd=str(self.work), stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            cmd = ["open", "-n", str(self.app)]
            for k, v in e.items():
                cmd += ["--env", f"{k}={v}"]
            subprocess.run(cmd, check=True, timeout=60)
        return t

    def log_text(self, home: Path) -> str:
        try:
            return (home / "desktop.log").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def wait(self, what: Callable[[], Any], timeout: float, step: float = 0.2) -> Any:
        end = time.time() + timeout
        while time.time() < end:
            v = what()
            if v:
                return v
            time.sleep(step)
        return what()

    def loaded(self, home: Path, nth: int = 1, timeout: float = 90) -> Optional[re.Match]:
        def find() -> Optional[re.Match]:
            ms = list(re.finditer(r"window loaded (\d+(?:\.\d+)?)", self.log_text(home)))
            return ms[nth - 1] if len(ms) >= nth else None
        return self.wait(find, timeout)

    def info(self, home: Path) -> Dict[str, Any]:
        try:
            return json.loads((home / "desktop.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def api(self, home: Path, path: str) -> Any:
        port = self.info(home).get("port")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10) as r:
            return json.loads(r.read())

    def ymir(self, home: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([str(self.cli), *args], env=dict(os.environ, YMIR_HOME=str(home)), cwd=str(self.work),
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)

    def procs(self) -> List[str]:
        """Processes of this app and of the stub (pid, command), without this script."""
        if WIN:
            ps = ("Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId)`t$($_.ExecutablePath)"
                  "`t$($_.CommandLine)\" }")
            out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=60).stdout
        else:
            out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=30).stdout
        roots = [str(self.app.parent if WIN else self.app).lower(), str(self.cli.parent).lower(), "stub_claude",
                 str(self.stub).lower()]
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
            return f"no screenshot: {e!r}"
        return path.name if path.exists() else "no screenshot: no file"

    def port_free(self, port: int) -> bool:
        with socket.socket() as s:
            return s.connect_ex(("127.0.0.1", port)) != 0

    def quit(self, home: Path) -> str:
        """The way a person quits (close the window on Windows, Quit on macOS); else the app's own quit call."""
        info = self.info(home)
        how = "none"
        try:
            if WIN:
                r = subprocess.run(["taskkill", "/PID", str(info["pid"])], capture_output=True, text=True, timeout=30)
                how = "taskkill without /F (window close)" if r.returncode == 0 else how
            else:
                r = subprocess.run(["osascript", "-e", f'tell application id "{self.bundle_id}" to quit'],
                                   capture_output=True, text=True, timeout=15)
                how = "osascript quit" if r.returncode == 0 else how
        except (OSError, KeyError, subprocess.SubprocessError):
            pass
        if how == "none" or not self.wait(lambda: not self.info(home), 4):
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{info['port']}/desktop/quit", data=b"",
                                             method="POST", headers={"X-Ymir-Desktop": info.get("key", "")})
                urllib.request.urlopen(req, timeout=5).read()
                how += " + /desktop/quit"
            except (OSError, KeyError):
                how += " + /desktop/quit failed"
        return how

    def gone(self, port: int) -> Dict[str, Any]:
        """Five seconds after quit: no process of the app or the stub, and the port is free."""
        time.sleep(5)
        left = self.procs()
        return {"ok": not left and self.port_free(port), "left": left, "port_free": self.port_free(port)}

    def cell(self, name: str, fn: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
        t = time.time()
        try:
            r = fn()
        except Exception as e:  # noqa: BLE001  (a failed check is a result, the next checks still run)
            r = {"ok": False, "error": repr(e)}
        r["seconds"] = round(time.time() - t, 2)
        self.results["cells"][name] = r
        print(f"{'PASS' if r.get('ok') else 'FAIL'} {name}: {json.dumps(r, ensure_ascii=True)[:600]}", flush=True)
        (self.out / "results.json").write_text(json.dumps(self.results, indent=1), encoding="utf-8")
        return r

    # ------------------------------------------------------------ the checks

    def main(self) -> int:
        home = self.work / ODD / "home"
        state: Dict[str, Any] = {}

        def size() -> Dict[str, Any]:
            root = self.app if self.app.is_dir() else self.app.parent
            n = sum(f.stat().st_size for f in root.rglob("*") if f.is_file() and not f.is_symlink())
            d = self.installer.stat().st_size if self.installer else None
            return {"ok": n > 0, "installed_bytes": n, "installed_mb": round(n / 1e6, 1), "download_bytes": d,
                    "download_mb": round(d / 1e6, 1) if d else None,
                    "download_file": self.installer.name if self.installer else None}

        def first_start() -> Dict[str, Any]:
            t = self.launch(home)
            m = self.loaded(home)
            wall = round(time.time() - t, 2)
            line = next((ln for ln in self.log_text(home).splitlines() if "serving http" in ln), "")
            state["port"] = self.info(home).get("port")
            return {"ok": bool(m), "wall_s_to_loaded": wall, "app_s_to_loaded": float(m.group(1)) if m else None,
                    "log": line, "port": state["port"], "home": str(home)}

        def paints() -> Dict[str, Any]:
            time.sleep(2)
            st = self.api(home, "/api/state")
            return {"ok": bool(st.get("ceo")), "state_keys": sorted(st)[:8], "screenshot": self.shot("first-start")}

        def bundled_python() -> Dict[str, Any]:
            m = re.search(r"frozen (\w+), python (.+?)\)", self.log_text(home))
            py = m.group(2) if m else ""
            inside = str(self.app.parent if WIN else self.app).lower() in py.lower()
            return {"ok": bool(m) and m.group(1) == "True" and inside, "python": py}

        def memory() -> Dict[str, Any]:
            pid = self.info(home)["pid"]
            if WIN:
                ps = f"(Get-Process -Id {pid}).WorkingSet64"
                out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                                     timeout=60).stdout
                mb = int(out.strip()) / 1e6
            else:
                mb = int(subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True,
                                        timeout=30).stdout.strip()) / 1e3
            return {"ok": mb > 0, "rss_mb": round(mb, 1), "note": "the app process only; the web view has its own"}

        def first_message() -> Dict[str, Any]:
            r = self.ymir(home, "post", "--as", "you", "smoke: the first message")
            mid = int(re.search(r"#(\d+)", r.stdout).group(1))

            def reply() -> Optional[str]:
                for m in self.api(home, f"/api/children?parent={mid}")["messages"]:
                    if "stub turn: ymir =" in (m.get("text") or ""):
                        return m["text"]
                return None
            text = self.wait(reply, 60, 0.5) or ""
            from_app = str(self.cli.parent).lower() in text.lower()
            return {"ok": r.returncode == 0 and "post exit 0" in text and from_app, "cli_exit": r.returncode,
                    "agent_reply": text, "screenshot": self.shot("first-message")}

        def second_start() -> Dict[str, Any]:
            before = self.info(home).get("pid")
            self.launch(home)
            said = self.wait(lambda: "second start" in self.log_text(home), 20)
            time.sleep(2)
            windows = [p for p in self.procs() if "ymir-desktop" in p.lower() or "ymir.app" in p.lower()]
            return {"ok": bool(said) and self.info(home).get("pid") == before and len(windows) == 1,
                    "app_processes": windows, "log": [ln for ln in self.log_text(home).splitlines()
                                                      if "second start" in ln][-1:]}

        def quit_idle() -> Dict[str, Any]:
            how = self.quit(home)
            r = self.gone(state["port"])
            r["how"] = how
            return r

        def reopen() -> Dict[str, Any]:
            self.launch(home)
            m = self.loaded(home, nth=2)
            texts = [x.get("text") for x in self.api(home, "/api/children?parent=general")["messages"]] if m else []
            port = self.info(home).get("port")
            return {"ok": bool(m) and "smoke: the first message" in texts and port == state["port"],
                    "port": port, "messages_after_reopen": len(texts), "screenshot": self.shot("reopen")}

        def quit_mid_turn() -> Dict[str, Any]:
            (home / "stub-sleep").write_text("120")
            (home / "stub-turn.pid").unlink(missing_ok=True)
            self.ymir(home, "post", "--as", "you", "smoke: a turn that hangs")
            started = self.wait(lambda: (home / "stub-turn.pid").exists(), 60)
            running = self.procs()
            how = self.quit(home)
            r = self.gone(state["port"])
            r.update(how=how, turn_started=bool(started), running_before_quit=len(running))
            r["ok"] = r["ok"] and bool(started)
            (home / "stub-sleep").unlink(missing_ok=True)
            return r

        def busy_port() -> Dict[str, Any]:
            other = self.work / ODD / "home2"
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                s.listen(1)
                taken = s.getsockname()[1]
                self.launch(other, {"YMIR_PORT": str(taken)})
                m = self.loaded(other)
                port = self.info(other).get("port")
                ok = bool(m) and port not in (None, taken) and bool(self.api(other, "/api/state").get("ceo"))
                shot = self.shot("busy-port")
            how = self.quit(other)
            r = self.gone(port or 0)
            return {"ok": ok and r["ok"], "taken": taken, "chosen": port, "screenshot": shot, "how": how,
                    "left": r["left"]}

        for name, fn in (("size", size), ("first_start", first_start), ("paints", paints),
                         ("bundled_python", bundled_python), ("memory", memory), ("first_message", first_message),
                         ("second_start", second_start), ("quit_idle", quit_idle), ("reopen", reopen),
                         ("quit_mid_turn", quit_mid_turn), ("busy_port", busy_port)):
            self.cell(name, fn)
        for h in (home, self.work / ODD / "home2"):
            if (h / "desktop.log").exists():
                (self.out / f"desktop-{h.name}.log").write_text(self.log_text(h), encoding="utf-8")
        for line in self.procs():            # never leave an app running on the runner
            subprocess.run(["taskkill", "/F", "/PID", line.split()[0]] if WIN else ["kill", "-9", line.split()[0]],
                           capture_output=True)
        failed = [k for k, v in self.results["cells"].items() if not v.get("ok")]
        print(f"{len(self.results['cells']) - len(failed)} of {len(self.results['cells'])} checks passed"
              + (f"; failed: {', '.join(failed)}" if failed else ""), flush=True)
        return 1 if failed else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--app", required=True, help="Ymir.app on macOS, the window .exe on Windows")
    ap.add_argument("--cli", required=True, help="the `ymir` program inside the app")
    ap.add_argument("--out", required=True, help="folder for results.json, screenshots and logs")
    ap.add_argument("--installer", help="the file a person downloads (its size goes into the results)")
    ap.add_argument("--label", default="")
    ap.add_argument("--bundle-id", default="com.useymir.desktop")
    sys.exit(Run(ap.parse_args()).main())
