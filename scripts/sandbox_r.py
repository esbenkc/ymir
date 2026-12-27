"""Required macOS integration check. Provision packages before entering the offline shell."""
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
                    'install.packages("tmle", lib="Rlib", repos="https://cloud.r-project.org", type="binary")'],
                   cwd=root, check=True)
    code, output = sandbox.execute(root, """Rscript --vanilla -e '
lib <- Sys.getenv("R_LIBS_USER")
stopifnot(normalizePath(lib) == normalizePath("Rlib"))
library(tmle, lib.loc=lib)
stopifnot(normalizePath(find.package("tmle")) == normalizePath("Rlib/tmle"))
writeLines("ok", "loaded")'""")
    if code or (root / "loaded").read_text().strip() != "ok":
        raise SystemExit(output or "tmle failed")
