"""Synthesize all sound from edit.json. Run python3 scripts/score.py a a.wav.

Requires NumPy and ffmpeg. Times are seconds after conversion from EDL frames.
"""
import json
import math
import re
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

RATE = 48000
TAU = 2 * math.pi
EDL = json.loads(Path(__file__).with_name("edit.json").read_text())
# Dmaj9, Bm9, Gmaj9, Asus, D6/9. Common tones bind the scene changes.
VOICES = [(38, 57, 61, 64, 66, 69), (35, 57, 62, 66, 69, 73),
          (31, 55, 59, 62, 66, 69), (33, 57, 62, 64, 67, 71),
          (38, 54, 57, 64, 69, 74)]


def timebase(seconds):
    return np.arange(round(seconds * RATE)) / RATE


def synth(edit):
    rng = np.random.default_rng(2005)
    length = edit["frames"] / EDL["fps"]
    beat = edit["beat"] / EDL["fps"]
    music, air, ui = np.zeros((3, round(length * RATE), 2), dtype=np.float32)
    drive = edit["score"] == "drive"
    quiet = edit["score"] == "air"

    def add(bus, at, samples, gain, pan=0):
        i = round(at * RATE)
        if i >= len(bus):
            return
        assert i >= 0
        n = min(len(samples), len(bus) - i)
        for side in (0, 1):
            bus[i:i+n, side] += samples[:n] * gain * math.sqrt(1 + (2*side-1)*pan)

    def note(bus, at, midi, duration, level, pan=0, attack=.006, sustain=False):
        t = timebase(duration)
        phase = TAU * 440 * 2**((midi-69)/12) * t
        if sustain:
            body = .55*np.sin(phase) + .45*np.sin(phase*1.003)
            body += .14*np.sin(phase*2)
            env = np.sin(np.pi*t/duration)**1.5
        else:
            # A short, slightly inharmonic strike over a long wooden body.
            body = np.sin(phase) + .24*np.sin(2.003*phase)*np.exp(-7*t)
            body += .16*np.sin(4.18*phase)*np.exp(-28*t)
            env = np.exp(-4.7*t/duration)
        env *= np.minimum(1, t/attack) * np.minimum(1, (duration-t)/.008)
        add(bus, at, body*env, level, pan)

    def breath(bus, at, seconds, gain, width, pan=0, apex=.55):
        t = timebase(seconds)
        noise = rng.normal(size=len(t))
        def smooth(n):
            return np.convolve(noise, np.ones(n)/n, mode="same")
        body = smooth(width) - smooth(4*width)
        x = t/seconds
        env = np.where(x < apex, x/apex, (1-x)/(1-apex))
        add(bus, at, body*np.sin(env*np.pi/2)**2, gain, pan)

    def kick(at, level):
        t = timebase(.31)
        phase = TAU*(55*t + 2.4*(1-np.exp(-42*t)))
        add(music, at, np.sin(phase)*np.exp(-18*t)*np.minimum(1,t/.003), level)

    for i, shot in enumerate(edit["shots"]):
        start, end = (shot[k]/EDL["fps"] for k in ("in", "out"))
        chord = VOICES[i]
        last = i == len(VOICES)-1
        for b in range(round((end-start)/beat)):
            at = start + b*beat
            if last and at > end-3:
                break
            if b % 4 == 0:
                for j, pitch in enumerate(chord[1:4]):
                    note(music, at, pitch, 5.8*beat, .044 if quiet else .032,
                         (j-1)*.5, sustain=True)
                note(music, at, chord[0], 3.8*beat, .095, attack=.033)
            if drive and not last:
                if b % 4 in (0, 2):
                    kick(at, .107)
                if b % 4 == 3:
                    breath(music, at, .115, .065, 5, .22, .08)
                breath(music, at+.52*beat, .069, .036, 2, -.24, .12)
                if b % 4 == 2:
                    note(music, at+.5*beat, chord[0]+12, .34, .074)
            elif not quiet and not last and b % 4 == 0:
                kick(at, .082)
            # Leave holes in the phrase for the voices of the controls.
            pattern = (1, 3, 4, 2, 0, 3, 5, 4)
            degree = pattern[b % 8]
            if degree and (not quiet or b % 4 == 2):
                note(music, at, chord[degree], beat*2.5, .056, (-1)**b*.32)
            if not quiet and b % 8 in (1, 5):
                note(music, at+.5*beat, chord[3]+12, beat*1.3, .029, .42)

        tr = shot["transition"]
        if tr:
            lead, tail = tr["lead_ms"]/1000, tr["tail_ms"]/1000
            breath(air, end-lead, lead+tail, .074 if quiet else .135,
                   32, -.17, lead/(lead+tail))
            note(air, end-.18, VOICES[i+1][3], .48, .046, .24, .12)
            note(air, end, VOICES[i+1][0]+12, .085, .075)
            note(air, end, chord[4], tail, .038, -.2)

        for event in shot["events"]:
            at, cue = event["frame"]/EDL["fps"], event["sound"]
            if cue == "tap":
                # Carve a half-beat hole before the decision.
                t = timebase(length)
                hole = np.clip(np.minimum((t-at+beat*.58)/.055, (at+.26-t)/.16), 0, 1)
                music *= (1-.82*hole[:, None])
            if cue in ("tick", "send", "tap"):
                breath(ui, at, .024, .135 if cue == "tap" else .066, 5, 0, .1)
                note(ui, at, 81 if cue == "tap" else 74, .058, .105, attack=.001)
                if cue == "send":
                    note(ui, at+.023, 81, .13, .058, .14)
            elif cue in ("ping", "resolve", "soft"):
                note(ui, at, chord[3]+12, .23, .055 if cue == "soft" else .089, -.1)
                if cue == "resolve":
                    note(ui, at+.065, chord[5]+12, .36, .081, .16)
            elif cue == "chord":
                for j, pitch in enumerate(chord[1:]):
                    note(ui, at+.055*j, pitch+12, 2.7, .049, (j-2)*.25)
            else:
                raise ValueError(cue)
            lo, hi = round((at-.04)*RATE), round((at+.18)*RATE)
            music[lo:hi] *= np.interp(np.arange(hi-lo)/RATE,
                                      [0,.04,.085,.22], [1,.63,.63,1])[:, None]

    mix = music + air + ui
    for delay, level in ((.083,.092), (.177,.058), (.283,.04)):
        n = round(delay*RATE)
        mix[n:] += level*mix[:-n, ::-1]
    mix[-2*RATE:] *= np.linspace(1,0,2*RATE)[:, None]**2
    return .29 * np.tanh(mix / .29) if drive else mix


def export(mix, path, ceiling):
    # Measure integrated loudness, then use one fixed gain to preserve dynamics.
    result = subprocess.run(["ffmpeg", "-hide_banner", "-f", "f32le", "-ar", str(RATE),
                             "-ac", "2", "-i", "-", "-af", "loudnorm=print_format=json",
                             "-f", "null", "-"], input=mix.astype("<f4").tobytes(),
                            stderr=subprocess.PIPE, check=True)
    stats = json.loads(re.search(rb'\{[^{}]*"input_i"[^{}]*\}', result.stderr).group())
    gain = min(-16-float(stats["input_i"]), ceiling-float(stats["input_tp"]))
    mix *= 10**(gain/20)
    assert np.max(abs(mix)) < 1
    print(path, stats["input_i"], stats["input_tp"], "gain dB", gain)
    with wave.open(str(path), "wb") as target:
        target.setparams((2, 2, RATE, 0, "NONE", ""))
        target.writeframes(np.rint(mix*32767).astype("<i2").tobytes())


if __name__ == "__main__":
    variant = next(v for v in EDL["variants"] if v["id"] == sys.argv[1])
    export(synth(variant), sys.argv[2], -2.83 if variant["score"] == "drive" else -1.8)
