"""First launch from outside Applications. Keep the source and never replace an installed copy."""
import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path

log = logging.getLogger(__name__)
TITLE = "Install Ymir?"
BODY = "Install copies Ymir to Applications and opens it from there.\n\nCancel keeps it running here; Ymir will not ask again."


def ask():
    from AppKit import NSAlert, NSAlertFirstButtonReturn, NSApplication
    NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
    alert = NSAlert.alloc().init()
    alert.setMessageText_(TITLE)
    alert.setInformativeText_(BODY)
    alert.addButtonWithTitle_("Install")
    alert.addButtonWithTitle_("Cancel").setKeyEquivalent_("\x1b")
    return alert.runModal() == NSAlertFirstButtonReturn


def install(source, target):
    from Foundation import NSFileManager
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp) / target.name
        subprocess.run(["/usr/bin/ditto", str(source), str(staged)], check=True)
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(staged)], check=True)
        subprocess.run(["/usr/sbin/spctl", "-a", "-t", "exec", str(staged)], check=True)
        ok, _ = NSFileManager.defaultManager().moveItemAtPath_toPath_error_(str(staged), str(target), None)
        if not ok:
            return False
    subprocess.run(["/usr/bin/open", "-n", str(target)], check=True)
    return True


def offer(home, source, applications):
    if source.name != "Ymir.app" or applications in source.parents or Path.home() / "Applications" in source.parents:
        return False
    target = applications / source.name
    if os.path.lexists(target) or not os.access(applications, os.W_OK):
        return False
    marker = home / "install-offered"
    try:
        marker.touch(exist_ok=False)
    except FileExistsError:
        return False
    return ask() and install(source, target)


def first_launch(home):
    if not TITLE or not BODY or not getattr(sys, "frozen", False) or os.environ.get("YMIR_DESKTOP_TEST"):
        return False
    try:
        return offer(home, Path(sys.executable).resolve().parents[2], Path("/Applications"))
    except Exception:  # noqa: BLE001 - the original app remains usable
        log.exception("Installation failed")
        return False
