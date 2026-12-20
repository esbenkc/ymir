#!/usr/bin/env python3
"""Render the designed trailer: title cards and a simplified, drawn Ymir office, one feature per scene, frame by
frame in headless Chromium. No screen recording. The scene script lives in scripts/motion.json.

    python scripts/build_motion.py                              # the hero variant -> assets/hero.mp4 + hero.gif
    python scripts/build_motion.py --all --out DIR              # every variant -> DIR/<variant>.mp4/.gif/.timeline.json
    python scripts/build_motion.py --variant a-calm --out DIR --frames DIR/stills   # also keep one PNG per second

How it works. Python turns each step of a scene into timed events (one motion at a time) and writes them, with
the scene's HTML, into one page. In the page, seek(t) sets every element from the events alone, so a frame is a
pure function of t and two renders are the same. The pace rule is part of the schedule: after a new text appears,
the next motion waits a reading gap ((words x gap_per_word + gap_base) x pace), and a part ends only when every text
has been on screen (words x 0.35 s + 1 s). The build fails when a text holds too short, two motions
overlap, or any text is smaller than the minimum size (computed styles in the page). DIR/<variant>.timeline.json
lists every text and every motion with its times, so a reviewer can check the rules without the video.
"""
from __future__ import annotations

import argparse
import copy
import html
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from record_demo import ASSETS, ffmpeg, to_gif  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "motion.json"
FONTS = ROOT / "scripts" / "fonts"   # Inter and IBM Plex Mono (SIL Open Font License, files next to them)
HERO_GIF_MAX = 9_500_000             # GitHub shows README images under 10 MB

MOVE = 0.5                           # one ease (seconds): a message, a ring, a header change
POP = 0.4                            # a label or a chip appearing
FLY = 1.0                            # a chip flying to the sidebar (a path, not an ease)
EXIT = 0.4                           # the fade to the card colour at the end of a part
EASE = (0.4, 0.6)                    # every ease lasts this long; paths (a flight, a line, typing) may take longer
ROW_H = 58                           # a sidebar row

# Ymir's dark theme (ymir/static/app.css, html.dark) and the title cards' colours (the b-it-grew trailer's dark cards).
COL = dict(paper="#000000", surface="#1c1c1e", side="#141416", ink="#f5f5f7", moss="#aeaeb2", sage="#8e8e93",
           line="rgba(84,84,88,.5)", accent="#0a84ff", active="rgba(10,132,255,.24)", faint="#2c2c2e",
           mark="#ff9f0a", card_bg="#121315", card_fg="#f4f1ea", card_sub="#c9c4ba", card_accent="#f07a45",
           card_chip="#3a3c40", code_bg="#24262a")
AVATAR = {"Odin": "#5e5ce6", "Scott": "#d0473a", "Tim": "#2f8a4f", "Phil": "#c46a00", "Ken": "#7d8a99",
          "Tony": "#2c8a92", "Greg": "#c2447a", "Bas": "#0a84ff", "Jony": "#8a5bc4"}


# --------------------------------------------------------------------------------------------------------- page

CSS = """
@font-face{font-family:"Inter";src:url("%(inter)s") format("woff2");font-weight:100 900}
@font-face{font-family:"Plex Mono";src:url("%(mono)s") format("truetype");font-weight:500}
*{margin:0;box-sizing:border-box}
html,body{width:1600px;height:1000px;overflow:hidden;background:%(card_bg)s;font-family:"Inter",sans-serif;
  letter-spacing:-.01em;-webkit-font-smoothing:antialiased}
#stage{position:absolute;inset:0;display:grid;grid-template-columns:470px 1fr;background:%(surface)s;color:%(ink)s}
#side{background:%(side)s;border-right:1px solid %(line)s;padding:34px 22px;overflow:hidden}
.brand{font-size:42px;font-weight:700;letter-spacing:-.02em;padding:0 16px 18px}
.nh{font-size:36px;font-weight:600;color:%(sage)s;text-transform:uppercase;letter-spacing:.05em;padding:20px 16px 6px}
.row{height:58px;overflow:hidden}
.row .ri{height:58px;display:flex;align-items:center;gap:16px;padding:0 16px;border-radius:14px;font-size:38px;color:%(moss)s}
.row.on .ri{background:%(active)s;color:%(accent)s}
.row .hash{color:%(sage)s;width:26px;text-align:center}
.row.on .hash{color:inherit}
.row .dot{width:14px;height:14px;border-radius:50%%;flex:0 0 14px}
.row .rn{white-space:nowrap}
.row .rr{font-size:36px;color:%(sage)s;white-space:nowrap;margin-left:auto}
.row.ping .ri{background:color-mix(in srgb,%(mark)s 26%%,transparent);color:%(ink)s}
main{display:flex;flex-direction:column;min-width:0;position:relative}
#head{height:128px;border-bottom:1px solid %(line)s;position:relative;flex:0 0 auto}
.hd{position:absolute;left:52px;top:0;bottom:0;display:flex;flex-direction:column;justify-content:center}
.ht{font-size:48px;font-weight:700;letter-spacing:-.02em}
.hs{font-size:36px;color:%(moss)s;margin-top:2px}
#stream{flex:1;padding:38px 52px 0;position:relative;overflow:hidden}
.grp{position:relative}
.msg{display:grid;grid-template-columns:92px minmax(0,1fr);gap:0 28px;margin-bottom:40px}
.msg.th{margin-left:120px;position:relative}
.msg.th::before{content:"";position:absolute;left:-74px;top:-32px;bottom:6px;width:4px;border-radius:2px;background:%(faint)s}
.av{width:92px;height:92px;border-radius:24px;display:grid;place-items:center;font-size:46px;font-weight:650;color:#fff}
.av.me{background:%(ink)s;color:%(surface)s}
.mh{display:flex;align-items:center;gap:16px;line-height:1.2}
.mn{font-size:46px;font-weight:650}
.kind{font-size:38px;font-weight:600;text-transform:uppercase;letter-spacing:.04em;line-height:1.15;padding:0 10px;
  border-radius:8px;color:var(--kc);background:color-mix(in srgb,var(--kc) 16%%,transparent)}
.mb{font-size:54px;line-height:1.26;margin-top:4px}
.nt{font-size:42px;font-style:italic;color:%(moss)s;margin-top:10px;width:max-content;max-width:100%%}
.nt .chan{color:%(accent)s;font-weight:600}
.mb .tag,.mb .chan{color:%(accent)s;font-weight:600}
.mb .mk{white-space:nowrap}
.btns{display:flex;gap:18px;margin-top:18px;width:max-content}
.btn{font-size:42px;font-weight:600;height:88px;padding:0 32px;border-radius:20px;display:flex;align-items:center;gap:12px;
  background:%(faint)s;color:%(ink)s;white-space:nowrap}
.btn .ok{display:none;color:%(accent)s}
.btn.chosen{background:%(accent)s;color:#fff}
.btn.chosen .ok{display:inline;color:#fff}
#composer{margin:0 52px 40px;height:118px;border:2px solid %(line)s;border-radius:24px;display:flex;align-items:center;
  padding:0 34px;font-size:40px;position:relative;flex:0 0 auto}
#composer .ph{color:%(sage)s;position:absolute;left:34px}
#composer .typed{white-space:pre}
#composer.busy .ph{display:none}
.notes{position:relative}
.note{display:flex;align-items:center;gap:22px;margin-bottom:28px;font-size:50px}
.note .nc{font-size:42px;font-weight:600;color:%(accent)s;background:%(active)s;border-radius:14px;padding:6px 18px;
  white-space:nowrap}
.summary{position:absolute;left:0;top:0;width:820px;border:3px solid %(accent)s;border-radius:28px;padding:30px 38px;
  background:%(surface)s}
.summary .st{font-size:48px;font-weight:700;margin-bottom:14px}
.summary li{font-size:46px;line-height:1.42;margin-left:44px}
#fx{position:absolute;inset:0;pointer-events:none}
.ring{position:absolute;border:5px solid %(mark)s;border-radius:16px}
.label{position:absolute;font-size:38px;font-weight:700;color:#1a1206;background:%(mark)s;border-radius:16px;
  padding:8px 22px;white-space:nowrap}
.chip{position:absolute;display:flex;align-items:center;gap:14px;font-size:38px;font-weight:600;color:%(ink)s;
  background:%(faint)s;border:3px solid %(mark)s;border-radius:18px;padding:6px 20px;white-space:nowrap}
.chip .dot{width:14px;height:14px;border-radius:50%%}
svg.lines{position:absolute;inset:0;width:1600px;height:1000px;overflow:visible}
svg.lines path{stroke:%(mark)s;stroke-width:5;stroke-linecap:round;fill:none}
svg.lines circle{fill:%(mark)s}
.cursor{position:absolute;left:0;top:0;width:58px;height:58px}
#veil{position:absolute;inset:0;background:%(card_bg)s;opacity:0}
/* the closing scene: every channel and agent in a compact sidebar, the line in big type beside it */
.compact #side{padding:22px 22px}
.compact .brand{display:none}
.compact .nh{padding:8px 16px 4px}
.compact .row,.compact .row .ri{height:44px}
.compact .row .ri{font-size:36px}
main.hero{align-items:center;justify-content:center;text-align:center;padding:0 60px}
main.hero h1{font-size:104px;font-weight:700;letter-spacing:-.035em;line-height:1.04;text-wrap:balance}
main.hero .w{display:inline-block;white-space:pre}
/* cards */
.card{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;
  text-align:center;padding:0 120px;background:%(card_bg)s;color:%(card_fg)s}
.card h1{font-size:112px;font-weight:700;letter-spacing:-.035em;line-height:1.04;text-wrap:balance}
.card h1.end{font-size:190px;letter-spacing:-.045em}
.card .w{display:inline-block;white-space:pre}
.card p{font-size:46px;color:%(card_sub)s;margin-top:26px}
.card code{margin-top:44px;font:500 40px/1 "Plex Mono",monospace;color:%(card_accent)s;background:%(code_bg)s;
  border-radius:14px;padding:22px 30px}
/* diagram: the same steps without the app frame */
.diagram #stage{background:%(card_bg)s}
.diagram #side{background:none;border:0}
.diagram .brand,.diagram .nh{display:none}
.diagram .row{margin-bottom:6px}
.diagram .row .ri{background:%(faint)s;border-radius:40px;color:%(ink)s;width:max-content;min-width:250px}
.diagram .row.on .ri{background:%(accent)s;color:#fff}
.diagram .row.on .hash{color:#fff}
.diagram #head{border:0}
.diagram .hs{display:none}
.diagram .msg{display:block;background:%(faint)s;border-radius:30px;padding:22px 32px;width:max-content;max-width:100%%}
.diagram .msg.th{margin-left:106px;max-width:calc(100%% - 106px)}
.diagram .msg.th::before{display:none}
.diagram .av{display:none}
.diagram .kind{display:none}
.diagram #composer{border-style:dashed}
"""

RUNTIME = r"""
const EV = %(events)s;
const W = 1600, H = 1000;
const ease = {io: p => p < .5 ? 4*p*p*p : 1 - Math.pow(-2*p + 2, 3)/2, out: p => 1 - Math.pow(1 - p, 3), lin: p => p};
const $ = id => document.getElementById(id);
function prog(e, t) {
  if (t <= e.t0) return 0;
  if (t >= e.t1 || e.t1 <= e.t0) return 1;
  return ease[e.e || 'io']((t - e.t0) / (e.t1 - e.t0));
}
const lerp = (a, b, p) => a + (b - a) * p;
function rect(id) {
  const r = $(id).getBoundingClientRect();
  return {x: r.left, y: r.top, w: r.width, h: r.height, cx: r.left + r.width/2, cy: r.top + r.height/2};
}
function place(e) {                        // a ring or a label next to its target
  const el = $(e.el), r = rect(e.target), pad = e.pad || 0;
  if (e.how === 'ring') {
    Object.assign(el.style, {left: (r.x - pad) + 'px', top: (r.y - pad) + 'px', width: (r.w + 2*pad) + 'px',
                             height: (r.h + 2*pad) + 'px'});
    return;
  }
  const lw = el.offsetWidth, lh = el.offsetHeight, g = 22;
  let side = e.side, x, y;
  if (side === 'auto') side = (r.x + r.w + g + lw < W - 30) ? 'right' : 'below';
  if (side === 'right') { x = r.x + r.w + g; y = r.cy - lh/2; }
  else if (side === 'below') { x = Math.min(r.x, W - 30 - lw); y = r.y + r.h + 14; }
  else if (side === 'above') { x = Math.min(r.x, W - 30 - lw); y = r.y - lh - 14; }
  else if (side === 'above-right') { x = r.x + r.w - lw; y = r.y - lh - 16; }
  x = Math.min(Math.max(x, 24), W - 24 - lw);       // never off the frame
  y = Math.min(Math.max(y, 24), H - 24 - lh);
  Object.assign(el.style, {left: x + 'px', top: y + 'px'});
}
function seek(t) {
  const seen = new Set();
  for (const e of EV) {                     // pass 1: properties, in start order
    if (['op', 'tf', 'h', 'chars', 'cls'].indexOf(e.k) < 0) continue;
    const key = e.el + '|' + e.k + '|' + (e.c || '');
    if (t < e.t0 && seen.has(key)) continue;
    seen.add(key);
    const el = $(e.el), p = prog(e, t);
    if (e.k === 'op') el.style.opacity = lerp(e.a, e.b, p);
    else if (e.k === 'h') el.style.height = lerp(e.a, e.b, p) + 'px';
    else if (e.k === 'tf') {
      const x = lerp(e.a[0], e.b[0], p), y = lerp(e.a[1], e.b[1], p), s = lerp(e.a[2], e.b[2], p);
      el.style.transform = `translate(${x}px,${y}px) scale(${s})`;
    } else if (e.k === 'chars') el.textContent = e.txt.slice(0, Math.round(lerp(e.a, e.b, p)));
    else if (e.k === 'cls') el.classList.toggle(e.c, t >= e.t0 ? !!e.b : !!e.a);
  }
  for (const e of EV) {                     // pass 2: things placed from the layout of this frame
    if (e.k === 'pin') place(e);
    else if (e.k === 'fly') {
      const el = $(e.el), s = rect(e.src), d = rect(e.dst), p = prog(e, t);
      const w = el.offsetWidth, h = el.offsetHeight;
      // born just right of its source (so it covers none of the source's words), or under it if no room
      let sx = s.x + s.w + 24, sy = s.cy - h/2;
      if (sx + w > W - 24) { sx = Math.min(s.x, W - 24 - w); sy = s.y + s.h + 12; }
      const dx = d.x + 8, dy = d.cy - h/2;
      const x = lerp(sx, dx, p), y = lerp(sy, dy, p) + Math.sin(Math.PI * p) * 40;   // dips below, off the text above
      Object.assign(el.style, {left: x + 'px', top: y + 'px'});
    } else if (e.k === 'line') {
      const el = $(e.el), a = rect(e.src), b = rect(e.dst), p = prog(e, t);
      el.style.visibility = p > 0 ? 'visible' : 'hidden';   // a zero-length line with round caps is a dot
      let d, x2, y2;
      if (e.route === 'right') {             // out to the right gutter, down it, back in: it crosses no text
        const x1 = a.x + a.w + 10, y1 = a.cy, g = W - 30, r = 24;
        x2 = b.x + b.w + 10; y2 = b.cy;
        d = `M${x1} ${y1} L${g - r} ${y1} Q${g} ${y1} ${g} ${y1 + r} L${g} ${y2 - r} Q${g} ${y2} ${g - r} ${y2} L${x2} ${y2}`;
      } else {                               // straight, from the source's left edge to the target's right edge
        const x1 = a.x - 8, y1 = a.cy;
        x2 = b.x + b.w + 8; y2 = b.cy;
        d = `M${x1} ${y1} L${x2} ${y2}`;
      }
      const path = el.querySelector('path'), dot = el.querySelector('circle');
      path.setAttribute('d', d);
      const len = path.getTotalLength();
      path.style.strokeDasharray = len; path.style.strokeDashoffset = len * (1 - p);
      dot.setAttribute('cx', x2); dot.setAttribute('cy', y2); dot.style.opacity = p >= 1 ? 1 : 0;
    } else if (e.k === 'cur') {
      const el = $(e.el), b = rect(e.dst), p = prog(e, t);
      const x = lerp(e.a[0], b.cx - 10, p), y = lerp(e.a[1], b.cy - 6, p);
      Object.assign(el.style, {left: x + 'px', top: y + 'px'});
    }
  }
}
function smallestText() {                   // every element that holds text, hidden ones included
  let min = 1e9, who = '';
  for (const el of document.querySelectorAll('body *')) {
    const own = [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
    if (!own) continue;
    const cs = getComputedStyle(el);
    if (cs.display === 'none') continue;
    const px = parseFloat(cs.fontSize);
    if (px < min) { min = px; who = el.textContent.trim().slice(0, 40); }
  }
  return [min, who];
}
"""

PAGE = """<!doctype html><html class="%(cls)s"><head><meta charset="utf-8"><style>%(css)s</style></head>
<body>%(body)s<script>%(runtime)s</script></body></html>"""


def words_of(text: str) -> int:
    return len([w for w in re.split(r"\s+", text.strip()) if w])


def esc(s: str) -> str:
    return html.escape(s, quote=True)


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


# ------------------------------------------------------------------------------------------------- scheduling

class Timeline:
    """The events of one part (card or scene), one motion at a time, plus the record the checker reads."""

    def __init__(self, pace: float, rule: Dict[str, float], still: float = 0.4):
        self.pace, self.rule = pace, rule
        self.t = still                       # every part opens on a still frame
        self.ev: List[Dict[str, Any]] = []
        self.motions: List[Dict[str, Any]] = []
        self.texts: List[Dict[str, Any]] = []

    def need(self, text: str) -> float:
        """How long a text stays on screen: the rule (words x 0.35 s + 1 s), times the variant's pace."""
        return (words_of(text) * self.rule["per_word"] + self.rule["base"]) * self.pace

    def motion(self, what: str, dur: float, events: List[Dict[str, Any]], kind: str = "ease",
               ease: Optional[float] = None) -> float:
        """One motion. kind "ease": each element eases over `ease` seconds (default: the whole motion); a cascade
        (words, chips, rows) staggers equal eases. kind "path": a flight, a line or typing."""
        t0 = self.t
        for e in events:
            e.setdefault("t0", t0)
            e.setdefault("t1", t0 + dur)
            self.ev.append(e)
        self.motions.append({"what": what, "t0": round(t0, 3), "t1": round(t0 + dur, 3), "kind": kind,
                             "ease": round(dur if ease is None else ease, 3)})
        self.t = t0 + dur
        return t0

    def show(self, text: str, what: str, gap: bool = True, el: Optional[str] = None) -> None:
        """A new text is fully on screen now: note it and wait the reading time before the next motion. gap=False
        for a text that arrived with the one just read (a new sidebar row under its 'new agent' label). `el` names
        an element that a later motion removes (a label), so its time on screen ends there."""
        self.texts.append({"text": text, "what": what, "words": words_of(text), "t_on": self.t, "el": el})
        if gap:
            self.t += (words_of(text) * self.rule["gap_per_word"] + self.rule["gap_base"]) * self.pace

    def wait(self, s: float) -> None:
        self.t += s

    def static(self, e: Dict[str, Any]) -> None:
        e.setdefault("t0", 0.0)
        e.setdefault("t1", 0.0)
        self.ev.append(e)

    def held_until(self, els: List[str]) -> None:
        """Wait until the texts of these elements have been on screen long enough, then mark them gone from now."""
        mine = [x for x in self.texts if x["el"] in els and "t_off" not in x]
        for x in mine:
            self.t = max(self.t, x["t_on"] + self.need(x["text"]))
        for x in mine:
            x["t_off"] = self.t

    def close(self) -> float:
        """End of the part: every text still on screen has held its time; then the fade to the card colour."""
        live = [x for x in self.texts if "t_off" not in x]
        for x in live:
            self.t = max(self.t, x["t_on"] + self.need(x["text"]))
        for x in live:
            x["t_off"] = self.t
        self.motion("fade out", EXIT, [{"k": "op", "el": "veil", "a": 0, "b": 1, "e": "lin"}])
        return self.t


def appear(el: str, dy: float = 24) -> List[Dict[str, Any]]:
    return [{"k": "op", "el": el, "a": 0, "b": 1, "e": "out"}, {"k": "tf", "el": el, "a": [0, dy, 1], "b": [0, 0, 1],
                                                                    "e": "out"}]


# ------------------------------------------------------------------------------------------------- scenes

class Scene:
    """Builds one scene's HTML and events from its steps."""

    def __init__(self, cfg: Dict[str, Any], spec: Dict[str, Any], variant: Dict[str, Any], state: Dict[str, Any]):
        self.cfg, self.spec, self.var = cfg, spec, variant
        self.user, self.ceo = cfg["user"], cfg["ceo"]
        self.tl = Timeline(variant["pace"], cfg["pace_rule"])
        office = spec.get("office") or state["office"]
        self.channels: List[str] = list(office["channels"])
        self.agents: List[str] = list(office["agents"])
        self.titles: Dict[str, str] = dict(cfg.get("titles", {}), **state["titles"])
        self.future_rows: List[str] = []            # rows that open during the scene
        self.channel = spec["channel"]
        self.msgs: List[Dict[str, Any]] = copy.deepcopy(state["msgs"]) if spec.get("keep") else []
        for m in self.msgs:
            m["pre"] = True
            m["marks"] = []
            for nt in m["notes"]:
                nt["pre"] = True
        self.last_note: Optional[str] = None
        self.last_ring: Optional[str] = None
        self.heads = [self.head_of(self.channel, state)]
        self.notes: List[Dict[str, Any]] = []
        self.summary: Optional[Dict[str, Any]] = None
        self.fx: List[str] = []
        self.n = state.get("n", 0)         # ids stay unique when a scene keeps the messages of the one before
        self.cursor_at: Optional[List[float]] = None
        self.outro = bool(spec.get("outro"))
        self.row_h = 44 if self.outro else ROW_H
        self.title = spec.get("title", "")  # the closing scene's line, already read on the card before it
        on = variant.get("labels", True)    # true: all, false: none, [scene ids or label texts]: only those
        self.labels_only = None if isinstance(on, bool) or spec["id"] in on else set(on)
        self.labels = on if isinstance(on, bool) else spec["id"] in on

    def head_of(self, channel: str, state: Dict[str, Any]) -> Dict[str, str]:
        return {"t": channel, "s": state.get("subs", {}).get(channel, "")}

    def uid(self, p: str) -> str:
        self.n += 1
        return f"{p}{self.n}"

    def last_by(self, who: str) -> Dict[str, Any]:
        for m in reversed(self.msgs):
            if m["who"] == who:
                return m
        raise SystemExit(f"{self.spec['id']}: no message by {who} before this step")

    def mark(self, m: Dict[str, Any], phrase: str) -> str:
        if phrase not in m["text"]:
            raise SystemExit(f"{self.spec['id']}: {phrase!r} is not in {m['text']!r}")
        for i, p in enumerate(m["marks"]):
            if p == phrase:
                return f"{m['id']}-k{i}"
        m["marks"].append(phrase)
        return f"{m['id']}-k{len(m['marks']) - 1}"

    def add_fx(self, markup: str) -> None:
        self.fx.append(markup)

    def label(self, target: str, text: str, side: str) -> None:
        if not text or not (self.labels or (self.labels_only and text in self.labels_only)):
            return
        el = self.uid("lb")
        self.add_fx(f'<div class="label" id="{el}" style="opacity:0">{esc(text)}</div>')
        self.tl.static({"k": "pin", "el": el, "target": target, "how": "label", "side": side})
        self.tl.motion(f"label '{text}'", POP, [{"k": "op", "el": el, "a": 0, "b": 1, "e": "out"},
                                                {"k": "tf", "el": el, "a": [0, 0, .85], "b": [0, 0, 1], "e": "out"}])
        self.tl.show(text, "label", el=el)

    def ring(self, target: str, pad: int = 8) -> str:
        el = self.uid("rg")
        self.add_fx(f'<div class="ring" id="{el}" style="opacity:0"></div>')
        self.tl.static({"k": "pin", "el": el, "target": target, "how": "ring", "pad": pad})
        self.tl.motion("ring", MOVE, [{"k": "op", "el": el, "a": 0, "b": 1, "e": "out"},
                                      {"k": "tf", "el": el, "a": [0, 0, 1.25], "b": [0, 0, 1], "e": "out"}])
        self.tl.wait(0.3 * self.var["pace"])
        self.last_ring = target
        return el

    def connect(self, src: str, dst: str, what: str, route: str = "straight") -> None:
        """A line drawn from one thing to another (a path motion); it ends in a dot."""
        el = self.uid("ln")
        self.add_fx(f'<svg class="lines" id="{el}"><path d="M0 0"/><circle r="10" cx="0" cy="0"/></svg>')
        self.tl.static({"k": "line", "el": el, "src": src, "dst": dst, "route": route, "t0": 9e9})
        line = self.tl.ev[-1]
        t0 = self.tl.motion(what, 0.7, [], kind="path")
        line["t0"], line["t1"] = t0, t0 + 0.7

    def clear_fx(self) -> None:
        """Rings, labels and lines of the step before fade out together (one motion)."""
        live = [x for x in self.live_fx]
        if not live:
            return
        self.tl.held_until(live)            # a label leaves only after it has been on screen long enough
        self.tl.motion("clear pointers", 0.4, [{"k": "op", "el": el, "a": 1, "b": 0, "e": "lin"} for el in live])
        self.live_fx = []

    def run(self) -> None:
        self.live_fx: List[str] = []
        for st in self.spec["steps"]:
            before = len(self.fx)
            getattr(self, "do_" + st["do"])(st)
            ids = [re.search(r'id="([^"]+)"', f).group(1) for f in self.fx[before:]]
            self.live_fx += [i for i in ids if not i.startswith("cp")]   # a chip hides itself when it lands

    # -- steps

    def new_msg(self, who: str, text: str, thread: bool, buttons: Optional[List[str]] = None) -> Dict[str, Any]:
        mid = self.uid("m")
        gid = self.msgs[-1]["gid"] if thread and self.msgs else mid
        m = {"id": mid, "gid": gid, "who": who, "text": text, "thread": thread, "buttons": buttons or [], "marks": [],
             "notes": [], "pre": False, "chosen": None}
        self.msgs.append(m)
        return m

    def post(self, m: Dict[str, Any], what: str) -> None:
        self.tl.motion(what, MOVE, appear(m["id"]))
        self.tl.show(" ".join([m["text"]] + m["buttons"]), what)

    def do_type(self, st: Dict[str, Any]) -> None:
        text = st["text"]
        m = self.new_msg(st.get("who", self.user), text, bool(st.get("thread")))
        dur = min(2.6, max(1.2, len(text) * 0.04))
        self.tl.motion("type", dur, [{"k": "cls", "el": "composer", "c": "busy", "a": 0, "b": 1},
                                     {"k": "chars", "el": "typed", "txt": text, "a": 0, "b": len(text), "e": "lin"}],
                       kind="path")
        self.tl.wait(0.35)
        t0 = self.tl.t
        self.tl.static({"k": "chars", "el": "typed", "txt": text, "a": len(text), "b": 0, "t0": t0, "t1": t0})
        self.tl.static({"k": "cls", "el": "composer", "c": "busy", "a": 1, "b": 0, "t0": t0, "t1": t0})
        self.post(m, f"send '{text}'")

    def do_reply(self, st: Dict[str, Any]) -> None:
        m = self.new_msg(st["who"], st["text"], bool(st.get("thread")), st.get("buttons"))
        self.post(m, f"{st['who']} posts")
        if st.get("label"):
            if m["buttons"]:
                self.label(f"{m['id']}-btns", st["label"], "right")
            else:
                self.label(f"{m['id']}-b", st["label"], "auto")

    def do_note(self, st: Dict[str, Any]) -> None:
        """Ymir's small line under an agent's reply that says what the reply did ("Created Scott (...)")."""
        m = self.last_by(st["under"])
        nid = f"{m['id']}-nt{len(m['notes'])}"
        m["notes"].append({"id": nid, "text": st["text"], "pre": False})
        self.last_note = nid
        link = st.get("link_from") == "ring"
        if not link:
            self.clear_fx()
        self.tl.motion("note under the reply", MOVE, appear(nid, 12))
        self.tl.show(st["text"], "note")
        if link:                            # the cause, ringed before, gets a line to the line it caused
            if not self.last_ring:
                raise SystemExit(f"{self.spec['id']}: 'link_from: ring' without a ring step before it")
            self.connect(self.last_ring, nid, "line from the ring to the note", route="right")
            self.label(nid, st.get("label", ""), "auto")

    def source(self, st: Dict[str, Any], name: str) -> str:
        """Where a chip is born: the note line just shown, the thread, or the named word in a reply."""
        frm = st.get("from", self.ceo)
        if frm == "note":
            if not self.last_note:
                raise SystemExit(f"{self.spec['id']}: 'from: note' without a note step before it")
            return self.last_note
        if frm == "thread":
            return f"g-{self.msgs[-1]['gid']}"
        m = self.last_by(frm)
        return self.mark(m, name) if name in m["text"] else f"{m['id']}-b"

    def do_ring(self, st: Dict[str, Any]) -> None:
        m = next(x for x in reversed(self.msgs) if st["phrase"] in x["text"])
        target = self.mark(m, st["phrase"])
        self.ring(target)
        self.label(target, st.get("label", ""), "auto")

    def fly_into_row(self, rid: str, src: str, chip_html: str, what: str,
                     on_land: Optional[Callable[[float], List[Dict[str, Any]]]] = None) -> None:
        chip = self.uid("cp")
        self.add_fx(f'<div class="chip" id="{chip}" style="opacity:0">{chip_html}</div>')
        self.tl.static({"k": "fly", "el": chip, "src": src, "dst": rid + "-i", "t0": 9e9, "t1": 9e9})
        fly = self.tl.ev[-1]
        self.tl.motion(f"{what} chip pops", POP, [{"k": "op", "el": chip, "a": 0, "b": 1, "e": "out"},
                                                  {"k": "tf", "el": chip, "a": [0, 0, .8], "b": [0, 0, 1], "e": "out"}])
        self.tl.wait(0.5 * self.var["pace"])
        self.open_row(what, rid)
        t0 = self.tl.motion(f"{what} chip flies to the sidebar", FLY, [], kind="path")
        fly["t0"], fly["t1"] = t0, t0 + FLY
        t = self.tl.t                       # the chip goes first, then the row text comes: never both at once
        self.tl.motion(f"{what} lands", 0.4, [{"k": "op", "el": chip, "a": 1, "b": 0, "e": "lin", "t1": t + 0.2},
                                              {"k": "op", "el": rid + "-i", "a": 0, "b": 1, "e": "lin", "t0": t + 0.15}]
                       + (on_land(t) if on_land else []))

    def open_row(self, what: str, rid: str) -> None:
        self.future_rows.append(rid)
        self.tl.motion(f"{what} row opens", 0.45, [{"k": "h", "el": rid, "a": 0, "b": self.row_h}])

    def do_spawn(self, st: Dict[str, Any]) -> None:
        name, title = st["agent"], st.get("title", "")
        src = self.source(st, name)
        self.clear_fx()
        self.agents.append(name)
        self.titles[name] = title
        rid = f"row-{slug(name)}"
        dot = AVATAR.get(name, COL["sage"])
        self.fly_into_row(rid, src, f'<span class="dot" style="background:{dot}"></span>{esc(name)}', "new agent")
        self.tl.show(name + " " + title, "new agent row", gap=not self.labels)   # on screen as it lands
        self.label(rid + "-i", st.get("label", ""), "below")

    def do_channel(self, st: Dict[str, Any]) -> None:
        name = st["name"]
        src = self.source(st, name)
        self.clear_fx()
        self.ring(src, pad=14 if st.get("from") == "thread" else 8)
        self.channels.append(name)
        rid = f"row-{slug(name)}"
        # with "header", the view switches to the new channel while the chip lands (one motion)
        switch = (lambda t: self.switch_view(st["header"], t, 0.4)) if st.get("header") else None
        self.fly_into_row(rid, src, f'<span style="color:{COL["sage"]}">#</span>{esc(name.lstrip("#"))}', "new channel",
                          on_land=switch)
        if switch:
            self.tl.show(st["header"], "header", gap=False)
        self.tl.show(name, "new channel row", gap=not self.labels)   # on screen as it lands
        self.label(rid + "-n", st.get("label", ""), "right")

    def switch_view(self, header: str, t0: float, dur: float) -> List[Dict[str, Any]]:
        """Events that move the view to another channel: header, composer placeholder and the sidebar highlight."""
        parts = re.split(r"\s{2,}", header.strip(), maxsplit=1)
        old = len(self.heads) - 1
        self.heads.append({"t": parts[0], "s": parts[1] if len(parts) > 1 else ""})
        new, mid = len(self.heads) - 1, t0 + dur / 2
        evs = [{"k": "op", "el": f"{p}{i}", "a": a, "b": 1 - a, "t0": t0, "t1": t0 + dur}
               for p in ("hd", "ph") for i, a in ((old, 1), (new, 0))]
        evs += [{"k": "cls", "el": f"row-{slug(self.channel)}", "c": "on", "a": 1, "b": 0, "t0": mid, "t1": mid},
                {"k": "cls", "el": f"row-{slug(parts[0])}", "c": "on", "a": 0, "b": 1, "t0": mid, "t1": mid}]
        self.channel = parts[0]
        return evs

    def do_header(self, st: Dict[str, Any]) -> None:
        self.clear_fx()
        self.tl.motion("header changes", MOVE, self.switch_view(st["text"], self.tl.t, MOVE))
        self.tl.show(st["text"], "header")

    def do_tag(self, st: Dict[str, Any]) -> None:
        m = self.last_by(st["from"])
        span = self.mark(m, "@" + st["to"])
        self.ring(span, pad=6)
        rid = f"row-{slug(st['to'])}"
        self.connect(span, rid + "-i", "line to the tagged agent")
        self.tl.motion("tagged agent lights up", 0.4, [{"k": "cls", "el": rid, "c": "ping", "a": 0, "b": 1}])
        self.label(rid + "-i", st.get("label", ""), "right")

    def do_tap(self, st: Dict[str, Any]) -> None:
        m = next(x for x in reversed(self.msgs) if st["button"] in x["buttons"])
        i = m["buttons"].index(st["button"])
        btn = f"{m['id']}-bt{i}"
        self.clear_fx()
        if self.cursor_at is None:
            self.add_fx(CURSOR)
            self.cursor_at = [1350, 900]
            self.tl.static({"k": "cur", "el": "cursor", "a": self.cursor_at, "dst": btn, "t0": 9e9})
            cur = self.tl.ev[-1]
            self.tl.motion("cursor appears", 0.4, [{"k": "op", "el": "cursor", "a": 0, "b": 1, "e": "out"}])
            t0 = self.tl.motion("cursor moves to the button", 1.0, [], kind="path")
            cur["t0"], cur["t1"] = t0, t0 + 1.0
        others = [f"{m['id']}-bt{j}" for j in range(len(m["buttons"])) if j != i]
        evs = [{"k": "tf", "el": "cursor", "a": [0, 0, 1], "b": [0, 0, .82], "t1": self.tl.t + 0.15},
               {"k": "tf", "el": "cursor", "a": [0, 0, .82], "b": [0, 0, 1], "t0": self.tl.t + 0.15},
               {"k": "cls", "el": btn, "c": "chosen", "a": 0, "b": 1, "t0": self.tl.t + 0.15}]
        evs += [{"k": "op", "el": o, "a": 1, "b": .3} for o in others]
        self.tl.motion("tap", 0.45, evs)
        m["chosen"] = i
        self.tl.wait(0.5 * self.var["pace"])

    def do_notes(self, st: Dict[str, Any]) -> None:
        for it in st["items"]:
            nid = self.uid("n")
            self.notes.append({"id": nid, **it})
            self.tl.motion(f"note from {it['channel']}", MOVE, appear(nid, 20))
            self.tl.show(f"{it['channel']} {it['text']}", "note")

    def do_fold(self, st: Dict[str, Any]) -> None:
        self.summary = {"title": st["into"], "items": [n["text"] for n in self.notes]}
        evs = []
        for k, n in enumerate(self.notes):
            evs += [{"k": "op", "el": n["id"], "a": 1, "b": 0, "e": "lin", "t1": self.tl.t + 0.5},
                    {"k": "tf", "el": n["id"], "a": [0, 0, 1], "b": [40, 30 - 20 * k, .9]}]
        evs += [{"k": "op", "el": "summary", "a": 0, "b": 1, "t0": self.tl.t + 0.3},
                {"k": "tf", "el": "summary", "a": [0, 0, .94], "b": [0, 0, 1], "t0": self.tl.t + 0.3}]
        self.tl.motion("notes fold into one summary", 0.9, evs, kind="path")
        self.tl.show(st["into"] + " " + " ".join(self.summary["items"]), "summary")
        self.label("summary", st.get("label", ""), "above-right")

    def do_fanout(self, st: Dict[str, Any]) -> None:
        self.clear_fx()
        evs, lines = [], []
        for a in self.agents:
            el = self.uid("ln")
            self.add_fx(f'<svg class="lines" id="{el}"><path d="M0 0"/><circle r="10" cx="0" cy="0"/></svg>')
            self.tl.static({"k": "line", "el": el, "src": "summary", "dst": f"row-{slug(a)}-i", "route": "straight",
                            "t0": 9e9})
            lines.append(self.tl.ev[-1])
        t0 = self.tl.motion("lines to every agent", 0.9, evs, kind="path")
        for ln in lines:
            ln["t0"], ln["t1"] = t0, t0 + 0.9
        self.label("summary", st.get("label", ""), "below")

    def do_hold(self, st: Dict[str, Any]) -> None:
        self.tl.wait(float(st["s"]) * self.var["pace"])

    def do_fill(self, st: Dict[str, Any]) -> None:
        """The closing scene: the channels and agents the office grew open in the sidebar, one after another."""
        new = [("ch", c) for c in st["channels"] if c not in self.channels] + \
              [("ag", a) for a in st["agents"] if a not in self.agents]
        self.channels += [n for k, n in new if k == "ch"]
        self.agents += [n for k, n in new if k == "ag"]
        evs, t, step = [], self.tl.t, 0.3
        for k, (_, name) in enumerate(new):
            rid = f"row-{slug(name)}"
            self.future_rows.append(rid)
            s = t + k * step
            evs += [{"k": "h", "el": rid, "a": 0, "b": self.row_h, "t0": s, "t1": s + 0.45},
                    {"k": "op", "el": rid + "-i", "a": 0, "b": 1, "e": "lin", "t0": s + 0.15, "t1": s + 0.45}]
        self.tl.motion("the sidebar fills", 0.45 + step * (len(new) - 1), evs, ease=0.45)
        self.tl.show(" ".join(n.lstrip("#") for _, n in new), "new rows")


    # -- markup

    def row_html(self, kind: str, name: str, present: bool) -> str:
        rid = f"row-{slug(name)}"
        on = " on" if kind == "ch" and name == self.channel else ""
        style = "" if present else ' style="height:0"'
        inner_style = "" if present else ' style="opacity:0"'
        if kind == "ch":
            inner = f'<span class="hash">#</span><span class="rn" id="{rid}-n">{esc(name.lstrip("#"))}</span>'
        else:
            inner = (f'<span class="dot" style="background:{AVATAR.get(name, COL["sage"])}"></span>'
                     f'<span class="rn">{esc(name)}</span><span class="rr">{esc(self.titles.get(name, ""))}</span>')
        return f'<div class="row{on}" id="{rid}"{style}><div class="ri" id="{rid}-i"{inner_style}>{inner}</div></div>'

    def body_html(self, m: Dict[str, Any]) -> str:
        text = m["text"]
        spans = sorted(((text.index(p), p, f"{m['id']}-k{i}") for i, p in enumerate(m["marks"])), key=lambda x: x[0])
        out, pos = [], 0
        for start, p, sid in spans:
            out.append(fmt(text[pos:start]))
            cls = "mk tag" if p.startswith("@") else "mk"
            out.append(f'<span id="{sid}" class="{cls}">{esc(p)}</span>')
            pos = start + len(p)
        out.append(fmt(text[pos:]))
        return "".join(out)

    def msg_html(self, m: Dict[str, Any]) -> str:
        who = m["who"]
        me = who == self.user
        av = (f'<div class="av me">{esc(who[0])}</div>' if me else
              f'<div class="av" style="background:{AVATAR.get(who, COL["sage"])}">{esc(who[0])}</div>')
        kind = ""
        if not me:
            title = "CEO" if who == self.ceo else self.titles.get(who, "")
            if title:
                kind = f'<span class="kind" style="--kc:{AVATAR.get(who, COL["sage"])}">{esc(title)}</span>'
        btns = ""
        if m["buttons"]:
            bs = []
            for j, b in enumerate(m["buttons"]):
                chosen = " chosen" if m.get("chosen") == j else ""
                bs.append(f'<span class="btn{chosen}" id="{m["id"]}-bt{j}"><span class="ok">&#10003;</span>{esc(b)}</span>')
            btns = f'<div class="btns" id="{m["id"]}-btns">{"".join(bs)}</div>'
        notes = "".join(f'<div class="nt" id="{nt["id"]}"{"" if nt["pre"] else " style=opacity:0"}>{fmt(nt["text"])}</div>'
                        for nt in m["notes"])
        hidden = "" if m["pre"] else ' style="opacity:0"'
        cls = "msg th" if m["thread"] else "msg"
        return (f'<div class="{cls}" id="{m["id"]}"{hidden}>{av}<div class="mc"><div class="mh"><span class="mn">{esc(who)}'
                f'</span>{kind}</div><div class="mb" id="{m["id"]}-b">{self.body_html(m)}</div>{btns}{notes}</div></div>')

    def stream_html(self) -> str:
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for m in self.msgs:
            groups.setdefault(m["gid"], []).append(m)
        out = [f'<div class="grp" id="g-{gid}">{"".join(self.msg_html(m) for m in g)}</div>' for gid, g in groups.items()]
        if self.notes:
            notes = "".join(f'<div class="note" id="{n["id"]}" style="opacity:0"><span class="nc">{esc(n["channel"])}'
                            f'</span><span>{esc(n["text"])}</span></div>' for n in self.notes)
            summary = ""
            if self.summary:
                items = "".join(f"<li>{esc(x)}</li>" for x in self.summary["items"])
                summary = (f'<div class="summary" id="summary" style="opacity:0"><div class="st">'
                           f'{esc(self.summary["title"])}</div><ul>{items}</ul></div>')
            out.append(f'<div class="notes">{notes}{summary}</div>')
        return "".join(out)

    def html(self) -> str:
        present_ch = [c for c in self.channels if f"row-{slug(c)}" not in self.future_rows]
        rows_ch = "".join(self.row_html("ch", c, c in present_ch) for c in self.channels)
        rows_ag = "".join(self.row_html("ag", a, f"row-{slug(a)}" not in self.future_rows) for a in self.agents)
        side = (f'<aside id="side"><div class="brand">Ymir</div><div class="nh">Channels</div>{rows_ch}'
                f'<div class="nh">Agents</div>{rows_ag}</aside>')
        if self.outro:
            main = f'<main class="hero"><h1>{esc(self.title)}</h1></main>'
            return f'<div id="stage" class="compact">{side}{main}</div><div id="fx">{"".join(self.fx)}</div><div id="veil"></div>'
        heads, phs = "", ""
        for i, h in enumerate(self.heads):
            sub = f'<div class="hs">{esc(h["s"])}</div>' if h["s"] else ""
            hidden = "" if i == 0 else ' style="opacity:0"'
            heads += f'<div class="hd" id="hd{i}"{hidden}><div class="ht">{esc(h["t"])}</div>{sub}</div>'
            phs += f'<span class="ph" id="ph{i}"{hidden}>Write in {esc(h["t"])}</span>'
        return (f'<div id="stage">{side}<main><div id="head">{heads}</div>'
                f'<div id="stream">{self.stream_html()}</div><div id="composer">{phs}'
                f'<span class="typed" id="typed"></span></div></main></div><div id="fx">{"".join(self.fx)}</div>'
                f'<div id="veil"></div>')

    def end_state(self, state: Dict[str, Any]) -> Dict[str, Any]:
        subs = dict(state.get("subs", {}))
        for h in self.heads:
            if h["s"]:
                subs[h["t"]] = h["s"]
        return {"office": {"channels": self.channels, "agents": self.agents}, "titles": self.titles,
                "msgs": self.msgs, "subs": subs, "n": self.n}


CURSOR = ('<svg class="cursor" id="cursor" viewBox="0 0 24 24" style="opacity:0"><path d="M4 2 L4 19 L8.6 14.8 L11.6 21.4 '
          'L14.4 20.2 L11.5 13.8 L17.6 13.6 Z" fill="#fff" stroke="#000" stroke-width="1.4" stroke-linejoin="round"/></svg>')


def fmt(s: str) -> str:
    """Message text: @tags and #channels in the accent colour."""
    out = esc(s)
    out = re.sub(r"(^|\s)(@[A-Za-z]+)", r'\1<span class="tag">\2</span>', out)
    return re.sub(r"(^|\s)(#[a-z]+)", r'\1<span class="chan">\2</span>', out)


# ------------------------------------------------------------------------------------------------- cards

def words_html(text: str) -> str:
    ws = text.split()
    return "".join(f'<span class="w" id="w{i}" style="opacity:0">{esc(w)}{" " if i < len(ws) - 1 else ""}</span>'
                   for i, w in enumerate(ws))


def words_rise(t0: float, text: str):
    """The words of a line rise in one after another (one motion): (duration, events)."""
    evs = []
    for i in range(len(text.split())):
        s = t0 + i * 0.09
        evs += [{"k": "op", "el": f"w{i}", "a": 0, "b": 1, "e": "out", "t0": s, "t1": s + 0.42},
                {"k": "tf", "el": f"w{i}", "a": [0, 30, 1], "b": [0, 0, 1], "e": "out", "t0": s, "t1": s + 0.42}]
    return 0.42 + 0.09 * (len(text.split()) - 1), evs


def card_part(text: str, pace: float, rule: Dict[str, float]):
    tl = Timeline(pace, rule, still=0.15)
    body = f'<div class="card"><h1>{words_html(text)}</h1></div><div id="veil"></div>'
    tl.motion(f"card '{text}'", *words_rise(tl.t, text), ease=0.42)
    tl.show(text, "card")
    tl.close()
    return body, tl


def end_part(end: Dict[str, str], pace: float, rule: Dict[str, float]):
    tl = Timeline(pace, rule)
    body = (f'<div class="card"><h1 class="end" id="et" style="opacity:0">{esc(end["title"])}</h1>'
            f'<p id="el" style="opacity:0">{esc(end["line"])}</p><code id="ec" style="opacity:0">{esc(end["install"])}</code>'
            f'</div><div id="veil"></div>')
    tl.motion("end title", MOVE, appear("et", 30))
    tl.show(end["title"], "end title")
    tl.motion("end line and install command", MOVE, appear("el", 18) + appear("ec", 18))
    tl.show(end["line"], "end line", gap=False)
    tl.show(end["install"], "install command")
    for x in tl.texts:
        tl.t = max(tl.t, x["t_on"] + tl.need(x["text"]))
    for x in tl.texts:
        x["t_off"] = tl.t
    return body, tl


# ------------------------------------------------------------------------------------------------- build

def parts_of(cfg: Dict[str, Any], vname: str) -> List[Dict[str, Any]]:
    var = cfg["variants"][vname]
    pace, rule = var["pace"], cfg["pace_rule"]
    state = {"office": cfg["start"], "titles": {cfg["ceo"]: "CEO"}, "msgs": [], "subs": {}}
    parts = []
    look = "diagram" if var["ui"] == "diagram" else ""
    keep = var.get("scenes")                  # a variant may play a subset of the scenes, in script order
    for spec in [s for s in cfg["scenes"] if keep is None or s["id"] in keep]:
        body, tl = card_part(spec["card"], pace, rule)
        parts.append({"name": f"card {spec['id']}", "body": body, "tl": tl, "cls": ""})
        sc = Scene(cfg, spec, var, state)
        sc.run()
        sc.tl.close()
        parts.append({"name": spec["id"], "body": sc.html(), "tl": sc.tl, "cls": look})
        state = sc.end_state(state)
    out = cfg["outro"]                        # a title card first, then the sidebar fills beside the same line
    body, tl = card_part(out["card"], pace, rule)
    parts.append({"name": "card outro", "body": body, "tl": tl, "cls": ""})
    spec = {"id": "outro", "outro": True, "channel": "#general", "title": out["card"],
            "steps": [{"do": "fill", **out["fill"]}]}
    sc = Scene(cfg, spec, var, state)
    sc.run()
    sc.tl.close()
    parts.append({"name": "outro", "body": sc.html(), "tl": sc.tl, "cls": look})
    body, tl = end_part(cfg["end"], pace, rule)
    parts.append({"name": "end", "body": body, "tl": tl, "cls": ""})
    return parts


def page_html(part: Dict[str, Any]) -> str:
    css = CSS % dict(COL, inter=(FONTS / "Inter-latin-opsz-var.woff2").as_uri(),
                     mono=(FONTS / "IBMPlexMono-Medium.ttf").as_uri())
    events = sorted(part["tl"].ev, key=lambda e: e["t0"])
    return PAGE % dict(cls=part["cls"], css=css, body=part["body"], runtime=RUNTIME % dict(events=json.dumps(events)))


def check(name: str, parts: List[Dict[str, Any]], min_px: float) -> Dict[str, Any]:
    """The pace rule, one motion at a time, and the smallest text, over the whole trailer."""
    texts, motions, problems, off = [], [], [], 0.0
    for p in parts:
        tl = p["tl"]
        for x in tl.texts:
            need = tl.need(x["text"])
            held = x["t_off"] - x["t_on"]
            row = dict(x, part=p["name"], t_on=round(off + x["t_on"], 3), t_off=round(off + x["t_off"], 3),
                       rule=round(need / tl.pace, 3), need=round(need, 3), held=round(held, 3), ok=held + 1e-9 >= need)
            texts.append(row)
            if not row["ok"]:
                problems.append(f"{p['name']}: '{x['text']}' holds {held:.2f} s < {need:.2f} s")
        prev = None
        for m in tl.motions:
            motions.append(dict(m, part=p["name"], t0=round(off + m["t0"], 3), t1=round(off + m["t1"], 3)))
            if prev and m["t0"] + 1e-6 < prev["t1"]:
                problems.append(f"{p['name']}: '{m['what']}' starts before '{prev['what']}' ends")
            if m["kind"] == "ease" and not EASE[0] - 1e-6 <= m["ease"] <= EASE[1] + 1e-6:
                problems.append(f"{p['name']}: '{m['what']}' eases {m['ease']} s, outside {EASE[0]}-{EASE[1]} s")
            prev = m
        off += p["dur"]
        if p["min_px"][0] + 1e-6 < min_px:
            problems.append(f"{p['name']}: text '{p['min_px'][1]}' is {p['min_px'][0]} px < {min_px} px")
    return {"variant": name, "length_s": round(off, 2), "min_px_at_1600": min(p["min_px"][0] for p in parts),
            "min_px_at_880": round(min(p["min_px"][0] for p in parts) * 880 / 1600, 1),
            "parts": [{"name": p["name"], "dur": round(p["dur"], 3), "min_px": p["min_px"][0]} for p in parts],
            "texts": texts, "motions": motions, "problems": problems}


def render(browser, cfg: Dict[str, Any], vname: str, out_mp4: Path, out_gif: Path, stills: Optional[Path]) -> Dict[str, Any]:
    fps = cfg["fps"]
    parts = parts_of(cfg, vname)
    frames = Path(tempfile.mkdtemp(prefix=f"motion-{vname}-"))
    page = browser.new_page(viewport={"width": 1600, "height": 1000}, device_scale_factor=1)
    idx = 0
    try:
        for p in parts:
            p["dur"] = p["tl"].t
            src = frames / f"{slug(p['name'])}.html"
            src.write_text(page_html(p))
            page.goto(src.as_uri())
            page.evaluate("document.fonts.ready")
            page.evaluate("seek(0)")
            p["min_px"] = page.evaluate("smallestText()")
            n = round(p["dur"] * fps)
            moving = [(e["t0"], e["t1"]) for e in p["tl"].ev if e["k"] != "pin" and e["t0"] < 1e9]
            last = None
            for i in range(n):
                t = i / fps
                dest = frames / f"{idx:06d}.png"
                still = last is not None and not any(a - 1 / fps <= t and t - 1 / fps <= b for a, b in moving)
                if still:
                    os.link(last, dest)
                else:
                    page.evaluate(f"seek({t})")
                    page.screenshot(path=str(dest))
                    last = dest
                idx += 1
        report = check(vname, parts, cfg["pace_rule"]["min_px_at_1600"])
        ffmpeg("-framerate", str(fps), "-i", str(frames / "%06d.png"), "-c:v", "libx264", "-crf", "18", "-preset", "slow",
               "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out_mp4))
        if stills:
            stills.mkdir(parents=True, exist_ok=True)
            for k in range(0, idx, fps):
                shutil.copy(frames / f"{k:06d}.png", stills / f"{vname}-{k // fps:03d}s.png")
    finally:
        page.close()
        shutil.rmtree(frames, ignore_errors=True)
    if out_gif:
        to_gif(out_mp4, out_gif, width=880, fps=12, limit=HERO_GIF_MAX)
        report["gif_bytes"] = out_gif.stat().st_size
    report["mp4_bytes"] = out_mp4.stat().st_size
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--all", action="store_true", help="every variant in motion.json, not only the hero")
    ap.add_argument("--variant", action="append", default=[], help="one variant by name (repeatable)")
    ap.add_argument("--out", type=Path, help="folder for <variant>.mp4/.gif/.timeline.json (default: hero.* in --assets)")
    ap.add_argument("--assets", type=Path, default=ASSETS, help="where hero.mp4 and hero.gif go without --out")
    ap.add_argument("--frames", type=Path, help="also keep one PNG per second here (for frame sheets)")
    ap.add_argument("--no-gif", action="store_true", help="skip the GIF (faster drafts)")
    a = ap.parse_args()
    cfg = json.loads(SCRIPT.read_text())
    names = list(cfg["variants"]) if a.all else (a.variant or [cfg["hero"]])
    from playwright.sync_api import sync_playwright
    failed = False
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for name in names:
            if a.out:
                a.out.mkdir(parents=True, exist_ok=True)
                mp4, gif, tl = a.out / f"{name}.mp4", a.out / f"{name}.gif", a.out / f"{name}.timeline.json"
            else:
                a.assets.mkdir(parents=True, exist_ok=True)
                mp4, gif, tl = a.assets / "hero.mp4", a.assets / "hero.gif", None
            rep = render(browser, cfg, name, mp4, None if a.no_gif else gif, a.frames)
            if tl:
                tl.write_text(json.dumps(rep, indent=1))
            print(f"{name}: {rep['length_s']} s, smallest text {rep['min_px_at_1600']} px at 1600 "
                  f"({rep['min_px_at_880']} px at 880), {len(rep['texts'])} texts, {len(rep['motions'])} motions, "
                  f"mp4 {rep['mp4_bytes'] / 1e6:.1f} MB" + (f", gif {rep['gif_bytes'] / 1e6:.1f} MB" if "gif_bytes" in rep else ""),
                  flush=True)
            for prob in rep["problems"]:
                print(f"  FAIL {prob}", file=sys.stderr)
            failed |= bool(rep["problems"])
        browser.close()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
