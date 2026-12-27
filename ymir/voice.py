"""Optional voice input: dictation into the composer. Off unless YMIR_WHISPER_URL is set.

transcribe(conn_factory, audio_bytes) -> {raw, text, target, said, cleaned, ms}
1. ffmpeg (when on PATH): any browser recording (webm/opus, mp4/aac) -> 16 kHz mono wav, and a silence check. Without
   ffmpeg the recording goes to the server as it is (whisper.cpp's server needs `--convert` for that).
2. The whisper server at YMIR_WHISPER_URL (a whisper.cpp `whisper-server` /inference endpoint, multipart form with
   `file`, `response_format=text`). The prompt carries the names of recent threads and agents, so they are heard
   right.
3. Optional cleanup by an OpenAI-compatible chat endpoint at YMIR_VOICE_LLM_URL (e.g. a local llama-server):
   removes filler words, fixes punctuation. Guard: if the cleaned text is much shorter or longer, the raw is kept.
4. Routing: a leading "in the <name> thread, ..." is matched against the user's threads (find.threads + fuzzy match
   on titles). target = {id, title, score} or None. The text is kept whole.
Audio never goes anywhere but the configured URLs.
"""
from __future__ import annotations

import difflib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List

from . import osdep

log = logging.getLogger("ymir.voice")
MAX_AUDIO = 25 * 1024 * 1024
SILENT_PEAK = 60                                       # of 32768; a quiet room with a live mic is in the hundreds

CLEAN_SYS = ("You clean up a dictation. Remove filler words (um, uh, like, you know) and words repeated by accident. "
             "Fix punctuation, capitalisation and obvious mishearings. Keep the language, the wording, the names and "
             "the meaning. Add nothing, translate nothing, do not answer the content. Reply with the cleaned text "
             "only.")

ROUTE = re.compile(
    r"^\s*(?:(?:um+|uh+|okay|ok|so|hey|and)[,.\s]+)*in\s+(?:the\s+)?"
    r"(?P<name>[#\w][\w\s\-#/.]{0,40}?)[\s\-]*"
    r"(?:thread|channel)\b[\s,:.\-]*", re.I)
# Whisper's known inventions on silence or noise: subtitle credits from its training data.
CREDITS = re.compile(r"^\W*(subtitles by|thanks for watching|transcribed by|amara\.org)\b.{0,60}$", re.I)


class Silent(Exception):
    """The recording has no sound in it (the microphone gave zeros)."""


def whisper_url() -> str:
    url = (os.environ.get("YMIR_WHISPER_URL") or "").strip()
    if desktop():
        from urllib.parse import urlsplit
        if urlsplit(url).hostname not in ("127.0.0.1", "::1"):
            return ""
    return url


def llm_url() -> str:
    return (os.environ.get("YMIR_VOICE_LLM_URL") or "").strip()


def desktop():
    return os.environ.get("YMIR_DESKTOP") == "1"


def enabled() -> bool:
    from . import local_voice
    if whisper_url():
        return True
    return desktop() and local_voice.model().status()["phase"] == "ready"


def _run(cmd: List[str], timeout: int) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                       **osdep.QUIET)
    if r.returncode != 0:
        raise RuntimeError(f"{Path(cmd[0]).name} exit {r.returncode}: {r.stderr[-300:]}")
    return r.stdout


def _post(url: str, body: bytes, ctype: str, timeout: float) -> bytes:
    import urllib.request
    req = urllib.request.Request(url, data=body, headers={"Content-Type": ctype}, method="POST")
    if desktop():
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args):
                return None
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(req, timeout=timeout) as r:
            return r.read()
    with urllib.request.urlopen(req, timeout=timeout, context=osdep.tls_context()) as r:
        return r.read()


def _whisper_server(audio: bytes, name: str, ctype: str, hints: str) -> str:
    b = uuid.uuid4().hex
    parts = []
    for k, v in (("response_format", "text"), ("temperature", "0"), ("prompt", hints[:600])):
        if v:
            parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
                 f'Content-Type: {ctype}\r\n\r\n'.encode() + audio + b"\r\n")
    parts.append(f"--{b}--\r\n".encode())
    return _post(whisper_url(), b"".join(parts), f"multipart/form-data; boundary={b}", 120).decode("utf-8", "replace")


def _credits(text: str) -> str:
    return "" if CREDITS.match(text) else text


def peak(wav: Path):
    """(largest absolute sample, seconds) of a 16-bit mono wav."""
    import array
    import wave
    with wave.open(str(wav), "rb") as w:
        n, rate = w.getnframes(), w.getframerate() or 16000
        a = array.array("h")
        a.frombytes(w.readframes(n))
    return (max(max(a), -min(a)) if a else 0), n / rate


def whisper(data: bytes, hints: str = "") -> str:
    if desktop() and not whisper_url():
        from . import local_voice
        model = local_voice.model()
        if model.status()["phase"] != "ready":
            raise RuntimeError("Model unavailable")
        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "input.wav"
            wav.write_bytes(data)
            if peak(wav)[0] < SILENT_PEAK:
                raise Silent("No sound")
            return _credits(_run([str(local_voice.cli()), "-m", str(model.path), "-l", "auto",
                                  "-nt", "-np", "-f", str(wav)], 180).strip())
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return _credits(re.sub(r"\s+", " ", _whisper_server(data, "in.webm", "application/octet-stream", hints)).strip())
    with tempfile.TemporaryDirectory(prefix="ymir-voice-") as d:
        src, wav = Path(d) / "in.bin", Path(d) / "in.wav"
        src.write_bytes(data)
        _run([ffmpeg, "-y", "-loglevel", "error", "-i", str(src), "-ar", "16000", "-ac", "1", str(wav)], 60)
        pk, secs = peak(wav)
        log.info("voice in: %d bytes, %.1f s, peak %d", len(data), secs, pk)
        if pk < SILENT_PEAK:
            # Some phones send recordings with no sound in them, and whisper then invents subtitle credits. Say so.
            raise Silent(f"peak {pk} of 32768 in {secs:.1f} s")
        out = _whisper_server(wav.read_bytes(), "in.wav", "audio/wav", hints)
    return _credits(re.sub(r"\s+", " ", out).strip())


def clean(text: str) -> str:
    if desktop():
        return text
    url = llm_url()
    if not url or len(text) < 12:
        return text
    try:
        body = json.dumps({"messages": [{"role": "system", "content": CLEAN_SYS}, {"role": "user", "content": text}],
                           "temperature": 0, "max_tokens": min(1200, len(text) // 2 + 64)}).encode()
        out = json.loads(_post(url, body, "application/json", 30))["choices"][0]["message"]["content"]
    except Exception as e:  # noqa: BLE001  the cleanup is optional: keep the raw text
        log.warning("voice cleanup failed: %s", type(e).__name__)
        return text
    return _guard(text, out)


def _guard(text: str, out: str) -> str:
    out = re.sub(r"<think>.*?</think>", "", out, flags=re.S)
    out = out.replace("<|im_end|>", "").replace("[end of text]", "").strip().strip('"').strip()
    if not out or not (0.55 * len(text) <= len(out) <= 1.3 * len(text) + 10):
        return text                                    # the small model rewrote or cut: keep what was said
    return out


def _norm(s: str) -> str:
    s = s.lower().replace("#", "")
    return re.sub(r"[^a-z0-9]+", "", s)


def route(c, text: str) -> Dict[str, Any]:
    """The thread named at the start, if any. Returns {target, name}."""
    m = ROUTE.match(text)
    if not m:
        return {"target": None, "name": None}
    name = m.group("name").strip(" -")
    from ymir import find
    want = _norm(name)
    if not want:
        return {"target": None, "name": name}
    cands: Dict[int, Dict[str, Any]] = {}
    for q in (name, ""):                                # direct hits first, then the recent threads for fuzzy match
        for t in find.threads(c, q, limit=40):
            cands.setdefault(t["id"], t)
    best, score = None, 0.0
    for t in cands.values():
        for label in (t.get("name"), t.get("title"), t.get("channel")):
            if not label:
                continue
            ln = _norm(label)
            if not ln:
                continue
            s = 1.0 if ln == want else 0.9 if (want in ln or ln in want) and len(want) >= 3 else \
                difflib.SequenceMatcher(None, want, ln[: max(len(want) + 4, 8)]).ratio()
            if s > score:
                best, score = t, s
    if best is None or score < 0.6:
        return {"target": None, "name": name}
    return {"target": {"id": best["id"], "title": best.get("title") or name, "score": round(score, 2)}, "name": name}


def hints(c) -> str:
    """A plain sentence with recent thread names and agent names: whisper reads the prompt as text said before."""
    from ymir import find, store
    names = []
    for t in find.threads(c, "", limit=25):
        n = t.get("name") or t.get("title") or ""
        if n and len(n) <= 40:
            names.append(n.lstrip("#"))
    agents = ", ".join(a["name"] for a in store.agents(c))
    return f"We are talking about {', '.join(dict.fromkeys(names))}, with {agents}."


def transcribe(c_factory, data: bytes, do_clean: bool = True) -> Dict[str, Any]:
    t0 = time.time()
    c = c_factory()
    try:
        h = hints(c)
    finally:
        c.close()
    raw = whisper(data, h)
    text = clean(raw) if do_clean else raw
    c = c_factory()
    try:
        r = route(c, text)
    finally:
        c.close()
    return {"raw": raw, "text": text, "target": r["target"], "said": r["name"], "cleaned": text != raw,
            "ms": int((time.time() - t0) * 1000)}
