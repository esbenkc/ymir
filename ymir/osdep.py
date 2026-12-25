"""The few things POSIX and Windows do differently: file locks, "is this pid alive", free RAM and child processes.

Everything else in Ymir is plain Python. Text files are always read and written as UTF-8 (pass encoding="utf-8";
the Windows default is the locale's code page).
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import IO, Any, Dict, Optional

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
            except OSError:
                if not wait:
                    raise

    def unlock(f: IO[Any]) -> None:
        os.lseek(f.fileno(), 0, os.SEEK_SET)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)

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

    def free_mb() -> Optional[float]:
        """Free RAM in MB, or None when this system has no cheap way to tell (the caller then does not hold back)."""
        import re
        out = subprocess.run(["/usr/bin/vm_stat"], capture_output=True, text=True, timeout=5).stdout
        page = int(re.search(r"page size of (\d+)", out).group(1))
        pages = sum(int(re.search(rf"{k}:\s+(\d+)", out).group(1))
                    for k in ("Pages free", "Pages inactive", "Pages speculative"))
        return pages * page / 1e6

    QUIET: Dict[str, Any] = {}
    DETACHED: Dict[str, Any] = {"start_new_session": True}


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
