#!/usr/bin/env python3
"""Privacy gate: fail when a file (or a file name) holds something that looks private.

Generic shapes only: home paths, tailnet host names, email addresses, API keys and private keys, bot tokens and
IPv4 addresses. Images, video and PDFs are scanned too (their printable metadata strings). Hits print as
path:line:col: rule; the matched text is never printed, so a CI log does not leak what it found. Exit status 1 on
any hit.

    python3 scripts/privacy_gate.py                 # every git-tracked file
    python3 scripts/privacy_gate.py --staged        # staged content (pre-commit hook)
    python3 scripts/privacy_gate.py --all-files DIR # every file under DIR, git or not
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import repofiles  # noqa: E402

EXAMPLE_USERS = {"you", "me", "user", "username", "yourname", "name", "example", "runner", "shared"}
TAILNET_PLACEHOLDERS = {"example", "tailnet", "your-tailnet", "machine", "your-machine", "host", "your-host",
                        "hostname", "my-machine"}
EMAIL_ALLOWED = {"noreply@github.com", "git@github.com"}
EMAIL_DOMAINS = {"example.com", "example.org", "example.net", "users.noreply.github.com"}
# name@2x.png and friends look like addresses; a file extension is never a real top-level domain here.
FILE_TLDS = {"png", "jpg", "jpeg", "gif", "svg", "webp", "ico", "mp4", "webm", "js", "mjs", "css", "py", "json",
             "md", "html", "txt", "toml", "yml", "yaml"}
# Loopback and the RFC 5737 documentation ranges are fine in docs and tests.
DOC_NETS = ("127.", "192.0.2.", "198.51.100.", "203.0.113.")

HOME_MAC = re.compile(r"/Users/([A-Za-z][\w.-]*)")
HOME_LINUX = re.compile(r"/home/([a-z]+)/")
TAILNET = re.compile(r"\b((?:[a-z0-9-]+\.)+)ts\.net\b", re.I)
EMAIL = re.compile(r"(?<![\w.%+-])([\w.%+-]+)@((?:[A-Za-z0-9-]+\.)+([A-Za-z]{2,}))\b")
IPV4 = re.compile(r"(?<![\w.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\w]|\.\d)")
SHAPES = [
    # Tailscale tailnet names are "tail" plus hex digits; requiring a digit keeps words like "tailed" out.
    ("tailnet-name", re.compile(r"\btail(?=[0-9a-f]*[0-9])[0-9a-f]{4,}\b", re.I)),
    ("api-key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}")),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")),
    ("slack-token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("aws-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("google-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("private-key", re.compile(r"-{5}BEGIN[A-Z ]*-{5}")),
    ("bot-token", re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")),
]


def check_line(line: str) -> List[Tuple[int, str]]:
    """(1-based column, rule name) for every hit in one line."""
    hits = []
    for m in HOME_MAC.finditer(line):
        if m.group(1).lower() not in EXAMPLE_USERS:
            hits.append((m.start() + 1, "home-path"))
    for m in HOME_LINUX.finditer(line):
        if m.group(1) not in EXAMPLE_USERS:
            hits.append((m.start() + 1, "home-path"))
    for m in TAILNET.finditer(line):
        labels = [x for x in m.group(1).lower().split(".") if x]
        if not all(x in TAILNET_PLACEHOLDERS or "example" in x for x in labels):
            hits.append((m.start() + 1, "tailnet-host"))
    for m in EMAIL.finditer(line):
        addr, domain, tld = m.group(0).lower(), m.group(2).lower(), m.group(3).lower()
        if addr in EMAIL_ALLOWED or tld in FILE_TLDS:
            continue
        if domain in EMAIL_DOMAINS or any(domain.endswith("." + d) for d in EMAIL_DOMAINS):
            continue
        hits.append((m.start() + 1, "email"))
    for m in IPV4.finditer(line):
        ip = m.group(0)
        if max(int(x) for x in m.groups()) > 255 or ip == "0.0.0.0" or ip.startswith(DOC_NETS):
            continue
        hits.append((m.start() + 1, "ipv4-address"))
    for name, rx in SHAPES:
        hits.extend((m.start() + 1, name) for m in rx.finditer(line))
    return sorted(hits)


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    repofiles.add_args(ap)
    args = ap.parse_args(argv)
    repofiles.MEDIA_STRINGS = True
    files = bad_files = hits = 0
    for path, text in repofiles.iter_files(args):
        files += 1
        found = [(0, col, f"{rule} (file name)") for col, rule in check_line(path)]
        if text is not None:
            for lineno, line in enumerate(text.splitlines(), 1):
                found.extend((lineno, col, rule) for col, rule in check_line(line))
        for lineno, col, rule in found:
            print(f"{path}:{lineno}:{col}: {rule}")
        if found:
            bad_files += 1
            hits += len(found)
    if hits:
        print(f"privacy gate: {hits} hit(s) in {bad_files} of {files} file(s)", file=sys.stderr)
        return 1
    print(f"privacy gate: OK ({files} files)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
