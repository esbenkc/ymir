"""Build the Ymir desktop app on this machine and package the one file a person downloads.

    python packaging/desktop/build.py --target mac-arm64 --out out [--also-next 0.1.1]

macOS: Ymir.app in a .dmg (with a link to Applications). Windows: an NSIS installer (.exe) for the current user.
Output: <out>/Ymir-<version>-<target>.dmg|.exe. --also-next builds the same code a second time under another
version number into <out>/next/, so the smoke test can prove an update from one to the other.

Signing is a switch on the environment (the workflow fills it from secrets, see .github/workflows/desktop.yml):
  SIGN_ID                          macOS: a "Developer ID Application: ..." identity in the keychain
  WINDOWS_CERT_PFX (+ _PASSWORD)   Windows: base64 of a code-signing .pfx
Without them: macOS gets an ad-hoc signature over the whole bundle (Apple Silicon runs no unsigned code), Windows
stays unsigned.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
INIT = ROOT / "ymir" / "__init__.py"


def sh(cmd: List[str], **kw) -> None:
    print("$", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def version() -> str:
    return re.search(r'__version__ = "([^"]+)"', INIT.read_text(encoding="utf-8")).group(1)


def icon(target: str) -> None:
    """The app icon in the platform's format, made from ymir/static/icon-512.png next to the spec (the spec and the
    installer script use it when it is there). Not committed: it is derived."""
    src = ROOT / "ymir" / "static" / "icon-512.png"
    if target.startswith("win"):
        from PIL import Image  # Pillow: only the Windows build needs it

        Image.open(src).save(HERE / "icon.ico", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
        return
    with tempfile.TemporaryDirectory() as d:
        iconset = Path(d) / "icon.iconset"
        iconset.mkdir()
        for size in (16, 32, 128, 256, 512):
            sh(["sips", "-z", str(size), str(size), src, "--out", iconset / f"icon_{size}x{size}.png"],
               stdout=subprocess.DEVNULL)
            if size <= 256:
                sh(["sips", "-z", str(size * 2), str(size * 2), src, "--out", iconset / f"icon_{size}x{size}@2x.png"],
                   stdout=subprocess.DEVNULL)
        sh(["iconutil", "-c", "icns", iconset, "-o", HERE / "icon.icns"])


def freeze(work: Path) -> Path:
    """PyInstaller: one folder with the window program and the command line. Returns the dist folder."""
    shutil.rmtree(work, ignore_errors=True)
    sh([sys.executable, "-m", "PyInstaller", "--noconfirm", "--log-level", "WARN", "--distpath", work / "dist",
        "--workpath", work / "work", HERE / "ymir.spec"], cwd=ROOT, env=dict(os.environ, PYTHONPATH=str(ROOT)))
    return work / "dist"


def mac(dist: Path, out: Path) -> None:
    app = dist / "Ymir.app"
    ident = os.environ.get("SIGN_ID")
    if ident:
        sh(["codesign", "--force", "--deep", "--options", "runtime", "--timestamp", "--entitlements",
            HERE / "entitlements.plist", "-s", ident, app])
    else:
        sh(["codesign", "--force", "--deep", "-s", "-", app])
    sh(["codesign", "--verify", "--deep", "--strict", app])
    with tempfile.TemporaryDirectory() as stage:
        sh(["ditto", app, Path(stage) / "Ymir.app"])
        os.symlink("/Applications", Path(stage) / "Applications")
        sh(["hdiutil", "create", "-volname", "Ymir", "-srcfolder", stage, "-ov", "-format", "UDZO", out])
    if ident:
        sh(["codesign", "--force", "--timestamp", "-s", ident, out])


def signtool(files: List[Path]) -> None:
    pfx = os.environ.get("WINDOWS_CERT_PFX")
    if not pfx:
        return
    kits = sorted(Path(r"C:\Program Files (x86)\Windows Kits\10\bin").glob("10.*/x64/signtool.exe"))
    with tempfile.TemporaryDirectory() as d:
        cert = Path(d) / "cert.pfx"
        cert.write_bytes(base64.b64decode(pfx))
        sh([kits[-1], "sign", "/fd", "SHA256", "/tr", "http://timestamp.digicert.com", "/td", "SHA256", "/f", cert,
            "/p", os.environ.get("WINDOWS_CERT_PASSWORD", ""), *files])


def windows(dist: Path, out: Path, ver: str) -> None:
    folder = dist / "Ymir"
    signtool([folder / "ymir-desktop.exe", folder / "ymir.exe"])
    nsis = shutil.which("makensis") or r"C:\Program Files (x86)\NSIS\makensis.exe"
    if not Path(nsis).exists():
        sh(["choco", "install", "nsis", "-y", "--no-progress"])
    # The one sentence the uninstaller shows is a text slot like the app's own (empty slot: the script shows its id)
    slots = json.loads((ROOT / "ymir" / "static" / "strings.json").read_text(encoding="utf-8"))
    note = [f"/DSLOT_DATA_NOTE={slots['uninstall.data_note']}"] if slots.get("uninstall.data_note") else []
    sh([nsis, "/V2", f"/DVERSION={ver}", f"/DSRC={folder}", f"/DOUT={out}", *note, HERE / "installer.nsi"])
    signtool([out])


def package(target: str, out_dir: Path, work: Path) -> Path:
    ver = version()
    out_dir.mkdir(parents=True, exist_ok=True)
    icon(target)
    dist = freeze(work)
    out = (out_dir / f"Ymir-{ver}-{target}.{'exe' if target.startswith('win') else 'dmg'}").resolve()
    out.unlink(missing_ok=True)
    (windows(dist, out, ver) if target.startswith("win") else mac(dist, out))
    import zipfile
    bundle = dist / ("Ymir" if target.startswith("win") else "Ymir.app")
    with zipfile.ZipFile(out.with_suffix(".zip"), "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(bundle.rglob("*")):
            name = path.relative_to(dist).as_posix()
            if path.is_symlink():
                entry = zipfile.ZipInfo(name)
                entry.external_attr = path.lstat().st_mode << 16
                archive.writestr(entry, os.readlink(path))
            elif path.is_file():
                archive.write(path, name)
    print(f"built {out} ({out.stat().st_size} bytes), version {ver}", flush=True)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", required=True, help="mac-arm64 | mac-x64 | win-x64")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--also-next", metavar="VERSION", help="build again as this version into <out>/next")
    a = ap.parse_args()
    work = ROOT / "build"
    package(a.target, a.out, work / "this")
    if a.also_next:
        keep = INIT.read_text(encoding="utf-8")
        try:
            INIT.write_text(keep.replace(f'__version__ = "{version()}"', f'__version__ = "{a.also_next}"'),
                            encoding="utf-8")
            package(a.target, a.out / "next", work / "next")
        finally:
            INIT.write_text(keep, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
