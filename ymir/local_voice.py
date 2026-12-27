"""Desktop-only model store. Only request('download') opens a network connection."""
import ctypes
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path

from . import osdep, store

FULL = ("ggml-large-v3-turbo.bin", 1624555275, "1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69")
SMALL = ("ggml-large-v3-turbo-q5_0.bin", 574041195, "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2")
GIB = 1 << 30


def hardware():
    arch = platform.machine().lower()
    if sys.platform == "darwin":
        return arch, int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.memsize"]))
    if sys.platform == "win32":
        ram = ctypes.c_ulonglong()
        if ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(ram)):
            return arch, ram.value * 1024
    return "", 0


def select(arch, ram):
    if arch not in ("arm64", "amd64", "x86_64") or ram < 8 * GIB:
        return None
    return FULL if arch == "arm64" and sys.platform == "darwin" and ram >= 16 * GIB else SMALL


def cli():
    root = getattr(sys, "_MEIPASS", None)
    if root:
        return Path(root) / "speech" / ("whisper-cli.exe" if os.name == "nt" else "whisper-cli")
    return Path(shutil.which("whisper-cli") or "missing-whisper-cli")


class HTTPS(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise ValueError("HTTPS required")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(name):
    opener = urllib.request.build_opener(HTTPS(), urllib.request.HTTPSHandler(context=osdep.tls_context()))
    return opener.open("https://huggingface.co/ggerganov/whisper.cpp/resolve/main/" + name, timeout=45)


class Model:
    def __init__(self):
        self.lock = threading.RLock()
        self.phase, self.done, self.valid = "idle", 0, None
        self.arch, self.ram = hardware()
        self.spec = select(self.arch, self.ram)
        self.cancel = threading.Event()
        self.path = store.home() / "speech" / (self.spec or SMALL)[0]

    def stamp(self):
        if self.path.is_symlink() or not self.path.is_file():
            return None
        s = self.path.stat()
        return s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns

    def status(self, action=None):
        with self.lock:
            size = (self.spec or SMALL)[1]
            info = dict(arch=self.arch, ram=self.ram, free=shutil.disk_usage(store.home()).free,
                        reserve=GIB, required=size + GIB, chip_ok=self.arch in ("arm64", "amd64", "x86_64"))
            if not self.spec:
                return dict(phase="unsupported", **info)
            if not cli().is_file():
                return dict(phase="missing", **info)
            if action == "cancel" and self.phase == "downloading":
                self.cancel.set()
            if self.phase not in ("checking", "downloading"):
                stamp = self.stamp()
                if action == "delete":
                    self.path.unlink(missing_ok=True)
                    self.phase, self.valid, stamp = "idle", None, None
                if stamp and stamp == self.valid:
                    self.phase = "ready"
                elif stamp and self.phase != "error":
                    self.start(False)
                elif info["free"] < info["required"]:
                    self.phase = "space"
                elif action == "download":
                    self.start(True)
                elif self.phase != "error":
                    self.phase = "idle"
            return dict(phase=self.phase, size=size, done=self.done, cancelling=self.cancel.is_set(), **info)

    def start(self, download):
        self.cancel.clear()
        self.phase, self.done = ("downloading" if download else "checking"), 0
        threading.Thread(target=self.transfer, args=(download,), daemon=True).start()

    def transfer(self, download):
        name, size, expected = self.spec
        try:
            self.path.parent.mkdir(mode=0o700, exist_ok=True)
            before = self.stamp()
            with tempfile.TemporaryDirectory(dir=self.path.parent) as tmp:
                part = Path(tmp) / "model"
                digest = hashlib.sha256()
                with (fetch(name) if download else self.path.open("rb")) as src, \
                        (part.open("wb") if download else open(os.devnull, "wb")) as dst:
                    while block := src.read(1024 * 1024):
                        if self.cancel.is_set():
                            raise InterruptedError
                        self.done += len(block)
                        if self.done > size:
                            raise ValueError
                        digest.update(block)
                        dst.write(block)
                if self.done != size or digest.hexdigest() != expected:
                    raise ValueError
                with self.lock:
                    if self.cancel.is_set():
                        raise InterruptedError
                    if download:
                        part.replace(self.path)
                    elif not before or before != self.stamp():
                        raise ValueError
                    self.valid, self.phase = self.stamp(), "ready"
        except Exception:
            with self.lock:
                self.phase = "idle" if self.cancel.is_set() else "error"
                self.cancel.clear()


_instance = None
_init = threading.Lock()


def model():
    global _instance
    with _init:
        if _instance is None:
            _instance = Model()
        return _instance
