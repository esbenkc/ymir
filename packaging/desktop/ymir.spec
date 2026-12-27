# PyInstaller spec of the Ymir desktop app. From the repo root:
#     pyinstaller --noconfirm --distpath build/dist --workpath build/work packaging/desktop/ymir.spec
# One folder with two programs that share every library: ymir-desktop (the window) and ymir (the command line the
# agents call; ymir/agents.py finds it next to the running program). On macOS the folder becomes Ymir.app.
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ymir import __version__  # noqa: E402

hidden = collect_submodules("ymir", filter=lambda name: ".tests" not in name)
datas = collect_data_files("ymir", excludes=["tests/**"])
speech = Path(SPECPATH) / "speech"
engine = speech / ("whisper-cli.exe" if sys.platform == "win32" else "whisper-cli")
if not engine.is_file():
    raise SystemExit("Build speech engine with packaging/desktop/speech.py first")
datas.append((str(speech / "LICENSE"), "speech"))
icon = {"darwin": "icon.icns", "win32": "icon.ico"}.get(sys.platform)
icon = str(Path(SPECPATH) / icon) if icon and (Path(SPECPATH) / icon).exists() else None


def analysis(script):
    return Analysis([str(Path(SPECPATH) / script)], pathex=[str(ROOT)], datas=datas, binaries=[(str(engine), "speech")], hiddenimports=hidden,
                    excludes=["tkinter", "unittest", "pydoc", "doctest"], noarchive=False)


gui, cli = analysis("gui.py"), analysis("cli.py")
exe_gui = EXE(PYZ(gui.pure), gui.scripts, [], exclude_binaries=True, name="ymir-desktop", console=False, icon=icon,
              upx=False)
exe_cli = EXE(PYZ(cli.pure), cli.scripts, [], exclude_binaries=True, name="ymir", console=True, upx=False)
folder = COLLECT(exe_gui, gui.binaries, gui.datas, exe_cli, cli.binaries, cli.datas, name="Ymir", upx=False)
if sys.platform == "darwin":
    # BUNDLE takes its settings from the last program of the folder (the console one): name the window program.
    app = BUNDLE(folder, name="Ymir.app", icon=icon, bundle_identifier="com.useymir.desktop", version=__version__,
                 info_plist={"CFBundleExecutable": "ymir-desktop", "LSBackgroundOnly": False,
                             "CFBundleShortVersionString": __version__, "CFBundleVersion": __version__,
                             "NSMicrophoneUsageDescription": "Ymir uses the microphone only when you press Dictate. Speech turns into text on this computer. The audio is never sent anywhere.", "NSHighResolutionCapable": True, "LSMinimumSystemVersion": "11.0",
                             "LSApplicationCategoryType": "public.app-category.productivity"})
