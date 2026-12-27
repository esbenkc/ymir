"""Build time only. No models in the installer."""
import shutil
import subprocess
import tempfile
from pathlib import Path

out = Path(__file__).resolve().parent / "speech"
out.mkdir(exist_ok=True)
with tempfile.TemporaryDirectory() as d:
    src = Path(d) / "src"
    build = Path(d) / "build"
    subprocess.check_call(["git", "clone", "--depth=1", "--branch", "v1.9.4",
                           "https://github.com/ggml-org/whisper.cpp.git", src])
    subprocess.check_call(["cmake", "-S", src, "-B", build, "-DCMAKE_BUILD_TYPE=Release",
                           "-DBUILD_SHARED_LIBS=OFF", "-DGGML_NATIVE=OFF", "-DGGML_OPENMP=OFF",
                           "-DGGML_METAL_EMBED_LIBRARY=ON", "-DWHISPER_BUILD_TESTS=OFF"])
    subprocess.check_call(["cmake", "--build", build, "--config", "Release", "--target", "whisper-cli", "-j", "3"])
    exe, = [p for p in build.rglob("*") if p.name in ("whisper-cli", "whisper-cli.exe") and p.is_file()]
    shutil.copy2(exe, out / exe.name)
    shutil.copy2(src / "LICENSE", out / "LICENSE")
