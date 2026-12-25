"""`ymir demo`: an office that grows out of use, played from a script, with no model and no network.

    ymir demo                    a fresh office in a temp dir; the story plays at reading speed
    ymir demo --fast             the same story, about four times faster
    ymir demo --scene 4          scenes 1-3 happen at once, then scene 4 plays at reading speed
    ymir demo --seed             the end state at once (every scene), so you can click around
    ymir demo --no-play          an empty office with the scripted agents; you (or scripts/record_demo.py) drive it

The story lives in ymir/demo/story.json (format: docs/demo-script.md):
  scenes[].steps   what the user does: post a message, run an agent now, tap a button, react, save a key, ...
  turns[]          what the agents answer: the raw JSON a model would write, matched by agent, turn kind and text.
The agents' answers go through the same parser and side effects as a real model's answers (llm.set_responder): a
scripted create_agent really creates the agent, a promote really makes the channel. Nothing here is special-cased in
the server or the worker.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

STORY = Path(__file__).resolve().parent / "demo" / "story.json"
NORMAL, FAST = 1.0, 0.25          # mock speed (live trace and typing) and pause scale
WATCH_GAP_S = 3.0                 # a member looks again after 3 s in the demo (30 min in a real office)
SCHEDULE_S = 1.0                  # the worker checks schedules and members' looks every second (every minute for real)
TICK_S = 2.0                      # focus-row names and compaction checks every 2 s (every 20 s for real)


def load_story(path: Optional[Path] = None) -> Dict[str, Any]:
    story = json.loads(Path(path or STORY).read_text(encoding="utf-8"))
    for s in story["scenes"]:
        for st in s["steps"]:
            st.setdefault("scene", s["n"])
    return story


# ---------------------------------------------------------------- the agents' side: a scripted responder

class Script:
    """Matches a model call to the first unused turn of the story. A turn's match: agent (handle), kind
    (reply | scheduled | watch | action), contains (text of the message the turn answers, case-insensitive) and
    prompt (text anywhere in the prompt, e.g. a reaction note). Each turn answers once. An unscripted scheduled run or
    watch is silent (useful: false); any other unscripted call falls through to the mock's generic answer."""

    def __init__(self, story: Dict[str, Any]):
        self.turns: List[Dict[str, Any]] = story["turns"]
        self.names: Dict[str, str] = story.get("focus_names") or {}
        self.unscripted = str(story.get("unscripted") or "")     # the office's answer to a message of the visitor's own
        self.used: set = set()
        self.missed: List[str] = []                  # unscripted replies/actions: the mock's generic answer went out
        self.lock = threading.Lock()

    def report(self) -> None:
        """After the story: say on stderr which calls found no turn and which turns never matched (a typo in a
        match makes the mock's generic answer appear in the story instead)."""
        unused = [f"turn {i + 1} ({(t.get('match') or {}).get('agent')}: {(t.get('match') or {}).get('contains', '')!r})"
                  for i, t in enumerate(self.turns) if i not in self.used]
        for label, items in (("calls had no scripted turn", self.missed), ("turns never matched", unused)):
            if items:
                print(f"story: {len(items)} {label}: " + "; ".join(items), file=sys.stderr, flush=True)

    def focus_names(self, prompt: str) -> str:
        """The worker names long threads for the focus row (focus.py): one JSON object {id: name}. A rename check
        keeps the name it was given."""
        m = re.search(r"(\[\s*\{.*\])\s*$", prompt, re.S)
        items = json.loads(m.group(1)) if m else []
        out = {}
        for it in items:
            if it.get("name"):
                out[str(it["id"])] = it["name"]
                continue
            first = str(it.get("first") or "")
            out[str(it["id"])] = next((v for k, v in self.names.items() if k.lower() in first.lower()),
                                      " ".join(first.split()[:3]).strip(" .,?!"))
        return json.dumps(out)

    def __call__(self, prompt: str, tag: str) -> Any:
        from . import llm
        parts = tag.split(".")
        if len(parts) != 2:                          # helper calls (repair, ...) are never scripted
            return None
        agent = parts[1]
        if agent == "focus":
            return self.focus_names(prompt)
        if agent == "compact":                      # the context summary (context.py): the mock's answer is fine
            return None
        kind = llm.turn_kind(prompt)
        focus = (llm.focus_text(prompt) or prompt).lower()
        low = prompt.lower()
        with self.lock:
            for i, t in enumerate(self.turns):
                m = t.get("match") or {}
                if i in self.used or m.get("agent") != agent or m.get("kind", "reply") != kind:
                    continue
                if m.get("contains") and m["contains"].lower() not in focus:
                    continue
                if t.get("prompt") and t["prompt"].lower() not in low:
                    continue
                self.used.add(i)
                return {"reply": json.dumps(t["reply"], ensure_ascii=False), "live": t.get("live") or [],
                        "delay_s": float(t.get("delay_s", 0.6))}
            if "YOUR TASK:" in prompt and kind in ("scheduled", "watch"):
                return json.dumps({"reply": "", "useful": False})
            self.missed.append(f"{agent} {kind} {' '.join(focus.split()[:6])!r}")
        if self.unscripted and kind in ("reply", "action"):
            return {"reply": json.dumps({"reply": self.unscripted, "useful": True}, ensure_ascii=False), "live": [], "delay_s": 0.6}
        return None


# ---------------------------------------------------------------- the user's side: a player over the HTTP API

class Player:
    """Plays the user's steps against a running office (base URL) and waits for the agents between steps. Every
    step type has a hook, so scripts/record_demo.py can do the same step through the real UI instead of the API."""

    def __init__(self, base: str, home: Path, story: Dict[str, Any], pace: float = NORMAL,
                 hooks: Optional[Dict[str, Callable[[Dict[str, Any]], None]]] = None,
                 log: Callable[[str], None] = print):
        self.base = base.rstrip("/") + "/"
        self.home = Path(home)
        self.story = story
        self.pace = pace
        self.hooks = hooks or {}
        self.log = log
        # A UI driver must keep its event loop turning while the player waits (Playwright's sync API delivers browser
        # events, e.g. screencast frames, only inside its own calls), so waiting is a hook too.
        self.sleep: Callable[[float], None] = self.hooks.get("sleep") or time.sleep
        self.ids: Dict[str, int] = {}                # step id -> the message id it posted

    # -- HTTP

    def api(self, path: str, body: Any = None, method: Optional[str] = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + "api/" + path, data=data, method=method or ("POST" if data else "GET"),
                                     headers={"Content-Type": "application/json"} if data else {})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")

    def db(self) -> "contextlib.closing[sqlite3.Connection]":
        return contextlib.closing(sqlite3.connect(f"file:{self.home / 'ymir.db'}?mode=ro", uri=True, timeout=10))

    # -- lookups

    def channel_id(self, name: str) -> int:
        for ch in self.api("state").get("channels", []):
            if ch.get("name") == name and ch.get("status", "active") == "active":
                return int(ch["msg_id"])
        raise LookupError(f"no channel #{name}")

    def parent_of(self, where: Any) -> Optional[int]:
        if where in (None, "general"):
            return None
        if isinstance(where, dict) and "thread" in where:
            return self.ids[where["thread"]]
        if isinstance(where, dict) and "channel" in where:
            return self.channel_id(where["channel"])
        raise ValueError(f"bad 'in': {where!r}")

    def latest(self, author: str, want: Callable[[Dict[str, Any]], bool] = lambda m: True) -> Dict[str, Any]:
        """The newest finished message by `author` that passes `want` (read from the database, read-only)."""
        with self.db() as c:
            c.row_factory = sqlite3.Row
            rows = c.execute("SELECT id FROM messages WHERE author=? AND deleted=0 AND status!='working' "
                             "ORDER BY id DESC LIMIT 40", (author,)).fetchall()
        for r in rows:
            m = self.message(r["id"])
            if m and want(m):
                return m
        raise LookupError(f"no message by {author} for this step")

    def message(self, mid: int) -> Optional[Dict[str, Any]]:
        d = self.api(f"children?parent={mid}&limit=1")
        return d.get("node")

    # -- waiting

    def busy(self) -> bool:
        with self.db() as c:
            jobs = c.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]
            work = c.execute("SELECT COUNT(*) FROM messages WHERE status='working' AND deleted=0").fetchone()[0]
        return bool(jobs or work)

    def wait_idle(self, timeout: float = 120.0) -> None:
        """Until no job is queued or running for a while (the worker looks for work every second, and members'
        watch turns are queued right after an answer lands)."""
        quiet_needed = 2.5 * self.pace if self.pace else 0.6   # seeding: just long enough for a queued watch turn
        end = time.time() + timeout
        quiet_since = None
        while time.time() < end:
            if self.busy():
                quiet_since = None
            elif quiet_since is None:
                quiet_since = time.time()
            elif time.time() - quiet_since >= quiet_needed:
                return
            self.sleep(0.25)
        raise TimeoutError("the office did not go quiet")

    def pause(self, s: float) -> None:
        if s > 0 and self.pace > 0:
            self.sleep(s * self.pace)

    # -- steps

    def play(self, scenes: Optional[List[int]] = None, pace: Optional[float] = None) -> None:
        if pace is not None:
            self.pace = pace
        for scene in self.story["scenes"]:
            if scenes is not None and scene["n"] not in scenes:
                continue
            self.log(f"Scene {scene['n']}: {scene['title']}. {scene['caption']}")
            hook = self.hooks.get("scene")
            if hook:
                hook(scene)
            for step in scene["steps"]:
                self.step(step)

    def step(self, st: Dict[str, Any]) -> None:
        kind = next(k for k in ("post", "run", "click", "react", "secret", "widget_send", "compact", "pause") if k in st)
        hook = self.hooks.get(kind)
        if kind == "pause":
            if hook:
                hook(st)
            self.pause(float(st["pause"]))
            return
        if hook:
            out = hook(st)
            if kind == "post" and st.get("id") and out:
                self.ids[st["id"]] = int(out)
        else:
            getattr(self, "do_" + kind)(st)
        self.wait_idle()

    def do_post(self, st: Dict[str, Any]) -> None:
        """A message as the user. "open": true is for the recorder (it opens the thread at once, so the live trace
        shows); over the API there is nothing to open."""
        body: Dict[str, Any] = {"text": st["post"], "attachments": [], "mentions": []}
        parent = self.parent_of(st.get("in"))
        if parent is not None:
            body["parent_id"] = parent
        m = self.api("messages", body)
        if st.get("id"):
            self.ids[st["id"]] = int(m["id"])

    def do_run(self, st: Dict[str, Any]) -> None:
        """Run an agent now, as its schedule would (the run_now op of the reply contract does the same)."""
        from . import store
        c = store.connect()
        try:
            store.enqueue(c, st["run"], None, "scheduled", {"run_now": True})
        finally:
            c.close()

    def do_click(self, st: Dict[str, Any]) -> None:
        m = self.latest(st["from"], lambda m: any(a.get("label") == st["click"] for a in m.get("actions") or []))
        act = next(a for a in m["actions"] if a.get("label") == st["click"])
        self.api(f"messages/{m['id']}/click", {"action_id": act["id"]})

    def do_react(self, st: Dict[str, Any]) -> None:
        m = self.latest(st["from"])
        body = {"emoji": st["react"]}
        if st.get("note"):
            body["note"] = st["note"]
        self.api(f"messages/{m['id']}/react", body)

    def do_secret(self, st: Dict[str, Any]) -> None:
        m = self.latest(st["from"], lambda m: "```secret" in (m.get("text") or ""))
        self.api(f"messages/{m['id']}/secret", {"idx": 0, "value": st["secret"]})

    def do_widget_send(self, st: Dict[str, Any]) -> None:
        """What the UI does after a tap on the widget's button and on Send: a reply in the widget's thread that tags
        the agent who wrote the widget."""
        m = self.latest(st["from"], lambda m: "```widget" in (m.get("text") or ""))
        parent = m["parent_id"] if m.get("parent_id") is not None else m["id"]
        self.api("messages", {"text": st["widget_send"], "attachments": [], "parent_id": parent,
                              "mentions": [{"kind": "agent", "handle": st["from"]}]})

    def do_compact(self, st: Dict[str, Any]) -> None:
        from . import context
        context.compact(force=True)


# ---------------------------------------------------------------- the command

def prepare(home: Path, story: Dict[str, Any]) -> Script:
    """Point this process at the demo home with the mock driver, install the story's agents and a short watch gap."""
    os.environ["YMIR_HOME"] = str(home)
    os.environ["YMIR_DRIVER"] = "mock"
    os.environ["YMIR_USER"] = story.get("user") or "You"
    os.environ["YMIR_KEYBOX_ROOT"] = str(home / "config")   # a demo key box never writes to your ~/.config
    os.environ.setdefault("YMIR_MOCK_SPEED", str(NORMAL))
    from . import llm, store, worker
    script = Script(story)
    llm.set_responder(script)
    watch_due = store.watch_due
    store.watch_due = lambda c, now=None, gap=WATCH_GAP_S: watch_due(c, now, gap=gap)
    worker.MINUTE_S = SCHEDULE_S
    worker.TICK_S = TICK_S
    return script


def pick_port(host: str, want: int = 8080, fallback: bool = True) -> Optional[int]:
    """`want` when it is free, else any free port; None when `want` is taken and there is no fallback."""
    for port in (want, 0) if fallback else (want,):
        with socket.socket() as s:
            try:
                s.bind((host, port))
            except OSError:
                continue
            return s.getsockname()[1]
    if fallback:
        raise OSError("no free port")
    return None


def wait_port(host: str, port: int, timeout: float = 30.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(f"http://{host}:{port}/api/state", timeout=2).read()
            return
        except (urllib.error.URLError, ConnectionError, OSError):
            time.sleep(0.2)
    raise TimeoutError(f"the demo server did not start on port {port}")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="ymir demo", description="An office that grows out of use, from a script.")
    ap.add_argument("--fast", action="store_true", help="play about four times faster")
    ap.add_argument("--scene", type=int, default=1, metavar="N", help="start at scene N (earlier scenes happen at once)")
    ap.add_argument("--seed", action="store_true", help="build the end state at once, then just serve")
    ap.add_argument("--no-play", action="store_true", help="an empty office with the scripted agents; you drive it")
    ap.add_argument("--home", type=Path, help="data dir for the demo office (default: a new temp dir)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, help="port (default 8080, or a free one when 8080 is taken)")
    ap.add_argument("--story", type=Path, default=STORY, help=argparse.SUPPRESS)
    ap.add_argument("--no-open", action="store_true", help="do not open a browser")
    a = ap.parse_args(argv)

    try:
        story = load_story(a.story)
    except (OSError, ValueError, KeyError) as e:
        ap.error(f"cannot read the story {a.story}: {e}")
    n_scenes = len(story["scenes"])
    if not 1 <= a.scene <= n_scenes:
        ap.error(f"--scene must be 1-{n_scenes}")
    # A taken --port fails here: the player would otherwise find the other program's server and play into it.
    if a.port is not None and pick_port(a.host, a.port, fallback=False) is None:
        ap.error(f"port {a.port} is in use; pick a free one with --port N, or leave --port out")
    home = (a.home or Path(tempfile.mkdtemp(prefix="ymir-demo-"))).expanduser().resolve()
    home.mkdir(parents=True, exist_ok=True)
    pace = FAST if a.fast else NORMAL
    os.environ["YMIR_MOCK_SPEED"] = "0" if a.seed or a.scene > 1 else str(pace)
    script = prepare(home, story)
    if a.port is None:
        a.port = pick_port(a.host)
    url = f"http://{a.host}:{a.port}/"

    def run() -> None:
        try:
            wait_port(a.host, a.port)
            if not a.no_open:
                webbrowser.open(url)
            if a.no_play:
                return
            p = Player(url, home, story, pace=0)
            all_scenes = [s["n"] for s in story["scenes"]]
            if a.seed:
                p.play(all_scenes, pace=0)
                script.report()
                print(f"Seeded: the whole story is in the office at {url}", flush=True)
                return
            before = [n for n in all_scenes if n < a.scene]
            if before:
                p.play(before, pace=0)
            os.environ["YMIR_MOCK_SPEED"] = str(pace)
            time.sleep(1.5 * pace)
            p.play([n for n in all_scenes if n >= a.scene], pace=pace)
            script.report()
            print(f"The story is over. The office stays open at {url} (Ctrl+C to stop).", flush=True)
        except Exception as e:  # the server keeps running; say what broke
            print(f"demo player stopped: {e!r}", file=sys.stderr, flush=True)

    parent = os.environ.get("YMIR_PARENT_PID")
    if parent:   # the demo of the desktop app: it must not outlive the app, also when the app is killed
        from . import osdep

        def leave_with_parent() -> None:
            while osdep.pid_alive(int(parent)):
                time.sleep(2)
            os._exit(0)
        threading.Thread(target=leave_with_parent, name="parent-watch", daemon=True).start()
    print(f"Demo office in {home} (mock driver, nothing leaves this machine)", flush=True)
    threading.Thread(target=run, name="demo-player", daemon=True).start()
    from . import server
    return server.main(["--host", a.host, "--port", str(a.port)])


if __name__ == "__main__":
    sys.exit(main())
