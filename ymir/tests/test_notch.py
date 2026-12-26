"""The notch (ymir/notch.py): the part without macOS. Where the island sits and how big it is on each kind of
screen, which screen it picks, the default at every start, and what the settings file holds."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from ymir import notch


def ns_screen(w, h, top=None, left=0.0, right=0.0, x=0.0, y=0.0):
    """A stand-in for NSScreen. top=None = macOS 11: the screen has no safeAreaInsets and no auxiliary areas."""
    s = NS(frame=lambda: NS(origin=NS(x=x, y=y), size=NS(width=w, height=h)))
    if top is not None:
        s.safeAreaInsets = lambda: NS(top=top)
        s.auxiliaryTopLeftArea = lambda: NS(size=NS(width=left))
        s.auxiliaryTopRightArea = lambda: NS(size=NS(width=right))
    return s


# Screens in points at the default scaling. The notch sizes are test values of the right order (a notch about 180 to
# 200 points wide and 32 to 38 high); nobody on the team measured them on such a MacBook.
SCREENS = {
    "pro14": (1512, 982, 32, 663, 664),
    "pro16": (1728, 1117, 32, 771, 772),
    "air13": (1470, 956, 32, 642, 643),
    "air15": (1710, 1112, 32, 762, 763),
    "pro14-more-space": (1800, 1169, 38, 790, 791),
}


class Geometry(unittest.TestCase):
    def test_each_notch_screen(self):
        for name, (w, h, top, left, right) in SCREENS.items():
            with self.subTest(name):
                s = notch.screen_of(ns_screen(w, h, top, left, right), bar=24)
                self.assertTrue(s.has_notch)
                self.assertEqual(s.notch_h, top)
                self.assertEqual(s.notch_w, w - left - right)
                pill = s.size("pill")
                self.assertEqual(pill, (s.notch_w + 2 * notch.EAR, top))          # two ears beside the notch
                x, y, ww, hh = s.window()
                self.assertAlmostEqual(x + ww / 2, w / 2)                          # centred
                self.assertEqual(y + hh, h)                                        # hangs from the top edge
                for mode in notch.MODES:
                    mw, mh = s.size(mode, strip_want=500)
                    self.assertLessEqual(mw, ww)
                    self.assertLessEqual(mh, hh)
                    self.assertLess(mw, 760)                                       # the page stays one column
                    rx, ry, rw, rh = notch.shape_rect((ww, hh), (mw, mh))
                    self.assertAlmostEqual(rx + rw / 2, ww / 2)
                    self.assertEqual(ry + rh, hh)
                self.assertEqual(s.size("strip", strip_want=10)[1], top + 60)     # the strip: 60 to 340 high
                self.assertEqual(s.size("strip", strip_want=999)[1], top + 340)
                self.assertGreater(s.size("peek", tall=True)[1], s.size("peek")[1])

    def test_no_notch_is_a_tab_as_high_as_the_menu_bar(self):
        s = notch.screen_of(ns_screen(1920, 1080, 0.0), bar=24)
        self.assertFalse(s.has_notch)
        self.assertEqual((s.notch_w, s.notch_h), (150.0, 24))
        self.assertEqual(s.size("pill"), (150 + 2 * notch.EAR, 24))

    def test_macos_11_screen_without_the_selectors(self):
        old = ns_screen(1440, 900, None)
        self.assertFalse(hasattr(old, "safeAreaInsets"))
        self.assertEqual(notch.notch_top(old), 0.0)
        s = notch.screen_of(old, bar=22)
        self.assertFalse(s.has_notch)
        self.assertEqual(s.size("pill"), (150 + 2 * notch.EAR, 22))

    def test_a_small_screen_keeps_the_island_inside(self):
        s = notch.screen_of(ns_screen(640, 480, 0.0), bar=24)
        self.assertLessEqual(s.size("full")[0], 640 - 40)
        self.assertLessEqual(s.size("full")[1], 480 - 60)

    def test_the_screen_with_the_notch_wins(self):
        ext, own = ns_screen(2560, 1440, 0.0, x=1512), ns_screen(1512, 982, 32, 663, 664)
        self.assertIs(notch.pick_screen([ext, own], ext), own)       # a MacBook with a second screen as the main one
        self.assertIs(notch.pick_screen([ext], ext), ext)            # lid closed: only the external screen
        self.assertIsNone(notch.pick_screen([], None))

    def test_test_size(self):
        s = notch.test_screen(notch.Screen(0, 0, 1920, 1080), "185x32")
        self.assertEqual((s.notch_w, s.notch_h), (185.0, 32.0))
        with self.assertRaises(ValueError):
            notch.test_screen(notch.Screen(0, 0, 1920, 1080), "throw")

    def test_outline(self):
        pts = notch.island_points((100, 500, 300, 60), s=8, r=22)
        self.assertEqual(pts[0], ("move", 100, 560))                  # the flat top, as wide as the island
        self.assertEqual(pts[1], ("line", 400, 560))
        self.assertEqual(pts[-1], ("close",))
        self.assertEqual([p[0] for p in pts].count("arc"), 4)         # two shoulders, two bottom corners
        self.assertEqual(notch.clamp_radius(300, 20, 8, 22), 12)      # a low shape gets a smaller corner


class Prefs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def file(self):
        return json.loads(notch.prefs_file(self.home).read_text(encoding="utf-8"))

    def test_no_file_no_choice(self):
        p = notch.load_prefs(self.home)
        self.assertNotIn("on", p)
        self.assertEqual((p["hover"], p["key"]), (True, False))
        self.assertTrue(notch.wanted(p, True))                        # a notch: shown
        self.assertFalse(notch.wanted(p, False))                      # no notch: not shown
        self.assertFalse(notch.prefs_file(self.home).exists())        # reading writes nothing

    def test_the_default_is_worked_out_at_every_start(self):
        # First start with the lid closed (no notch), next start with the lid open: nothing was saved in between.
        self.assertFalse(notch.wanted(notch.load_prefs(self.home), False))
        self.assertTrue(notch.wanted(notch.load_prefs(self.home), True))

    def test_only_the_choice_is_saved(self):
        notch.save_prefs(self.home, {"on": False})
        self.assertEqual(self.file(), {"on": False})
        self.assertFalse(notch.wanted(notch.load_prefs(self.home), True))    # your choice wins over the notch
        notch.save_prefs(self.home, {"on": True, "hover": False})
        self.assertEqual(self.file(), {"on": True, "hover": False})
        self.assertTrue(notch.wanted(notch.load_prefs(self.home), False))
        notch.save_prefs(self.home, {"hover": True, "key": True})             # back to a default: the key leaves the file
        self.assertEqual(self.file(), {"on": True, "key": True})

    def test_the_intro_mark(self):
        notch.save_prefs(self.home, {"intro": True})
        self.assertEqual(self.file(), {"intro": True})
        p = notch.load_prefs(self.home)
        self.assertTrue(p["intro"])
        self.assertNotIn("on", p)                                     # the mark is not a choice

    def test_a_broken_or_strange_file_is_no_choice(self):
        for text in ("{", "[1]", '{"on": "yes", "hover": 3, "key": null, "width": 9000}'):
            notch.prefs_file(self.home).write_text(text, encoding="utf-8")
            p = notch.load_prefs(self.home)
            self.assertEqual({k: p.get(k) for k in ("on", "hover", "key")}, {"on": None, "hover": True, "key": False})

    def test_unknown_keys_are_not_written(self):
        notch.save_prefs(self.home, {"on": True, "url": "http://example.invalid", "hover": "no"})
        self.assertEqual(self.file(), {"on": True})


class Import(unittest.TestCase):
    def test_the_module_loads_without_macos(self):
        import subprocess
        import sys
        code = ("import sys; sys.platform = 'linux'; import ymir.notch as n; "
                "bad = [m for m in ('AppKit', 'WebKit', 'Quartz', 'objc', 'Foundation') if m in sys.modules]; "
                "print(n.MAC, n.has_notch(), bad)")
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                             cwd=str(Path(notch.__file__).resolve().parents[1]), env=dict(os.environ))
        self.assertEqual(out.stdout.strip(), "False False []", out.stderr)


if __name__ == "__main__":
    unittest.main()
