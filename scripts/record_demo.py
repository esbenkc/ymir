#!/usr/bin/env python3
"""Rebuild every demo asset from scratch: the hero GIF and MP4, one clip per feature, and light, dark and phone
screenshots. It plays ymir/demo/story.json through the real UI in headless Chromium (Playwright), against
`ymir demo --no-play` (mock driver, no network), and burns the story's captions in as small lower-thirds.

    pip install playwright && python -m playwright install chromium     # once; ffmpeg must be on PATH
    python scripts/record_demo.py                 # everything into assets/
    python scripts/record_demo.py --only shots    # screenshots only (fast)
    python scripts/record_demo.py --variants DIR  # also hero variants (pace, crop, ending) for picking one

Outputs (the README links these paths):
    assets/hero.gif, assets/hero.mp4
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
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
W, H, DPR = 1280, 800, 2
FPS = 30
TYPE_MS = 32                       # per character: readable, not slow
CLIP_MAX_S = 11.5                  # README clips: 5-12 s each, sped up when the moment is longer
GIF_MAX = 8_000_000                # under 8 MB as GitHub and the brief count it
END_HOLD_S = 3.0                   # the end card stays this long at normal speed, also in a sped-up hero

CAPTION_CSS = """
#rec-cap{position:fixed;left:50%;bottom:12px;transform:translateX(-50%);z-index:9999;max-width:min(760px,80vw);
  padding:9px 16px;border-radius:12px;background:rgba(20,20,23,.86);color:#f5f5f7;font:500 15px/1.35 -apple-system,
  BlinkMacSystemFont,"Inter",system-ui,sans-serif;letter-spacing:-.01em;box-shadow:0 8px 30px rgba(0,0,0,.18);
  opacity:0;transition:opacity .25s;pointer-events:none;text-align:center}
#rec-cap.on{opacity:1}
#rec-end{position:fixed;inset:0;z-index:10000;display:flex;flex-direction:column;align-items:center;justify-content:center;
  gap:14px;background:rgba(245,245,247,.94);color:#1d1d1f;font:600 34px/1.2 -apple-system,BlinkMacSystemFont,"Inter",
  system-ui,sans-serif;letter-spacing:-.02em;opacity:0;transition:opacity .6s}
#rec-end small{font-size:17px;font-weight:500;color:#6e6e73;letter-spacing:0}
#rec-end.on{opacity:1}
html{zoom:1.25}
:root{--side-w:210px;--pane-w:400px}
"""
# The recording shows the UI at 125 % with slimmer side columns, so the text stays readable when a clip is shown
# 800-1000 px wide (the screenshots stay at 100 %).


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
    """CDP screencast frames (JPEG at device pixels) with their timestamps; ffmpeg turns them into a video."""

    def __init__(self, page, out: Path):
        self.out = out
        self.out.mkdir(parents=True, exist_ok=True)
        self.frames: List[tuple] = []
        self.cdp = page.context.new_cdp_session(page)
        self.cdp.on("Page.screencastFrame", self._frame)

    def _frame(self, e: Dict[str, Any]) -> None:
        n = len(self.frames)
        path = self.out / f"f{n:06d}.jpg"
        path.write_bytes(base64.b64decode(e["data"]))
        self.frames.append((e["metadata"]["timestamp"], path))
        self.cdp.send("Page.screencastFrameAck", {"sessionId": e["sessionId"]})

    def start(self) -> None:
        self.cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 92, "maxWidth": W * DPR, "maxHeight": H * DPR,
                                                "everyNthFrame": 1})

    def stop(self) -> None:
        self.cdp.send("Page.stopScreencast")

    def still(self, page) -> None:
        """A screenshot as a frame now: a fading overlay may send no screencast frame of its final state."""
        path = self.out / f"still{len(self.frames):06d}.jpg"
        page.screenshot(path=str(path), type="jpeg", quality=92)
        self.frames.append((time.time(), path))

    def render(self, dest: Path, parts: List[tuple], crop: Optional[str] = None) -> None:
        """Wall-time parts [(t0, t1, speed), ...] into an H.264 MP4 at exactly FPS: each output frame shows the newest
        captured frame at its moment (a concat list of short durations rounds each still up to 1/25 s and stretches
        fast parts, so the frames are laid out one by one instead)."""
        self.frames.sort(key=lambda f: f[0])          # a still's wall time may land between screencast timestamps
        times = [t for t, _ in self.frames]
        seq = Path(tempfile.mkdtemp(prefix="seq-", dir=self.out))
        n = 0
        for t0, t1, speed in parts:
            k = 0
            while True:
                t = t0 + k * speed / FPS
                if t > t1:
                    break
                i = max(0, bisect.bisect_right(times, t) - 1)
                os.symlink(self.frames[i][1], seq / f"{n:06d}.jpg")
                n += 1
                k += 1
        if not n:
            raise RuntimeError(f"no frames for {dest.name}")
        vf = [f"scale={W * DPR}:{H * DPR}:force_original_aspect_ratio=decrease", f"pad={W * DPR}:{H * DPR}:(ow-iw)/2:(oh-ih)/2:white"]
        if crop:
            vf.append(f"crop={crop}")
        vf.append("format=yuv420p")
        ffmpeg("-framerate", str(FPS), "-i", str(seq / "%06d.jpg"), "-vf", ",".join(vf), "-c:v", "libx264", "-crf", "20",
               "-preset", "medium", "-movflags", "+faststart", str(dest))
        shutil.rmtree(seq)


def to_gif(src: Path, dest: Path, width: int = 960, fps: int = 12, limit: int = GIF_MAX) -> None:
    """MP4 to an optimized GIF (one palette per clip); under the size limit it drops colours and fps first, then
    width, because the width is what keeps the text readable (the UI is mostly white and grey: 64 colours look clean)."""
    for w, r, colours in ((width, fps, 128), (width, 10, 64), (width, 8, 64), (int(width * 0.85), 8, 64), (720, 7, 64)):
        pal = dest.with_suffix(".png")
        flt = f"fps={r},scale={w}:-1:flags=lanczos"
        ffmpeg("-i", str(src), "-vf", f"{flt},palettegen=max_colors={colours}:stats_mode=diff", str(pal))
        ffmpeg("-i", str(src), "-i", str(pal), "-lavfi", f"{flt}[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle",
               str(dest))
        pal.unlink()
        if dest.stat().st_size <= limit:
            return
    raise RuntimeError(f"{dest.name} is {dest.stat().st_size} bytes, over {limit}")


class Recorder:
    """Plays the story's user steps through the UI (the demo Player's hooks) and marks scene times."""

    def __init__(self, page, office: Office, story: Dict[str, Any], cast: "Screencast"):
        from ymir.demo import Player
        self.page = page
        self.office = office
        self.story = story
        self.cast = cast
        self.marks: Dict[str, List[float]] = {}         # clip name -> [start, end] wall times
        self.scenes: Dict[int, List[float]] = {}
        self.t_card = 0.0                               # when the end card is up
        self.player = Player(office.url, office.home, story, pace=1.0, log=lambda s: print(s, flush=True), hooks={
            "scene": self.scene, "post": self.post, "run": self.run, "click": self.click, "react": self.react,
            "secret": self.secret, "widget_send": self.widget_send, "compact": self.compact, "pause": self.pause,
            "sleep": lambda s: self.page.wait_for_timeout(max(1, int(s * 1000)))})

    # -- page helpers

    def go(self, h: str) -> None:
        self.page.evaluate("h => { if (location.hash !== h) location.hash = h; }", h)
        self.page.wait_for_timeout(700)

    def caption(self, text: Optional[str]) -> None:
        self.page.evaluate("""t => {
            let el = document.getElementById('rec-cap');
            if (!el) { el = document.createElement('div'); el.id = 'rec-cap'; document.body.append(el); }
            if (t) { el.textContent = t; el.classList.add('on'); } else el.classList.remove('on');
        }""", text or "")

    def end_card(self, title: str, sub: str) -> None:
        self.page.evaluate("""([t, s]) => {
            const el = document.createElement('div'); el.id = 'rec-end';
            el.innerHTML = '<div></div><small></small>';
            el.firstChild.textContent = t; el.lastChild.textContent = s;
            document.body.append(el); requestAnimationFrame(() => el.classList.add('on'));
        }""", [title, sub])

    def newest_mine(self) -> int:
        with sqlite3.connect(f"file:{self.office.home / 'ymir.db'}?mode=ro", uri=True) as c:
            return int(c.execute("SELECT MAX(id) FROM messages WHERE author='you'").fetchone()[0])

    def type_into(self, sel: str, text: str) -> None:
        self.page.click(sel)
        self.page.keyboard.type(text, delay=TYPE_MS)
        self.page.wait_for_timeout(250)
        self.page.keyboard.press("Enter")

    def at_message(self, mid: int) -> None:
        self.go(f"#m{mid}")
        self.page.wait_for_selector(f'.msg[data-id="{mid}"]', timeout=10000)
        self.page.wait_for_timeout(400)

    # -- hooks

    def start_clip(self, name: Optional[str]) -> None:
        now = time.time()
        for m in self.marks.values():
            if len(m) == 1:
                m.append(now)
        if name:
            self.marks[name] = [now]

    def scene(self, sc: Dict[str, Any]) -> None:
        now = time.time()
        for s in self.scenes.values():
            if len(s) == 1:
                s.append(now)
        self.scenes[sc["n"]] = [now]
        self.start_clip(sc.get("clip"))

    def step_caption(self, st: Dict[str, Any]) -> None:
        if st.get("clip"):
            self.start_clip(st["clip"])
        if st.get("caption"):
            self.caption(st["caption"])

    def post(self, st: Dict[str, Any]) -> int:
        self.step_caption(st)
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
        self.step_caption(st)
        a = next(x for x in self.player.api("state")["agents"] if x["handle"] == st["run"])
        if a.get("home_msg_id"):
            self.go(f"#c{a['home_msg_id']}")
        self.page.wait_for_timeout(600)
        self.player.do_run(st)

    def click(self, st: Dict[str, Any]) -> None:
        self.step_caption(st)
        m = self.player.latest(st["from"], lambda m: any(a.get("label") == st["click"] for a in m.get("actions") or []))
        self.at_message(m["id"])
        self.page.wait_for_timeout(900)
        self.page.locator(f'.msg[data-id="{m["id"]}"] .m-acts button', has_text=st["click"]).first.click()

    def react(self, st: Dict[str, Any]) -> None:
        self.step_caption(st)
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
        self.page.wait_for_timeout(800)

    def secret(self, st: Dict[str, Any]) -> None:
        self.step_caption(st)
        m = self.player.latest(st["from"], lambda m: "```secret" in (m.get("text") or ""))
        self.at_message(m["id"])
        box = self.page.locator(f'.msg[data-id="{m["id"]}"] .sec').first
        box.locator(".sec-in").click()
        self.page.keyboard.type(st["secret"], delay=12)
        self.page.wait_for_timeout(400)
        box.locator(".sec-save").click()

    def widget_send(self, st: Dict[str, Any]) -> None:
        self.step_caption(st)
        m = self.player.latest(st["from"], lambda m: "```widget" in (m.get("text") or ""))
        self.at_message(m["id"])
        frame = self.page.frame_locator(f'.msg[data-id="{m["id"]}"] iframe.wg-f')
        self.page.wait_for_timeout(700)
        # A click by coordinates misses inside an iframe of a zoomed page (Chromium hit-tests the unzoomed box), so
        # the button is pressed through the frame's own DOM, as a tap would.
        frame.locator("button.primary").evaluate("b => b.click()")
        self.page.wait_for_timeout(900)
        self.page.locator(f'.msg[data-id="{m["id"]}"] .wg-ask button', has_text="Send").click()

    def compact(self, st: Dict[str, Any]) -> None:
        self.step_caption(st)
        self.player.do_compact(st)

    def pause(self, st: Dict[str, Any]) -> None:
        if st.get("caption"):
            self.caption(st["caption"])

    def play(self) -> None:
        self.go("#general")
        self.page.wait_for_timeout(1200)
        self.player.play()
        self.start_clip(None)                            # the last clip ends with the story; the rest is the hero's
        self.profiles()
        self.go("#general")                              # the whole office, the sidebar full of what grew
        self.page.wait_for_timeout(1800)
        self.caption(None)
        self.page.wait_for_timeout(600)
        self.end_card("Nobody configured this. It grew.", "Ymir: an office for you and your agents")
        self.page.wait_for_timeout(900)
        self.cast.still(self.page)
        self.t_card = time.time()
        self.page.wait_for_timeout(int(END_HOLD_S * 1000))
        self.start_clip(None)
        self.scenes[max(self.scenes)].append(time.time())

    def profiles(self) -> None:
        """The org chart at the end: profile cards of agents that grew out of use (charter, schedule, access, work)."""
        self.caption("Every agent has a profile: its job, its schedule, its access, its work")
        for handle, channel in (("juno", "launch-lisbon"), ("pip", "signups")):
            self.go(f"#c{self.player.channel_id(channel)}")
            # the first message of a group carries the avatar (.cont rows hide theirs)
            av = self.page.locator(f'.msg:not(.cont) .av.pf-open[title^="{handle.capitalize()}"]').last
            av.click(timeout=10000)
            self.page.wait_for_selector("#profile:not([hidden]) .pf-name", timeout=10000)
            self.page.wait_for_timeout(2600)
            self.page.keyboard.press("Escape")
            self.page.wait_for_timeout(400)


def record(out: Path, variants: Optional[Path]) -> None:
    from playwright.sync_api import sync_playwright
    story = json.loads((ROOT / "ymir" / "demo" / "story.json").read_text())
    office = Office()
    os.environ["YMIR_HOME"] = str(office.home)          # the Player's run and compact steps use this office,
    os.environ["YMIR_DRIVER"] = "mock"                  # and the compaction summary comes from the mock, never a model
    os.environ["YMIR_MOCK_SPEED"] = "0"
    frames = Path(tempfile.mkdtemp(prefix="ymir-frames-"))
    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            page = b.new_page(viewport={"width": W, "height": H}, device_scale_factor=DPR, color_scheme="light")
            page.goto(office.url + "?theme=light#general")
            page.add_style_tag(content=CAPTION_CSS)
            page.wait_for_timeout(1000)
            cast = Screencast(page, frames)
            cast.start()
            t_start = time.time()
            rec = Recorder(page, office, story, cast)
            rec.play()
            t_end = time.time()
            cast.stop()
            b.close()
        clips = out / "clips"
        clips.mkdir(parents=True, exist_ok=True)
        for name, (t0, t1) in rec.marks.items():
            speed = max(1.0, (t1 - t0) / CLIP_MAX_S)
            mp4 = clips / f"{name}.mp4"
            cast.render(mp4, [(t0, t1, speed)])
            to_gif(mp4, clips / f"{name}.gif", width=1024, fps=12, limit=4 * 1024 * 1024)
            print(f"clip {name}: {t1 - t0:.0f} s at {speed:.1f}x", flush=True)
        card = rec.t_card
        fast = lambda a, z, target: (a, z, max(1.0, (z - a) / target))   # noqa: E731
        hold = (card, t_end, 1.0)                                         # the end card at normal speed
        hero = out / "hero.mp4"
        cast.render(hero, [fast(t_start, card, 52), hold])
        to_gif(hero, out / "hero.gif", width=960, fps=12)
        print(f"hero: {t_end - t_start:.0f} s story -> {hero}", flush=True)
        if variants:
            variants.mkdir(parents=True, exist_ok=True)
            grow_end, t7 = rec.scenes[4][1], rec.scenes[7][0]
            plan = {
                "a-full-story": ([fast(t_start, card, 52), hold], None),
                "b-grow-then-weeks": ([fast(t_start, grow_end, 30), fast(t7, card, 10), hold], None),
                "c-slow-first-agent": ([(rec.scenes[2][0], rec.scenes[2][1], 1.0), fast(t7, card, 8), hold], None),
                "d-tight-crop": ([fast(t_start, card, 52), hold], f"{W * DPR - 525}:{H * DPR - 260}:525:0"),
            }
            for name, (parts, crop) in plan.items():
                mp4 = variants / f"{name}.mp4"
                cast.render(mp4, parts, crop=crop)
                to_gif(mp4, variants / f"{name}.gif", width=960, fps=12)
                print(f"variant {name}: {mp4}", flush=True)
    finally:
        office.stop()
        shutil.rmtree(frames, ignore_errors=True)


def shots(out: Path) -> None:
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
            pg = b.new_page(viewport={"width": W, "height": H}, device_scale_factor=DPR, color_scheme="light")
            pg.goto(office.url + f"?theme=light#c{ch['launch-lisbon']}")
            pg.wait_for_timeout(1500)
            pg.screenshot(path=str(d / "light.png"))
            pg.goto(office.url + f"?theme=dark#c{ch['signups']}")
            pg.wait_for_timeout(1500)
            pg.screenshot(path=str(d / "dark.png"))
            pg.close()
            ph = b.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=3, is_mobile=True, has_touch=True)
            ph.goto(office.url + f"?theme=light#c{ch['newsletter']}")
            ph.wait_for_timeout(1500)
            ph.screenshot(path=str(d / "phone.png"))
            b.close()
        for f in sorted(d.glob("*.png")):
            print(f"screenshot {f}", flush=True)
    finally:
        office.stop()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, default=ASSETS)
    ap.add_argument("--only", choices=("video", "shots"))
    ap.add_argument("--variants", type=Path, help="also write hero variants (pace, crop, ending) into this folder")
    a = ap.parse_args()
    if not shutil.which("ffmpeg") and a.only != "shots":
        sys.exit("ffmpeg is not on PATH")
    sys.path.insert(0, str(ROOT))
    if a.only != "video":
        shots(a.out)
    if a.only != "shots":
        record(a.out, a.variants)
    return 0


if __name__ == "__main__":
    sys.exit(main())
