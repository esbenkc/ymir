"""A second app for the smoke test of the notch: one small window that writes down every click and key it gets.

    python other_app.py LOG_FILE X Y W H SCREEN_H   (X, Y = the window's top left corner in screen points, Y from the top)

The notch's panel is larger than its black shape, and clicks beside the shape must reach the app below, also when
that app is not Ymir. This window is such an app: it lies under the panel's frame, and each mouse-down and key it
gets is one JSON line in LOG_FILE ({"kind": "ready" | "click" | "key" | "active" | "inactive", ...}). The test reads
the file. No Apple event, no accessibility call: the window only records what the system hands to it.
It ends when LOG_FILE + ".stop" exists (or with the test's process group).
"""
from __future__ import annotations

import json
import os
import sys
import time
from typing import Any

import AppKit
import Foundation
from PyObjCTools import AppHelper

OUT = sys.argv[1]
X, Y, W, H, SCREEN_H = (float(v) for v in sys.argv[2:7])


def log(kind: str, **more: Any) -> None:
    with open(OUT, "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": round(time.time(), 3), "kind": kind, "active": bool(AppKit.NSApp.isActive()), **more}) + "\n")


class Pad(AppKit.NSView):
    def acceptsFirstResponder(self) -> bool:
        return True

    def acceptsFirstMouse_(self, event: Any) -> bool:
        return True                                            # the click that reaches an inactive window counts

    def mouseDown_(self, event: Any) -> None:
        p = event.locationInWindow()
        log("click", at=[round(p.x), round(p.y)])

    def keyDown_(self, event: Any) -> None:
        log("key", chars=str(event.charactersIgnoringModifiers() or ""), code=int(event.keyCode()), flags=int(event.modifierFlags()))

    def performKeyEquivalent_(self, event: Any) -> bool:
        log("key", chars=str(event.charactersIgnoringModifiers() or ""), code=int(event.keyCode()), flags=int(event.modifierFlags()), cmd=True)
        return True

    def drawRect_(self, rect: Any) -> None:
        AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.93, 0.93, 0.95, 1).setFill()
        AppKit.NSRectFill(rect)


class Delegate(AppKit.NSObject):
    def applicationDidBecomeActive_(self, note: Any) -> None:
        log("active")

    def applicationDidResignActive_(self, note: Any) -> None:
        log("inactive")

    def tick_(self, timer: Any) -> None:
        if os.path.exists(OUT + ".stop"):
            AppKit.NSApp.terminate_(None)


def main() -> None:
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)   # a window, no Dock icon, no menu bar
    delegate = Delegate.alloc().init()
    app.setDelegate_(delegate)
    style = AppKit.NSWindowStyleMaskTitled
    win = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        ((X, SCREEN_H - Y - H), (W, H)), style, AppKit.NSBackingStoreBuffered, False)
    win.setTitle_("Other app")
    win.setReleasedWhenClosed_(False)
    pad = Pad.alloc().initWithFrame_(((0, 0), (W, H)))
    win.setContentView_(pad)
    win.makeFirstResponder_(pad)
    win.orderFrontRegardless()
    Foundation.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(0.3, delegate, "tick:", None, True)
    AppHelper.callLater(0.3, lambda: log("ready", frame=[X, Y, W, H]))
    AppHelper.runEventLoop()


if __name__ == "__main__":
    main()
