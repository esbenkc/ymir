"""Ymir from a terminal (you, agents, scripts, tests).

    ymir serve [--host H] [--port N] [--no-worker]    the web server, with the worker in the same process
    ymir worker                                       the worker that runs agent turns (ymir/worker.py)
    ymir demo [...]                                   an office with scripted agents (ymir/demo.py)
    ymir post --as <handle|you|system> [--parent ID] [--status S] TEXT
    ymir read [ID] [--limit N] [--json]               #general, or the whole thread holding message ID
    ymir agents [--all] [--json]
    ymir jobs [--all] [--limit N] [--json]
    ymir create-agent --handle H --name N --title T --charter TEXT|@FILE [--schedule S]
                          [--model opus|sonnet|haiku] [--kind task|permanent] [--home ID] [--by odin]
    ymir charter HANDLE [TEXT|@FILE]                  print or replace a charter
    ymir avatar HANDLE [FILE]                         print or set a profile picture (png/jpg/webp/gif)
    ymir access HANDLE [JSON|@FILE]                   print or set an access profile (read|scoped|full)
    ymir promote ID NAME AGENT [--schedule S] [--members H..]
    ymir members ID [list|add|rm] [H..]               a channel's agents
    ymir context [show|status|search WORDS|entry ID..|summaries|compact|backfill]
                                                          the shared context window (ymir/context.py)
    ymir restart-worker                               hand over to a fresh worker when the old one is idle

`post --as you` is a human post (it routes to the home agent like a message from the UI); `--as <agent>` posts as
that agent (its @tags route to other agents). `python -m ymir` works the same way.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import hooks, store


def _when(ts: Optional[float]) -> str:
    return datetime.fromtimestamp(ts).strftime("%m-%d %H:%M") if ts else "-"


STATUS = {"working": " (working...)", "failed": " (failed)", "done": ""}


def _line(m: Dict[str, Any], mark: bool = False) -> str:
    pad = "    " * m["depth"]
    head = f"{pad}#{m['id']} {_when(m['created'])} {m['author_name'] or m['author']}{STATUS.get(m['status'], '')}"
    if mark:
        head += "  <<<"
    if m["depth"] == 0 and m["reply_count"]:
        head += f"  [{m['reply_count']} replies]"
    body = "(deleted)" if m["deleted"] else (m["text"] or "")
    out = [head] + [pad + "  " + x for x in body.splitlines()]
    for a in m["attachments"]:
        out.append(f"{pad}  [{a.get('type')}] {a.get('url') or a.get('name') or ''}")
    if m["actions"]:
        chosen = (m["meta"].get("chosen") or {}).get("action_id")
        out.append(pad + "  " + " ".join(f"[{a['id']}: {a['label']}{' (chosen)' if a['id'] == chosen else ''}]"
                                          for a in m["actions"]))
    return "\n".join(out)


def cmd_post(c, a) -> int:
    who = a.author.lower()
    if who == store.USER:
        kind = "human"
    elif who == "system":
        kind = "system"
    else:
        ag = store.get_agent(c, who)
        if not ag or ag["status"] != "active":
            print(f"unknown or retired agent: {a.author}", file=sys.stderr)
            return 2
        kind = "agent"
    meta = None
    if kind == "human":      # not the user's window; from an agent's shell (YMIR_AGENT is set there) it says whose
        by = os.environ.get("YMIR_AGENT") or ""
        meta = {"via": "cli", **({"via_agent": by} if by else {})}
    m = store.post(c, text=" ".join(a.text), author=who, author_kind=kind, parent_id=a.parent, status=a.status or "",
                   meta=meta)
    print(json.dumps(m, ensure_ascii=False) if a.json else f"#{m['id']}")
    return 0


def cmd_read(c, a) -> int:
    if a.id is None:
        msgs = store.children(c, None, limit=a.limit)
        mark = None
    else:
        root = store.get(c, a.id)["root_id"]
        msgs = store.tree(c, root)
        mark = a.id
        # tree() is in id order; show each sub-thread under its depth-1 parent
        kids: Dict[Optional[int], List[Dict[str, Any]]] = {}
        for m in msgs:
            kids.setdefault(m["parent_id"], []).append(m)
        ordered: List[Dict[str, Any]] = []

        def walk(m: Dict[str, Any]) -> None:
            ordered.append(m)
            for k in kids.get(m["id"], []):
                walk(k)
        walk(msgs[0])
        msgs = ordered
    if a.json:
        print(json.dumps(msgs, ensure_ascii=False, indent=1))
    else:
        print("\n".join(_line(m, m["id"] == mark) for m in msgs) or "(empty)")
    return 0


def cmd_agents(c, a) -> int:
    rows = store.agents(c, include_retired=a.all)
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    for r in rows:
        print(f"@{r['handle']:<12} {r['name']:<12} {r['title']:<16} {r['kind']:<9} {r['model']:<7} "
              f"{r['schedule'] or '-':<16} home #{r['home_msg_id'] or '-'}  next {_when(r['next_run'])}  "
              f"active {_when(r['last_activity'])}  {r['status']}")
    return 0


def cmd_jobs(c, a) -> int:
    q = "SELECT * FROM jobs" + ("" if a.all else " WHERE status IN ('queued','running') OR finished>?") + \
        " ORDER BY id DESC LIMIT ?"
    args = (a.limit,) if a.all else (time.time() - 3600, a.limit)
    rows = [store.row(r) for r in c.execute(q, args)]
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    for r in reversed(rows):
        err = f"  {r['error'][:120]}" if r["error"] else ""
        print(f"{r['id']:>5} {r['status']:<8} {r['agent']:<10} {r['kind']:<9} msg {r['msg_id'] or '-':<6} "
              f"{_when(r['created'])}{err}")
    return 0


def _text_arg(v: str) -> str:
    """TEXT, or @path to read it from a file."""
    return Path(v[1:]).expanduser().read_text(encoding="utf-8") if v.startswith("@") else v


def cmd_create_agent(c, a) -> int:
    ag = store.create_agent(c, handle=a.handle, name=a.name, title=a.title, charter=_text_arg(a.charter),
                            home_msg_id=a.home, model=a.model, kind=a.kind, schedule=a.schedule, created_by=a.by)
    print(json.dumps(ag, ensure_ascii=False) if a.json else f"@{ag['handle']} created")
    return 0


def cmd_charter(c, a) -> int:
    ag = store.get_agent(c, a.handle)
    if not ag:
        raise KeyError(a.handle)
    if a.text is None:
        print(ag["charter"])
        return 0
    ag = store.update_agent(c, a.handle, charter=_text_arg(a.text))
    print(json.dumps(ag, ensure_ascii=False) if a.json else f"@{ag['handle']} charter updated")
    return 0


def cmd_avatar(c, a) -> int:
    if a.handle != store.USER and not store.get_agent(c, a.handle):
        raise KeyError(a.handle)
    if a.file is None:
        print(store.avatar_path(a.handle) or "(none)")
        return 0
    p = store.set_avatar(a.handle, Path(a.file.lstrip("@")).expanduser().read_bytes())
    print(f"@{a.handle} avatar: {p}")
    return 0


def cmd_access(c, a) -> int:
    from ymir import agents
    if not store.get_agent(c, a.handle):
        raise KeyError(a.handle)
    if a.spec is None:
        print(json.dumps(agents.access(a.handle), ensure_ascii=False, indent=2))
        return 0
    # An agent's shell carries YMIR_AGENT=<its handle>: it can never grant more than its own access.
    by = os.environ.get("YMIR_AGENT") or None
    try:
        acc = agents.set_access(a.handle, json.loads(_text_arg(a.spec)), by=by)
    except agents.NeedsApproval as e:
        print(f"refused: {e}. Ask the user with a grant_access button instead.", file=sys.stderr)
        return 3
    print(json.dumps(acc, ensure_ascii=False, indent=2))
    return 0


def cmd_context(c, a) -> int:
    from ymir import context
    cc = context.connect()
    try:
        if a.op == "show":
            print(context.render(cc))
        elif a.op == "status":
            print(json.dumps(context.status(cc), indent=2))
        elif a.op == "search":
            for e in context.search(cc, " ".join(a.args), a.limit):
                print(f"[e{e['id']} {_when(e['ts'])}] {e['text']}\n")
        elif a.op == "entry":
            for i in a.args:
                e = cc.execute("SELECT * FROM entries WHERE id=?", (int(i.lstrip("e")),)).fetchone()
                print(f"[e{e['id']} {_when(e['ts'])} msg #{e['msg_id']}] {e['text']}\n" if e else f"e{i}: none")
        elif a.op == "summaries":
            for s in cc.execute("SELECT * FROM summaries ORDER BY id DESC LIMIT ?", (a.limit,)):
                print(f"--- summary {s['id']} {_when(s['ts'])} upto e{s['upto']} ({s['tokens']} tok)\n{s['text']}\n")
        elif a.op == "compact":
            print(json.dumps(context.compact(cc, force=True)))
        elif a.op == "backfill":
            print(f"{context.backfill(c, cc)} entries added")
        return 0
    finally:
        cc.close()


def cmd_members(c, a) -> int:
    """Channel members: list, or add/rm agents (the owner cannot be removed; promote moves ownership)."""
    if a.op == "add":
        print("added:", ", ".join(store.add_members(c, a.id, a.handles)) or "none")
    elif a.op == "rm":
        for h in a.handles:
            print(f"{h}: {'removed' if store.remove_member(c, a.id, h) else 'not a member (or the owner)'}")
    for m in store.members(c, a.id):
        print(f"@{m['agent']}  {m['role']}  {m['schedule'] or ''}  seen #{m['seen_id']}")
    return 0


def cmd_promote(c, a) -> int:
    ch = store.promote(c, a.id, a.name, a.agent, schedule=a.schedule or None, members=a.members or [])
    print(json.dumps(ch, ensure_ascii=False) if a.json else f"#{ch['name']} active (agent @{ch['agent']})")
    return 0


# Subcommands that hand the rest of the command line to their own module.
RUNNERS = ("serve", "worker", "demo")


def _run(cmd: str, rest: List[str]) -> int:
    if cmd == "serve":
        from ymir import server
        return server.main(rest)
    if cmd == "worker":
        from ymir import worker
        return worker.main()
    from ymir import demo
    return demo.main(rest)


DIST = "ymir-office"   # the installed distribution name


def version() -> str:
    from importlib import metadata
    try:
        return metadata.version(DIST)
    except metadata.PackageNotFoundError:
        from ymir import __version__
        return __version__


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in RUNNERS:
        return _run(argv[0], argv[1:])
    ap = argparse.ArgumentParser(prog="ymir", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"%(prog)s {version()}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the web server")
    sub.add_parser("worker", help="run the worker")
    sub.add_parser("demo", help="run the demo office")
    p = sub.add_parser("hook", help="manage incoming notifications")
    operations = p.add_subparsers(dest="operation", required=True)
    operations.add_parser("create").add_argument("channel", type=int)
    operations.add_parser("list")
    operations.add_parser("revoke").add_argument("id", type=int)
    p = sub.add_parser("post")
    p.add_argument("--as", dest="author", required=True)
    p.add_argument("--parent", type=int)
    p.add_argument("--status", choices=["", "working", "done", "failed"])
    p.add_argument("--json", action="store_true")
    p.add_argument("text", nargs="+")
    p = sub.add_parser("read")
    p.add_argument("id", nargs="?", type=int)
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("agents")
    p.add_argument("--all", action="store_true")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("jobs")
    p.add_argument("--all", action="store_true")
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("create-agent")
    p.add_argument("--handle", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--title", default="")
    p.add_argument("--charter", required=True, help="text, or @path to a markdown file")
    p.add_argument("--schedule", default="")
    p.add_argument("--model", default="sonnet", choices=["opus", "sonnet", "haiku"])
    p.add_argument("--kind", default="task", choices=["task", "permanent"])
    p.add_argument("--home", type=int)
    p.add_argument("--by", default=store.ODIN)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("charter", help="print an agent's charter, or replace it (text or @path)")
    p.add_argument("handle")
    p.add_argument("text", nargs="?")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("avatar", help="print a profile picture path, or set it from a png/jpg/webp/gif (max 2 MB)")
    p.add_argument("handle")
    p.add_argument("file", nargs="?")
    p = sub.add_parser("access", help="print an agent's access profile, or set it (JSON text or @path)")
    p.add_argument("handle")
    p.add_argument("spec", nargs="?")
    p = sub.add_parser("context", help="the shared context window: show|status|search W|entry ID|summaries|compact|backfill")
    p.add_argument("op", nargs="?", default="show",
                   choices=["show", "status", "search", "entry", "summaries", "compact", "backfill"])
    p.add_argument("args", nargs="*")
    p.add_argument("--limit", type=int, default=20)
    sub.add_parser("restart-worker", help="restart the worker safely: it stops claiming and exits when idle")
    p = sub.add_parser("promote")
    p.add_argument("id", type=int)
    p.add_argument("name")
    p.add_argument("agent")
    p.add_argument("--schedule", default="", help="the agent's run in this channel (needed when it already owns one)")
    p.add_argument("--members", nargs="*", help="agents to invite as members")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("members", help="a channel's agents: list | add H.. | rm H..")
    p.add_argument("id", type=int)
    p.add_argument("op", nargs="?", default="list", choices=["list", "add", "rm"])
    p.add_argument("handles", nargs="*")
    a = ap.parse_args(argv)
    if a.cmd == "restart-worker":
        from ymir import worker
        worker.restart_flag().write_text(str(time.time()))
        print(f"wrote {worker.restart_flag()}: a new worker takes over now; running turns finish in the old one")
        return 0
    c = store.connect()
    try:
        return {"hook": hooks.command, "post": cmd_post, "read": cmd_read, "agents": cmd_agents, "jobs": cmd_jobs,
                "create-agent": cmd_create_agent, "charter": cmd_charter, "access": cmd_access, "avatar": cmd_avatar,
                "promote": cmd_promote, "context": cmd_context, "members": cmd_members}[a.cmd](c, a)
    except (ValueError, KeyError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        c.close()


if __name__ == "__main__":
    sys.exit(main())
