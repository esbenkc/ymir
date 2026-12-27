"""Key box: the user gives an agent an API key without the key ever entering the chat (otherwise it would be pasted
into the conversation history).

An agent writes a ```secret fence in its reply:

    ```secret
    {"name": "acme", "label": "Acme API key", "file": "~/.config/acme/key", "env": "ACME_API_KEY"}
    ```

Ymir shows a masked field with a Save button. The value goes straight from the browser to POST
/api/messages/<id>/secret and from there into the file (mode 600). It is never stored in ymir.db, never logged and
never shown to an agent: the thread only gets "▸ Saved: <label> (N chars) to <file>", and the agent that asked gets
a turn.

Rules (the spec comes from the stored agent message, never from the browser):
- only an agent message can define a slot;
- the file lies under ~/.config/<dir>/..., no dot-dot, no symlink out of ~/.config;
- "env": NAME writes a NAME=value line (other lines in the file stay); without it the file is the bare value;
- an existing file is copied to <file>.bak-<date>-keybox first.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

FENCE = re.compile(r"^[ \t]*```secret[ \t]*\n(.*?)\n[ \t]*```[ \t]*$", re.S | re.M)
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
ENV = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
MAX_VALUE = 16384


def sandbox_login(value=None):
    """A fixed private slot. Never expose its value via chat or the HTTP response."""
    import stat
    import tempfile

    from . import store
    base = store.home()
    if base.is_symlink() or base.stat().st_uid != os.getuid() or base.stat().st_mode & 0o022:
        raise ValueError("Sandbox login permissions")
    base = base / "credentials"
    base.mkdir(mode=0o700, exist_ok=True)
    if base.is_symlink() or base.stat().st_uid != os.getuid() or stat.S_IMODE(base.stat().st_mode) != 0o700:
        raise ValueError("Sandbox login permissions")
    path = base / "sandbox-login"
    if value is not None:
        if not isinstance(value, str) or not re.fullmatch(r"[!-~]{1,16384}", value.strip()):
            raise ValueError("Sandbox login")
        with tempfile.NamedTemporaryFile(dir=base, delete=False) as tmp:
            try:
                os.fchmod(tmp.fileno(), 0o600)
                tmp.write(value.strip().encode())
                tmp.flush()
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("Sandbox login permissions")
        data = stream.read(MAX_VALUE + 1)
        if not re.fullmatch(rb"[!-~]{1,16384}", data):
            raise ValueError("Sandbox login")
        return data.decode()


def root() -> Path:
    return Path(os.environ.get("YMIR_KEYBOX_ROOT") or (Path.home() / ".config"))


def _spec(raw: str) -> Optional[Dict[str, str]]:
    try:
        d = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    name, file, env = d.get("name"), d.get("file"), d.get("env") or ""
    if not (isinstance(name, str) and NAME.match(name) and isinstance(file, str) and isinstance(env, str)):
        return None
    if env and not ENV.match(env):
        return None
    if not file.startswith("~/.config/"):
        return None
    parts = file[len("~/.config/"):].split("/")
    if len(parts) < 2 or len(parts) > 4 or not all(PART.match(p) for p in parts) or any(".." in p for p in parts):
        return None
    label = " ".join(str(d.get("label") or name).split())[:80]
    return {"name": name, "label": label, "file": file, "env": env, "rel": "/".join(parts)}


def specs(text: str) -> List[Optional[Dict[str, str]]]:
    """One entry per ```secret fence in text, in order; None for a fence Ymir refuses."""
    return [_spec(m.group(1)) for m in FENCE.finditer(str(text or "").replace("\r\n", "\n"))]


def _target(spec: Dict[str, str]) -> Path:
    base = root().resolve()
    dest = base / spec["rel"]
    parent = dest.parent.resolve()
    if base != parent and base not in parent.parents:
        raise ValueError("the path points outside ~/.config")
    if dest.is_symlink() or dest.is_dir():
        raise ValueError("the path is not a regular file")
    return parent / dest.name


def write(spec: Dict[str, str], value: str) -> Dict[str, Any]:
    """Write value to the spec's file. Returns {chars, replaced}; never returns or logs the value."""
    value = str(value or "").replace("\r\n", "\n").strip()
    if not value or len(value) > MAX_VALUE or "\x00" in value:
        raise ValueError("empty or too long value")
    if spec["env"] and "\n" in value:
        raise ValueError("an env key is one line")
    dest = _target(spec)
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    old = dest.read_text(encoding="utf-8", errors="replace") if dest.is_file() else None
    if spec["env"]:
        line = f"{spec['env']}={value}"
        keep = [ln for ln in (old or "").splitlines() if not re.match(rf"^\s*(export\s+)?{spec['env']}\s*=", ln)]
        body = "\n".join(keep + [line]) + "\n"
    else:
        body = value + "\n"
    if old is not None:
        bak = dest.with_name(f"{dest.name}.bak-{time.strftime('%Y-%m-%d-%H%M%S')}-keybox")
        fd = os.open(bak, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(old)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(body)
    os.chmod(tmp, 0o600)
    os.replace(tmp, dest)
    return {"chars": len(value), "replaced": old is not None}


def save(c, mid: int, idx: int, value: str) -> Dict[str, Any]:
    """The user pressed Save on secret slot idx of agent message mid. Writes the file, notes it on the message
    (meta.secrets[name] = {at, chars}), posts a line without the value and gives the asking agent a turn."""
    from ymir import store
    m = store.get(c, mid)
    if m["deleted"] or m["author_kind"] != "agent":
        raise ValueError("only an agent message can hold a key box")
    all_ = specs(m["text"])
    if not (0 <= idx < len(all_)) or not all_[idx]:
        raise ValueError("unknown key box")
    spec = all_[idx]
    res = write(spec, value)
    with store.tx(c):
        done = dict(m["meta"].get("secrets") or {})
        done[spec["name"]] = {"at": time.time(), "chars": res["chars"]}
        store.edit(c, mid, meta={"secrets": done})
        text = (f"▸ Saved: {spec['label']} ({res['chars']} chars) to `{spec['file']}`"
                + (" (replaced the old value)" if res["replaced"] else ""))
        act = {"id": f"secret:{spec['name']}", "label": f"Save {spec['label']}",
               "payload": {"secret_saved": spec["name"], "file": spec["file"], "env": spec["env"], "chars": res["chars"],
                           "replaced": res["replaced"]}}
        posted = store.post(c, text=text, author=store.USER, author_kind="human", parent_id=store.reply_parent(m),
                            meta={"action": {"msg_id": mid, "id": act["id"], "payload": act["payload"]}}, route_jobs=False)
        store.enqueue(c, m["author"], posted["id"], "action", {"msg_id": mid, "action": act, "note": ""})
    return {"ok": True, "name": spec["name"], "chars": res["chars"], "message": posted, "target": store.get(c, mid)}
