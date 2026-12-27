import runpy
import unittest
from pathlib import Path
from unittest.mock import patch


class SpeechBuildTest(unittest.TestCase):
    def test_revision_checked_before_configure(self):
        script = Path(__file__).resolve().parents[2] / "packaging/desktop/speech.py"
        speech = runpy.run_path(str(script))
        rev = speech["REVISION"]
        with patch("subprocess.check_call") as call, patch("subprocess.check_output") as head:
            head.return_value = rev + "\n"
            speech["checkout"](Path("src"))
            self.assertIn(rev, call.call_args_list[1].args[0])
            self.assertEqual(call.call_args.args[0][-2:], ["--detach", rev])
            head.return_value = "0" * 40
            with self.assertRaisesRegex(SystemExit, "revision"):
                speech["checkout"](Path("src"))
            head.assert_called_with(["git", "rev-parse", "HEAD"], cwd=Path("src"), text=True)
