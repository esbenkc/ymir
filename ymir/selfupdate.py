"""Signed desktop updates. No URL, key or install path comes from the web view."""
from __future__ import annotations

import base64
import ctypes
import hashlib
import io
import json
import os
import platform
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

from . import osdep, update

KEYS: tuple[str, ...] = ()  # base64 raw Ed25519 public keys, current and next
LIMIT = 350 * 1024**2
window = None
busy = threading.Lock()


def target():
    return {("darwin", "arm64"): "mac-arm64", ("darwin", "x86_64"): "mac-x64",
            ("win32", "amd64"): "win-x64"}.get((sys.platform, platform.machine().lower()))


def wrong_location():
    return bool(sys.platform == "darwin" and getattr(sys, "frozen", False)
                and Path(sys.executable).resolve() != Path("/Applications/Ymir.app") / executable(True))


def available():
    return bool(KEYS and target() and window and getattr(sys, "frozen", False)
                and update.feed_url() == update.FEED and update.enabled())


def verify(raw, signature, version, system, current):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    for key in KEYS:
        try:
            Ed25519PublicKey.from_public_bytes(base64.b64decode(key, validate=True)).verify(signature, raw)
            break
        except InvalidSignature:
            continue
    else:
        raise ValueError("signature")
    data = json.loads(raw)
    if (not re.fullmatch(r'[0-9]{1,6}(?:\.[0-9]{1,6}){2}', version)
            or not update.newer(version, current) or data["version"] != version
            or data["platform"] != system or data["filename"] != f"Ymir-{version}-{system}.zip"
            or type(data["size"]) is not int or not 0 < data["size"] <= LIMIT
            or not re.fullmatch("[0-9a-f]{64}", data["sha256"])):
        raise ValueError("manifest")
    return data


class Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urlsplit(newurl)
        if u.scheme != "https" or u.netloc != "release-assets.githubusercontent.com":
            raise ValueError("redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, limit):
    opener = urllib.request.build_opener(Redirect(), urllib.request.HTTPSHandler(context=osdep.tls_context()))
    with opener.open(url, timeout=30) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("size")
    return data


def unpack(blob, manifest, root):
    # Immutable bytes, so replacement of a downloaded file cannot race extraction.
    if len(blob) != manifest["size"] or hashlib.sha256(blob).hexdigest() != manifest["sha256"]:
        raise ValueError("digest")
    mac = manifest["platform"].startswith("mac-")
    app = root / ("Ymir.app" if mac else "Ymir")
    links = []
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        entries = archive.infolist()
        if len(entries) > 30000 or sum(e.file_size for e in entries) > 4 * LIMIT:
            raise ValueError("expanded size")
        for entry in entries:
            parts = entry.filename.split("/")
            if (parts[0] != app.name or any(p in ("", ".", "..") or p.endswith((" ", "."))
                    or re.search(r'[\\:]', p) or Path(p).is_reserved() for p in parts)):
                raise ValueError("path")
            path = root.joinpath(*parts)
            mode = entry.external_attr >> 16
            path.parent.mkdir(parents=True, exist_ok=True)
            if mac and stat.S_ISLNK(mode) and entry.file_size < 4096:
                link = archive.read(entry).decode()
                if os.path.isabs(link):
                    raise ValueError("absolute link")
                links.append((path, link))
            elif stat.S_ISREG(mode) or not stat.S_IFMT(mode):
                with archive.open(entry) as src, path.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                path.chmod(0o755 if mode & 0o111 else 0o644)
            else:
                raise ValueError("file type")
    # PyInstaller frameworks need internal links. Never write files through one.
    for path, link in links:
        path.symlink_to(link)
    for path, _ in links:
        if not path.resolve(strict=True).is_relative_to(app):
            raise ValueError("external link")
    if mac:
        info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        if (info["CFBundleIdentifier"] != "com.useymir.desktop"
                or info["CFBundleShortVersionString"] != manifest["version"]
                or info["CFBundleExecutable"] != "ymir-desktop"):
            raise ValueError("bundle")
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", app], check=True)
    if not (app / executable(mac)).is_file():
        raise ValueError("executable")
    return app


def executable(mac):
    return Path("Contents/MacOS/ymir-desktop" if mac else "ymir-desktop.exe")


def prepare(version, root):
    system = target()
    if not re.fullmatch(r'[0-9]{1,6}(?:\.[0-9]{1,6}){2}', version):
        raise ValueError("version")
    prefix = f"{update.RELEASES}/download/v{version}/Ymir-{version}-{system}"
    manifest = verify(fetch(prefix + ".json", 4096), fetch(prefix + ".sig", 64),
                      version, system, update.current())
    return unpack(fetch(prefix + ".zip", manifest["size"]), manifest, root)


def install(version):
    if wrong_location() or not available() or not busy.acquire(False):
        return False
    try:
        state = update.view()
        if not state["newer"] or state["latest"] != version:
            return False
        strings = json.loads((Path(__file__).parent / "static/strings.json").read_text(encoding="utf-8"))
        if not window.create_confirmation_dialog("Ymir", strings["app.update.confirm"].replace("{version}", version)):
            return False
        mac = sys.platform == "darwin"
        binary = Path(sys.executable).resolve()
        live = binary.parents[2 if mac else 0]
        if live.name != ("Ymir.app" if mac else "Ymir") or binary != live / executable(mac):
            return False
        if not mac and live.parent != Path(os.environ["LOCALAPPDATA"]) / "Programs":
            return False
        root = Path(tempfile.mkdtemp(prefix=".ymir-update-", dir=live.parent))
        try:
            staged = prepare(version, root)
            if not mac:
                shutil.copy2(live / "Uninstall Ymir.exe", staged)
            expected = tree_digest(staged)
            helper = root / "helper" / live.name
            shutil.copytree(live, helper, symlinks=True)
            subprocess.Popen([str(helper / executable(mac)), "--apply-update", str(os.getpid()), version, expected],
                             cwd=root, env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"))
        except Exception:
            shutil.rmtree(root, ignore_errors=True)
            raise
        window.destroy()
        return True
    finally:
        busy.release()


def exchange(live, staged):
    if sys.platform == "darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.renamex_np(os.fsencode(live), os.fsencode(staged), 2):
            raise OSError(ctypes.get_errno(), "renamex_np")
    else:
        # Windows cannot exchange directories. Restore immediately on a failed second rename.
        spare = staged.parent / ("failed" if staged.name == "previous" else "previous")
        live.rename(spare)
        try:
            staged.rename(live)
        except OSError:
            spare.rename(live)
            raise
        return spare
    return staged


def tree_digest(app):
    """Bind the helper to the extracted tree across the parent process exit."""
    digest = hashlib.sha256()

    def visit(path):
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode) and path != app:
            value = os.readlink(path)
        elif stat.S_ISREG(mode) and path != app:
            content = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    content.update(block)
            value = content.hexdigest()
        elif stat.S_ISDIR(mode) and not getattr(path.lstat(), "st_reparse_tag", 0):
            value = None
            for child in sorted(path.iterdir()):
                visit(child)
        else:
            raise OSError("unexpected update entry")
        digest.update(json.dumps([path.relative_to(app).as_posix(), mode, value]).encode())

    visit(app)
    return digest.hexdigest()


def reboot(live, staged, version, expected):
    mac = sys.platform == "darwin"
    marker = staged.parent / "ready"
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
    binary = str(live / executable(mac))
    backup = exchange(live, staged)
    try:
        if tree_digest(live) != expected:
            raise OSError("update changed before launch")
        child = subprocess.Popen([binary], cwd=live.parent, env=dict(env, YMIR_UPDATE_READY=str(marker)))
        for _ in range(240):
            if child.poll() is not None:
                break
            if marker.exists() and marker.read_text() == version:
                shutil.rmtree(backup, ignore_errors=True)
                return True
            time.sleep(.25)
        if child.poll() is None:
            child.kill()
            child.wait()
    except OSError:
        pass
    exchange(live, backup)
    subprocess.Popen([binary], cwd=live.parent, env=env)
    return False


def helper(pid, version, expected):
    mac = sys.platform == "darwin"
    me = Path(sys.executable).resolve().parents[2 if mac else 0]
    root = me.parent.parent
    if me.parent.name != "helper" or not root.name.startswith(".ymir-update-") or pid <= 1:
        return 1
    if mac:
        for _ in range(300):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(.1)
        else:
            return 1
    else:
        kernel = ctypes.WinDLL("kernel32")
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x100000, False, pid)
        if handle and kernel.WaitForSingleObject(ctypes.c_void_p(handle), 30000) != 0:
            return 1
    return int(not reboot(root.parent / me.name, root / me.name, version, expected))
