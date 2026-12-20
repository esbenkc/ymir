"""Quick search for threads: Cmd+K in Ymir finds a thread, not a message.

threads(c, q) returns one row per thread (a depth-0 message and everything under it), best first:
  {id, title, name, channel, line, hit, hit_id, hit_author, last, replies, focus}
- title: "#name" for a channel, else the focus name (the pill), else the first line of the opening message.
- line:  the first line of the opening message when the title is a name.
- hit:   the matching piece of text when the match is not in the title (hit_id = that message).
An empty q gives the threads with the newest activity. Matching: every word must be in the title/name/opening text
(substring, so "card" finds "postcard"), or in one message of the thread (FTS5, words as prefixes).
"""
from __future__ import annotations

import re
import sqlite3
import time
from typing import Any, Dict, List

LIMIT = 20
LINE_MAX = 110


def first_line(text: str, n: int = LINE_MAX) -> str:
    t = re.sub(r"```.*?(```|$)", " ", text or "", flags=re.S)             # pasted blocks and code are not the title
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"[*_`>#]+", "", t)
    t = next((ln.strip() for ln in t.splitlines() if ln.strip()), "")
    t = re.sub(r"\s+", " ", t)
    return t if len(t) <= n else t[: n - 1].rstrip() + "\u2026"


def _fold(s: str) -> str:
    return (s or "").lower()


def _roots(c: sqlite3.Connection) -> Dict[int, Dict[str, Any]]:
    chans = {r["msg_id"]: r["name"] for r in c.execute("SELECT msg_id, name FROM channels")}
    names = {r["root_id"]: r["name"] for r in c.execute("SELECT root_id, name FROM focus WHERE name<>''")}
    last = {r[0]: (r[1], r[2]) for r in c.execute(
        "SELECT root_id, MAX(created), COUNT(*) FROM messages WHERE deleted=0 GROUP BY root_id")}
    out: Dict[int, Dict[str, Any]] = {}
    for r in c.execute("SELECT id, text, created, author_name FROM messages WHERE depth=0 AND deleted=0"):
        rid = r["id"]
        line = first_line(r["text"])
        ch = chans.get(rid)
        name = names.get(rid, "")
        title = f"#{ch}" if ch else (name or line or "(no text)")
        la, n = last.get(rid, (r["created"], 1))
        out[rid] = {"id": rid, "title": title, "name": name, "channel": ch or "", "line": line if title != line else "",
                    "hit": "", "hit_id": None, "hit_author": "", "last": la, "replies": max(0, n - 1),
                    "focus": bool(name), "_text": r["text"] or ""}
    return out


def threads(c: sqlite3.Connection, q: str, limit: int = LIMIT) -> List[Dict[str, Any]]:
    roots = _roots(c)
    words = [w.lower() for w in re.findall(r"\w+", q or "")][:8]
    now = time.time()

    def fresh(t: Dict[str, Any]) -> float:                                # 0..1, a week old is about a half
        return 1.0 / (1.0 + max(0.0, now - (t["last"] or 0)) / (7 * 86400))

    if not words:
        rows = sorted(roots.values(), key=lambda t: -(t["last"] or 0))[:limit]
        return [{k: v for k, v in t.items() if not k.startswith("_")} for t in rows]

    score: Dict[int, float] = {}
    for rid, t in roots.items():
        head = _fold(f"{t['title']} {t['name']} {t['channel']}")
        if all(w in head for w in words):
            score[rid] = 3.0 + (0.5 if head.strip("# ").startswith(words[0]) else 0)
        elif all(w in _fold(t["_text"]) or w in head for w in words):
            score[rid] = 2.0
    fts = " ".join(f'"{w}"*' for w in words)
    try:
        hits = c.execute(
            "SELECT m.id, m.root_id, m.depth, m.author_name, m.author, "
            "snippet(messages_fts, 0, '', '', '\u2026', 14) AS snip, bm25(messages_fts) AS bm "
            "FROM messages_fts JOIN messages m ON m.id=messages_fts.rowid "
            "WHERE messages_fts MATCH ? AND m.deleted=0 ORDER BY bm LIMIT 400", (fts,)).fetchall()
    except sqlite3.OperationalError:
        hits = []
    for i, r in enumerate(hits):
        rid = r["root_id"] or r["id"]
        t = roots.get(rid)
        if not t:
            continue
        if not t["hit"] and not (r["depth"] == 0 and rid in score):       # the best message of the thread, once
            snip = re.sub(r"\[([^\]]*)\]\([^)]*\)?", r"\1", r["snip"] or "")
            t["hit"] = re.sub(r"\s+", " ", re.sub(r"[*_`\[\]]+", "", snip)).strip()
            t["hit_id"] = r["id"]
            t["hit_author"] = r["author_name"] or r["author"]
        score[rid] = max(score.get(rid, 0.0), 1.0) + 0.3 / (1 + i)         # more and better hits lift a thread a little
    ranked = sorted(score, key=lambda rid: -(score[rid] + fresh(roots[rid])))[:limit]
    return [{k: v for k, v in roots[rid].items() if not k.startswith("_")} for rid in ranked]
