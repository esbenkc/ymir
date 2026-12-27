"""CI only. Build disposable signed fixtures, drive the desktop UI and record the Mac runner."""
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[2]


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true" or sys.platform != "darwin":
        raise SystemExit("Requires a disposable macOS GitHub runner")
    out = ROOT / "out" / "proof" / "mac-arm64" / "signed-update.mov"
    out.parent.mkdir(parents=True, exist_ok=True)
    trial = Path(tempfile.mkdtemp())
    for folder in ("ymir", "packaging"):
        shutil.copytree(ROOT / folder, trial / folder)
    os.chdir(trial)
    sys.path.insert(0, str(trial))
    from ymir import __version__, desktop, onboarding
    major, minor, patch = __version__.split(".")
    new = f"{major}.{minor}.{int(patch)+1}"
    key = Ed25519PrivateKey.generate()
    pub = base64.b64encode(key.public_key().public_bytes_raw()).decode()

    def substitute(name, old, replacement):
        path = trial / name
        text = path.read_text()
        if text.count(old) != 1:
            raise RuntimeError(name)
        path.write_text(text.replace(old, replacement))

    # No test keys or transport overrides in the shipped builds.
    key_line = next(line for line in Path("ymir/selfupdate.py").read_text().splitlines() if line.startswith("KEYS:"))
    substitute("ymir/selfupdate.py", key_line, f"KEYS = ({pub!r},)")
    substitute("ymir/selfupdate.py", "    opener = urllib", '''    return (Path(os.environ["YMIR_FIXTURE"]) / url.split("/")[-1]).read_bytes()
    opener = urllib''')
    substitute("ymir/update.py", "got = fetch(feed_url())", f"got = dict(latest='{new}', tag='v{new}')")
    # Webview test driver synthesizes a click. Stub the OS dialog only in this disposable copy.
    substitute("ymir/static/app.js", "!event.isTrusted || btn.disabled", "btn.disabled")
    substitute("ymir/selfupdate.py", "if not window.create_confirmation_dialog", "if False and not window.create_confirmation_dialog")
    subprocess.run([sys.executable, "packaging/desktop/build.py", "--target", "mac-arm64",
                    "--out", "out", "--also-next", new], check=True)
    package = trial / "out/next" / f"Ymir-{new}-mac-arm64.zip"
    raw = json.dumps(dict(platform="mac-arm64", version=new, filename=package.name,
                          size=package.stat().st_size, sha256=hashlib.sha256(package.read_bytes()).hexdigest())).encode()
    package.with_suffix(".json").write_bytes(raw)
    package.with_suffix(".sig").write_bytes(key.sign(raw))
    home = trial / "home"
    home.mkdir()
    os.environ.update(YMIR_HOME=str(home), YMIR_DRIVER="mock", YMIR_DESKTOP_TEST="1",
                      YMIR_PORT="0", YMIR_CLAUDE_BIN="/nonexistent", YMIR_FIXTURE=str(package.parent))
    (home / "onboarding.json").write_text(json.dumps(dict(v=onboarding.V, office=True,
        steps={step: {"state": "done"} for step in onboarding.STEPS}, started=1, finished=1)))
    (home / "sentinel").write_text("unchanged")
    app = trial / "Ymir.app"
    shutil.copytree("build/this/dist/Ymir.app", app, symlinks=True)
    proc = subprocess.Popen([app / "Contents/MacOS/ymir-desktop"])
    try:
        for _ in range(60):
            time.sleep(1)
            if (home / "update.json").exists():
                break
        else:
            raise RuntimeError("update check")
        time.sleep(22)
        recording = subprocess.Popen(["screencapture", "-x", "-v", "-V", "30", str(out)])
        time.sleep(3)
        (home / "desktop-eval.js").write_text("document.querySelector('#update-bar button').click()")
        proc.wait(timeout=60)
        if recording.wait(timeout=45) or not out.stat().st_size:
            raise RuntimeError("recording")
        if not any(p.read_text() == new for p in trial.glob(".ymir-update-*/ready")):
            raise RuntimeError("no healthy restart")
        if (home / "sentinel").read_text() != "unchanged":
            raise RuntimeError("data changed")
        print(__version__, "->", new, "ready")
    finally:
        desktop.tell("quit")


if __name__ == "__main__":
    main()
