import runpy
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


class Sheet(unittest.TestCase):
    def cancel(self, states, focused=True):
        path = Path(__file__).resolve().parents[2] / "packaging/desktop/smoke_notch.py"
        cancel = runpy.run_path(str(path))["cancel_sheet"]
        keys = Mock()
        with patch.dict(cancel.__globals__, {
            "windows": Mock(side_effect=[[{"number": i} for i in ids] for ids in states]),
            "front_app": lambda: "com.useymir.desktop" if focused else "other",
            "front": Mock(), "key": keys, "wait": lambda predicate, timeout: predicate(),
        }):
            return cancel(42, {2}), keys.call_count

    def test_escape_during_animation(self):
        self.assertEqual(self.cancel([[1, 2]] * 3 + [[1]]), (True, 2))
        self.assertEqual(self.cancel([[1, 2], [1]]), (True, 1))

    def test_stuck_or_unfocused(self):
        self.assertEqual(self.cancel([[1, 2]] * 4), (False, 2))
        self.assertEqual(self.cancel([], False), (False, 0))
