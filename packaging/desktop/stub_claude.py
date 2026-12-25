"""A stand-in for Claude Code in the desktop smoke test (YMIR_CLAUDE_BIN points at it; no model, no network).

It does what a real agent turn does with its shell tool: it runs `ymir post` by its bare name, so the turn only
works when the app put its own command line on the turn's PATH. The answer names what it found.
YMIR_HOME/stub-sleep (a number of seconds) makes the turn hang, for the quit-during-a-turn test.
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

argv = sys.argv[1:]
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
