"""Ymir worker: the resident loop that runs agent turns.

    ymir worker          (or `ymir serve`, which runs the server and this worker in one process)

Every second   claim queued jobs (store.claim; at most MAX_TURNS at once, above BASE_TURNS only with free RAM; per agent
               up to store.PARALLEL, one per tree), each in its own thread with its own SQLite connection:
               - a button op in agents.OPS -> agents.run_op, a one-line confirmation, no LLM;
               - else an LLM turn: placeholder reply (status working), llm.run, agents.parse/apply.
Every 20 s     (ticker thread) context compaction, focus names, bridges (ymir/bridges), and notifications for
               messages that tag you (at most one per PING_GAP_S, the rest batched; YMIR_NOTIFY_CMD).
Every 60 s     due agents -> 'scheduled' jobs, members' watch turns, reset_stale, the 24 h retire grace;
               from 09:00 once a day the 14-day retire warnings.

Kill switch YMIR_HOME/flags/stop: no LLM turns and no button ops; their jobs wait in the queue.
Budget: DAILY_TURNS LLM turns a day (YMIR_HOME/budget.json); above it the CEO posts one line in #general and the
LLM jobs wait until midnight.
"""
from __future__ import annotations

import importlib
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import agents, bridges, context, llm, onboarding, osdep, store

log = logging.getLogger("ymir")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default


KILL = "stop"
MAX_TURNS = _env_int("YMIR_MAX_TURNS", 8)  # concurrent jobs; the memory guard below also limits them
BASE_TURNS = 4   # always allowed, whatever the memory says
MIN_FREE_MB = 1500  # above BASE_TURNS, start a new job only while free+inactive+speculative RAM is above this
DAILY_TURNS = _env_int("YMIR_DAILY_TURNS", 200)
TURN_TIMEOUT = 900
FULL_TURN_TIMEOUT = 3600  # a full-access agent may build and test things; that can take most of an hour
TICK_S = 20
MINUTE_S = 60
STALE_S = 3600
# Restarts: SIGTERM drains (no new jobs; running turns may finish for up to DRAIN_S, so a service manager's stop
# timeout must be larger). `ymir restart-worker` writes restart.request instead: the worker hands off to a new
# worker at once and finishes its running turns.
DRAIN_S = 840
MAX_REQUEUES = 2  # a job cut off by restarts this often fails instead of running a fourth time
RETIRE_HOUR = 9
GRACE_S = 24 * 3600
PING_GAP_S = 120
DEFERRED = "deferred"


# ---------------------------------------------------------------- small state files in YMIR_HOME

def _state_path(name: str) -> Path:
    return store.home() / name


def load_state(name: str) -> Dict[str, Any]:
    try:
        d = json.loads(_state_path(name).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(name: str, d: Dict[str, Any]) -> None:
    p = _state_path(name)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    osdep.replace(tmp, p)


class Budget:
    """LLM turns per local day (budget.json: {date, turns, announced}). Thread-safe within the process."""

    def __init__(self, limit: int = DAILY_TURNS):
        self.limit = limit
        self.lock = threading.Lock()

    def _read(self) -> Dict[str, Any]:
        d = load_state("budget.json")
        today = date.today().isoformat()
        return d if d.get("date") == today else {"date": today, "turns": 0, "announced": False}

    def take(self) -> bool:
        with self.lock:
            d = self._read()
            if d["turns"] >= self.limit:
                return False
            d["turns"] += 1
            save_state("budget.json", d)
            return True

    def exhausted(self) -> bool:
        with self.lock:
            return self._read()["turns"] >= self.limit

    def announce(self) -> bool:
        """True the first time it is called on an exhausted day (the caller posts the one line)."""
        with self.lock:
            d = self._read()
            if d["turns"] < self.limit or d.get("announced"):
                return False
            d["announced"] = True
            save_state("budget.json", d)
            return True


_logged: Dict[str, float] = {}


def _call(modname: str, fn: str, *args: Any) -> Any:
    """modname.fn(*args); import errors and exceptions are logged (the same error at most every 10 min)."""
    try:
        mod = importlib.import_module(modname)
        return getattr(mod, fn)(*args)
    except Exception as e:  # noqa: BLE001  (a broken hook must never stop the worker)
        key = f"{modname}.{fn}: {type(e).__name__}: {e}"[:300]
        if time.time() - _logged.get(key, 0) > 600:
            _logged[key] = time.time()
            log.exception("%s", key)
        return None


# ---------------------------------------------------------------- jobs

def kill_switch() -> bool:
    return store.flag_path(KILL).exists()


def claim_next(c, budget: Budget, exclude: List[str] = ()) -> Optional[Dict[str, Any]]:
    """The next job to run. None while the kill switch is set, the day's budget is used, or the desktop app has no
    signed-in model yet (the jobs wait in the queue and run when it has one)."""
    if kill_switch() or not onboarding.model_ready():
        return None
    if budget.exhausted():
        if budget.announce():
            store.post(c, text=f"Today's budget of {budget.limit} agent turns is used. The agents pause until "
                               "midnight; waiting messages get answered after that.",
                       author=store.ODIN, author_kind="agent", route_jobs=False)
            log.info("budget: %d turns used today; LLM jobs wait until midnight", budget.limit)
        return None
    return store.claim(c, exclude=exclude)


def _requeue(c, job_id: int) -> None:
    c.execute("UPDATE jobs SET status='queued', started=NULL WHERE id=?", (job_id,))


def run_job(job: Dict[str, Any], budget: Budget) -> None:
    """One claimed job, on its own connection. Marks it done or failed (or leaves it queued when deferred)."""
    c = store.connect()
    t0 = time.time()
    try:
        res = handle_job(c, job, budget)
        if res != DEFERRED:
            store.finish(c, job["id"], True)
        log.info("job %s %s/%s msg=%s: %s (%.0fs)", job["id"], job["agent"], job["kind"], job["msg_id"], res or "done",
                 time.time() - t0)
    except Exception as e:  # noqa: BLE001
        log.exception("job %s %s/%s failed", job["id"], job["agent"], job["kind"])
        store.finish(c, job["id"], False, f"{type(e).__name__}: {e}")
    finally:
        c.close()


def denial(agent, profile, denied):
    tools = ", ".join(denied)
    level = profile["level"]
    message = f"Ymir: {tools} denied by Claude Code during a {level} turn."
    actions = []
    if "Bash" in denied and level in ("read", "scoped"):
        message = "Ymir blocked Bash for this agent. This agent's access profile has no shell. It is not your Claude plan or your Claude login. The button below gives a new project agent a shell inside a macOS sandbox, in one new folder, offline."
        button = agents.project_button(agent)
        button["payload"]["new_project_agent"] = True
        actions.append(button)
    return {"useful": True, "reply": message, "actions": actions}


def handle_job(c, job: Dict[str, Any], budget: Budget) -> str:
    p = job.get("payload") or {}
    if job["kind"] == "action":
        action = p.get("action") or {}
        op = (action.get("payload") or {}).get("op")
        if op in agents.OPS:
            if kill_switch():
                _requeue(c, job["id"])
                return DEFERRED
            trigger = store.get(c, job["msg_id"])
            line = agents.run_op(c, store.get(c, p["msg_id"]), action)
            store.post(c, text=line, author="system", author_kind="system", parent_id=store.reply_parent(trigger),
                       meta={"job_id": job["id"]}, route_jobs=False)
            return f"op {op}"
    agent = store.get_agent(c, job["agent"])
    if not agent or agent["status"] != "active":
        raise RuntimeError(f"agent {job['agent']} is not active")
    return llm_turn(c, job, agent, budget)


def _short(e: BaseException) -> str:
    from .sandbox import SandboxError
    if isinstance(e, SandboxError):
        return str(e)
    s = " ".join(str(e).split())
    return f"{type(e).__name__}: {s[:180]}" if s else type(e).__name__


def _steerer(job: Dict[str, Any], trigger: Dict[str, Any], ph: Optional[int]):
    """Your new messages in this thread go INTO the running turn, not into a second turn after it. Runs on the
    driver's poll thread, so it keeps its own connection."""
    own: Dict[str, Any] = {}

    def steer() -> List[Dict[str, Any]]:
        if "c" not in own:
            own["c"] = store.connect()
        sc = own["c"]
        items = []
        for m in store.steer_candidates(sc, job, trigger):
            def sent(m=m) -> None:
                store.steer_take(sc, m["job_id"], job["id"], m["id"], ph)
                log.info("job %s: steered msg %s (job %s) into the running turn", job["id"], m["id"], m["job_id"])
            who = m.get("author_name") or store.user_name()
            att = "".join(f"\nattachment {agents._attachment(a)}" for a in m.get("attachments") or [])
            items.append({"text": f"#{m['id']} {who}: {m['text']}{att}\n\n(Take this into account now. It replaces or "
                                  "adds to the task. Only your LAST JSON object is posted, and this message gets no "
                                  "separate answer. If you already wrote your JSON answer, write the whole JSON "
                                  "object again: the earlier answer plus this.)", "sent": sent})
        return items
    return steer


def llm_turn(c, job: Dict[str, Any], agent: Dict[str, Any], budget: Budget) -> str:
    """Placeholder -> prompt -> model -> JSON -> apply. A scheduled run posts only when useful."""
    h = agent["handle"]
    scheduled = job["kind"] == "scheduled"
    quiet = scheduled or job["kind"] == "watch"  # no placeholder: these post only when useful
    chan = (job.get("payload") or {}).get("channel") if scheduled else None
    trigger = store.get(c, job["msg_id"]) if job["msg_id"] else None
    if trigger is None and not scheduled:
        raise ValueError(f"a {job['kind']} job needs a message")
    if trigger is not None and trigger["deleted"]:
        return "trigger deleted"
    if kill_switch() or not budget.take():
        _requeue(c, job["id"])
        return DEFERRED
    ph = None if quiet else agents.placeholder(c, agent, job, store.reply_parent(trigger))
    seen: Dict[str, Any] = {}
    useful = False
    try:
        prompt = agents.build_prompt(c, agent, job, trigger, skip=ph)
        on_live = None
        if ph is not None:
            def on_live(view: Dict[str, Any]) -> None:
                seen["steps"] = view.get("steps") or []
                store.edit(c, ph, meta={"live": view})
        profile = agents.access(h)
        full = profile["level"] == "full"
        steer = _steerer(job, trigger, ph) if trigger is not None and not scheduled else None
        if profile["level"] == "sandboxed" and not profile["project"]:
            out = {"reply": "Choose a new project folder.", "actions": [agents.project_button(agent)]}
        elif profile["level"] == "sandboxed":
            from . import sandbox
            stop = store.flag_path(f"stop-{ph}") if ph is not None else None
            # FULL_TURN_TIMEOUT stays under STALE_S: a longer turn would be requeued while it still runs.
            out = sandbox.turn(prompt, agent["model"], profile["project"], FULL_TURN_TIMEOUT,
                               lambda: kill_switch() or bool(stop and stop.exists()), on_live)
        else:
            trace = {"tag": f"{h}-{ph or job['msg_id'] or 'sched'}", "agent": h, "model": agent["model"],
                             "job": job["id"], "kind": job["kind"], "trigger_msg": job["msg_id"],
                             "reply_msg": ph, "full_access": full}
            raw = llm.run(prompt, tag=f"ymir.{h}", model=agent["model"], tools=agents.tools(agent),
                          timeout=FULL_TURN_TIMEOUT if full else TURN_TIMEOUT, cwd=store.agent_dir(h),
                          on_live=on_live, full=full, trace=trace, steer=steer)
            out = (denial(agent, profile, trace["denied"]) if trace.get("denied")
                   else agents.parse(raw, h))
        res = agents.apply(c, agent, job, out, placeholder=ph, trigger=trigger)
        useful = res["useful"]
        if res["msg_id"]:
            store.steer_answered(c, job["id"], res["msg_id"])   # check mark on follow-ups this turn took in
        try:  # report into the shared context window (a failure here must not fail the turn)
            context.record(c, agent, job, trigger, res["msg_id"], res["notes"])
        except Exception:  # noqa: BLE001
            log.exception("context.record failed for job %s", job["id"])
        return f"msg {res['msg_id']}" + (f" ({'; '.join(res['notes'])})" if res["notes"] else "")
    except Exception as e:
        if ph is not None:
            from .sandbox import LoginError, SandboxError
            message = _short(e) if isinstance(e, SandboxError) else f"The turn failed: {_short(e)}"
            store.edit(c, ph, text=message, status="failed",
                       meta={"sandbox_login": True} if isinstance(e, LoginError) else {})
        raise
    finally:
        if ph is not None:
            store.flag_path(f"stop-{ph}").unlink(missing_ok=True)
            try:
                trace = [x.get("label", "") for x in seen.get("steps", [])]
                store.edit(c, ph, meta={"live": None, "trace": trace} if trace else {"live": None})
            except Exception:
                log.exception("clearing live state of msg %s", ph)
        if scheduled and chan:
            store.mark_channel_ran(c, int(chan), h, useful)
        elif scheduled:
            store.mark_ran(c, h, useful)


# ---------------------------------------------------------------- schedules, retire, notifications

def schedule(c, budget: Budget, now: Optional[float] = None) -> List[int]:
    """Due agents -> 'scheduled' jobs (enqueue dedupes a run already queued)."""
    jobs = []
    paused = kill_switch() or budget.exhausted()
    for a in store.due_agents(c, now):
        if not paused:
            jobs.append(store.enqueue(c, a["handle"], None, "scheduled"))
    for m in store.due_channel_runs(c, now):  # an agent's run in a channel that is not its home
        if not paused:
            jobs.append(store.enqueue(c, m["agent"], None, "scheduled", {"channel": m["msg_id"]}))
    if not paused:  # members look at channel activity they were not asked about, and drop in when it helps
        for w in store.watch_due(c, now):
            jobs.append(store.enqueue(c, w["agent"], w["msg_id"], "watch", {"channel": w["channel"], "ids": w["ids"]}))
    return jobs


def _home_parent(c, a: Dict[str, Any]) -> Optional[int]:
    if not a["home_msg_id"]:
        return None
    try:
        home = store.get(c, a["home_msg_id"])
    except store.NotFound:
        return None
    return home["id"] if home["depth"] < store.MAX_DEPTH else home["parent_id"]


def retire_pass(c, now: Optional[float] = None) -> List[str]:
    """The daily 14-day check: the CEO warns each stale agent once, in its home thread, with [Keep alive] [Retire]."""
    now = now or time.time()
    st = load_state("retire.json")
    warned = st.setdefault("warned", {})
    out = []
    for a in store.stale_agents(c, now):
        if a["handle"] in warned:
            continue
        m = store.post(c, text=f"@{a['name']} has done nothing useful in {store.RETIRE_DAYS} days. "
                               "I will retire it tomorrow.",
                       author=store.ODIN, author_kind="agent", parent_id=_home_parent(c, a), route_jobs=False,
                       actions=[{"label": "Keep alive", "style": "primary",
                                 "payload": {"op": "keep_alive", "agent": a["handle"]}},
                                {"label": "Retire now", "style": "danger",
                                 "payload": {"op": "retire", "agent": a["handle"]}}])
        warned[a["handle"]] = {"at": now, "msg_id": m["id"]}
        out.append(a["handle"])
    st["last_pass"] = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    save_state("retire.json", st)
    return out


def retire_due(now: Optional[float] = None) -> bool:
    now = now or time.time()
    t = datetime.fromtimestamp(now)
    return t.hour >= RETIRE_HOUR and load_state("retire.json").get("last_pass") != t.strftime("%Y-%m-%d")


def retire_grace(c, now: Optional[float] = None) -> List[str]:
    """Warned agents: kept alive (any activity after the warning) -> forget the warning; 24 h without -> retire."""
    now = now or time.time()
    st = load_state("retire.json")
    warned = dict(st.get("warned") or {})
    retired, dropped = [], False
    for h, w in list(warned.items()):
        a = store.get_agent(c, h)
        if not a or a["status"] != "active" or a["last_activity"] > w["at"]:
            warned.pop(h)
            dropped = True
        elif now - w["at"] >= GRACE_S:
            store.retire(c, h)  # sync_channels demotes its channel
            store.post(c, text=f"{a['name']} is retired: no activity in {store.RETIRE_DAYS} days and no click "
                               "in 24 hours.", author=store.ODIN, author_kind="agent",
                       parent_id=_home_parent(c, a), route_jobs=False)
            warned.pop(h)
            retired.append(h)
    if dropped or retired:
        st["warned"] = warned
        save_state("retire.json", st)
    return retired


def _user_tag() -> "re.Pattern[str]":
    names = sorted({"you", store.user_name().lower()}, key=len, reverse=True)
    return re.compile(r"(?i)(?<![\w@])@(?:" + "|".join(re.escape(n) for n in names) + r")\b")


def _plain(text: str) -> str:
    """A notification is plain text: no markdown marks, no @tag of the reader."""
    t = _user_tag().sub("", text or "")
    t = re.sub(r"```.*?```", " [code] ", t, flags=re.S)
    t = re.sub(r"[*_`#>]+", "", t)
    t = " ".join(t.split())
    return t if len(t) <= 220 else t[:219] + "…"


def _for_user(text: str) -> str:
    """The part of a message that is addressed to you: from the first line that tags you to the end. A reply to
    another agent often opens with words meant for that agent, and those make no sense alone on a phone. No such
    line (or only the trailing tag that tag_user adds): the whole text."""
    lines = (text or "").split("\n")
    tag = _user_tag()
    for i, ln in enumerate(lines):
        m = tag.search(ln)
        if m and ln[m.end():].strip():
            return "\n".join(lines[i:])
    return text or ""


def _where(c, m: Dict[str, Any]) -> str:
    """' in "first words of the thread"' for a reply, so a notification says what it is about."""
    try:
        if m.get("root_id") and m["root_id"] != m["id"]:
            t = " ".join(re.sub(r"[*_`#>@]+", "", store.get(c, m["root_id"])["text"] or "").split())
            if t:
                return f' in "{t if len(t) <= 40 else t[:39] + "…"}"'
    except Exception:  # noqa: BLE001  (a notification must go out even when the root is gone)
        pass
    return ""


def notify(c, now: Optional[float] = None) -> int:
    """Pending mentions of you -> one notification (batched), at most one per PING_GAP_S. Returns how many."""
    now = now or time.time()
    pend = store.pending_notifications(c)
    if not pend:
        return 0
    st = load_state("notify.json")
    if now - st.get("last", 0) < PING_GAP_S:
        return 0
    items = []
    for n in pend:
        try:
            m = store.get(c, n["msg_id"])
        except store.NotFound:
            continue
        if not m["deleted"]:
            items.append(m)
    if items:
        url = agents.base_url()
        if len(items) == 1:
            m = items[0]
            text = (f"Ymir, {m['author_name']}{_where(c, m)}: {_plain(_for_user(m['text']))}\n"
                    f"{url}#m{m['id']}")
        else:
            text = f"Ymir: {len(items)} messages for you\n" + "\n".join(
                f"- {m['author_name']}{_where(c, m)}: {_plain(_for_user(m['text']))} {url}#m{m['id']}"
                for m in items[:10])
            if len(items) > 10:
                text += f"\n(+{len(items) - 10} more)"
        bridges.notify(text)
    for n in pend:
        store.mark_notified(c, n["id"])
    st["last"] = now
    save_state("notify.json", st)
    return len(items)


def tick(c) -> None:
    """Compaction, focus names, bridges and notifications (every TICK_S, on the ticker thread)."""
    try:   # heartbeat: the log is silent on a night with no jobs, this file is not
        (store.home() / "worker.alive").touch()
    except OSError:
        pass
    _call("ymir.context", "tick", c)
    _call("ymir.focus", "tick", c)
    _call("ymir.bridges", "tick", c)
    try:
        notify(c)
    except Exception:  # noqa: BLE001  (a failing notify command: try again next tick)
        log.exception("notify failed")


# ---------------------------------------------------------------- the loop

_mem = {"t": 0.0, "mb": 1e9}


def free_mb() -> float:
    """Free RAM in MB (cached 2 s): free + inactive + speculative pages from vm_stat on macOS, available physical
    memory on Windows. Each claude turn holds ~300-400 MB."""
    if time.time() - _mem["t"] < 2:
        return _mem["mb"]
    try:
        _mem["mb"] = osdep.free_mb() or 1e9
    except Exception:  # noqa: BLE001  (no vm_stat: do not block)
        _mem["mb"] = 1e9
    _mem["t"] = time.time()
    return _mem["mb"]


def restart_flag() -> Path:
    return store.home() / "restart.request"


def _alive(pid: Any) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    return pid == os.getpid() or osdep.pid_alive(pid)


def orphaned_running(c) -> List[int]:
    """Running jobs whose worker is gone. A job stamped with the pid of a live, draining worker (a hand-off) is
    not orphaned: that worker still finishes it."""
    return [r[0] for r in c.execute("SELECT id, json_extract(payload,'$.pid') FROM jobs WHERE status='running'")
            if not _alive(r[1])]


def requeue_left_running(c) -> tuple:
    """Jobs a dead worker left running go back to queued, with payload.requeues + 1; past MAX_REQUEUES they fail."""
    ids = orphaned_running(c)
    if not ids:
        return 0, []
    marks = ",".join("?" * len(ids))
    dead = [r[0] for r in c.execute(
        f"SELECT id FROM jobs WHERE id IN ({marks}) AND COALESCE(json_extract(payload,'$.requeues'),0)>=?",
        (*ids, MAX_REQUEUES))]
    for i in dead:
        store.finish(c, i, False, f"cut off by {MAX_REQUEUES + 1} worker restarts; not run again")
    n = c.execute(f"UPDATE jobs SET status='queued', started=NULL, payload=json_set(payload,'$.requeues',"
                  f"COALESCE(json_extract(payload,'$.requeues'),0)+1) WHERE status='running' AND id IN ({marks})",
                  ids).rowcount
    return n, dead


def log_file() -> Path:
    d = store.home() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d / "worker.log"


class Worker:
    def __init__(self, lock: Any = None) -> None:
        self.c = store.connect()
        self.budget = Budget()
        self.pool = ThreadPoolExecutor(MAX_TURNS, thread_name_prefix="turn")
        self.running: Dict[Future, str] = {}
        self.job_ids: Dict[Future, int] = {}
        self.stop = threading.Event()
        self.lock = lock
        self.handed_off = False

    def start(self) -> None:
        n, dead = requeue_left_running(self.c)
        if n:
            log.info("requeued %d jobs left running by the last worker", n)
        if dead:
            log.warning("failed %d jobs cut off by %d+ restarts: %s", len(dead), MAX_REQUEUES, dead)
        _, loaded = agents.user_context()
        log.info("start: driver %s; user context: %s", llm.driver_name(), ", ".join(loaded) or "none (optional)")
        threading.Thread(target=self._ticker, name="ticker", daemon=True).start()

    def _ticker(self) -> None:
        c = store.connect()
        while not self.stop.is_set():
            try:
                tick(c)
            except Exception:  # noqa: BLE001
                log.exception("tick failed")
            self.stop.wait(TICK_S)

    def claim(self) -> None:
        for f in [f for f in self.running if f.done()]:
            del self.running[f]
            self.job_ids.pop(f, None)
        if restart_flag().exists():
            self.hand_off()
            return
        while len(self.running) < MAX_TURNS:
            if len(self.running) >= BASE_TURNS and free_mb() < MIN_FREE_MB:
                return
            job = claim_next(self.c, self.budget, exclude=())  # store.claim enforces per agent and per tree
            if not job:
                return
            # the pid tells a later worker that this job is still alive here (hand-offs, orphan sweep)
            self.c.execute("UPDATE jobs SET payload=json_set(payload,'$.pid',?) WHERE id=?", (os.getpid(), job["id"]))
            f = self.pool.submit(run_job, job, self.budget)
            self.running[f] = job["agent"]
            self.job_ids[f] = job["id"]

    def minute(self) -> None:
        now = time.time()
        n = store.reset_stale(self.c, STALE_S)
        if n:
            log.info("reset %d stale jobs", n)
        n, dead = requeue_left_running(self.c)  # jobs whose worker died (killed during a hand-off, a crash)
        if n or dead:
            log.info("orphan sweep: requeued %d, failed %s", n, dead)
        schedule(self.c, self.budget, now)
        for h in retire_grace(self.c, now):
            log.info("retired %s after the 24 h grace", h)
        if retire_due(now) and not kill_switch():
            warned = retire_pass(self.c, now)
            if warned:
                log.info("retire warnings: %s", ", ".join(warned))

    def run(self) -> None:
        self.start()
        last_minute = 0.0
        while not self.stop.is_set():
            try:
                self.claim()
                if time.time() - last_minute >= MINUTE_S:
                    last_minute = time.time()
                    self.minute()
            except Exception:  # noqa: BLE001  (a locked db or a bad row must not kill the loop)
                log.exception("loop")
            self.stop.wait(1)
        self.drain(None if self.handed_off else DRAIN_S)

    def hand_off(self) -> None:
        """restart.request: a new worker (new code) starts claiming right away; this one stops claiming, finishes
        its running turns and exits, so one long turn never holds every new message until it ends. Locking: the new
        worker gets the lock; a service-manager-started instance waits on the lock as a standby and takes over if
        the active worker dies."""
        restart_flag().unlink(missing_ok=True)
        live = [self.job_ids[f] for f in self.running if not f.done() and f in self.job_ids]
        for jid in live:
            self.c.execute("UPDATE jobs SET payload=json_set(payload,'$.pid',?) WHERE id=?", (os.getpid(), jid))
        if self.lock is not None:
            osdep.unlock(self.lock)
        pid = self.spawn()
        log.info("restart.request: handed off to pid %d; finishing %d running turns here (jobs %s)", pid,
                 len(live), live)
        self.handed_off = True
        self.stop.set()

    def spawn(self) -> int:
        """Start the next worker (tests replace this)."""
        with open(log_file(), "a", encoding="utf-8") as out:
            child = subprocess.Popen(self_cmd(), cwd=str(Path.home()),
                                     env=os.environ.copy(), stdout=out, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, **osdep.DETACHED)
        return child.pid

    def drain(self, limit_s: Optional[float] = DRAIN_S) -> int:
        """Let running turns finish (no new claims) for up to limit_s (None: until done; a hand-off). Returns how
        many were still running."""
        live = [f for f in self.running if not f.done()]
        if live:
            log.info("draining: waiting %s for %d running turns", f"up to {limit_s:.0f}s" if limit_s else "until done",
                     len(live))
            wait(live, timeout=limit_s)
            live = [f for f in live if not f.done()]
            if live:
                log.warning("drain timeout: %d turns still running; the next worker requeues them", len(live))
        self.pool.shutdown(wait=False)
        return len(live)


def self_cmd() -> List[str]:
    """The command that starts a worker with this installation."""
    return osdep.cli_cmd() + ["worker"]


def take_lock() -> Optional[Any]:
    """The worker lock (one active worker per YMIR_HOME), or None when another worker holds it."""
    return osdep.lock_file(store.home() / "worker.lock")


def start_thread() -> Optional[Worker]:
    """Run a worker on a daemon thread of this process (what `ymir serve` does). None when another worker
    already serves this YMIR_HOME."""
    lock = take_lock()
    if lock is None:
        log.info("another worker holds %s; this process only serves the web app", store.home() / "worker.lock")
        return None
    w = Worker(lock)
    threading.Thread(target=w.run, name="worker", daemon=True).start()
    log.info("worker up in-process (driver %s, kill switch %s)", llm.driver_name(), "ON" if kill_switch() else "off")
    return w


def main(argv: Optional[List[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(asctime)s %(threadName)s %(message)s")
    lock = take_lock()
    if lock is None:
        path = store.home() / "worker.lock"
        log.info("standby: another worker holds %s; waiting to take over (pid %d)", path, os.getpid())
        lock = osdep.lock_file(path, wait=True)
        # The code may have changed while this standby waited: start over as a fresh process with the current code.
        log.info("standby pid %d took the lock; re-exec with current code", os.getpid())
        lock.close()
        if osdep.WINDOWS:   # no exec there: os.execv starts a new process and does not quote a path with a space
            subprocess.Popen(self_cmd(), cwd=str(Path.home()), stdin=subprocess.DEVNULL, **osdep.DETACHED)
            return 0
        os.execv(self_cmd()[0], self_cmd())
    w = Worker(lock)

    def _stop(*_: Any) -> None:
        log.info("stopping (draining running turns first)")
        w.stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log.info("worker up (pid %d, db %s, driver %s, kill switch %s)", os.getpid(), store.db_path(),
             llm.driver_name(), "ON" if kill_switch() else "off")
    w.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
