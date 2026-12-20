"""Check a decoded edit. python3 scripts/inspect_edit.py a path/to/a.mp4

Needs NumPy, OpenCV and ffmpeg. Saves evidence beside the input.
"""
import json
import subprocess
import sys
from pathlib import Path

import cv2 as cv
import numpy as np


def analyze(key, path):
    doc = json.loads(Path(__file__).with_name("edit.json").read_text())
    edit = next(v for v in doc["variants"] if v["id"] == key)
    fps = doc["fps"]
    output = path.with_suffix("")
    cap = cv.VideoCapture(str(path))
    assert cap.get(cv.CAP_PROP_FPS) == fps
    cmd = ["ffmpeg", "-loglevel", "error", "-i", str(path)]
    audio = np.frombuffer(subprocess.check_output(cmd + [
        "-ar", "48000", "-ac", "1", "-f", "f32le", "-"]), "<f4")
    spf = 48000 // fps
    assert abs(len(audio) - edit["frames"]*spf) <= 1024
    loud = subprocess.run(cmd + ["-loglevel", "info", "-af", "loudnorm=print_format=json",
                                 "-f", "null", "-"], stderr=subprocess.PIPE, check=True)
    stats = json.loads(loud.stderr[loud.stderr.rfind(b"{"):loud.stderr.rfind(b"}")+1])
    cuts = {shot["out"]: shot["transition"] for shot in edit["shots"][:-1]}
    frames = {}
    needed = {k+d for k in cuts for d in range(-6, 6)}
    samples = {round(n*fps/4) for n in range((edit["frames"]*4+fps-1)//fps)}
    sheet = np.zeros((((len(samples)+9)//10)*140,2240,3), np.uint8)
    j = 0
    for f in range(edit["frames"]):
        ok, img = cap.read()
        assert ok and img.shape[:2] == (1000, 1600)
        if f in needed:
            frames[f] = img
        if f in samples:
            y, x = 140*(j//10), 224*(j%10)
            tile = cv.resize(img, (224,140), interpolation=cv.INTER_AREA)
            cv.putText(tile, str(f), (3,136), 0, .34, (120,200,220), 1, cv.LINE_AA)
            sheet[y:y+140,x:x+224] = tile
            j += 1
    assert not cap.read()[0]
    cap.release()
    assert cv.imwrite(f"{output}-sheet.jpg", sheet)
    report = dict(frames=edit["frames"], samples=j, loudness=stats, cuts=[])
    for index, (k,tr) in enumerate(cuts.items(), 1):
        strip = np.zeros((460,3072,3), np.uint8)
        # Register the same badge interior against every decoded frame.
        # The search window includes 150 px of freedom in both directions.
        template = frames[k][395:465,662:958]
        centers, confidence = [], []
        for i, f in enumerate(range(k-6,k+6)):
            img = frames[f]
            region = img[245:615,512:1108]
            match = cv.matchTemplate(region, template, cv.TM_CCOEFF_NORMED)
            _, value, _, (x,y) = cv.minMaxLoc(match)
            centers.append([660+x,280+y])
            confidence.append(round(value, 4))
            col = i*256
            strip[32:192,col:col+256] = cv.resize(img,(256,160),interpolation=cv.INTER_AREA)
            strip[202:362,col:col+256] = cv.resize(img[230:630,490:1130],
                                                    (256,160),interpolation=cv.INTER_AREA)
            cv.putText(strip,str(f),(col+8,23),0,.65,(210,210,210),1,cv.LINE_AA)
        clip = audio[(k-6)*spf:(k+6)*spf]
        for x in range(3072):
            s = clip[x*len(clip)//3072:(x+1)*len(clip)//3072]
            cv.line(strip,(x,410-round(47*s.max())),(x,410-round(47*s.min())),(203,208,96))
        cv.line(strip,(1536,0),(1536,459),(45,140,250),2)
        assert cv.imwrite(f"{output}-cut{index}.jpg",strip)
        delta = np.diff(centers,axis=0)
        rms = [round(10*np.log10(max(1e-12,float((seg**2).mean()))),2)
               for seg in np.split(clip[3*spf:9*spf],2)]
        v = [tr["vx"],tr["vy"]]
        ok = bool(np.max(abs(delta[2:10]-v)) <= 1 and min(confidence) > .9)
        report["cuts"].append(dict(frame=k,target=v,centers=centers,delta=delta.tolist(),
                                   confidence=confidence,rms=rms,matched=ok))
        print(k, v, delta[4:7].tolist(), min(confidence), rms, ok)
    Path(f"{output}-proof.json").write_text(json.dumps(report,indent=2)+"\n")
    print(key,j,stats["input_i"],stats["input_tp"])
    assert all(c["matched"] for c in report["cuts"])
    assert abs(float(stats["input_i"])+16)<=1 and float(stats["input_tp"])<=-1


if __name__ == "__main__":
    analyze(sys.argv[1], Path(sys.argv[2]))
