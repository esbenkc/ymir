import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from ymir import selfupdate


class UpdateLocationTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "macOS")
    def test_location(self):
        with patch.object(sys, "platform", "darwin"), patch.object(sys, "frozen", True, create=True):
            for folder in ("/Volumes/Disk", str(Path.home() / "Downloads"), "/Applications"):
                path = Path(folder) / "Ymir.app" / selfupdate.executable(True)
                with patch.object(sys, "executable", str(path)):
                    self.assertEqual(selfupdate.wrong_location(), folder != "/Applications")

    def test_strings(self):
        data = json.loads((Path(selfupdate.__file__).parent / "static/strings.json").read_text())
        for key in ("install", "busy", "failed", "confirm", "location"):
            self.assertTrue(data["app.update." + key])
        self.assertIn("{version}", data["app.update.confirm"])
