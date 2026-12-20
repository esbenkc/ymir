"""File selection shared by the repo gates (privacy_gate.py, danish_scan.py).

Modes:
- default: every git-tracked file (working-tree content), optionally limited to the given paths;
- --staged: the staged content of added/copied/modified/renamed files (for the pre-commit hook);
- --all-files PATH...: every file under the paths, git or not (skips caches, venvs and .git).
"""
from __future__ import annotations

import argparse
import os
import re
import struct
import subprocess
import sys
import zlib
from typing import Iterator, List, Optional, Tuple

BINARY_EXT = {
    ".png", ".gif", ".jpg", ".jpeg", ".webp", ".ico", ".icns", ".bmp", ".tif", ".tiff",
    ".mp4", ".webm", ".mov", ".mp3", ".wav", ".ogg", ".m4a", ".flac",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".pdf", ".zip", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".tar",
    ".db", ".sqlite", ".sqlite3", ".pyc", ".pyo", ".so", ".dylib", ".dll", ".exe", ".whl",
}
SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", ".ruff_cache", ".mypy_cache",
             ".pytest_cache", "dist", "build", ".tox"}
# Images, video and PDFs can carry metadata (author, file paths, software). When MEDIA_STRINGS is on, the printable
# runs of 8+ ASCII characters in their metadata are returned as text lines, so the privacy gate scans metadata too.
# PNG, GIF, JPEG and MP4 are parsed and only their metadata parts are read (text chunks, comment and application
# blocks, APPn/COM segments, everything outside 'mdat'): random runs in compressed pixels look like addresses.
MEDIA_EXT = {".png", ".gif", ".jpg", ".jpeg", ".webp", ".ico", ".mp4", ".webm", ".mov", ".pdf", ".svgz"}
MEDIA_STRINGS = False
_RUNS = re.compile(rb"[\x20-\x7e]{8,}")


# Each parser returns the metadata parts plus any bytes after the file's end marker, or None when the structure does
# not end cleanly (then the whole file is scanned).
def _png_meta(raw: bytes) -> Optional[List[bytes]]:
    out, i = [], 8
    while i + 8 <= len(raw):
        n, kind = struct.unpack(">I4s", raw[i:i + 8])
        data = raw[i + 8:i + 8 + n]
        if kind in (b"tEXt", b"iTXt", b"eXIf"):
            out.append(data)
        elif kind == b"zTXt":
            key, _, rest = data.partition(b"\0")
            out += [key, zlib.decompress(rest[1:])]
        i += 12 + n
        if kind == b"IEND":
            return out + [raw[i:]]
    return None


def _gif_meta(raw: bytes) -> Optional[List[bytes]]:
    def blocks(i: int) -> Tuple[bytes, int]:
        buf = b""
        while i < len(raw) and raw[i]:
            buf += raw[i + 1:i + 1 + raw[i]]
            i += 1 + raw[i]
        return buf, i + 1
    out = []
    flags = raw[10]
    i = 13 + (3 * 2 ** ((flags & 7) + 1) if flags & 0x80 else 0)
    while i < len(raw):
        b = raw[i]
        if b == 0x21:                               # extension: comment (FE), application (FF), others skipped
            data, j = blocks(i + 2)
            if raw[i + 1] in (0xFE, 0xFF):
                out.append(data)
            i = j
        elif b == 0x2C:                             # image: descriptor, local colour table, LZW pixels (skipped)
            f = raw[i + 9]
            i += 10 + (3 * 2 ** ((f & 7) + 1) if f & 0x80 else 0) + 1
            _, i = blocks(i)
        elif b == 0x3B:                             # trailer
            return out + [raw[i + 1:]]
        else:
            return None
    return None


def _jpeg_meta(raw: bytes) -> Optional[List[bytes]]:
    out, i = [], 2
    while i + 4 <= len(raw) and raw[i] == 0xFF:
        marker, n = raw[i + 1], struct.unpack(">H", raw[i + 2:i + 4])[0]
        if marker == 0xDA:                          # start of scan: pixels follow, up to the last end-of-image
            end = raw.rfind(b"\xff\xd9")
            return out + [raw[end + 2:]] if end > i else None
        if 0xE0 <= marker <= 0xEF or marker == 0xFE:
            out.append(raw[i + 4:i + 2 + n])
        i += 2 + n
    return None


def _mp4_meta(raw: bytes) -> Optional[List[bytes]]:
    out, i = [], 0
    while i + 8 <= len(raw):
        n, kind = struct.unpack(">I4s", raw[i:i + 8])
        head = 8
        if n == 1:
            n, head = struct.unpack(">Q", raw[i + 8:i + 16])[0], 16
        elif n == 0:
            n = len(raw) - i
        if n < head:
            break
        if kind != b"mdat":                         # moov/udta/meta hold the metadata; mdat is the media
            out.append(raw[i + head:i + n])
        i += n
    return out if i == len(raw) else None


_MAGIC = {".png": lambda r: r[:8] == b"\x89PNG\r\n\x1a\n", ".gif": lambda r: r[:4] == b"GIF8",
          ".jpg": lambda r: r[:2] == b"\xff\xd8", ".jpeg": lambda r: r[:2] == b"\xff\xd8",
          ".mp4": lambda r: r[4:8] == b"ftyp", ".mov": lambda r: r[4:8] in (b"ftyp", b"moov", b"wide", b"mdat")}


def _media_text(raw: bytes, ext: str) -> str:
    """Printable runs of the file's metadata. Fail closed: a file whose bytes do not match its extension, or that
    does not parse, is scanned whole."""
    parse = {".png": _png_meta, ".gif": _gif_meta, ".jpg": _jpeg_meta, ".jpeg": _jpeg_meta, ".mp4": _mp4_meta,
             ".mov": _mp4_meta}.get(ext)
    parts = None
    if parse and _MAGIC[ext](raw):
        try:
            parts = parse(raw)
        except (IndexError, struct.error, zlib.error):
            parts = None
    return "\n".join(m.group(0).decode("ascii") for p in (parts if parts is not None else [raw])
                     for m in _RUNS.finditer(p))


def add_args(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("paths", nargs="*", help="limit the scan to these files or directories")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--staged", action="store_true", help="scan staged content (pre-commit hook)")
    mode.add_argument("--all-files", action="store_true",
                      help="scan every file under the paths (default .), tracked by git or not")


def _git(args: List[str], cwd: Optional[str] = None) -> bytes:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True).stdout


def _decode(raw: bytes, path: str) -> Optional[str]:
    """Text content, or None for binary files (media files give their printable runs when MEDIA_STRINGS is on)."""
    ext = os.path.splitext(path)[1].lower()
    if MEDIA_STRINGS and ext in MEDIA_EXT:
        return _media_text(raw, ext)
    if ext in BINARY_EXT or b"\0" in raw[:8192]:
        return None
    return raw.decode("utf-8", errors="replace")


def _read(path: str) -> Optional[str]:
    if os.path.islink(path):
        return None
    with open(path, "rb") as f:
        return _decode(f.read(), path)


def _walk(paths: List[str]) -> Iterator[str]:
    for p in paths:
        if os.path.isfile(p):
            yield p
            continue
        for d, dirs, files in os.walk(p):
            dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.endswith(".egg-info"))
            for name in sorted(files):
                yield os.path.join(d, name)


def iter_files(args: argparse.Namespace) -> Iterator[Tuple[str, Optional[str]]]:
    """Yield (display path, text or None for binary/symlink) for every selected file."""
    if args.all_files:
        for path in _walk(args.paths or ["."]):
            yield os.path.normpath(path), _read(path)
        return
    try:
        root = _git(["rev-parse", "--show-toplevel"]).decode().strip()
    except (OSError, subprocess.CalledProcessError):
        sys.exit("not inside a git work tree; use --all-files PATH")
    spec = [os.path.relpath(os.path.abspath(p), root) for p in args.paths]
    if args.staged:
        out = _git(["diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR", "--", *spec], cwd=root)
        for rel in filter(None, out.decode().split("\0")):
            yield rel, _decode(_git(["show", f":{rel}"], cwd=root), rel)
        return
    out = _git(["ls-files", "-z", "--", *spec], cwd=root)
    for rel in filter(None, out.decode().split("\0")):
        full = os.path.join(root, rel)
        if os.path.lexists(full):
            yield rel, _read(full)
