"""Required macOS integration check. Provision packages before entering the offline shell."""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ymir import sandbox  # noqa: E402

RSCRIPT = str(Path(sandbox.R) / "Resources/bin/Rscript")
EXPECTED = {"smoke": 1000, "real": 5000, "heavy": 20000}


def progress(root):
    log = root / "progress.log"
    return log.read_text(errors="replace") if log.exists() else "(no progress.log)\n"


def check(root, tier, where, seconds):
    data = json.loads((root / "tmle-result.json").read_text())
    print(f"{tier} {where}: n={data['n']} r_seconds={data['seconds']} wall={seconds:.1f}", flush=True)
    if data["tier"] != tier or data["n"] != EXPECTED[tier] or data["close"] is not True:
        raise SystemExit(f"TMLE outside tolerance ({where})")


def outside(root, tier):
    # Same command and R_LIBS_USER, no sandbox. Separates a slow runner from a hang in the profile.
    for f in ("tmle-result.json", "progress.log"):
        (root / f).unlink(missing_ok=True)
    start = time.monotonic()
    env = dict(os.environ, R_LIBS_USER=str(root / "Rlib"), R_ENVIRON_USER="/dev/null", R_PROFILE_USER="/dev/null")
    try:
        proc = subprocess.run([RSCRIPT, "--vanilla", "scenario.R", tier], cwd=root, env=env,
                              capture_output=True, text=True, timeout=1800)
    except subprocess.TimeoutExpired:
        print(f"{tier} outside: TIMEOUT after 1800 s\n" + progress(root), flush=True)
        return False
    seconds = time.monotonic() - start
    print(f"--- {tier} outside progress ---\n" + progress(root), flush=True)
    if proc.returncode or not (root / "tmle-result.json").exists():
        print(proc.stdout[-4000:] + proc.stderr[-4000:], flush=True)
        raise SystemExit(f"{tier} failed outside the sandbox")
    check(root, tier, "outside", seconds)
    return True


def denials(since):
    # Sandbox denials logged by the kernel during the sandboxed run. Information only.
    try:
        out = subprocess.run(["log", "show", "--style", "compact", "--start", since,
                              "--predicate", 'sender == "Sandbox" AND eventMessage CONTAINS "deny"'],
                             capture_output=True, text=True, timeout=300).stdout
    except (subprocess.TimeoutExpired, OSError) as exc:
        return f"(log show failed: {type(exc).__name__})"
    lines = sorted({line.split("deny", 1)[1].strip() for line in out.splitlines() if "deny" in line})
    return "\n".join(lines[:200]) or "(no sandbox denials logged)"


def inside(root, tier):
    for f in ("tmle-result.json", "progress.log"):
        (root / f).unlink(missing_ok=True)
    since = time.strftime("%Y-%m-%d %H:%M:%S")
    start = time.monotonic()
    error = None
    try:
        code, output = sandbox.execute(root, f"Rscript --vanilla scenario.R {tier}")
    except sandbox.SandboxError as exc:
        code, output, error = -1, "", str(exc)
    seconds = time.monotonic() - start
    print(f"--- {tier} sandbox progress ({seconds:.1f} s) ---\n" + progress(root), flush=True)
    if code or not (root / "tmle-result.json").exists():
        print(f"--- sandbox denials since {since} ---\n" + denials(since), flush=True)
        raise SystemExit(error or output or "TMLE failed in the sandbox")
    check(root, tier, "sandbox", seconds)


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp).resolve()
    (root / "Rlib").mkdir()
    subprocess.run([RSCRIPT, "--vanilla", "-e",
                    'install.packages(c("tmle","SuperLearner","glmnet","dbarts","gam","ltmle"), lib="Rlib", repos="https://cloud.r-project.org", type="binary")'],
                   cwd=root, env=dict(os.environ, R_LIBS_USER=str(root / "Rlib")), check=True)
    code, output = sandbox.execute(root, """Rscript --vanilla -e '
lib <- Sys.getenv("R_LIBS_USER")
stopifnot(normalizePath(lib) == normalizePath("Rlib"))
library(tmle, lib.loc=lib)
stopifnot(normalizePath(find.package("tmle")) == normalizePath("Rlib/tmle"))
writeLines("ok", "loaded")'""")
    if code or (root / "loaded").read_text().strip() != "ok":
        raise SystemExit(output or "tmle failed")

    (root / "scenario.R").write_bytes(Path(__file__).with_name("scenario.R").read_bytes())
    tiers = ("heavy",) if os.environ.get("TMLE_HEAVY") == "true" else ("smoke", "real")
    for tier in tiers:
        if tier != "smoke":
            outside(root, tier)
        inside(root, tier)
