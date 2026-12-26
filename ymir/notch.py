"""The notch (macOS only): the office in the black area at the top of a MacBook screen.

One transparent panel hangs from the top centre of the screen that has the notch. It never moves or resizes. Inside
it a black "island" is a mask that springs between four shapes, so nothing jumps:

    pill    two ears beside the camera housing: left, the faces of the agents that work now; right, how many
            threads hold a reply you have not opened
    peek    a two-line card under the notch for 8 s when a reply comes in: who, where, and the first words
    strip   the threads in focus and a one-line composer (the mouse rests on the notch, or a click on it)
    full    the whole column: #general, or one thread

The page draws what is inside (static/app.js, `?notch=1`); this module owns the window, the shape, the mouse and the
keys. Clicks outside the black shape fall through to the app below. A screen without a notch gets a black tab as
tall as the menu bar at the top centre.

No macOS permission is needed, and none is asked for: the mouse position is read 20 times a second, clicks outside
the island come from a mouse monitor (mouse events need no permission; key events would, so none is used), and the
keys are system hot keys. The keys that belong to the island (Esc, Cmd-J, Cmd-1..9, Cmd-[ and Cmd-0) are held only
while the island has the keyboard; at every other time they stay with the app you are in. Option-Space and
Option-Shift-Space from every app are a setting of their own (`key`), off by default. The island's web view shows
one page of this app, refuses the microphone and the camera, has no context menu, and takes messages only from
that page.

The pure part (Screen, sizes, island_points) has no macOS import, so its tests run everywhere. Everything else
runs on the main thread of the desktop app (ymir/desktop.py), next to its window.

YMIR_DESKTOP_TEST=1 (the smoke test only): YMIR_NOTCH_TEST="<width>x<height>" lays the island out as on a screen
whose notch has that size (YMIR_NOTCH_TEST=throw makes the start fail, to prove that the office opens without the
island), YMIR_NOTCH_SLOW=<n> makes every animation n times slower, YMIR_NOTCH_SCALE=<n> draws the island n times as
large with its page zoomed n times (a test screen has 1 pixel per point; a picture of it then holds n pixels per
point of the island), and a line written to YMIR_HOME/notch-eval.txt (`state`, `mode strip`, `js <code>`, ...) is
carried out; the answer lands in notch-eval.out.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

log = logging.getLogger("ymir.notch")

MAC = sys.platform == "darwin"
MODES = ("pill", "peek", "strip", "full")
EAR = 76.0                 # width of each ear beside the notch
PEEK_S = 8.0               # how long a new reply stays under the notch
HOVER_S = 0.12             # the mouse rests this long on the closed island before it opens
AWAY_S = 0.6               # the mouse is away this long from an open strip (without the keyboard) before it folds
PAGE_WAIT_S = 0.15         # a page that does not answer a mode change in this time does not hold the island back
WIDE = 540.0               # width of the open island (below 760, so the page lays out as one column)
KEYS_ROW = True            # Settings has the row "keys from any app" (Option-Space, Option-Shift-Space)
DEFAULTS: Dict[str, Any] = {"hover": True, "key": False}


# ---- the pure part: where the island is and how big ----

@dataclass(frozen=True)
class Screen:
    """One screen in points, origin bottom left: its frame, the height of the notch (0 = none), the widths of the
    free menu-bar areas left and right of the notch, and the height of the menu bar."""
    x: float
    y: float
    w: float
    h: float
    top: float = 0.0
    left: float = 0.0
    right: float = 0.0
    bar: float = 24.0

    @property
    def has_notch(self) -> bool:
        return self.top > 0

    @property
    def notch_h(self) -> float:
        return self.top if self.top > 0 else self.bar

    @property
    def notch_w(self) -> float:
        if self.top > 0 and self.left > 0 and self.right > 0:
            return max(120.0, self.w - self.left - self.right)
        return 150.0

    @property
    def wide(self) -> float:
        return min(max(WIDE, self.notch_w + 2 * EAR), self.w - 40)

    @property
    def full_h(self) -> float:
        return min(self.h - 60, 900.0)

    def size(self, mode: str, strip_want: float = 86.0, tall: bool = False) -> Tuple[float, float]:
        """Width and height of the island in a mode. `strip_want` is the height the page measured for the strip;
        `tall` is the peek with two lines of words (the first-time card)."""
        if mode == "pill":
            return (self.notch_w + 2 * EAR, self.notch_h)
        if mode == "peek":
            return (max(self.notch_w + 2 * EAR, 440.0), self.notch_h + (66 if tall else 48))
        if mode == "strip":
            return (self.wide, self.notch_h + min(max(strip_want, 60.0), 340.0))
        if mode == "full":
            return (self.wide, self.full_h)
        raise ValueError(mode)

    def window(self) -> Tuple[float, float, float, float]:
        """The fixed frame of the panel: as wide as the widest island plus its shoulders, as tall as the column."""
        w, h = self.wide + 16, self.full_h
        return (self.x + self.w / 2 - w / 2, self.y + self.h - h, w, h)


def shoulder(mode: str) -> float:
    return 6.0 if mode == "pill" else 8.0


def radius(mode: str) -> float:
    return 10.0 if mode == "pill" else 22.0


def shape_rect(bounds: Tuple[float, float], size: Tuple[float, float]) -> Tuple[float, float, float, float]:
    """The island inside the panel: centred, hanging from the top (y up)."""
    return ((bounds[0] - size[0]) / 2, bounds[1] - size[1], size[0], size[1])


def clamp_radius(w: float, h: float, s: float, r: float) -> float:
    return min(r, max(0.0, (w - 2 * s) / 2), max(0.0, h - s))


def island_points(rect: Tuple[float, float, float, float], s: float, r: float) -> List[Tuple[Any, ...]]:
    """The outline of the island as drawing steps (y up): a flat top as wide as `rect`, concave shoulders of radius
    `s` that curve in from the screen edge, straight sides, and convex bottom corners of radius `r`.
    Steps: ("move", x, y), ("line", x, y), ("arc", cx, cy, radius, start, end, clockwise), ("close",)."""
    from math import pi
    x0, y0, w, h = rect
    r = clamp_radius(w, h, s, r)
    return [("move", x0, y0 + h), ("line", x0 + w, y0 + h),
            ("arc", x0 + w, y0 + h - s, s, pi / 2, pi, False),
            ("line", x0 + w - s, y0 + r),
            ("arc", x0 + w - s - r, y0 + r, r, 0.0, -pi / 2, True),
            ("line", x0 + s + r, y0),
            ("arc", x0 + s + r, y0 + r, r, -pi / 2, -pi, True),
            ("line", x0 + s, y0 + h - s),
            ("arc", x0, y0 + h - s, s, 0.0, pi / 2, False),
            ("close",)]


def test_screen(real: Screen, spec: str) -> Screen:
    """YMIR_NOTCH_TEST: the same screen with a notch of "<width>x<height>" points in the middle of its top edge."""
    w, h = (float(v) for v in spec.lower().split("x"))
    side = (real.w - w) / 2
    return Screen(real.x, real.y, real.w, real.h, top=h, left=side, right=side, bar=real.bar)


# ---- the settings: YMIR_HOME/notch.json ----

def prefs_file(home: Path) -> Path:
    return home / "notch.json"


def load_prefs(home: Path) -> Dict[str, Any]:
    """{"on": true | false | absent, "hover": bool, "key": bool, "intro": true | absent}. The file holds only what
    you chose yourself, plus `intro`: the mark that the first-time card was shown. `on` absent = not chosen yet:
    then the default is worked out at every start (shown on a screen with a notch, not shown without one), so a
    MacBook first started with its lid closed is not off for ever."""
    try:
        d = json.loads(prefs_file(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    out = dict(DEFAULTS)
    if isinstance(d, dict):
        if isinstance(d.get("on"), bool):
            out["on"] = d["on"]
        for k in ("hover", "key"):
            if isinstance(d.get(k), bool):
                out[k] = d[k]
        if d.get("intro") is True:
            out["intro"] = True
    return out


def save_prefs(home: Path, change: Dict[str, Any]) -> Dict[str, Any]:
    cur = load_prefs(home)
    for k, v in change.items():
        if k in ("on", "hover", "key") and isinstance(v, bool):
            cur[k] = v
        elif k == "intro" and v is True:
            cur[k] = True
    tmp = prefs_file(home).with_suffix(".tmp")
    tmp.write_text(json.dumps({k: v for k, v in cur.items() if k == "on" or v != DEFAULTS.get(k)}), encoding="utf-8")
    os.replace(tmp, prefs_file(home))
    return cur


def wanted(prefs: Dict[str, Any], has_notch: bool) -> bool:
    """Is the island shown? Your choice when you made one; else only where the screen has a notch."""
    return prefs["on"] if isinstance(prefs.get("on"), bool) else has_notch


# ---- macOS from here on ----

K_SPACE, K_ESC, K_J, K_LBRACKET = 0x31, 0x35, 0x26, 0x21
K_DIGITS = (0x1D, 0x12, 0x13, 0x14, 0x15, 0x17, 0x16, 0x1A, 0x1C, 0x19)      # 0..9
M_CMD, M_SHIFT, M_OPT = 0x0100, 0x0200, 0x0800
HK_TOGGLE, HK_LATEST, HK_ESC, HK_SIZE, HK_BACK, HK_NUM0 = 1, 3, 10, 11, 12, 20


class HotKeys:
    """System hot keys (Carbon RegisterEventHotKey through ctypes): they reach the app while another app has the
    keyboard, and need no permission. `on_key(id)` runs on the main thread."""

    def __init__(self, on_key: Callable[[int], None]) -> None:
        import ctypes
        self.ct, self.on_key = ctypes, on_key
        self.refs: Dict[int, Any] = {}
        self.lib = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")

        class HotKeyID(ctypes.Structure):
            _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]

        class TypeSpec(ctypes.Structure):
            _fields_ = [("cls", ctypes.c_uint32), ("kind", ctypes.c_uint32)]

        self.HotKeyID = HotKeyID
        L = self.lib
        L.GetApplicationEventTarget.restype = ctypes.c_void_p
        self.Handler = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
        L.InstallEventHandler.argtypes = [ctypes.c_void_p, self.Handler, ctypes.c_ulong, ctypes.POINTER(TypeSpec),
                                          ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        L.InstallEventHandler.restype = ctypes.c_int32
        L.RemoveEventHandler.argtypes = [ctypes.c_void_p]
        L.RegisterEventHotKey.argtypes = [ctypes.c_uint32, ctypes.c_uint32, HotKeyID, ctypes.c_void_p,
                                          ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
        L.RegisterEventHotKey.restype = ctypes.c_int32
        L.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]
        L.GetEventParameter.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                        ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p]
        L.GetEventParameter.restype = ctypes.c_int32

        def handler(_call: Any, event: Any, _user: Any) -> int:
            hk = HotKeyID()
            # '----' = the direct object of the event, 'hkid' = a hot key id
            if L.GetEventParameter(event, 0x2D2D2D2D, 0x686B6964, None, ctypes.sizeof(hk), None, ctypes.byref(hk)) == 0:
                try:
                    self.on_key(int(hk.id))
                except Exception:  # noqa: BLE001  (a Python error must not travel into the system's event loop)
                    log.exception("hot key %d", hk.id)
            return 0

        self._handler = self.Handler(handler)                 # keep it: the system calls it for as long as it is on
        spec = TypeSpec(0x6B657962, 5)                        # 'keyb', a hot key was pressed
        self.target = L.GetApplicationEventTarget()
        self.installed = ctypes.c_void_p()
        st = L.InstallEventHandler(self.target, self._handler, 1, ctypes.byref(spec), None, ctypes.byref(self.installed))
        if st != 0:
            log.warning("hot keys: no event handler (%d)", st)

    def add(self, key: int, mods: int, hk_id: int) -> bool:
        if hk_id in self.refs:
            return True
        ref = self.ct.c_void_p()
        st = self.lib.RegisterEventHotKey(key, mods, self.HotKeyID(0x594D4952, hk_id), self.target, 0, self.ct.byref(ref))
        if st != 0 or not ref.value:
            log.info("hot key %d is taken or failed (%d)", hk_id, st)      # another app holds it: not an error
            return False
        self.refs[hk_id] = ref
        return True

    def drop(self, hk_id: int) -> None:
        ref = self.refs.pop(hk_id, None)
        if ref is not None:
            self.lib.UnregisterEventHotKey(ref)

    def close(self) -> None:
        for hk_id in list(self.refs):
            self.drop(hk_id)
        if self.installed.value:
            self.lib.RemoveEventHandler(self.installed)
            self.installed = self.ct.c_void_p()


def yes(r: Any) -> bool:
    """A JavaScript `true` that came back through the web view (it arrives as a number object)."""
    return not isinstance(r, str) and r is not None and bool(r)


_classes: Dict[str, Any] = {}


def _cocoa() -> Dict[str, Any]:
    """The two Objective-C classes of the island, made once (a class name can be registered once per process)."""
    if _classes:
        return _classes
    import AppKit
    import objc
    import WebKit

    class YmirNotchPanel(AppKit.NSPanel):
        def canBecomeKeyWindow(self) -> bool:
            # Only the open island takes the keyboard. The closed one must not get it back when Ymir comes to the
            # front again (the system gives the keyboard to the window that had it last): it would swallow Cmd-Q.
            owner = getattr(self, "owner", None)
            return owner is None or owner.may_key()

        def canBecomeMainWindow(self) -> bool:
            return False

        def constrainFrameRect_toScreen_(self, rect: Any, screen: Any) -> Any:
            return rect                                        # it may sit over the menu bar

        def accessibilitySubrole(self) -> Any:
            return AppKit.NSAccessibilitySystemFloatingWindowSubrole      # window tilers leave it alone

        def performKeyEquivalent_(self, event: Any) -> bool:
            # While you type in the island, the menu bar shows the name of the app you came from, but a key would
            # go to Ymir's own menu. So Cmd-Q, Cmd-H and Cmd-W fold the island here: they never quit, hide or close
            # the office from under another app.
            owner = getattr(self, "owner", None)
            flags = event.modifierFlags() & AppKit.NSEventModifierFlagDeviceIndependentFlagsMask
            # Both readings of the key: with Command held, `characters` is the Latin letter also on a keyboard
            # that types Cyrillic, Greek or Hebrew; `charactersIgnoringModifiers` is the letter on Dvorak.
            typed = {str(event.characters() or "").lower(), str(event.charactersIgnoringModifiers() or "").lower()}
            if owner is not None and owner.mode in ("strip", "full") and flags == AppKit.NSEventModifierFlagCommand \
                    and typed & {"q", "h", "w"}:
                owner.guard(owner.collapse)
                return True
            return objc.super(YmirNotchPanel, self).performKeyEquivalent_(event)

        def sendEvent_(self, event: Any) -> None:
            # A click on the island always gives it the keyboard, so Esc and Cmd-J work after any click; in the open
            # island the cursor goes to the input line, so you can type after a click on any free place.
            owner = getattr(self, "owner", None)
            if owner is not None and event.type() == AppKit.NSEventTypeLeftMouseDown and not self.isKeyWindow():
                owner.take_key()
                if owner.mode in ("strip", "full"):
                    owner.focus_composer()
            objc.super(YmirNotchPanel, self).sendEvent_(event)

    class YmirNotchDelegate(AppKit.NSObject):
        """The web view's delegate. `owner` is the Notch; every method hands over and never raises."""

        def userContentController_didReceiveScriptMessage_(self, controller: Any, message: Any) -> None:
            try:
                if self.owner.own_page(message.frameInfo()):
                    self.owner.from_page(message.body())
            except Exception:  # noqa: BLE001
                log.exception("message from the page")

        def webView_decidePolicyForNavigationAction_decisionHandler_(self, webview: Any, action: Any, handler: Any) -> None:
            try:
                handler(1 if self.owner.may_load(action) else 0)        # 1 = allow, 0 = cancel
            except Exception:  # noqa: BLE001
                log.exception("navigation")
                handler(0)

        def webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_(
                self, webview: Any, config: Any, action: Any, features: Any) -> Any:
            self.owner.open_outside(action.request().URL())
            return None

        def webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(
                self, webview: Any, params: Any, frame: Any, handler: Any) -> None:
            self.owner.pick_files(params, handler)

        def webView_didFinishNavigation_(self, webview: Any, navigation: Any) -> None:
            self.owner.page_loaded()

        def webView_didFailProvisionalNavigation_withError_(self, webview: Any, navigation: Any, error: Any) -> None:
            self.owner.page_failed(error)

        def webView_requestMediaCapturePermissionForOrigin_initiatedByFrame_type_decisionHandler_(
                self, webview: Any, origin: Any, frame: Any, kind: Any, handler: Any) -> None:
            handler(2)                                         # deny: the island never asks for the microphone

    class YmirNotchWeb(WebKit.WKWebView):
        def willOpenMenu_withEvent_(self, menu: Any, event: Any) -> None:
            menu.removeAllItems()                              # no context menu (Reload, Inspect Element)

    class YmirMenuTarget(AppKit.NSObject):
        def ymirSettings_(self, sender: Any) -> None:
            fn = getattr(self, "run", None)
            if fn is not None:
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    log.exception("settings menu item")

    _classes.update(panel=YmirNotchPanel, delegate=YmirNotchDelegate, web=YmirNotchWeb, menu=YmirMenuTarget)
    return _classes


def notch_top(ns_screen: Any) -> float:
    """The height of the notch of a screen, 0 without one. macOS 11 has no safeAreaInsets (it came with macOS 12):
    there every screen counts as a screen without a notch."""
    fn = getattr(ns_screen, "safeAreaInsets", None)
    return float(fn().top) if callable(fn) else 0.0


def screen_of(ns_screen: Any, bar: float) -> Screen:
    f = ns_screen.frame()
    top = notch_top(ns_screen)
    lf, rf = getattr(ns_screen, "auxiliaryTopLeftArea", None), getattr(ns_screen, "auxiliaryTopRightArea", None)
    left = float(lf().size.width) if top > 0 and callable(lf) else 0.0
    right = float(rf().size.width) if top > 0 and callable(rf) else 0.0
    return Screen(f.origin.x, f.origin.y, f.size.width, f.size.height, top=top, left=left, right=right, bar=bar)


def pick_screen(screens: List[Any], main: Any) -> Any:
    """The screen the island lives on: the one with a notch, else the main one. None without any screen."""
    for s in screens:
        if notch_top(s) > 0:
            return s
    return main or (screens[0] if screens else None)


def read_screen() -> Optional[Screen]:
    import AppKit
    pick = pick_screen(list(AppKit.NSScreen.screens()), AppKit.NSScreen.mainScreen())
    return screen_of(pick, float(AppKit.NSStatusBar.systemStatusBar().thickness())) if pick is not None else None


def has_notch() -> bool:
    """Does any screen of this Mac have a notch right now? (False with the lid closed.)"""
    if not MAC:
        return False
    try:
        s = read_screen()
        return bool(s and s.has_notch)
    except Exception:  # noqa: BLE001  (no screen session)
        return False


class Notch:
    """The island. Every method runs on the main thread. start() shows it, stop() removes all of it: the panel, the
    timer, the mouse monitor and the hot keys."""

    def __init__(self, url: str, home: Path, prefs: Dict[str, Any], test: bool = False,
                 intro: Optional[Callable[[], None]] = None) -> None:
        self.url, self.home, self.prefs, self.test = url, home, dict(prefs), test
        self.intro = intro                     # set = show the first-time card once; called when the page showed it
        self.tall = False                      # the peek holds two lines of words (the first-time card)
        self.refused = 0                       # messages from a page that is not this app's
        self.mode = "pill"
        self.auto_full = False
        self.pane_until = 0.0                  # Option-Shift-Space asked the page for a thread: it may open the column
        self.far_y: Optional[float] = None     # under this height the mouse is far from the closed island (set by place)
        self.ignoring = False                  # what the panel was last told about clicks (True = they fall through)
        self.far_n = 0
        self.key_until = 0.0                   # until then the closed island may take the keyboard (it is about to open)
        self.last_in = False
        self.strip_want = 86.0
        self.wait_exit = False
        self.peek_until = 0.0
        self.picking = False
        self.scripted = False                  # a test walks the states: the mouse rules are off
        self.last_in = False
        self.in_since: Optional[float] = None
        self.last_inside = 0.0
        self.tgen = 0                          # one number per mode change: a newer change drops an older one's steps
        self.gen = 0                           # the same for the shape animation
        self.switch_gen = -1
        self.waiting: Dict[int, Callable[[Optional[float]], None]] = {}
        self.shape = (200.0, 32.0)
        self.s, self.r = shoulder("pill"), radius("pill")
        self.prev_app: Any = None
        self.prev_win: Any = None
        self.panel: Any = None
        self.ghost: Any = None
        self.keys: Optional[HotKeys] = None
        self.ctx_on = False
        self.tokens: List[Any] = []
        self.monitors: List[Any] = []
        self.timer: Any = None
        self.slow = 1.0
        self.z = 1.0                           # test only: the island n times as large (see the module text)
        self.fake: Optional[str] = None
        if test:
            try:
                self.slow = max(1.0, float(os.environ.get("YMIR_NOTCH_SLOW") or 1))
                self.z = min(3.0, max(1.0, float(os.environ.get("YMIR_NOTCH_SCALE") or 1)))
            except ValueError:
                self.slow = self.z = 1.0
            self.fake = os.environ.get("YMIR_NOTCH_TEST") or None
        self.screen: Optional[Screen] = None
        self.events: List[str] = []            # the last state changes, for the test's `state`

    # -- geometry --

    def read(self) -> Optional[Screen]:
        s = read_screen()
        if s and self.z != 1:                  # the same screen in units of the enlarged island
            s = Screen(*(v / self.z for v in (s.x, s.y, s.w, s.h, s.top, s.left, s.right)), s.bar)
        if s and self.fake:
            try:
                s = test_screen(s, self.fake)
            except ValueError:
                log.warning("YMIR_NOTCH_TEST=%r is not <width>x<height>", self.fake)
        return s

    def size(self, mode: str) -> Tuple[float, float]:
        assert self.screen
        w, h = self.screen.size(mode, self.strip_want, self.tall)
        return (w * self.z, h * self.z)

    def frame(self) -> Tuple[float, float, float, float]:
        assert self.screen
        x, y, w, h = self.screen.window()
        self.far_y = (self.screen.y + self.screen.h - 160) * self.z
        return (x * self.z, y * self.z, w * self.z, h * self.z)

    def bounds(self) -> Tuple[float, float]:
        f = self.panel.frame()
        return (f.size.width, f.size.height)

    def on_screen(self, dx: float = 0, dy: float = 0) -> Tuple[float, float, float, float]:
        """The black shape in screen points, optionally grown by a margin for the mouse."""
        x, y, w, h = shape_rect(self.bounds(), self.shape)
        f = self.panel.frame()
        return (f.origin.x + x - dx, f.origin.y + y - dy, w + 2 * dx, h + dy + 2)

    def note(self, what: str) -> None:
        log.info(what)
        self.events.append(f"{time.time():.3f} {what}")
        del self.events[:-60]

    # -- start and stop --

    def start(self) -> bool:
        import AppKit
        import Foundation
        import Quartz
        import WebKit
        if self.fake == "throw":
            raise RuntimeError("YMIR_NOTCH_TEST=throw")
        self.screen = self.read()
        if self.screen is None:
            log.info("no screen: the island is not shown")
            return False
        C = _cocoa()
        self.delegate = C["delegate"].alloc().init()
        self.delegate.owner = self
        cfg = WebKit.WKWebViewConfiguration.alloc().init()
        cfg.userContentController().addScriptMessageHandler_name_(self.delegate, "ymirNotch")
        self.web = C["web"].alloc().initWithFrame_configuration_(((0, 0), (10, 10)), cfg)
        self.web.setNavigationDelegate_(self.delegate)
        self.web.setUIDelegate_(self.delegate)
        self.web.setAllowsBackForwardNavigationGestures_(False)
        try:
            self.web.setValue_forKey_(False, "drawsBackground")       # the black comes from the island
        except Exception:  # noqa: BLE001
            log.info("the web view keeps its own background")
        self.web.setWantsLayer_(True)
        if self.z != 1:
            self.web.setPageZoom_(self.z)

        x, y, w, h = self.frame()
        style = AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel
        p = C["panel"].alloc().initWithContentRect_styleMask_backing_defer_(((x, y), (w, h)), style,
                                                                           AppKit.NSBackingStoreBuffered, False)
        p.owner = self
        p.setCollectionBehavior_(AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
                                 | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
                                 | AppKit.NSWindowCollectionBehaviorStationary
                                 | AppKit.NSWindowCollectionBehaviorIgnoresCycle)
        p.setFloatingPanel_(True)
        p.setLevel_(AppKit.NSPopUpMenuWindowLevel)          # after setFloatingPanel (it sets a level of its own):
        #                                                     above the menu bar, also the one of a full-screen app
        p.setHidesOnDeactivate_(False)
        p.setCanHide_(False)                                # Cmd-H hides the office window, not the island
        p.setOpaque_(False)
        p.setBackgroundColor_(AppKit.NSColor.clearColor())
        p.setHasShadow_(False)
        p.setAnimationBehavior_(AppKit.NSWindowAnimationBehaviorNone)
        p.setMovable_(False)
        p.setMovableByWindowBackground_(False)
        p.setReleasedWhenClosed_(False)
        p.setAcceptsMouseMovedEvents_(True)
        p.setIgnoresMouseEvents_(True)
        self.panel = p
        self.box = AppKit.NSView.alloc().initWithFrame_(((0, 0), (w, h)))
        self.box.setWantsLayer_(True)
        self.box.layer().setBackgroundColor_(Quartz.CGColorCreateGenericRGB(0, 0, 0, 1))
        self.mask = Quartz.CAShapeLayer.layer()
        self.mask.setFrame_(((0, 0), (w, h)))
        self.box.layer().setMask_(self.mask)
        self.box.addSubview_(self.web)
        p.setContentView_(self.box)
        self.shape = self.size("pill")
        self.go(self.shape, shoulder("pill"), radius("pill"), animate=False)

        nc = Foundation.NSNotificationCenter.defaultCenter()
        main_q = Foundation.NSOperationQueue.mainQueue()
        self.tokens = [
            nc.addObserverForName_object_queue_usingBlock_(AppKit.NSApplicationDidChangeScreenParametersNotification,
                                                           None, main_q, lambda n: self.guard(self.place)),
            nc.addObserverForName_object_queue_usingBlock_(AppKit.NSWindowDidBecomeKeyNotification, p, main_q,
                                                           lambda n: self.guard(self.became_key)),
            nc.addObserverForName_object_queue_usingBlock_(AppKit.NSWindowDidResignKeyNotification, p, main_q,
                                                           lambda n: self.guard(self.sync_keys)),
        ]
        # A click that goes to another app is a click outside the island (clicks outside the black shape fall
        # through, and a global monitor sees only events of other apps): the open island folds, and the app you
        # clicked keeps the keyboard.
        down = (AppKit.NSEventMaskLeftMouseDown | AppKit.NSEventMaskRightMouseDown | AppKit.NSEventMaskOtherMouseDown)
        self.monitors = [
            AppKit.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(down, lambda e: self.guard(self.click_away)),
            AppKit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(down, self._local_down),
        ]
        self.timer = Foundation.NSTimer.scheduledTimerWithTimeInterval_repeats_block_(
            0.05, True, lambda t: self.guard(self.tick))
        try:
            self.keys = HotKeys(self.on_key)
        except Exception:  # noqa: BLE001  (no Carbon: the island works with the mouse)
            log.exception("hot keys are off")
            self.keys = None
        self.set_global_key(bool(self.prefs.get("key")))
        self.load()
        p.orderFrontRegardless()
        self.note(f"start screen {self.screen} hover {self.prefs.get('hover')} key {self.prefs.get('key')}")
        return True

    def stop(self) -> None:
        import AppKit
        import Foundation
        if self.panel is None:
            return
        if self.timer is not None:
            self.timer.invalidate()
            self.timer = None
        for m in self.monitors:
            if m is not None:
                AppKit.NSEvent.removeMonitor_(m)
        self.monitors = []
        nc = Foundation.NSNotificationCenter.defaultCenter()
        for t in self.tokens:
            nc.removeObserver_(t)
        self.tokens = []
        if self.keys is not None:
            self.keys.close()
            self.keys = None
        self.ctx_on = False
        was_key = self.panel.isKeyWindow()
        try:
            self.web.configuration().userContentController().removeScriptMessageHandlerForName_("ymirNotch")
            self.web.setNavigationDelegate_(None)
            self.web.setUIDelegate_(None)
            self.web.loadHTMLString_baseURL_("", None)
        except Exception:  # noqa: BLE001
            log.exception("stop: web view")
        if self.ghost is not None:
            self.ghost.orderOut_(None)
            self.ghost = None
        self.panel.orderOut_(None)
        self.panel.owner = None
        self.panel.close()
        self.panel = None
        self.delegate.owner = None
        if was_key and self.prev_win is not None:
            self.prev_win.makeKeyWindow()
        self.note("stop")

    def guard(self, fn: Callable[[], Any]) -> Any:
        """Run a step that the system called; an error in it is logged, never raised into the event loop."""
        if self.panel is None:
            return None
        try:
            return fn()
        except Exception:  # noqa: BLE001
            log.exception("notch step %s", getattr(fn, "__name__", fn))
            return None

    def later(self, delay: float, fn: Callable[[], Any]) -> None:
        from PyObjCTools import AppHelper
        AppHelper.callLater(delay, lambda: self.guard(fn))

    def _local_down(self, event: Any) -> Any:
        """A click inside this app but not on the island (the office window): the open island folds."""
        if self.panel is not None and event.window() is not self.panel:
            self.guard(self.click_away)
        return event

    # -- the page --

    def load(self) -> None:
        import Foundation
        self.web.loadRequest_(Foundation.NSURLRequest.requestWithURL_(Foundation.NSURL.URLWithString_(self.url)))

    def js(self, code: str, then: Optional[Callable[[Any], None]] = None) -> None:
        def done(result: Any, error: Any) -> None:
            if then is not None:
                self.guard(lambda: then(None if error is not None else result))
        self.web.evaluateJavaScript_completionHandler_(code, done)

    def tell_page(self, mode: Optional[str] = None, gen: int = 0) -> None:
        assert self.screen
        self.js(f"window.ymirNotch&&(ymirNotch.island({int(self.screen.notch_h)},{int(self.screen.notch_w)},"
                f"{json.dumps(bool(self.prefs.get('key')))}),ymirNotch.mode({json.dumps(mode or self.mode)},{gen}))")

    def page_loaded(self) -> None:
        self.tell_page()
        self.later(1.5, self.tell_page)
        if self.intro is not None:
            self.later(2.5, self.first_card)

    def first_card(self) -> None:
        """The first-time card: asked for until the page has its words and shows it (at most 10 tries)."""
        if self.intro is None or self.mode != "pill":
            return
        self.tries = getattr(self, "tries", 0) + 1

        def after(r: Any) -> None:
            if not yes(r) and self.tries < 10:
                self.later(1.0, self.first_card)
        self.js("window.ymirNotch&&ymirNotch.first?ymirNotch.first():false", after)

    def own_page(self, frame: Any) -> bool:
        """A message counts only from the main frame of this app's own page (same scheme, host and port)."""
        import Foundation
        home = Foundation.NSURL.URLWithString_(self.url)
        o = frame.securityOrigin() if frame is not None else None
        ok = bool(o is not None and frame.isMainFrame() and str(o.protocol()) == str(home.scheme())
                  and str(o.host()) == str(home.host()) and int(o.port()) == int(home.port() or 0))
        if not ok:
            self.refused += 1
            self.note("a message from a page that is not this app's: refused")
        return ok

    def page_failed(self, error: Any) -> None:
        code = int(error.code())
        if code == -999 or (str(error.domain()) == "WebKitErrorDomain" and code in (101, 102)):
            return                                             # a cancelled load is not an outage
        self.note(f"the page did not load ({error.domain()} {code}); again in 5 s")
        self.later(5, self.load)

    def may_load(self, action: Any) -> bool:
        """The island shows one page. A link or a file opens outside it: in the default browser."""
        import Foundation
        u = action.request().URL()
        if u is None:
            return True
        scheme = str(u.scheme() or "")
        frame = action.targetFrame()
        if scheme in ("about", "blob", "data") or (frame is not None and not frame.isMainFrame()):
            return True
        home = Foundation.NSURL.URLWithString_(self.url)
        same = str(u.host() or "") == str(home.host() or "") and u.port() == home.port()
        if same and frame is not None and str(u.path() or "/") == str(home.path() or "/"):
            return True                                        # the page itself: its first load, a reload, #t12
        self.open_outside(u)
        return False

    def open_outside(self, url: Any) -> None:
        import AppKit
        if url is not None and str(url.scheme() or "") in ("http", "https", "mailto"):
            AppKit.NSWorkspace.sharedWorkspace().openURL_(url)

    def pick_files(self, params: Any, handler: Any) -> None:
        # The file dialog lives outside the island, and the system draws it in another process, so its clicks
        # look like clicks outside. While it is open, and half a second after, nothing folds the island.
        import AppKit
        self.picking = True
        self.note(f"file dialog: asked in {self.mode}")
        o = AppKit.NSOpenPanel.openPanel()
        o.setAllowsMultipleSelection_(bool(params.allowsMultipleSelection()))
        o.setCanChooseDirectories_(False)
        o.setLevel_(AppKit.NSModalPanelWindowLevel)
        AppKit.NSApp.activateIgnoringOtherApps_(True)

        def done(result: int) -> None:
            self.note(f"file dialog: closed with {int(result)}")
            handler(list(o.URLs()) if result == AppKit.NSModalResponseOK else None)
            self.last_inside = time.time()

            def after() -> None:
                self.picking = False
                self.last_inside = time.time()
                if self.mode in ("strip", "full"):
                    self.take_key()
                    self.focus_composer()
            self.later(0.5, after)
        o.beginWithCompletionHandler_(done)

    def from_page(self, d: Any) -> None:
        """What the page says: {h} the strip's height, {open} a click on the closed island, {peek} a new reply,
        {esc} Esc in an empty strip, {full} show the column, {pane} a thread opened or closed, {ready, h} the
        answer to a mode change."""
        if self.panel is None or not hasattr(d, "get"):
            return
        if d.get("ready") is not None:
            fn = self.waiting.pop(int(d["ready"]), None)
            if fn:
                h = d.get("h")
                fn(float(h) if isinstance(h, (int, float)) and h > 0 else None)
            return
        h = d.get("h")
        if isinstance(h, (int, float)) and abs(float(h) - self.strip_want) > 0.5:
            self.strip_want = float(h)
            if self.mode == "strip" and self.switch_gen != self.tgen:
                self.go(self.size("strip"), shoulder("strip"), radius("strip"), animate=self.panel.isVisible())
        if d.get("open") is not None:
            self.wait_exit = False
            self.open(focus=True)
        if d.get("peek") is not None and self.mode == "pill":
            self.tall = bool(d.get("first"))
            self.peek_until = time.time() + PEEK_S
            self.apply("peek")
            if d.get("first") and self.intro is not None:
                done, self.intro = self.intro, None
                done()
        if d.get("esc") is not None and self.mode in ("strip", "full"):
            self.collapse()
        if d.get("full") is not None:
            self.auto_full = False
            if self.mode != "full":
                self.apply("full")
            self.panel.orderFrontRegardless()
            if not self.panel.isKeyWindow():
                self.take_key()
            self.focus_composer()
        if isinstance(d.get("pane"), (bool, int)):
            # A thread opened in the page makes the column; the column that came this way goes back to the line
            # when the thread closes. A closed island stays closed (the page closes its thread a moment after a
            # fold, and its report of that must open nothing); only Option-Shift-Space opens a thread from there.
            pane = bool(d["pane"])
            asked, self.pane_until = time.time() < self.pane_until, 0.0
            self.note(f"page: thread {'open' if pane else 'closed'} in {self.mode}")
            if pane and (self.mode == "strip" or (asked and self.mode in ("pill", "peek"))):
                self.apply("full")
                self.auto_full = True
                self.panel.orderFrontRegardless()
            elif not pane and self.auto_full and self.mode == "full":
                self.apply("strip")
                if self.panel.isKeyWindow():
                    self.focus_composer()
            elif not pane and self.mode in ("strip", "full") and self.panel.isKeyWindow():
                self.focus_composer()

    # -- the shape --

    def path(self, size: Tuple[float, float], s: float, r: float) -> Any:
        import Quartz
        p = Quartz.CGPathCreateMutable()
        for step in island_points(shape_rect(self.bounds(), size), s, r):
            if step[0] == "move":
                Quartz.CGPathMoveToPoint(p, None, step[1], step[2])
            elif step[0] == "line":
                Quartz.CGPathAddLineToPoint(p, None, step[1], step[2])
            elif step[0] == "arc":
                Quartz.CGPathAddArc(p, None, step[1], step[2], step[3], step[4], step[5], step[6])
            else:
                Quartz.CGPathCloseSubpath(p)
        return p

    def place_web(self, size: Tuple[float, float], s: float) -> None:
        """The web view always fills the shape (minus the shoulders), hung from the top, so its content never moves."""
        import Quartz
        x, y, w, h = shape_rect(self.bounds(), size)
        Quartz.CATransaction.begin()
        Quartz.CATransaction.setDisableActions_(True)
        self.web.setFrame_(((x + s, y), (max(1.0, w - 2 * s), h)))
        Quartz.CATransaction.commit()

    @property
    def busy(self) -> bool:
        return self.mask.animationForKey_("morph") is not None

    def go(self, size: Tuple[float, float], s: float, r: float, animate: bool,
           done: Optional[Callable[[], None]] = None) -> None:
        """Move the shape. Growing springs; shrinking eases, and the web view takes its new size at once and rides
        up with the bottom edge, so the row and the input line stay inside the shrinking mask."""
        import Quartz
        s, r = s * self.z, r * self.z
        self.gen += 1
        my = self.gen
        shown = self.mask.presentationLayer()
        from_path = (shown.path() if shown is not None else None) or self.mask.path()
        grow = size[1] > self.shape[1] + 0.5 or size[0] > self.shape[0] + 0.5
        to_path = self.path(size, s, r)
        old_h = Quartz.CGPathGetBoundingBox(from_path).size.height if from_path is not None else self.shape[1]
        self.shape, self.s, self.r = size, s, r
        self.place_web(size, s)
        if animate and not grow:
            dy = old_h - size[1]
            layer = self.web.layer()
            if dy > 1 and layer is not None:
                slide = Quartz.CABasicAnimation.animationWithKeyPath_("transform.translation.y")
                slide.setFromValue_(-dy)
                slide.setToValue_(0)
                slide.setDuration_(0.2)
                slide.setTimingFunction_(Quartz.CAMediaTimingFunction.functionWithControlPoints____(0.4, 0, 0.6, 1))
                slide.setSpeed_(1 / self.slow)
                layer.removeAnimationForKey_("slide")
                layer.addAnimation_forKey_(slide, "slide")
        if not animate or from_path is None:
            Quartz.CATransaction.begin()
            Quartz.CATransaction.setDisableActions_(True)
            self.mask.removeAnimationForKey_("morph")
            self.mask.setPath_(to_path)
            Quartz.CATransaction.commit()
            if done:
                done()
            return

        def finished() -> None:
            if self.panel is None or self.gen != my:
                return
            if done:
                self.guard(done)
        Quartz.CATransaction.begin()
        Quartz.CATransaction.setCompletionBlock_(finished)
        if grow:
            a = Quartz.CASpringAnimation.animationWithKeyPath_("path")
            a.setMass_(1)
            a.setStiffness_(320)
            a.setDamping_(26)
            a.setInitialVelocity_(0)
            a.setDuration_(a.settlingDuration())
        else:
            a = Quartz.CABasicAnimation.animationWithKeyPath_("path")
            a.setDuration_(0.2)
            a.setTimingFunction_(Quartz.CAMediaTimingFunction.functionWithControlPoints____(0.4, 0, 0.6, 1))
        a.setSpeed_(1 / self.slow)
        a.setFromValue_(from_path)
        a.setToValue_(to_path)
        Quartz.CATransaction.setDisableActions_(True)
        self.mask.setPath_(to_path)
        self.mask.removeAnimationForKey_("morph")
        self.mask.addAnimation_forKey_(a, "morph")
        Quartz.CATransaction.commit()

    def fade(self, to: float, dur: float, delay: float = 0) -> None:
        """Opacity of the content, from what is on screen now (an interrupted fade never jumps)."""
        import Quartz
        layer = self.web.layer()
        if layer is None:
            return
        shown = layer.presentationLayer()
        cur = shown.opacity() if shown is not None else layer.opacity()
        Quartz.CATransaction.begin()
        Quartz.CATransaction.setDisableActions_(True)
        layer.removeAnimationForKey_("fade")
        layer.setOpacity_(to)
        if dur > 0 and abs(cur - to) > 0.01:
            f = Quartz.CABasicAnimation.animationWithKeyPath_("opacity")
            f.setFromValue_(cur)
            f.setToValue_(to)
            f.setDuration_(dur)
            f.setSpeed_(1 / self.slow)
            if delay > 0:
                f.setBeginTime_(Quartz.CACurrentMediaTime() + delay * self.slow)
                f.setFillMode_(Quartz.kCAFillModeBackwards)
            layer.addAnimation_forKey_(f, "fade")
        Quartz.CATransaction.commit()

    def place(self) -> None:
        """The screens changed (lid, external screen, resolution): hang the panel on the right screen again."""
        s = self.read()
        if s is None:
            return
        self.screen = s
        x, y, w, h = self.frame()
        self.panel.setFrame_display_animate_(((x, y), (w, h)), True, False)
        self.box.setFrame_(((0, 0), (w, h)))
        self.mask.setFrame_(((0, 0), (w, h)))
        self.go(self.size(self.mode), shoulder(self.mode), radius(self.mode), animate=False)
        self.tell_page()
        self.note(f"placed on {s}")

    # -- the states --

    def apply(self, m: str, animate: bool = True) -> None:
        """Every state change goes through here, one rule per kind of change:
        fold   (to pill, or from the open island to peek): text out, the shape folds, the page switches while hidden, text in.
        card   (pill to peek): the card grows out of the closed notch like an unfold: words as soon as the page has drawn.
        unfold (pill or peek to strip or full): the shape springs at once, text hidden until the page has drawn.
        resize (strip and full): text stays; the page switches first, then the shape moves once, to the measured size.
        A newer change drops the steps of an older one, and every path ends with the text visible."""
        old, self.mode = self.mode, m
        if m != "full":
            self.auto_full = False
        self.tgen += 1
        g, t0 = self.tgen, time.time()
        anim = animate and bool(self.panel.isVisible())
        if old != m:
            self.note(f"mode {old} -> {m} #{g}{' (replaces one that was running)' if self.busy or self.switch_gen >= 0 else ''}")
        self.sync_keys()
        closed_new, closed_old = m in ("pill", "peek"), old in ("pill", "peek")

        def shape(done: Optional[Callable[[], None]] = None) -> None:
            self.go(self.size(m), shoulder(m), radius(m), animate=anim, done=done)

        def ready() -> None:
            if self.switch_gen == g:
                self.switch_gen = -1
            self.note(f"  #{g} {m} ready after {int((time.time() - t0) * 1000)} ms")

        if not anim:
            self.tell_page(m)
            shape()
            self.fade(1, 0)
            return
        if old == m:
            shape()
            self.fade(1, 0.12)
            return
        self.switch_gen = g
        if closed_new and not (m == "peek" and old == "pill"):
            self.fade(0, 0.09)

            def folded() -> None:
                if self.tgen != g:
                    return

                def shown(_h: Optional[float]) -> None:
                    if self.tgen != g:
                        return
                    self.fade(1, 0.14)
                    ready()
                self.page_switch(m, g, shown)
            shape(folded)
        elif closed_old:
            self.fade(0, 0.05)
            shape()

            def drawn(h: Optional[float]) -> None:
                if self.tgen != g:
                    return
                if m == "strip" and h is not None and h > 20 and abs(h - self.strip_want) > 0.5:
                    self.strip_want = h
                    shape()
                self.fade(1, 0.2)
                ready()
            self.page_switch(m, g, drawn)
        else:
            def switched(h: Optional[float]) -> None:
                if self.tgen != g:
                    return
                if m == "strip" and h is not None and h > 20:
                    self.strip_want = h
                shape()
                self.fade(1, 0.12)
                ready()
            self.page_switch(m, g, switched)

    def page_switch(self, m: str, g: int, then: Callable[[Optional[float]], None]) -> None:
        """Switch the page to mode m. It answers {ready: g, h} two frames later, with the strip's real height."""
        fired = [False]

        def finish(h: Optional[float]) -> None:
            if fired[0]:
                return
            fired[0] = True
            self.waiting.pop(g, None)
            then(h)

        def late() -> None:
            if not fired[0]:
                self.note(f"  #{g} the page did not answer in {int(PAGE_WAIT_S * 1000)} ms ({m}); shown anyway")
                finish(None)
        self.waiting[g] = finish
        self.tell_page(m, g)
        self.later(PAGE_WAIT_S, late)

    def remember_front(self) -> None:
        """The app (or the office window) that had the keyboard before the island took it; Esc gives it back."""
        import AppKit
        a = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        if a is not None and a.processIdentifier() != os.getpid():
            self.prev_app, self.prev_win = a, None
        else:
            k = AppKit.NSApp.keyWindow()
            if k is not None and k is not self.panel:
                self.prev_app, self.prev_win = None, k

    def may_key(self) -> bool:
        """The island may have the keyboard: it is open, or it was just asked to take it (a click or a key opens it)."""
        return self.mode in ("strip", "full") or time.time() < self.key_until

    def take_key(self) -> None:
        if not self.panel.isKeyWindow():
            self.remember_front()
        self.key_until = time.time() + 1.5
        self.panel.makeKeyWindow()

    def drop_key(self) -> None:
        """The closed island got the keyboard (it must not have it): hand it to the office window, else reorder."""
        import AppKit
        if self.panel is None or self.may_key() or not self.panel.isKeyWindow():
            return
        self.note("the closed island had the keyboard: handed on")
        self.panel.makeFirstResponder_(None)
        for w in AppKit.NSApp.orderedWindows():
            if w is not self.panel and w.isVisible() and w.canBecomeKeyWindow():
                w.makeKeyWindow()
                return
        self.ghost_reorder()

    def collapse(self, hand_back: bool = True) -> None:
        was_key = bool(self.panel.isKeyWindow())
        self.apply("pill")
        if was_key:
            # First hand the keyboard back to where you came from. Only if the island still has it after the fold:
            # take the panel out and put it back, behind a still copy (so nothing blinks).
            self.panel.makeFirstResponder_(None)
            if hand_back:
                if self.prev_win is not None and self.prev_win.isVisible():
                    self.prev_win.makeKeyWindow()
                elif self.prev_app is not None:
                    self.prev_app.activateWithOptions_(0)

            def check() -> None:
                if self.panel.isKeyWindow() and self.mode == "pill":
                    self.note("collapse: still has the keyboard, reorder behind a copy")
                    self.ghost_reorder()
            self.later(0.35 * self.slow, check)
        self.wait_exit = True
        self.in_since = None
        self.sync_keys()

    def ghost_reorder(self) -> None:
        import AppKit
        import Quartz

        def shot(image: Any, _error: Any) -> None:
            if self.panel is None or not self.panel.isKeyWindow() or self.mode != "pill":
                return
            f = self.panel.frame()
            style = AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel
            g = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(f, style, AppKit.NSBackingStoreBuffered, False)
            g.setLevel_(self.panel.level())
            g.setCollectionBehavior_(self.panel.collectionBehavior())
            g.setOpaque_(False)
            g.setBackgroundColor_(AppKit.NSColor.clearColor())
            g.setHasShadow_(False)
            g.setIgnoresMouseEvents_(True)
            g.setAnimationBehavior_(AppKit.NSWindowAnimationBehaviorNone)
            g.setReleasedWhenClosed_(False)
            b = AppKit.NSView.alloc().initWithFrame_(((0, 0), (f.size.width, f.size.height)))
            b.setWantsLayer_(True)
            b.layer().setBackgroundColor_(Quartz.CGColorCreateGenericRGB(0, 0, 0, 1))
            mk = Quartz.CAShapeLayer.layer()
            mk.setFrame_(((0, 0), (f.size.width, f.size.height)))
            mk.setPath_(self.path(self.shape, self.s, self.r))
            b.layer().setMask_(mk)
            if image is not None:
                iv = AppKit.NSImageView.alloc().initWithFrame_(self.web.frame())
                iv.setImage_(image)
                iv.setImageScaling_(AppKit.NSImageScaleAxesIndependently)
                b.addSubview_(iv)
            g.setContentView_(b)
            g.orderFrontRegardless()
            self.ghost = g

            def swap() -> None:
                self.panel.orderOut_(None)
                self.panel.orderFrontRegardless()

                def drop() -> None:
                    if self.ghost is not None:
                        self.ghost.orderOut_(None)
                        self.ghost = None
                self.later(0.15, drop)
            self.later(0, swap)
        self.web.takeSnapshotWithConfiguration_completionHandler_(None, lambda i, e: self.guard(lambda: shot(i, e)))

    def open(self, focus: bool) -> None:
        if self.mode in ("pill", "peek"):
            self.apply("strip")
        self.panel.orderFrontRegardless()
        if focus:
            self.take_key()
            self.focus_composer()
        self.sync_keys()

    def focus_composer(self) -> None:
        def f() -> None:
            self.panel.makeFirstResponder_(self.web)
            self.js("window.ymirNotch&&ymirNotch.focus()")
        self.later(0.06, f)

    def inside(self, rect: Tuple[float, float, float, float], p: Any) -> bool:
        return rect[0] <= p.x <= rect[0] + rect[2] and rect[1] <= p.y <= rect[1] + rect[3]

    def tick(self) -> None:
        """20 times a second: is the mouse on the black shape? Then the island takes clicks, else they fall
        through. Resting on the closed island opens the strip; away from an open strip without the keyboard folds it."""
        import AppKit
        if self.scripted:
            return
        p = AppKit.NSEvent.mouseLocation()
        if self.mode == "pill" and self.far_y is not None and p.y < self.far_y and not self.last_in:
            # Closed and the mouse is far below the top edge: it has left the island (so the next rest on it opens
            # it again), clicks fall through, and there is nothing else to work out.
            self.wait_exit, self.in_since = False, None
            self.far_n += 1
            if not self.ignoring or self.far_n % 20 == 0:      # asked again once a second
                if not self.panel.ignoresMouseEvents():
                    self.panel.setIgnoresMouseEvents_(True)
                self.ignoring = True
            return
        exact = self.inside(self.on_screen(), p)
        if self.ignoring == exact or bool(self.panel.ignoresMouseEvents()) == exact:
            self.ignoring = not exact
            self.panel.setIgnoresMouseEvents_(not exact)
        closed = self.mode in ("pill", "peek")
        zone = self.on_screen(36, 26) if closed else self.on_screen(10, 10)
        is_in = self.inside(zone, p)
        self.last_in = is_in
        now = time.time()
        if is_in:
            if self.in_since is None:
                self.in_since = now
            self.last_inside = now
        else:
            self.in_since = None
            self.wait_exit = False
        if self.mode == "peek" and now > self.peek_until and not is_in:
            self.apply("pill")
        if closed and self.prefs.get("hover") and not self.wait_exit and self.in_since is not None \
                and now - self.in_since >= HOVER_S and AppKit.NSEvent.pressedMouseButtons() == 0:
            self.note("the mouse rests on the island: open")
            self.open(focus=False)
        elif self.mode == "strip" and not is_in and now - self.last_inside > AWAY_S \
                and not self.panel.isKeyWindow() and not self.picking:
            self.apply("pill")

    def click_away(self) -> None:
        import AppKit
        if self.scripted or self.mode not in ("strip", "full") or self.picking:
            return
        if self.inside(self.on_screen(), AppKit.NSEvent.mouseLocation()):
            return
        self.note(f"click outside in {self.mode}: fold")
        self.collapse(hand_back=False)

    # -- the keys --

    def toggle(self) -> None:
        """Option-Space: open with the cursor in the input line; again closes. While a reply peeks (or within 12 s
        of it), it opens that reply's thread."""
        if self.mode not in ("pill", "peek") and self.panel.isKeyWindow():
            self.collapse()
            return
        self.panel.orderFrontRegardless()
        self.take_key()

        def after(r: Any) -> None:
            if yes(r):
                self.note("toggle: opened the reply that peeked")
                self.focus_composer()
                self.sync_keys()
            else:
                self.open(focus=True)
        self.js("window.ymirNotch&&ymirNotch.peekOpen?ymirNotch.peekOpen():false", after)

    def latest(self) -> None:
        """Option-Shift-Space: the newest thread with a reply you have not opened."""
        self.panel.orderFrontRegardless()
        self.take_key()
        self.pane_until = time.time() + 3.0

        def after(r: Any) -> None:
            if not yes(r):
                self.pane_until = 0.0
                self.open(focus=True)
            self.focus_composer()
        self.js("window.ymirNotch&&ymirNotch.latest&&ymirNotch.latest()", after)

    def toggle_size(self) -> None:
        self.apply("strip" if self.mode == "full" else "full")
        self.panel.orderFrontRegardless()
        if self.panel.isKeyWindow():
            self.focus_composer()

    def escape(self) -> None:
        """Esc: the page closes the top-most thing it has (a menu, a dialog); else the island folds."""
        def after(r: Any) -> None:
            what = r if isinstance(r, str) else "close"
            self.note(f"esc -> {what} in {self.mode}")
            if what == "page":
                return
            if what == "back":
                self.focus_composer()
            elif what == "strip":
                self.apply("strip")
                self.focus_composer()
            else:
                self.collapse()
        self.js("window.ymirNotch&&ymirNotch.esc?ymirNotch.esc():'close'", after)

    def back(self) -> None:
        self.js("window.ymirNotch&&ymirNotch.back&&ymirNotch.back()", lambda r: self.focus_composer())

    def number(self, n: int) -> None:
        """Cmd-1 = #general in the column; Cmd-2..9 = the threads in the row. The key of the view you are in
        toggles it."""
        closed = self.mode in ("pill", "peek")
        if closed and n != 1:
            self.open(focus=True)
        if closed and n == 1:
            self.panel.orderFrontRegardless()
            self.take_key()

        def after(r: Any) -> None:
            what = r if isinstance(r, str) else ""
            self.note(f"num {n} -> {what or r} in {self.mode}")
            if what == "close":
                self.collapse()
                return
            if what == "strip":
                self.apply("strip")
                self.focus_composer()
                return
            if what == "general":
                self.auto_full = False
                if self.mode != "full":
                    self.apply("full")
            self.focus_composer()
        self.js(f"window.ymirNotch&&ymirNotch.num&&ymirNotch.num({int(n)})", after)

    def on_key(self, k: int) -> None:
        if self.panel is None:
            return
        if k == HK_TOGGLE:
            self.toggle()
        elif k == HK_LATEST:
            self.latest()
        elif k == HK_ESC:
            self.escape()
        elif k == HK_SIZE:
            self.toggle_size()
        elif k in (HK_BACK, HK_NUM0):
            self.back()
        elif HK_NUM0 < k <= HK_NUM0 + 9:
            self.number(k - HK_NUM0)

    def set_global_key(self, on: bool) -> None:
        """Option-Space and Option-Shift-Space from every app (the `key` setting)."""
        if self.keys is None:
            return
        if on:
            self.keys.add(K_SPACE, M_OPT, HK_TOGGLE)
            self.keys.add(K_SPACE, M_OPT | M_SHIFT, HK_LATEST)
        else:
            self.keys.drop(HK_TOGGLE)
            self.keys.drop(HK_LATEST)

    def became_key(self) -> None:
        self.sync_keys()
        if not self.may_key():                 # the system gave the closed island the keyboard (Ymir came to the front)
            self.later(0.05, self.drop_key)
        self.later(1.6, self.drop_key)         # asked to open but still closed then: it must not keep the keyboard

    def sync_keys(self) -> None:
        """The island's own keys are held only while it has the keyboard. Then they work whatever the page has
        focused; at every other time Esc, Cmd-J and the Cmd-number keys stay with the app you are in."""
        if self.keys is None or self.panel is None:
            return
        want = bool(self.panel.isKeyWindow())
        if want == self.ctx_on:
            return
        self.ctx_on = want
        ids = [(K_ESC, 0, HK_ESC), (K_J, M_CMD, HK_SIZE), (K_LBRACKET, M_CMD, HK_BACK)]
        ids += [(code, M_CMD, HK_NUM0 + i) for i, code in enumerate(K_DIGITS)]
        for key, mods, hk_id in ids:
            if want:
                self.keys.add(key, mods, hk_id)
            else:
                self.keys.drop(hk_id)

    def set_prefs(self, prefs: Dict[str, Any]) -> None:
        self.prefs = dict(prefs)
        self.set_global_key(bool(prefs.get("key")))
        if self.panel is not None:
            self.tell_page()

    # -- the smoke test's hands --

    def state(self) -> Dict[str, Any]:
        import AppKit
        f = self.panel.frame()
        w = self.web.frame()
        front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        return {"mode": self.mode, "shape": list(self.on_screen()), "frame": [f.origin.x, f.origin.y, f.size.width, f.size.height],
                "web": [f.origin.x + w.origin.x, f.origin.y + w.origin.y, w.size.width, w.size.height],
                "behavior": int(self.panel.collectionBehavior()), "can_hide": bool(self.panel.canHide()),
                "front_app": str(front.bundleIdentifier() or front.localizedName() or "") if front is not None else "",
                "picking": self.picking, "web_class": type(self.web).__name__, "zoom": self.z,
                "shoulder": self.s / self.z, "radius": self.r / self.z,
                "screen": self.screen.__dict__ if self.screen else None, "visible": bool(self.panel.isVisible()),
                "key": bool(self.panel.isKeyWindow()), "ignores_mouse": bool(self.panel.ignoresMouseEvents()),
                "level": int(self.panel.level()), "window": int(self.panel.windowNumber()),
                "hot_keys": sorted(self.keys.refs) if self.keys else None, "monitors": len(self.monitors),
                "timer": self.timer is not None, "busy": self.busy, "strip_want": self.strip_want,
                "refused": self.refused, "intro_pending": self.intro is not None,
                "mouse": [AppKit.NSEvent.mouseLocation().x, AppKit.NSEvent.mouseLocation().y],
                "app_active": bool(AppKit.NSApp.isActive()), "scripted": self.scripted, "fake": self.fake,
                "slow": self.slow, "events": self.events[-25:]}

    def command(self, line: str, answer: Callable[[Any], None]) -> None:
        """One line from the smoke test. `answer` gets a value that json can write."""
        word, _, rest = line.strip().partition(" ")
        if word == "state":
            answer(self.state())
        elif word == "js":
            self.js(rest, lambda r: answer({"result": r if isinstance(r, (str, int, float, bool, type(None))) else str(r)}))
        elif word == "mode" and rest in MODES:
            if rest == "peek":
                self.peek_until = time.time() + 3600
            self.apply(rest)
            answer({"ok": True})
        elif word == "scripted":
            self.scripted = rest == "on"
            answer({"ok": True})
        elif word == "key" and rest.isdigit():
            self.on_key(int(rest))
            answer({"ok": True})
        elif word in ("open", "collapse", "toggle", "latest", "escape", "back", "toggle_size", "place"):
            if word == "open":
                self.open(focus=rest == "focus")
            else:
                getattr(self, word)()
            answer({"ok": True})
        else:
            answer({"error": f"unknown: {line[:40]}"})


class Controller:
    """What the desktop app holds: it reads the settings, shows or removes the island, and answers the page's
    settings calls. Its methods may be called from any thread; the island itself is touched on the main thread."""

    def __init__(self, url: str, home: Path, open_settings: Optional[Callable[[], None]] = None) -> None:
        self.url, self.home, self.open_settings = url, home, open_settings
        self.test = bool(os.environ.get("YMIR_DESKTOP_TEST"))
        self.notch: Optional[Notch] = None
        self.last: Optional[Notch] = None      # the island that was taken down last (the smoke test reads what it left)
        self.seen_notch = False
        self.menu_target: Any = None
        self.watch: Any = None

    def notch_here(self) -> bool:
        """This Mac has a notch right now (or the smoke test says so with a size)."""
        fake = os.environ.get("YMIR_NOTCH_TEST") or ""
        return self.seen_notch or bool(self.test and "x" in fake.lower())

    def view(self) -> Dict[str, Any]:
        """For Settings: what is chosen, what is shown, and whether this Mac has a notch."""
        p = load_prefs(self.home)
        hn = self.notch_here()
        return {"available": True, "has_notch": hn, "chosen": p.get("on"), "on": wanted(p, hn), "hover": p["hover"],
                "key": p["key"], "keys_row": KEYS_ROW, "intro": bool(p.get("intro")), "shown": self.notch is not None}

    def menu(self) -> None:
        """The Settings item of the app menu (Cmd-comma), once. Its word comes from static/strings.json."""
        if self.menu_target is not None or self.open_settings is None:
            return
        import AppKit

        from . import server
        main = AppKit.NSApp.mainMenu()
        if main is None or main.numberOfItems() == 0:
            return
        app_menu = main.itemAtIndex_(0).submenu()
        try:
            words = json.loads((server.static_dir() / "strings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            words = {}
        self.menu_target = _cocoa()["menu"].alloc().init()
        self.menu_target.run = self.open_settings
        item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            words.get("app.menu.settings") or "[app.menu.settings]", "ymirSettings:", ",")
        item.setTarget_(self.menu_target)
        at = min(2, app_menu.numberOfItems())                 # after "About Ymir" and its line
        app_menu.insertItem_atIndex_(item, at)
        app_menu.insertItem_atIndex_(AppKit.NSMenuItem.separatorItem(), at + 1)

    def change(self, change: Dict[str, Any]) -> Dict[str, Any]:
        save_prefs(self.home, change)
        self.apply()
        return self.view()

    def apply(self) -> None:
        from PyObjCTools import AppHelper
        AppHelper.callAfter(self._apply)

    def _apply(self) -> None:
        try:
            self.menu()
            if self.watch is None:
                # The screens changed (the lid opened, a screen was plugged in): work the default out again, so a
                # MacBook that started with its lid closed gets its notch without a restart.
                import AppKit
                import Foundation
                self.watch = Foundation.NSNotificationCenter.defaultCenter().addObserverForName_object_queue_usingBlock_(
                    AppKit.NSApplicationDidChangeScreenParametersNotification, None,
                    Foundation.NSOperationQueue.mainQueue(), lambda n: self._apply())
        except Exception as e:  # noqa: BLE001
            log.error("no Settings item in the app menu: %r", e)
        n: Optional[Notch] = None
        try:
            p = load_prefs(self.home)
            self.seen_notch = has_notch()
            want = wanted(p, self.notch_here())
            if want and self.notch is None:
                # The first-time card: only when the notch is on by itself (no choice in the file) and the card was
                # never shown. Never after you turned the switch on by hand.
                first = "on" not in p and not p.get("intro")
                n = Notch(self.url, self.home, p, test=self.test,
                          intro=(lambda: save_prefs(self.home, {"intro": True})) if first else None)
                if n.start():
                    self.notch = n
            elif not want and self.notch is not None:
                self.notch.stop()
                self.last, self.notch = self.notch, None
            elif self.notch is not None:
                self.notch.set_prefs(p)
        except Exception as e:  # noqa: BLE001  (the office must run when the notch cannot)
            log.error("the notch could not start and stays off: %r", e)
            try:
                if n is not None and self.notch is None:
                    n.stop()                                   # take down what a half-made start left
            except Exception:  # noqa: BLE001
                pass

    def close(self) -> None:
        """The app ends. On the main thread the island is taken down in order; from another thread nothing is
        touched (the process ends a moment later, and the system removes the window, the monitor and the keys)."""
        try:
            import Foundation
            if self.notch is not None and Foundation.NSThread.isMainThread():
                self.notch.stop()
                self.notch = None
        except Exception:  # noqa: BLE001
            log.exception("the island did not stop cleanly")

    def test_driver(self, stop: Any) -> None:
        """YMIR_DESKTOP_TEST: carry out lines from YMIR_HOME/notch-eval.txt (a thread of its own)."""
        from PyObjCTools import AppHelper
        inbox, out = self.home / "notch-eval.txt", self.home / "notch-eval.out"

        def write(v: Any) -> None:
            tmp = out.with_suffix(".tmp")
            tmp.write_text(json.dumps(v, default=str), encoding="utf-8")
            os.replace(tmp, out)

        def run(line: str) -> None:
            try:
                word, _, rest = line.strip().partition(" ")
                if word == "fake":                             # the screens "change": a notch of this size, or none
                    import AppKit
                    import Foundation
                    os.environ.pop("YMIR_NOTCH_TEST", None)
                    if rest and rest != "none":
                        os.environ["YMIR_NOTCH_TEST"] = rest
                    Foundation.NSNotificationCenter.defaultCenter().postNotificationName_object_(
                        AppKit.NSApplicationDidChangeScreenParametersNotification, AppKit.NSApp)
                    write({"ok": True, "view": self.view()})
                elif word == "park":                           # the big window small, in the bottom right corner
                    import AppKit
                    done = []
                    for w in AppKit.NSApp.windows():
                        if (self.notch is not None and w is self.notch.panel) or not w.isVisible() or w.frame().size.width < 300:
                            continue
                        vf = w.screen().visibleFrame()
                        w.setFrame_display_(((vf.origin.x + vf.size.width - 660, vf.origin.y + 10), (640, 480)), True)
                        done.append([w.frame().origin.x, w.frame().origin.y])
                    write({"ok": bool(done), "windows": done})
                elif word == "big":                            # the big window as large as the screen allows, its page zoomed
                    import AppKit
                    import WebKit

                    def web_of(view: Any) -> Any:
                        if view is None or isinstance(view, WebKit.WKWebView):
                            return view
                        for sub in view.subviews():
                            got = web_of(sub)
                            if got is not None:
                                return got
                        return None
                    done = []
                    for w in AppKit.NSApp.windows():
                        if (self.notch is not None and w is self.notch.panel) or not w.isVisible() or w.frame().size.width < 300:
                            continue
                        vf = w.screen().visibleFrame()
                        w.setFrame_display_(((vf.origin.x + 24, vf.origin.y + 24), (vf.size.width - 48, vf.size.height - 48)), True)
                        web = web_of(w.contentView())
                        if web is not None:
                            web.setPageZoom_(float(rest or 1))
                            done.append([w.frame().size.width, w.frame().size.height])
                    write({"ok": bool(done), "windows": done})
                elif word == "gone":                           # what the last island left behind after stop()
                    n = self.last
                    write({"stopped": n is not None, "panel": n is not None and n.panel is not None,
                           "timer": n is not None and n.timer is not None, "monitors": len(n.monitors) if n else None,
                           "observers": len(n.tokens) if n else None, "hot_keys": n is not None and n.keys is not None,
                           "shown": self.notch is not None})
                elif line.strip() == "view":
                    write(self.view())
                elif self.notch is None:
                    write({"error": "no island", "view": self.view()})
                else:
                    self.notch.command(line, write)
            except Exception as e:  # noqa: BLE001  (the test reads the error)
                write({"error": repr(e)})
        while not stop.wait(0.1):
            if inbox.exists():
                try:
                    line = inbox.read_text(encoding="utf-8")
                    inbox.unlink()
                except OSError:
                    continue
                AppHelper.callAfter(run, line)
