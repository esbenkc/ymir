"""Render one EDL with Chromium and ffmpeg. See scripts/EDIT.md."""
import argparse
import base64
import json
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent


def validate(edit):
    holds = []
    start = 0
    for shot in edit["shots"]:
        assert shot["in"] == start and start % edit["beat"] == 0
        start = shot["out"]
        stop = start - (shot["transition"] or {"frames": 0})["frames"] // 2
        for event in shot["events"]:
            key = event["id"]
            if key == "tap":
                continue  # A press, not a new label.
            # Include the adjacent Scott, Owner Scott, Steve and Wait labels.
            extra = {"agent": 1, "channel": 2, "confirm": 1, "options": 1}
            words = len(event["text"].split()) + extra.get(key, 0)
            need = 30 + math.ceil(10.5 * words)
            end = stop
            if key == "options":
                end = next(e["frame"] for e in shot["events"] if e["id"] == "tap") - 18
            held = end - event["frame"] - 10
            assert held >= need, (key, held, need)
            holds.append(dict(event=key, words=words, start=event["frame"] + 10, end=end, need=need, held=held))
    assert start == edit["frames"]
    return holds


def render(edit, output):
    name = edit["id"]
    holds = validate(edit)
    output.mkdir(exist_ok=True, parents=True)
    audio = output / (name + ".wav")
    subprocess.run([sys.executable, HERE / "score.py", name, audio], check=True)
    movie = output / (name + ".mp4")
    temp = movie.with_suffix(".tmp.mp4")
    command = ["ffmpeg", "-loglevel", "error", "-y", "-f", "image2pipe", "-framerate", "30",
               "-vcodec", "mjpeg", "-i", "-", "-i", str(audio), "-c:v", "libx264", "-crf", "16",
               "-preset", "veryfast", "-threads", "4", "-pix_fmt", "yuv420p", "-c:a", "aac",
               "-b:a", "192k", "-movflags", "+faststart", str(temp)]
    tracking = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.goto((HERE / "stage.html").as_uri())
        page.evaluate("init()")
        page.evaluate("e=>window.edit=e", edit)
        with subprocess.Popen(command, stdin=subprocess.PIPE) as encoder:
            for f in range(edit["frames"]):
                pos, data = page.evaluate("f=>[paint([edit,f]),stage.toDataURL('image/jpeg',0.97)]", f)
                if pos:
                    tracking.append(pos)
                encoder.stdin.write(base64.b64decode(data.split(",")[1]))
                if f % 300 == 0:
                    print(name, f, flush=True)
        if encoder.returncode:
            raise RuntimeError("ffmpeg failed")
        browser.close()
    (output / (name + ".tracking.json")).write_text(json.dumps(tracking, indent=2))
    (output / (name + ".holds.json")).write_text(json.dumps(holds, indent=2))
    temp.replace(movie)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("id", choices=["a", "b", "c", "all"])
    parser.add_argument("output", type=Path)
    parser.add_argument("--hero", action="store_true", help="Write only hero.mp4 and hero.gif")
    args = parser.parse_args()
    if args.hero and args.id == "all":
        parser.error("choose one edit for --hero")
    for edit in json.loads((HERE / "edit.json").read_text())["variants"]:
        if args.id in (edit["id"], "all"):
            if not args.hero:
                render(edit, args.output)
                continue
            from record_demo import to_gif

            args.output.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                render(edit, folder)
                movie = folder / (args.id + ".mp4")
                to_gif(movie, folder / "hero.gif", width=800, fps=10)
                shutil.copyfile(movie, args.output / "hero.mp4")
                shutil.copyfile(folder / "hero.gif", args.output / "hero.gif")


if __name__ == "__main__":
    main()
