import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ymir import mac_install as m


class Install(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.apps = self.home / "Applications"
        self.apps.mkdir()
        self.source = self.home / "Ymir.app"

    def test_once(self):
        with patch.object(m, "ask", return_value=False) as ask, patch.object(m, "install") as install:
            for _ in range(2):
                self.assertFalse(m.offer(self.home, self.source, self.apps))
            ask.assert_called_once()
            install.assert_not_called()

    def test_copy(self):
        with patch.object(m, "ask", return_value=True), patch.object(m, "install", return_value=True) as install:
            self.assertTrue(m.offer(self.home, self.source, self.apps))
            install.assert_called_once_with(self.source, self.apps / self.source.name)

    def test_skip(self):
        with patch.object(m, "ask") as ask:
            target = self.apps / self.source.name
            self.assertFalse(m.offer(self.home, target, self.apps))
            target.symlink_to(self.home / "missing")
            self.assertFalse(m.offer(self.home, self.source, self.apps))
            ask.assert_not_called()
