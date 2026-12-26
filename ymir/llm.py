"""LLM drivers: the one seam between Ymir and a model.

Every model call in Ymir goes through `run()`. The driver is picked by YMIR_DRIVER:

  claude (default)  headless `claude -p` with stream-json (ymir/stream.py): live trace, tool steps, steering.
                    Needs Claude Code installed and logged in (`claude` on PATH, or YMIR_CLAUDE_BIN).
  mock              scripted and deterministic, no network. Powers `ymir demo`, the tests and the videos.

A driver is a class with one method:

    def run(self, prompt, *, tag, model, tools, full, timeout, cwd, bare, on_live, trace, steer) -> str

It returns the model's final text. Agents answer with one JSON object (see agents.CONTRACT); the caller parses it
with agents.parse(), so a mock answer goes through exactly the same parser and side effects as a real one.
To add another CLI (codex, gemini, ...), write a class like ClaudeDriver and register it in DRIVERS.

Mock sources, first match wins:
  1. a responder installed with set_responder(fn): fn(prompt, tag) -> str | dict | None;
  2. YMIR_MOCK_SCRIPT: a JSON file with a list of scripted turns (the demo story uses this format):
       [{"match": {"agent": "odin", "contains": "signups", "kind": "reply"},
         "reply": "<raw model text, usually the JSON answer>", "live": ["Reading signups.csv", ...], "delay_s": 0.7}]
     The first entry not used yet whose match fits wins. match.agent = the agent handle; match.contains = a
     case-insensitive substring of the message the turn answers (the whole prompt for runs without one);
     match.kind = reply | scheduled | watch | action. Every key is optional. Each entry answers once.
  3. YMIR_MOCK_FILE: a JSON file {tag: text}. A tag that is not in the file raises KeyError (tests rely on it);
  4. otherwise a short generic JSON answer, so `ymir serve` with the mock driver still answers.
A dict answer may hold {"reply": <raw text>, "live": ["Reading signups.csv", ...], "delay_s": 0.6}: the steps play
as a live trace (on_live) before the text is returned. YMIR_MOCK_SPEED scales the delays (0 = instant).
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

OnLive = Optional[Callable[[Dict[str, Any]], None]]
Steer = Optional[Callable[[], List[Dict[str, Any]]]]


class ClaudeDriver:
    name = "claude"

    def run(self, prompt: str, *, tag: str, model: str, tools: Sequence[str] = (), full: bool = False,
            timeout: int = 900, cwd: Optional[Path] = None, bare: bool = False, on_live: OnLive = None,
            trace: Optional[Dict[str, Any]] = None, steer: Steer = None) -> str:
        from . import stream
        if bare:
            return stream.run_bare(prompt, model=model, timeout=timeout, cwd=cwd)
        return stream.run(prompt, tag=tag, model=model, extra_tools=tools, timeout=timeout, cwd=cwd,
                          on_live=on_live, full=full, trace=trace, steer=steer)


Responder = Callable[[str, str], Any]
_responder: Dict[str, Optional[Responder]] = {"fn": None}
_lock = threading.Lock()


def set_responder(fn: Optional[Responder]) -> None:
    """Install (or clear, with None) the mock driver's scripted responder."""
    with _lock:
        _responder["fn"] = fn


def mock_speed() -> float:
    """YMIR_MOCK_SPEED scales the mock's step delays (0 = instant, 1 = readable, 2 = twice as slow)."""
    try:
        return max(0.0, float(os.environ.get("YMIR_MOCK_SPEED", "0")))
    except ValueError:
        return 0.0


def generic_answer(prompt: str, tag: str) -> str:
    """The mock's fallback: a plain answer that names what it would do. Bare calls (summaries, names) get text."""
    if tag.endswith(".compact"):
        return ("## Standing preferences and decisions\n-\n## Open loops\n-\n## Active work by thread\n-\n"
                "## Built and shipped\n-\n## Facts worth keeping\n-\n## Closed (one line each)\n-")
    if tag.endswith(".focus"):
        return "Mock thread"
    m = re.search(r"<<< ANSWER THIS\n((?:  .*\n?)+)", prompt)
    asked = " ".join(m.group(1).split())[:160] if m else ""
    text = ("This office runs on the mock driver, so no model saw your message. Set YMIR_DRIVER=claude "
            "to get real answers." + (f" You wrote: \"{asked}\"" if asked else ""))
    return json.dumps({"reply": text, "useful": True})


_FOCUS = re.compile(r"<<< ANSWER THIS\n((?:  .*(?:\n|$))+)")
_script: Dict[str, Any] = {"path": None, "mtime": None, "entries": [], "used": set()}


def turn_kind(prompt: str) -> str:
    """reply | scheduled | watch | action, read from the YOUR TASK line of an agent prompt."""
    m = re.search(r"^YOUR TASK: (.*)$", prompt, re.M)
    task = m.group(1) if m else ""
    if task.startswith("your scheduled run") or task.startswith("this is your scheduled run"):
        return "scheduled"
    if task.startswith("a look at #"):
        return "watch"
    if " clicked the button " in task or " saved the secret " in task:
        return "action"
    return "reply"


def focus_text(prompt: str) -> str:
    m = _FOCUS.search(prompt)
    return " ".join(m.group(1).split()) if m else ""


def reset_script() -> None:
    """Forget which scripted entries were used (the demo calls this when it restarts a story)."""
    with _lock:
        _script.update(path=None, mtime=None, entries=[], used=set())


def _scripted(prompt: str, tag: str) -> Any:
    path = os.environ.get("YMIR_MOCK_SCRIPT")
    if not path:
        return None
    with _lock:
        mtime = Path(path).stat().st_mtime
        if _script["path"] != path or _script["mtime"] != mtime:
            _script.update(path=path, mtime=mtime, entries=json.loads(Path(path).read_text(encoding="utf-8")),
                           used=set())
        agent = tag.split(".")[1] if tag.count(".") >= 1 else ""
        if tag.count(".") >= 2:  # ymir.<agent>.repair and other helper calls are never scripted
            return None
        kind = turn_kind(prompt)
        hay = (focus_text(prompt) or prompt).lower()
        for i, e in enumerate(_script["entries"]):
            if i in _script["used"]:
                continue
            m = e.get("match") or {}
            if m.get("agent") and m["agent"] != agent:
                continue
            if not m.get("agent") and "YOUR TASK:" not in prompt:  # summaries and names match only by name
                continue
            if m.get("kind") and m["kind"] != kind:
                continue
            if m.get("contains") and str(m["contains"]).lower() not in hay:
                continue
            _script["used"].add(i)
            return e
    return None


class MockDriver:
    name = "mock"

    def answer(self, prompt: str, tag: str) -> Any:
        fn = _responder["fn"]
        if fn is not None:
            out = fn(prompt, tag)
            if out is not None:
                return out
        out = _scripted(prompt, tag)
        if out is not None:
            return out
        path = os.environ.get("YMIR_MOCK_FILE")
        if path:
            table = json.loads(Path(path).read_text(encoding="utf-8"))
            return table[tag]  # KeyError on purpose: a test that forgot a tag fails loudly
        return generic_answer(prompt, tag)

    def run(self, prompt: str, *, tag: str, model: str, tools: Sequence[str] = (), full: bool = False,
            timeout: int = 900, cwd: Optional[Path] = None, bare: bool = False, on_live: OnLive = None,
            trace: Optional[Dict[str, Any]] = None, steer: Steer = None) -> str:
        out = self.answer(prompt, tag)
        if isinstance(out, dict):
            text = out.get("reply") if isinstance(out.get("reply"), str) else json.dumps(out.get("reply"))
            steps = [str(s) for s in out.get("live") or []]
            step_s = float(out.get("delay_s", 0.7))
        else:
            text, steps, step_s = str(out), [], 0.0
        if isinstance(out, dict) and isinstance(out.get("calls"), list):   # scripted tool calls: a trace on disk
            from .stream import write_trace
            write_trace(trace, prompt, [x for x in out["calls"] if isinstance(x, dict)], text)
        speed = mock_speed()
        if on_live and steps:
            done: List[Dict[str, Any]] = []
            for label in steps:
                done.append({"kind": "tool", "label": label, "done": False})
                on_live({"steps": [dict(s) for s in done], "hidden": 0, "reply": "", "think": ""})
                time.sleep(step_s * speed)
                done[-1]["done"] = True
            on_live({"steps": [dict(s) for s in done], "hidden": 0, "reply": "", "think": ""})
        if on_live and speed:
            from .stream import partial_reply
            words = text.split(" ")
            n = max(1, len(words) // 6)
            for i in range(n, len(words), n):
                on_live({"steps": [{"kind": "tool", "label": s, "done": True} for s in steps], "hidden": 0,
                         "reply": partial_reply(" ".join(words[:i])), "think": ""})
                time.sleep(0.12 * speed)
        return text


DRIVERS = {"claude": ClaudeDriver, "mock": MockDriver}


def driver_name() -> str:
    return (os.environ.get("YMIR_DRIVER") or "claude").strip().lower()


def driver():
    name = driver_name()
    if name not in DRIVERS:
        raise RuntimeError(f"unknown YMIR_DRIVER {name!r}; known: {', '.join(sorted(DRIVERS))}")
    return DRIVERS[name]()


def is_mock() -> bool:
    return driver_name() == "mock"


def run(prompt: str, *, tag: str, model: str = "sonnet", tools: Sequence[str] = (), full: bool = False,
        timeout: int = 900, cwd: Optional[Path] = None, bare: bool = False, on_live: OnLive = None,
        trace: Optional[Dict[str, Any]] = None, steer: Steer = None) -> str:
    """One model call. tag names the call site (ymir.<agent>, ymir.compact, ...): logs and the mock use it.
    bare=True: text only (no tools, no MCP servers, no session), for summaries and names."""
    return driver().run(prompt, tag=tag, model=model, tools=tuple(tools), full=full, timeout=timeout, cwd=cwd,
                        bare=bare, on_live=on_live, trace=trace, steer=steer)


def parse_json(text: str, want: Optional[type] = None) -> Any:
    """The JSON in a model answer. Models wrap JSON in prose or fences, and prose may contain '[' or '{', so try
    every start position and return the first value that decodes (and has type `want`, when given)."""
    s = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*\n(.*?)\n```", s, re.S)
    candidates = [fence.group(1)] if fence else []
    candidates.append(s)
    dec = json.JSONDecoder()
    for cand in candidates:
        for i, ch in enumerate(cand):
            if ch not in "{[":
                continue
            try:
                val, _ = dec.raw_decode(cand[i:])
            except ValueError:
                continue
            if want is None or isinstance(val, want):
                return val
    raise ValueError("no JSON in model output")
