"""Required macOS integration check. Provision packages before entering the offline shell."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ymir import sandbox  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp).resolve()
    (root / "Rlib").mkdir()
    subprocess.run([str(Path(sandbox.R) / "Resources/bin/Rscript"), "--vanilla", "-e",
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
        result = root / "tmle-result.json"
        result.unlink(missing_ok=True)
        code, output = sandbox.execute(root, f"Rscript --vanilla scenario.R {tier}")
        if code or not result.exists():
            raise SystemExit(output or "TMLE failed")
        data = json.loads(result.read_text())
        print(tier, data["n"], data["seconds"], flush=True)
        expected = {"smoke": 1000, "real": 5000, "heavy": 20000}
        if data["tier"] != tier or data["n"] != expected[tier] or data["close"] is not True:
            raise SystemExit("TMLE outside tolerance")
