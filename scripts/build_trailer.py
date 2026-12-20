#!/usr/bin/env python3
"""Cut the trailer: title cards set in code, then a zoomed shot of `ymir demo`, then the next card, and so on, and
an end card with the name, one line and the install command. The cut lists live in scripts/trailer.json; the shots
come from `python scripts/record_demo.py --shots DIR` (one MP4 per scene plus shots.json with the beat times).

    python scripts/build_trailer.py SHOTS_DIR                      # the hero variant -> assets/hero.mp4 + hero.gif
    python scripts/build_trailer.py SHOTS_DIR --all --out DIR      # every variant -> DIR/<variant>.mp4 + .gif

Cards are HTML pages in headless Chromium (Playwright). Their motion runs on the Web Animations API, paused and
stepped one frame at a time, so every render is the same. The parts join with hard cuts; a card's text fades out
to the plain card colour before the cut, so no frame shows card text over the app.
"""
from __future__ import annotations

import argparse
import html
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent))
from record_demo import ASSETS, ffmpeg, to_gif  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CUTS = ROOT / "scripts" / "trailer.json"
FONTS = ROOT / "scripts" / "fonts"   # Inter and IBM Plex Mono (SIL Open Font License, files next to them)
HERO_GIF_MAX = 9_500_000          # GitHub shows README images under 10 MB
CARD_EXIT_MS = 250                # a card's text fades out over its last 250 ms, then a hard cut

THEMES = {
    "light": dict(bg="#f7f3ec", fg="#17181a", sub="#35373a", accent="#c2481b", chip="#17181a", code_bg="#efe9de"),
    "dark": dict(bg="#121315", fg="#f4f1ea", sub="#c9c4ba", accent="#f07a45", chip="#3a3c40", code_bg="#24262a"),
}

PAGE = """<!doctype html><html><head><meta charset="utf-8"><style>
@font-face{font-family:"Inter";src:url("%(inter)s") format("woff2");font-weight:100 900}
@font-face{font-family:"Plex Mono";src:url("%(mono)s") format("truetype");font-weight:500}
*{margin:0;box-sizing:border-box}
html,body{width:%(w)dpx;height:%(h)dpx;overflow:hidden;background:%(bg)s;color:%(fg)s;font-family:"Inter",sans-serif;
  font-optical-sizing:auto}
.c{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;
  text-align:center;padding:0 %(pad)dpx}
.k{font-size:%(ks)dpx;font-weight:600;letter-spacing:.01em;color:%(accent)s;margin-bottom:%(kg)dpx}
h1{font-size:%(fs)dpx;font-weight:700;letter-spacing:-.035em;line-height:1.04}
h1.end{font-size:%(es)dpx;letter-spacing:-.045em}
.w{display:inline-block;white-space:pre}
p{font-size:%(ls)dpx;color:%(sub)s;letter-spacing:-.01em;margin-top:%(lg)dpx}
code{margin-top:%(cg)dpx;font:500 %(cs)dpx/1 "Plex Mono",monospace;color:%(accent)s;background:%(code_bg)s;
  border-radius:%(cr)dpx;padding:%(cp)dpx %(cq)dpx}
.o{display:flex;gap:%(og)dpx;margin-top:%(om)dpx}
.o i{width:%(od)dpx;height:%(od)dpx;border-radius:%(orad)dpx;display:grid;place-items:center;font:650 %(of)dpx/1 "Inter";
  font-style:normal;color:#fff;background:%(chip)s}
.o i.new{background:%(accent)s}
</style></head><body><div class="c">%(body)s</div></body></html>"""


def words(text: str) -> str:
    return "".join(f'<span class="w">{html.escape(t)}{" " if i < len(text.split()) - 1 else ""}</span>'
                   for i, t in enumerate(text.split()))


def card_html(w: int, h: int, item: Dict[str, Any], cfg: Dict[str, Any], theme: str, before: int) -> str:
    """One card. `office` on a card shows that many agents as chips (the office so far); the ones added since the
    previous card (`before`) are in the accent colour and pop in after the words."""
    s = w / 1600
    end = cfg["end"]
    if item.get("end"):
        body = (f'<h1 class="end">{words(end["title"])}</h1><p class="rise">{html.escape(end["line"])}</p>'
                f'<code class="rise">{html.escape(end["install"])}</code>')
    else:
        kick = f'<div class="k rise">{html.escape(item["kicker"])}</div>' if item.get("kicker") else ""
        body = f'{kick}<h1>{words(item["card"])}</h1>'
        if item.get("office"):
            chips = "".join(f'<i class="{"new pop" if i >= before else ""}" title="{html.escape(n)}">{html.escape(n[0])}</i>'
                            for i, n in enumerate(cfg["agents"][:item["office"]]))
            body += f'<div class="o">{chips}</div>'
    return PAGE % dict(THEMES[theme], w=w, h=h, inter=(FONTS / "Inter-latin-opsz-var.woff2").as_uri(),
                       mono=(FONTS / "IBMPlexMono-Medium.ttf").as_uri(), pad=round(120 * s), fs=round(112 * s),
                       es=round(190 * s), ks=round(34 * s), kg=round(18 * s), ls=round(42 * s), lg=round(22 * s),
                       cs=round(28 * s), cg=round(40 * s), cr=round(12 * s), cp=round(16 * s), cq=round(24 * s),
                       og=round(14 * s), om=round(56 * s), od=round(56 * s), orad=round(16 * s), of=round(24 * s),
                       body=body)


# Words rise in one after another; the kicker, the end line and the install command follow; new agent chips pop in
# last. Times in ms.
ANIMATE = """([dur, exit]) => {
  const ease = 'cubic-bezier(.2,.8,.2,1)';
  if (exit) document.querySelector('.c').animate([{opacity: 1}, {opacity: 0}],
                                                 {duration: exit, delay: dur - exit, easing: 'ease-in', fill: 'both'});
  const ws = [...document.querySelectorAll('.w')];
  ws.forEach((el, i) => el.animate([{opacity: 0, transform: 'translateY(.35em)'}, {opacity: 1, transform: 'none'}],
                                   {duration: 420, delay: 80 + i * 90, easing: ease, fill: 'both'}));
  const after = 260 + ws.length * 90;
  const row = document.querySelector('.o');
  if (row) row.animate([{opacity: 0}, {opacity: 1}], {duration: 300, delay: 80, easing: ease, fill: 'both'});
  [...document.querySelectorAll('.rise')].forEach((el, i) =>
    el.animate([{opacity: 0, transform: 'translateY(14px)'}, {opacity: 1, transform: 'none'}],
               {duration: 480, delay: after + i * 220, easing: ease, fill: 'both'}));
  [...document.querySelectorAll('.pop')].forEach((el, i) =>
    el.animate([{opacity: 0, transform: 'scale(.4)'}, {opacity: 1, transform: 'scale(1.12)', offset: .7},
                {opacity: 1, transform: 'none'}], {duration: 360, delay: after + i * 110, easing: 'ease-out', fill: 'both'}));
  document.getAnimations().forEach(a => a.pause());
}"""


def render_card(browser, item: Dict[str, Any], cfg: Dict[str, Any], theme: str, before: int, dest: Path) -> float:
    w, h = cfg["size"]
    fps = cfg["fps"]
    dur = cfg["end"]["dur"] if item.get("end") else item["dur"]
    page = browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=1)
    src = dest.with_suffix(".html")                 # a file URL, so the page may load the font files
    src.write_text(card_html(w, h, item, cfg, theme, before))
    page.goto(src.as_uri())
    page.evaluate("document.fonts.ready")
    n = round(dur * fps)
    page.evaluate(ANIMATE, [n * 1000 / fps, 0 if item.get("end") else CARD_EXIT_MS])
    seq = Path(tempfile.mkdtemp(prefix="card-"))
    for i in range(n):
        page.evaluate("t => document.getAnimations().forEach(a => { a.currentTime = t; })", i * 1000 / fps)
        page.screenshot(path=str(seq / f"{i:05d}.png"))
    page.close()
    ffmpeg("-framerate", str(fps), "-i", str(seq / "%05d.png"), "-c:v", "libx264", "-crf", "16", "-preset", "medium",
           "-pix_fmt", "yuv420p", str(dest))
    shutil.rmtree(seq)
    return n / fps


def cut_shot(item: Dict[str, Any], shots: Dict[str, Any], shots_dir: Path, cfg: Dict[str, Any], dest: Path) -> float:
    w, h = cfg["size"]
    shot = shots[item["shot"]]
    if "beat" in item:
        times = [b["t"] for b in shot["beats"] if b["what"] == item["beat"]]
        nth = item.get("nth", 0)
        if len(times) <= nth:
            raise SystemExit(f"shot {item['shot']} has no beat {item['beat']!r} #{nth} "
                             f"(it has {sorted({b['what'] for b in shot['beats']})})")
        t0, t1 = times[nth] - item["pre"], times[nth] + item["post"]
    else:
        t0, t1 = item["from"], item["to"]
    t0, t1 = max(0.0, t0), min(float(shot["dur"]), t1)
    speed = float(item.get("speed", 1.0))
    vf = (f"setpts=(PTS-STARTPTS)/{speed},fps={cfg['fps']},scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos,"
          f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:white,format=yuv420p")
    ffmpeg("-ss", f"{t0:.3f}", "-to", f"{t1:.3f}", "-i", str(shots_dir / shot["file"]), "-an", "-vf", vf,
           "-c:v", "libx264", "-crf", "16", "-preset", "medium", str(dest))
    return probe(dest)


def probe(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return float(out)


def join(parts: List[Path], dest: Path) -> None:
    """Every part after the previous one, with hard cuts (all parts share size, frame rate and pixel format)."""
    args: List[str] = []
    for f in parts:
        args += ["-i", str(f)]
    streams = "".join(f"[{i}:v]" for i in range(len(parts)))
    ffmpeg(*args, "-filter_complex", f"{streams}concat=n={len(parts)}:v=1:a=0[v]", "-map", "[v]", "-c:v", "libx264",
           "-crf", "20", "-preset", "slow", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dest))


def build(name: str, cfg: Dict[str, Any], shots_dir: Path, mp4: Path, gif: Path, browser) -> float:
    shots = json.loads((shots_dir / "shots.json").read_text())
    tmp = Path(tempfile.mkdtemp(prefix=f"trailer-{name}-"))
    try:
        parts, office = [], 0
        theme = cfg.get("themes", {}).get(name, "light")
        for i, item in enumerate(cfg["variants"][name]):
            dest = tmp / f"{i:02d}.mp4"
            if "shot" in item:
                cut_shot(item, shots, shots_dir, cfg, dest)
            else:
                render_card(browser, item, cfg, theme, office, dest)
                office = item.get("office", office)
            parts.append(dest)
        join(parts, mp4)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    to_gif(mp4, gif, width=960, fps=12, limit=HERO_GIF_MAX)
    length = probe(mp4)
    print(f"{name}: {length:.1f} s -> {mp4} ({mp4.stat().st_size / 1e6:.1f} MB), {gif} ({gif.stat().st_size / 1e6:.1f} MB)",
          flush=True)
    return length


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("shots", type=Path, help="folder with shots.json and the shot MP4s (record_demo.py --shots)")
    ap.add_argument("--all", action="store_true", help="every variant in trailer.json, not only the hero")
    ap.add_argument("--variant", action="append", default=[], help="one variant by name (repeatable)")
    ap.add_argument("--out", type=Path, help="folder for <variant>.mp4/.gif (default: assets/hero.mp4 and hero.gif)")
    a = ap.parse_args()
    cfg = json.loads(CUTS.read_text())
    names = list(cfg["variants"]) if a.all else (a.variant or [cfg["hero"]])
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for name in names:
            if a.out:
                a.out.mkdir(parents=True, exist_ok=True)
                mp4, gif = a.out / f"{name}.mp4", a.out / f"{name}.gif"
            else:
                mp4, gif = ASSETS / "hero.mp4", ASSETS / "hero.gif"
            length = build(name, cfg, a.shots, mp4, gif, browser)
            if not 30 <= length <= 45:
                print(f"warning: {name} is {length:.1f} s, outside 30-45 s", file=sys.stderr)
        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
