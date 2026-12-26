"""A stand-in for Claude Code in the desktop smoke test (YMIR_CLAUDE_BIN points at it; no model, no network).

It does what a real agent turn does with its shell tool: it runs `ymir post` by its bare name, so the turn only
works when the app put its own command line on the turn's PATH. The answer names what it found.
It also answers the first-run probe (`--version`, `auth status --json`) and `auth login`.
Files in YMIR_HOME steer it: stub-sleep (seconds: the turn hangs, for the quit-during-a-turn test) and
stub-signed-out (present: `auth status` says signed out until `auth login` removes it).
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

argv = sys.argv[1:]
signed_out = Path(os.environ["YMIR_HOME"]) / "stub-signed-out"
if argv == ["--version"]:
    print("0.0.0-stub (Claude Code)")
    sys.exit(0)
if argv == ["auth", "status", "--json"]:
    out = signed_out.exists()
    print(json.dumps({"loggedIn": not out, "authMethod": "none" if out else "stub"}))
    sys.exit(1 if out else 0)
if argv == ["auth", "login"]:   # like the real one, it prints a link; the app must not keep what it prints
    print("Opening browser to sign in. If the browser didn't open, visit: https://example.com/oauth/authorize?state=stub")
    signed_out.unlink(missing_ok=True)
    sys.exit(0)
if "--output-format" in argv and argv[argv.index("--output-format") + 1] == "text":
    sys.stdin.read()
    sys.stdout.write("Stub thread")
    sys.exit(0)
sys.stdin.readline()
home = Path(os.environ["YMIR_HOME"])
(home / "stub-turn.pid").write_text(str(os.getpid()))
nap = home / "stub-sleep"
if nap.exists():
    time.sleep(float(nap.read_text()))
found = shutil.which("ymir")
r = subprocess.run('ymir post --as odin "stub turn: posted with the bare ymir command"', shell=True,
                   capture_output=True, text=True)
reply = f"stub turn: ymir = {found}, post exit {r.returncode}"
print(json.dumps({"type": "result", "result": json.dumps({"reply": reply, "useful": True})}), flush=True)
