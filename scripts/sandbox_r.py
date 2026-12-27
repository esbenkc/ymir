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
EXPECTED = {"smoke": 1000, "real": 5000}


def progress(root):
    log = root / "progress.log"
    return log.read_text(errors="replace") if log.exists() else "(no progress.log)\n"


def check(root, tier, where, seconds):
    data = json.loads((root / "tmle-result.json").read_text())
    print(f"{tier} {where}: n={data['n']} r_seconds={data['seconds']} wall={seconds:.1f}", flush=True)
    if data["tier"] != tier or data["n"] != EXPECTED[tier] or data["close"] is not True:
        raise SystemExit(f"TMLE outside tolerance ({where})")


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
    for tier in ("smoke", "real"):  # heavy (n=20,000) is not run in CI (#5835)
        inside(root, tier)
