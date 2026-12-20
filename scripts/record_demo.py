#!/usr/bin/env python3
"""Rebuild every demo asset from scratch: the hero trailer (GIF and MP4), one clip per feature, and light, dark and
phone screenshots. It plays ymir/demo/story.json through the real UI in headless Chromium (Playwright), against
`ymir demo --no-play` (mock driver, no network), and films it with a virtual camera that follows the action.

    pip install playwright pillow && python -m playwright install chromium     # once; ffmpeg must be on PATH
    python scripts/record_demo.py                       # everything into assets/
    python scripts/record_demo.py --only shots          # screenshots only (fast)
    python scripts/record_demo.py --keep DIR            # also keep the raw recording (frames + session.json) in DIR
    python scripts/record_demo.py --from DIR            # cut clips, shots and the trailer again from a kept recording
    python scripts/record_demo.py --from DIR --shots OUT --only video   # also keep the trailer's shots in OUT

How it films: the page is 920 x 575 CSS px at device scale 3. While the story plays, a small poller in the page notes
where things change (the bottom of a feed that grows, a new row in the sidebar) and the recorder notes what it does
(the message it taps, a profile it opens). The camera turns those notes into a 720 x 450 CSS px window (640 x 400 on
the sidebar) that cuts or pans to the action, so 15 px body text is about 18 px tall in a README column 880 px wide.
The recorded UI and the screenshots are set in Inter and IBM Plex Mono (scripts/fonts/, OFL), not the system font.
The trailer (scripts/build_trailer.py, scripts/trailer.json) puts title cards, set in code, between real-time shots of
the same recording (s1..s7, profiles, wide; see export_shots).

Outputs (the README links these paths):
    assets/hero.gif, assets/hero.mp4                    the trailer ("hero" in scripts/trailer.json)
    assets/clips/<clip>.gif (+ .mp4), one per "clip" mark in story.json: 01-ask ... 10-weeks
    assets/screenshots/light.png, dark.png, phone.png
"""
from __future__ import annotations

import argparse
import base64
import bisect
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
FONTS = Path(__file__).resolve().parent / "fonts"
PROFILES = (("tim", "carrier"), ("scott", "purple"))          # profile cards opened at the end: (agent, its channel)
SCREENS = {"light": "carrier", "dark": "purple", "phone": "keynote"}   # the channel each screenshot shows

# The page the camera films, and the frame it writes.
V_W, V_H, DPR = 920, 575, 3        # CSS px; above the 760 px phone layout, so the desktop layout with all three columns
OUT_W, OUT_H = 1600, 1000          # 16:10, like the viewport, so the one wide shot needs no bars
ASPECT = OUT_H / OUT_W
SIDE_W, PANE_W = 200, 420          # slim columns: the camera window (main + thread) is 720 px wide
COL_W = V_W - SIDE_W               # 720: main and thread pane together; every feed shot shows both, nothing cut
NAV_W = 640                        # the sidebar shot: the sidebar and the start of the main column
SHOT_W, SHOT_H, SHOT_DPR = 1280, 800, 2   # the screenshots keep the full desktop size

FPS = 30
TYPE_MS = 32                       # per character: readable, not slow
CLIP_MAX_S = 11.5                  # README clips: 5-12 s each, sped up when the moment is longer
GIF_MAX = 9_500_000                # GitHub shows a README image up to 10 MB
CLIP_GIF_MAX = 4 * 1024 * 1024

# Camera timing, in output seconds (so a sped-up clip pans as slowly as a real-time one).
PAN_S = 0.6                        # an eased pan when the window moves within a column
HOLD_S = 0.9                       # a shot lasts at least this long before the camera moves again
LOCK_S = 1.6                       # a new sidebar row or an opened profile holds the camera this long
MIN_MOVE = 24                      # CSS px: smaller changes of the target are ignored

# Below 1100 px the app slides the thread over the stream; the recording keeps the wide layout's three columns (the
# stream narrows instead), so no message is half hidden under the thread.
REC_CSS = f"""
:root{{--side-w:{SIDE_W}px!important;--pane-w:{PANE_W}px!important}}
body.pane-open .app{{grid-template-columns:var(--side-w) minmax(0,1fr) var(--pane-w)!important}}
.pane{{position:static!important;width:auto!important;box-shadow:none!important}}
::-webkit-scrollbar{{display:none}}
"""
WEIGHTS = {"thin": 100, "extralight": 200, "light": 300, "regular": 400, "medium": 500, "semibold": 600, "bold": 700,
           "extrabold": 800, "black": 900}


def font_css() -> str:
    """@font-face rules for every Inter and IBM Plex Mono file in scripts/fonts (inlined, so no request leaves the
    page), and the rules that put them on the UI's text and code. A variable file covers weights 100-900."""
    rules = []
    for f in sorted(FONTS.glob("*")):
        if f.suffix not in (".woff2", ".ttf", ".otf"):
            continue
        fam = "Ymir Sans" if f.name.lower().startswith("inter") else "Ymir Mono" if "plexmono" in f.name.lower() else None
        if not fam:
            continue
        style = f.stem.split("-")[-1].lower().replace("italic", "")
        italic = "italic" in f.stem.lower()
        weight = "100 900" if "[" in f.name or "var" in f.name.lower() or "opsz" in f.name.lower() else WEIGHTS.get(style or "regular", 400)
        fmt = {".woff2": "woff2", ".ttf": "truetype", ".otf": "opentype"}[f.suffix]
        mime = {".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf"}[f.suffix]
        data = base64.b64encode(f.read_bytes()).decode()
        rules.append(f"@font-face{{font-family:'{fam}';font-style:{'italic' if italic else 'normal'};font-weight:{weight};"
                     f"src:url(data:{mime};base64,{data}) format('{fmt}')}}")
    if not any("Ymir Sans" in r for r in rules) or not any("Ymir Mono" in r for r in rules):
        raise SystemExit(f"Inter and IBM Plex Mono font files are missing in {FONTS}")
    return "\n".join(rules) + """
body,button,input,select,textarea{font-family:'Ymir Sans',sans-serif!important}
code,pre,kbd,samp,.lv-steps,.sec-in,.md code,.md pre{font-family:'Ymir Mono',monospace!important}
"""


def font_script() -> str:
    """An init script that adds font_css() to every frame as it loads, the widgets' sandboxed iframes included (their
    CSP allows inline styles and data: fonts)."""
    return ("(() => { const css = " + json.dumps(font_css()) + "; const add = () => { const s = document.createElement('style');"
            " s.textContent = css; (document.head || document.documentElement).appendChild(s); };"
            " if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', add); else add(); })()")

# Notes where the page changes. A feed "moves" when its last message changes (a new message, or a streamed reply
# that grows); the inline thread previews in #general are not part of the last message's body, so they do not count.
# A new row in the sidebar is a new channel or agent: the office growing.
CAM_JS = """() => {
  if (window.__cam) return;
  window.__cam = [];
  const R = (el) => { const b = el.getBoundingClientRect(); return [b.x, b.y, b.width, b.height]; };
  const seen = {};
  const sig = (id) => {
    const box = document.getElementById(id);
    if (!box || !box.getClientRects().length) return null;
    const ms = box.querySelectorAll('.msg[data-id]');
    const m = ms[ms.length - 1];
    if (!m) return '0';
    const b = m.querySelector('.m-b');
    return ms.length + '|' + m.dataset.id + '|' + (b ? b.textContent.length : 0);
  };
  const rows = () => [...document.querySelectorAll('#nav-channels .nav-row, #nav-agents .nav-i')];
  const key = (el) => el.dataset.ch ? 'c' + el.dataset.ch : 'a' + ((el.querySelector('.nav-t') || el).textContent);
  let known = null;
  setInterval(() => {
    const t = Date.now() / 1000;
    for (const id of ['feed', 'pane-feed']) {
      const s = sig(id);
      if (s !== null && seen[id] !== undefined && s !== seen[id]) window.__cam.push({t, kind: 'feed', src: id});
      seen[id] = s;
    }
    const now = rows();
    const keys = new Set(now.map(key));
    if (known) for (const el of now) if (!known.has(key(el))) window.__cam.push({t, kind: 'nav', r: R(el), src: key(el)});
    known = keys;
  }, 100);
}"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


class Office:
    """`ymir demo --no-play` in a temp home, on a free port, stopped by its own pid."""

    def __init__(self, seed: bool = False):
        self.home = Path(tempfile.mkdtemp(prefix="ymir-rec-"))
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}/"
        env = {k: v for k, v in os.environ.items() if not k.startswith("YMIR_")}
        env["PYTHONPATH"] = str(ROOT)
        args = [sys.executable, "-m", "ymir", "demo", "--no-open", "--home", str(self.home), "--port", str(self.port)]
        args.append("--seed" if seed else "--no-play")
        self.proc = subprocess.Popen(args, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.lines: List[str] = []
        threading.Thread(target=self._read, daemon=True).start()
        end = time.time() + 240
        while time.time() < end:
            try:
                urllib.request.urlopen(self.url + "api/state", timeout=2).read()
                break
            except OSError:
                time.sleep(0.25)
        if seed:
            while time.time() < end and not any(x.startswith("Seeded") for x in self.lines):
                time.sleep(0.5)

    def _read(self) -> None:
        for line in self.proc.stdout:
            self.lines.append(line)

    def stop(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        shutil.rmtree(self.home, ignore_errors=True)


class Screencast:
    """CDP screencast frames (JPEG at device pixels) with their wall times, written to a folder."""

    def __init__(self, page, out: Path):
        self.out = out
        self.out.mkdir(parents=True, exist_ok=True)
        self.frames: List[Tuple[float, str]] = []
        self.cdp = page.context.new_cdp_session(page)
        self.cdp.on("Page.screencastFrame", self._frame)

    def _frame(self, e: Dict[str, Any]) -> None:
        name = f"f{len(self.frames):06d}.jpg"
        (self.out / name).write_bytes(base64.b64decode(e["data"]))
        self.frames.append((e["metadata"]["timestamp"], name))
        self.cdp.send("Page.screencastFrameAck", {"sessionId": e["sessionId"]})

    def start(self) -> None:
        self.cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 90, "maxWidth": V_W * DPR,
                                                "maxHeight": V_H * DPR, "everyNthFrame": 1})

    def stop(self) -> None:
        self.cdp.send("Page.stopScreencast")

    def still(self, page) -> None:
        """A screenshot as a frame now: a fading overlay may send no screencast frame of its final state."""
        name = f"still{len(self.frames):06d}.jpg"
        page.screenshot(path=str(self.out / name), type="jpeg", quality=90)
        self.frames.append((time.time(), name))


class Recorder:
    """Plays the story's user steps through the UI (the demo Player's hooks) and notes what happens when: clip and
    scene times, every step (anchors for the trailer) and where the camera should look."""

    def __init__(self, page, office: Office, story: Dict[str, Any], cast: Screencast):
        from ymir.demo import Player
        self.page = page
        self.office = office
        self.story = story
        self.cast = cast
        self.marks: Dict[str, List[float]] = {}         # clip name -> [start, end] wall times
        self.scenes: Dict[int, List[float]] = {}
        self.steps: List[Dict[str, Any]] = []           # {"t", "kind", "id"?, "scene"}: the trailer's anchors
        self.cam: List[Dict[str, Any]] = []             # the recorder's own camera notes (the page adds its own)
        self.player = Player(office.url, office.home, story, pace=1.0, log=lambda s: print(s, flush=True), hooks={
            "scene": self.scene, "post": self.post, "run": self.run, "click": self.click, "react": self.react,
            "secret": self.secret, "widget_send": self.widget_send, "compact": self.compact, "pause": self.pause,
            "sleep": lambda s: self.page.wait_for_timeout(max(1, int(s * 1000)))})

    # -- page helpers

    def go(self, h: str) -> None:
        self.page.evaluate("h => { if (location.hash !== h) location.hash = h; }", h)
        self.page.wait_for_timeout(700)

    def look(self, kind: str, sel: Optional[str] = None, locator=None) -> None:
        """A camera note: look at this element now (kind msg or modal), or at the bottom of the feeds (kind feed)."""
        r = None
        if locator is not None or sel:
            b = (locator if locator is not None else self.page.locator(sel).first).bounding_box()
            if b:
                r = [b["x"], b["y"], b["width"], b["height"]]
        self.cam.append({"t": time.time(), "kind": kind, "r": r})

    def park_mouse(self) -> None:
        """Move the pointer onto the stream's title, so no hover toolbar stays up on the message it just tapped."""
        self.page.mouse.move(SIDE_W + 120, 24)

    def newest_mine(self) -> int:
        with sqlite3.connect(f"file:{self.office.home / 'ymir.db'}?mode=ro", uri=True) as c:
            return int(c.execute("SELECT MAX(id) FROM messages WHERE author='you'").fetchone()[0])

    def type_into(self, sel: str, text: str) -> None:
        self.page.click(sel)
        self.look("feed")
        self.page.keyboard.type(text, delay=TYPE_MS)
        self.page.wait_for_timeout(250)
        self.page.keyboard.press("Enter")

    def at_message(self, mid: int) -> None:
        self.go(f"#m{mid}")
        self.page.wait_for_selector(f'.msg[data-id="{mid}"]', timeout=10000)
        self.page.wait_for_timeout(400)
        self.look("msg", f'.msg[data-id="{mid}"]')

    # -- hooks

    def start_clip(self, name: Optional[str]) -> None:
        now = time.time()
        for m in self.marks.values():
            if len(m) == 1:
                m.append(now)
        if name:
            self.marks[name] = [now]

    def note(self, kind: str, st: Dict[str, Any]) -> None:
        self.steps.append({"t": time.time(), "kind": kind, "id": st.get("id"), "scene": st.get("scene"),
                           "what": str(st.get(kind, ""))[:80]})

    def scene(self, sc: Dict[str, Any]) -> None:
        now = time.time()
        for s in self.scenes.values():
            if len(s) == 1:
                s.append(now)
        self.scenes[sc["n"]] = [now]
        self.start_clip(sc.get("clip"))

    def step_clip(self, st: Dict[str, Any]) -> None:
        if st.get("clip"):
            self.start_clip(st["clip"])

    def post(self, st: Dict[str, Any]) -> int:
        self.step_clip(st)
        self.note("post", st)
        where = st.get("in")
        if where in (None, "general"):
            self.go("#general")
            sel = "#main-compose textarea"
        elif "thread" in where:
            tid = self.player.ids[where["thread"]]
            pane = self.page.evaluate("() => location.hash")
            if pane != f"#t{tid}":
                self.go(f"#t{tid}")
            sel = "#pane-compose textarea"
        else:
            self.go(f"#c{self.player.channel_id(where['channel'])}")
            sel = "#main-compose textarea"
        self.type_into(sel, st["post"])
        self.page.wait_for_timeout(400)
        mid = self.newest_mine()
        if st.get("open"):
            self.go(f"#t{mid}")
        return mid

    def run(self, st: Dict[str, Any]) -> None:
        self.step_clip(st)
        self.note("run", st)
        a = next(x for x in self.player.api("state")["agents"] if x["handle"] == st["run"])
        if a.get("home_msg_id"):
            self.go(f"#c{a['home_msg_id']}")
        self.look("feed")
        self.page.wait_for_timeout(600)
        self.player.do_run(st)

    def click(self, st: Dict[str, Any]) -> None:
        self.step_clip(st)
        self.note("click", st)
        m = self.player.latest(st["from"], lambda m: any(a.get("label") == st["click"] for a in m.get("actions") or []))
        self.at_message(m["id"])
        self.page.wait_for_timeout(900)
        self.page.locator(f'.msg[data-id="{m["id"]}"] .m-acts button', has_text=st["click"]).first.click()
        self.park_mouse()

    def react(self, st: Dict[str, Any]) -> None:
        self.step_clip(st)
        self.note("react", st)
        m = self.player.latest(st["from"])
        self.at_message(m["id"])
        row = self.page.locator(f'.msg[data-id="{m["id"]}"]').first
        row.hover()
        self.page.wait_for_timeout(500)
        row.locator('.m-tools .rx-t[title="Not good enough"]').click()
        if st.get("note"):
            inp = self.page.locator(".rx-note").first
            inp.wait_for(timeout=5000)
            inp.click()
            self.page.keyboard.type(st["note"], delay=TYPE_MS)
            self.page.wait_for_timeout(300)
            self.page.keyboard.press("Enter")
        self.park_mouse()
        self.page.wait_for_timeout(800)

    def secret(self, st: Dict[str, Any]) -> None:
        self.step_clip(st)
        self.note("secret", st)
        m = self.player.latest(st["from"], lambda m: "```secret" in (m.get("text") or ""))
        self.at_message(m["id"])
        box = self.page.locator(f'.msg[data-id="{m["id"]}"] .sec').first
        box.locator(".sec-in").click()
        self.page.keyboard.type(st["secret"], delay=12)
        self.page.wait_for_timeout(400)
        box.locator(".sec-save").click()
        self.park_mouse()

    def widget_send(self, st: Dict[str, Any]) -> None:
        self.step_clip(st)
        self.note("widget_send", st)
        m = self.player.latest(st["from"], lambda m: "```widget" in (m.get("text") or ""))
        self.at_message(m["id"])
        frame = self.page.frame_locator(f'.msg[data-id="{m["id"]}"] iframe.wg-f')
        self.page.wait_for_timeout(700)
        frame.locator("button.primary").evaluate("b => b.click()")
        self.page.wait_for_timeout(900)
        self.page.locator(f'.msg[data-id="{m["id"]}"] .wg-ask button', has_text="Send").click()
        self.park_mouse()

    def compact(self, st: Dict[str, Any]) -> None:
        self.step_clip(st)
        self.note("compact", st)
        self.player.do_compact(st)

    def pause(self, st: Dict[str, Any]) -> None:
        pass

    def play(self) -> None:
        self.go("#general")
        self.page.wait_for_timeout(1500)
        self.steps.append({"t": time.time(), "kind": "start", "id": None, "scene": 0, "what": ""})
        self.player.play()
        self.start_clip(None)                            # the last clip ends with the story; the rest is the trailer's
        self.profiles()
        self.go("#general")                              # the whole office, the sidebar full of what grew
        self.look("nav", locator=self.page.locator("#nav-agents"))
        self.steps.append({"t": time.time(), "kind": "end", "id": None, "scene": 8, "what": ""})
        self.page.wait_for_timeout(3000)
        self.scenes[max(self.scenes)].append(time.time())

    def profiles(self) -> None:
        """The org chart at the end: profile cards of agents that grew out of use (charter, schedule, access, work)."""
        for handle, channel in PROFILES:
            self.go(f"#c{self.player.channel_id(channel)}")
            av = self.page.locator(f'.msg:not(.cont) .av.pf-open[title^="{handle.capitalize()}"]').last
            self.steps.append({"t": time.time(), "kind": "profile", "id": handle, "scene": 8, "what": handle})
            av.click(timeout=10000)
            self.page.wait_for_selector("#profile:not([hidden]) .pf-name", timeout=10000)
            self.page.wait_for_timeout(300)
            self.look("modal", "#profile .pf")
            self.page.wait_for_timeout(2600)
            self.page.keyboard.press("Escape")
            self.park_mouse()
            self.page.wait_for_timeout(400)
            self.look("feed")


def record(keep: Path) -> Path:
    """Play the story once and keep the raw recording: JPEG frames and session.json (frame times, clip marks,
    steps and camera notes). Everything else is cut from this folder."""
    from playwright.sync_api import sync_playwright
    story = json.loads((ROOT / "ymir" / "demo" / "story.json").read_text())
    office = Office()
    os.environ["YMIR_HOME"] = str(office.home)          # the Player's run and compact steps use this office,
    os.environ["YMIR_DRIVER"] = "mock"                  # and the compaction summary comes from the mock, never a model
    os.environ["YMIR_MOCK_SPEED"] = "0"
    if keep.exists():
        shutil.rmtree(keep)
    frames = keep / "frames"
    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            page = b.new_page(viewport={"width": V_W, "height": V_H}, device_scale_factor=DPR, color_scheme="light")
            page.add_init_script(font_script())
            page.goto(office.url + "?theme=light#general")
            page.add_style_tag(content=REC_CSS)
            page.evaluate("document.fonts.ready")
            page.evaluate(CAM_JS)
            page.wait_for_timeout(1000)
            cast = Screencast(page, frames)
            cast.start()
            rec = Recorder(page, office, story, cast)
            t_start = time.time()
            rec.play()
            t_end = time.time()
            cam = page.evaluate("() => window.__cam")
            cast.stop()
            b.close()
        with sqlite3.connect(f"file:{office.home / 'ymir.db'}?mode=ro", uri=True) as c:
            db = {"messages": [{"id": i, "author": a, "author_name": n, "created": t, "watch": bool(json.loads(m or "{}").get("watch"))}
                               for i, a, n, t, m in c.execute("SELECT id, author, author_name, created, meta FROM messages ORDER BY id")],
                  "agents": [{"handle": h, "name": n, "created": t}
                             for h, n, t in c.execute("SELECT handle, name, created FROM agents WHERE handle != 'odin' ORDER BY created")]}
        session = {"viewport": [V_W, V_H, DPR], "t_start": t_start, "t_end": t_end, "frames": sorted(cast.frames),
                   "marks": rec.marks, "scenes": rec.scenes, "steps": rec.steps, "db": db,
                   "cam": sorted(cam + rec.cam, key=lambda e: e["t"])}
        (keep / "session.json").write_text(json.dumps(session, indent=1))
        print(f"recording: {len(cast.frames)} frames, {t_end - t_start:.0f} s -> {keep}", flush=True)
    finally:
        office.stop()
    return keep


# ---------------------------------------------------------------- the camera

Rect = Tuple[float, float, float, float]          # x, y, w, h in CSS px of the viewport


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def window(kind: str, r: Optional[List[float]] = None) -> Rect:
    """The camera window for one kind of action. Feed shots show the main column and the thread pane together, so
    no message is cut at the side; they sit at the bottom, where new messages and the composer are."""
    if kind == "wide":
        return (0.0, 0.0, float(V_W), float(V_H))
    if kind == "nav":
        w = NAV_W
        h = w * ASPECT
        cy = r[1] + r[3] / 2 if r else V_H / 2
        return (0.0, clamp(cy - h / 2, 0, V_H - h), w, h)
    if kind in ("modal", "modal-end") and r:
        w = clamp(r[2] + 100, 560, V_W)
        h = w * ASPECT
        x = clamp(r[0] + r[2] / 2 - w / 2, 0, V_W - w)
        y = r[1] - 24 if kind == "modal" else r[1] + r[3] + 24 - h
        return (x, clamp(y, 0, V_H - h), w, h)
    w = COL_W
    h = w * ASPECT
    if kind == "msg" and r:
        y = r[1] + r[3] / 2 - h * 0.5 if r[3] < h - 40 else r[1] - 20      # a tall message: show its top
        return (float(SIDE_W), clamp(y, 0, V_H - h), w, h)
    return (float(SIDE_W), V_H - h, w, h)


def smooth(x: float) -> float:
    return x * x * (3 - 2 * x)


def track(events: List[Dict[str, Any]], times: List[float], fixed: Optional[Rect] = None) -> List[Rect]:
    """One camera window per output frame (times = the wall time each output frame shows). The window follows the
    newest camera note; a new sidebar row or a profile holds it for LOCK_S, a shot lasts at least HOLD_S, a move within
    the same column pans (PAN_S, eased) and a move to another column cuts."""
    if fixed:
        return [fixed] * len(times)
    merged: List[Dict[str, Any]] = []
    for e in events:                     # a new channel and its agent appear together: frame both rows
        p = merged[-1] if merged else None
        if p and e["kind"] == "nav" and p["kind"] == "nav" and e["t"] - p["t"] < 0.6 and e.get("r") and p.get("r"):
            x0, y0 = min(p["r"][0], e["r"][0]), min(p["r"][1], e["r"][1])
            x1 = max(p["r"][0] + p["r"][2], e["r"][0] + e["r"][2])
            y1 = max(p["r"][1] + p["r"][3], e["r"][1] + e["r"][3])
            merged[-1] = {**p, "r": [x0, y0, x1 - x0, y1 - y0]}
        else:
            merged.append(e)
    events = merged
    ts = [e["t"] for e in events]

    def target(e: Optional[Dict[str, Any]]) -> Rect:
        return window(e["kind"], e.get("r")) if e else window("feed")

    i0 = bisect.bisect_right(ts, times[0]) - 1
    last = events[i0] if i0 >= 0 else None
    cur = target(last)
    if last and last["kind"] == "modal":
        cur = window("modal", last["r"])
    nxt = i0 + 1
    out: List[Rect] = []
    lock_until, held_from = -1, 0
    pending: Optional[Dict[str, Any]] = None
    want = cur
    pan: Optional[Tuple[Rect, Rect, int]] = None              # from, to, start frame
    hold, lock, pan_n = int(HOLD_S * FPS), int(LOCK_S * FPS), max(1, int(PAN_S * FPS))
    for i, t in enumerate(times):
        while nxt < len(events) and ts[nxt] <= t:
            e = events[nxt]
            nxt += 1
            if e["kind"] in ("nav", "modal"):
                want, pending, lock_until = target(e), None, i + lock
                if e["kind"] == "modal":                         # read the card top to bottom while it is open
                    pending = {"kind": "modal-end", "r": e["r"], "t": t}
                    lock_until = i + lock // 2
            elif i < lock_until:
                pending = e
            else:
                want = target(e)
        if pending is not None and i >= lock_until:
            want, pending = target(pending), None
            if want[0] != SIDE_W or want[2] != COL_W:
                lock_until = i + lock // 2
        moved = max(abs(a - b) for a, b in zip(want, pan[1] if pan else cur)) > MIN_MOVE
        if moved and (i - held_from >= hold or i < lock_until):
            base = cur
            if abs(want[0] - base[0]) < 1 and abs(want[2] - base[2]) < 1:       # same column: pan up or down
                pan = (base, want, i)
            else:
                pan, cur = None, want
            held_from = i
        if pan:
            a, z, s = pan
            k = smooth(min(1.0, (i - s) / pan_n))
            cur = tuple(p + (q - p) * k for p, q in zip(a, z))     # type: ignore[assignment]
            if k >= 1:
                pan = None
        out.append(cur)
    return out


# ---------------------------------------------------------------- frames and encoding

EDGE_FADE = 0.16                   # a window that cuts through the stream fades out over this share of its width


def _render_frame(job: Tuple[str, Rect, str]) -> None:
    """One output frame: the camera window of a recorded frame, scaled to OUT_W x OUT_H. A window whose right edge
    cuts through the page (the sidebar shot) fades to white there, so no line of text ends in a hard cut."""
    from PIL import Image
    src, rect, dest = job
    im = Image.open(src)
    s = im.width / V_W
    x, y, w, h = rect
    out = im.convert("RGB").resize((OUT_W, OUT_H), Image.LANCZOS, box=(x * s, y * s, (x + w) * s, (y + h) * s))
    if x + w < V_W - 1 and x < SIDE_W - 1:
        fw = int(OUT_W * EDGE_FADE)
        ramp = Image.linear_gradient("L").rotate(-90, expand=True).resize((fw, OUT_H))   # 255 at the left, 0 at the right
        white = Image.new("RGB", (fw, OUT_H), (255, 255, 255))
        region = out.crop((OUT_W - fw, 0, OUT_W, OUT_H))
        out.paste(Image.composite(region, white, ramp), (OUT_W - fw, 0))
    out.save(dest, quality=95)


class Session:
    """A kept recording: frames, anchors, camera notes and what the office database says happened when."""

    def __init__(self, folder: Path):
        d = json.loads((folder / "session.json").read_text())
        self.frames = [(t, str(folder / "frames" / n)) for t, n in d["frames"]]
        self.times = [t for t, _ in self.frames]
        self.marks = d["marks"]
        self.scenes = {int(k): v for k, v in d["scenes"].items()}
        self.steps = d["steps"]
        self.cam = d["cam"]
        self.db = d.get("db", {"messages": [], "agents": []})
        self.t_start, self.t_end = d["t_start"], d["t_end"]

    def at(self, t: float) -> str:
        return self.frames[max(0, bisect.bisect_right(self.times, t) - 1)][1]

    def film(self, t0: float, t1: float, dest: Path, secs: Optional[float] = None, fixed: Optional[Rect] = None) -> float:
        """Wall time [t0, t1] through the camera into an MP4 of `secs` seconds (default: real time)."""
        n = max(2, int(round((secs if secs else t1 - t0) * FPS)))
        times = [t0 + (t1 - t0) * k / (n - 1) for k in range(n)]
        rects = track(self.cam, times, fixed)
        seq = Path(tempfile.mkdtemp(prefix="seq-"))
        try:
            jobs = [(self.at(t), r, str(seq / f"{i:06d}.jpg")) for i, (t, r) in enumerate(zip(times, rects))]
            with ProcessPoolExecutor(max_workers=min(6, os.cpu_count() or 2)) as ex:
                list(ex.map(_render_frame, jobs, chunksize=16))
            ffmpeg("-framerate", str(FPS), "-i", str(seq / "%06d.jpg"), "-vf", "format=yuv420p", "-c:v", "libx264",
                   "-crf", "20", "-preset", "medium", "-movflags", "+faststart", str(dest))
        finally:
            shutil.rmtree(seq, ignore_errors=True)
        return n / FPS

    def beats(self, t0: float, t1: float) -> List[Dict[str, Any]]:
        """What happens in [t0, t1], in seconds from t0. Names are unique per shot: a story step's id ("ask"), its
        kind ("post", "run", "click", ...), "agent" for a new agent in the sidebar, "dropin" for a member's
        drop-in, "msg" for any message; a repeat gets a number ("agent2", "post3")."""
        raw = []
        for s in self.steps:
            raw.append((s["t"], s["kind"], s.get("what", "")))
            if s.get("id"):
                raw.append((s["t"], s["id"], s.get("what", "")))
        for a in self.db["agents"]:
            raw.append((a["created"], "agent", a["name"]))
        for m in self.db["messages"]:
            raw.append((m["created"], "dropin" if m["watch"] else "msg", m["author_name"]))
        out, seen = [], {}
        for t, what, detail in sorted(raw):
            if t0 <= t <= t1:
                seen[what] = seen.get(what, 0) + 1
                name = what if seen[what] == 1 else f"{what}{seen[what]}"
                out.append({"t": round(t - t0, 3), "what": name, "detail": detail})
        return out


def to_gif(src: Path, dest: Path, width: int = 960, fps: int = 12, limit: int = GIF_MAX) -> None:
    """MP4 to an optimized GIF (one palette per clip); under the size limit it drops colours and fps first, then
    width, because the width is what keeps the text readable (the UI is mostly white and grey: 64 colours look clean)."""
    for w, r, colours in ((width, fps, 128), (width, 10, 96), (width, 10, 64), (width, 8, 64), (int(width * 0.92), 8, 64)):
        pal = dest.with_suffix(".png")
        flt = f"fps={r},scale={w}:-1:flags=lanczos"
        ffmpeg("-i", str(src), "-vf", f"{flt},palettegen=max_colors={colours}:stats_mode=diff", str(pal))
        ffmpeg("-i", str(src), "-i", str(pal), "-lavfi", f"{flt}[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle",
               str(dest))
        pal.unlink()
        if dest.stat().st_size <= limit:
            return
    raise RuntimeError(f"{dest.name} is {dest.stat().st_size} bytes, over {limit}")


def cut_clips(ses: Session, out: Path) -> None:
    """One README clip per clip mark: the camera follows the action, sped up to at most CLIP_MAX_S."""
    clips = out / "clips"
    clips.mkdir(parents=True, exist_ok=True)
    for name, (t0, t1) in ses.marks.items():
        secs = min(CLIP_MAX_S, t1 - t0)
        mp4 = clips / f"{name}.mp4"
        ses.film(t0, t1, mp4, secs)
        to_gif(mp4, clips / f"{name}.gif", width=960, fps=12, limit=CLIP_GIF_MAX)
        print(f"clip {name}: {t1 - t0:.0f} s at {(t1 - t0) / secs:.1f}x", flush=True)


def export_shots(ses: Session, folder: Path) -> None:
    """Real-time camera shots for the trailer (scripts/build_trailer.py): s1..s7 (one per scene), profiles (the
    org chart at the end), wide (the one establishing shot: the whole office at the end) and wide-start (the empty
    office), plus shots.json {name: {file, dur, beats: [{t, what, detail}]}}."""
    folder.mkdir(parents=True, exist_ok=True)
    prof = next(s["t"] for s in ses.steps if s["kind"] == "profile")
    end = next(s["t"] for s in ses.steps if s["kind"] == "end")
    start = next(s["t"] for s in ses.steps if s["kind"] == "start")
    spans: Dict[str, Tuple[float, float, Optional[Rect]]] = {f"s{n}": (a, min(b, prof), None) for n, (a, b) in sorted(ses.scenes.items())}
    spans["profiles"] = (prof, end, None)
    spans["wide"] = (end + 0.4, ses.t_end, window("wide"))
    spans["wide-start"] = (ses.t_start, start, window("wide"))
    index = {}
    for name, (t0, t1, fixed) in spans.items():
        dur = ses.film(t0, t1, folder / f"{name}.mp4", fixed=fixed)
        index[name] = {"file": f"{name}.mp4", "dur": round(dur, 3), "beats": ses.beats(t0, t1)}
        print(f"shot {name}: {dur:.1f} s, {len(index[name]['beats'])} beats", flush=True)
    (folder / "shots.json").write_text(json.dumps(index, indent=1))


def cut(ses: Session, out: Path, shots_dir: Optional[Path]) -> None:
    """Clips into out/clips, shots into shots_dir, then the trailer (scripts/build_trailer.py) into out/hero.*."""
    cut_clips(ses, out)
    tmp = None if shots_dir else Path(tempfile.mkdtemp(prefix="ymir-shots-"))
    folder = shots_dir or tmp
    try:
        export_shots(ses, folder)
        hero = ["--out", str(out)] if out != ASSETS else []
        subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "build_trailer.py"), str(folder), *hero],
                       check=True)
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def screenshots(out: Path) -> None:
    """Light, dark and phone screenshots of the seeded office (the story's end state)."""
    from playwright.sync_api import sync_playwright
    office = Office(seed=True)
    try:
        st = json.loads(urllib.request.urlopen(office.url + "api/state").read())
        ch = {c["name"]: c["msg_id"] for c in st["channels"]}
        d = out / "screenshots"
        d.mkdir(parents=True, exist_ok=True)
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page(viewport={"width": SHOT_W, "height": SHOT_H}, device_scale_factor=SHOT_DPR, color_scheme="light")
            fonts = font_script()

            def snap(page, theme: str, name: str) -> None:
                page.add_init_script(fonts)
                page.goto(office.url + f"?theme={theme}#c{ch[SCREENS[name]]}")
                page.evaluate("document.fonts.ready")
                page.wait_for_timeout(1500)
                page.screenshot(path=str(d / f"{name}.png"))

            snap(pg, "light", "light")
            snap(pg, "dark", "dark")
            pg.close()
            ph = b.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=3, is_mobile=True, has_touch=True)
            snap(ph, "light", "phone")
            b.close()
        for f in sorted(d.glob("*.png")):
            print(f"screenshot {f}", flush=True)
    finally:
        office.stop()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, default=ASSETS)
    ap.add_argument("--only", choices=("video", "shots"))
    ap.add_argument("--keep", type=Path, help="keep the raw recording (frames + session.json) in this folder")
    ap.add_argument("--from", dest="src", type=Path, help="cut clips, shots and the trailer from a kept recording; no new recording")
    ap.add_argument("--shots", type=Path, help="keep the trailer's real-time shots (s1..s7, profiles, wide + shots.json) here")
    a = ap.parse_args()
    if not shutil.which("ffmpeg") and a.only != "shots":
        sys.exit("ffmpeg is not on PATH")
    sys.path.insert(0, str(ROOT))
    if a.only != "video" and not a.src:
        screenshots(a.out)
    if a.only != "shots":
        if a.src:
            cut(Session(a.src), a.out, a.shots)
            return 0
        keep = a.keep or Path(tempfile.mkdtemp(prefix="ymir-raw-"))
        try:
            cut(Session(record(keep)), a.out, a.shots)
        finally:
            if not a.keep:
                shutil.rmtree(keep, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
