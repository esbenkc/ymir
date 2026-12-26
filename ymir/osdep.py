"""The few things POSIX and Windows do differently: file locks, "is this pid alive", free RAM and child processes.

Everything else in Ymir is plain Python. Text files are always read and written as UTF-8 (pass encoding="utf-8";
the Windows default is the locale's code page).
"""
from __future__ import annotations

import errno
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import IO, Any, Dict, List, Optional

WINDOWS = os.name == "nt"

if WINDOWS:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)

    class _MemoryStatus(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    def _flock(f: IO[Any], wait: bool) -> None:
        # msvcrt locks from the file position. LK_LOCK gives up after 10 tries of 1 s, so a waiting caller loops.
        while True:
            os.lseek(f.fileno(), 0, os.SEEK_SET)
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
                return
            except OSError as e:
                if not wait or e.errno not in (errno.EACCES, errno.EDEADLK):   # only "someone holds it" is a retry
                    raise

    def unlock(f: IO[Any]) -> None:
        os.lseek(f.fileno(), 0, os.SEEK_SET)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)

    _job: List[Any] = []

    def die_with_children() -> bool:
        """Put this process in a job that Windows ends when the process ends, however it ends. Every child (an agent
        turn, the demo office) is in the job too, so quitting the app leaves nothing running."""
        if _job:
            return True
        k = _k32

        class _Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class _Extended(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", _Basic), ("IoInfo", ctypes.c_ulonglong * 6),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        k.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        k.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        k.GetCurrentProcess.restype = wintypes.HANDLE
        job = k.CreateJobObjectW(None, None)
        info = _Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000              # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not job or not k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)) \
                or not k.AssignProcessToJobObject(job, k.GetCurrentProcess()):
            return False
        _job.append(job)                                            # keep the handle open for the process lifetime
        return True

    def pid_alive(pid: int) -> bool:
        # Never os.kill(pid, 0) here: on Windows that ends the process.
        h = _k32.OpenProcess(0x1000, False, pid)                  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.get_last_error() == 5                   # access denied: it exists, it is not ours
        code = wintypes.DWORD()
        ok = _k32.GetExitCodeProcess(h, ctypes.byref(code))
        _k32.CloseHandle(h)
        return bool(ok) and code.value == 259                     # STILL_ACTIVE

    def free_mb() -> Optional[float]:
        st = _MemoryStatus()
        st.dwLength = ctypes.sizeof(st)
        return st.ullAvailPhys / 1e6 if _k32.GlobalMemoryStatusEx(ctypes.byref(st)) else None

    # A child of a windowed app must not open a console window of its own.
    QUIET: Dict[str, Any] = {"creationflags": subprocess.CREATE_NO_WINDOW}
    DETACHED: Dict[str, Any] = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
else:
    import fcntl

    def _flock(f: IO[Any], wait: bool) -> None:
        fcntl.flock(f, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)

    def unlock(f: IO[Any]) -> None:
        fcntl.flock(f, fcntl.LOCK_UN)

    def pid_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def die_with_children() -> bool:
        """Windows only (a job object). On POSIX the app ends its children itself when it quits."""
        return False

    def free_mb() -> Optional[float]:
        """Free RAM in MB, or None when this system has no cheap way to tell (the caller then does not hold back)."""
        if sys.platform != "darwin":
            return None
        import re
        out = subprocess.run(["/usr/bin/vm_stat"], capture_output=True, text=True, timeout=5).stdout
        page = int(re.search(r"page size of (\d+)", out).group(1))
        pages = sum(int(re.search(rf"{k}:\s+(\d+)", out).group(1))
                    for k in ("Pages free", "Pages inactive", "Pages speculative"))
        return pages * page / 1e6

    QUIET: Dict[str, Any] = {}
    DETACHED: Dict[str, Any] = {"start_new_session": True}


def cli_dir() -> Optional[Path]:
    """The folder that holds the `ymir` program of this installation: next to Python (venv, pipx, uv tool, the
    desktop app) or in Scripts on a Windows install outside a venv. None in a source checkout without it."""
    here = Path(sys.executable).parent
    for d, name in ((here, "ymir"), (here, "ymir.exe"), (here / "Scripts", "ymir.exe")):
        if (d / name).is_file():
            return d
    return None


def cli_cmd() -> List[str]:
    """The Ymir command line of this installation as a command for a child process. In the desktop app (a frozen
    bundle) sys.executable is the window program, so it is the `ymir` program next to it."""
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).with_name("ymir.exe" if WINDOWS else "ymir"))]
    return [sys.executable, "-u", "-m", "ymir"]


def shell_tools(rules: List[str]) -> List[str]:
    """Claude Code's shell tool on Windows is PowerShell (always when Git Bash is missing, and the model may pick it
    when both exist), with rules of the same shape as Bash rules. So there every Bash(...) rule gets a PowerShell
    twin; without it each `ymir post` of an agent would be refused."""
    if not WINDOWS:
        return rules
    return rules + ["PowerShell" + r[4:] for r in rules if r.startswith("Bash(") or r == "Bash"]


def replace(src: Path, dst: Path) -> None:
    """os.replace for a state file that other threads read. Windows refuses to replace a file while a reader has
    it open, so try again for up to a second there."""
    for _ in range(50 if WINDOWS else 0):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            time.sleep(0.02)
    os.replace(src, dst)


# Where a system keeps its list of certificate authorities as one file: macOS, Debian and Ubuntu, Fedora and RHEL.
CA_FILES = ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt")
_tls: List[Any] = []


def tls_context() -> Any:
    """The TLS settings for an HTTPS call: Python's own, certificate and host name checks on.

    The packaged app carries no list of certificate authorities. Its Python then looks where the BUILD machine kept
    that list, finds nothing on your computer, and every HTTPS call fails. So the system's own file is loaded in
    addition to Python's list (macOS: /etc/ssl/cert.pem): authorities the system trusts anyway. Not when
    SSL_CERT_FILE or SSL_CERT_DIR is set: then the list is yours. On Windows Python reads the system's store itself."""
    if not _tls:
        import ssl
        ctx = ssl.create_default_context()
        if not WINDOWS and not os.environ.get("SSL_CERT_FILE") and not os.environ.get("SSL_CERT_DIR"):
            for f in CA_FILES:
                if os.path.isfile(f):
                    try:
                        ctx.load_verify_locations(cafile=f)
                    except (OSError, ssl.SSLError):
                        continue
                    break
        _tls.append(ctx)
    return _tls[0]


def lock_file(path: Path, wait: bool = False) -> Optional[IO[Any]]:
    """An exclusive lock on path, held by the returned open file until unlock() or close(). None when another
    holder has it and wait is False; with wait=True this blocks until the lock is free. A second lock_file() in the
    same process is refused like one from another process."""
    f = open(path, "a")       # append: never truncate a file that another process has locked
    try:
        _flock(f, wait)
    except OSError:
        f.close()
        return None
    return f
