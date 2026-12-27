import os
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ymir import keybox, sandbox


class LoginTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "macOS")
    def test_slot(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, YMIR_HOME=tmp):
            keybox.sandbox_login("example")
            keybox.sandbox_login("replacement")
            path = Path(tmp, "credentials", "sandbox-login")
            self.assertEqual(list(path.parent.iterdir()), [path])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(keybox.sandbox_login(), "replacement")
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                keybox.sandbox_login()
            path.rename(path.with_suffix(".other"))
            path.symlink_to(path.with_suffix(".other"))
            with self.assertRaises(OSError):
                keybox.sandbox_login()

    def test_actions(self):
        self.assertEqual(sandbox.action('Intro\n```json\n{"reply":"ok"}\n```'), {"reply": "ok"})
        for text in ['{"shell":"x"} {"reply":"y"}', '{"shell":"x","shell":"y"}', '{"shell":1}', '{"other":"x"}']:
            with self.assertRaises(ValueError):
                sandbox.action(text)

    def test_retry_and_limit(self):
        with patch.dict(os.environ, YMIR_DRIVER="claude"), patch("ymir.stream.claude_bin"), \
                patch.object(sandbox, "driver_env", return_value={}), patch.object(sandbox, "driver_command", return_value=[]), \
                patch.object(sandbox, "tunnel", return_value=nullcontext(1)), patch.object(sandbox, "project"), \
                patch.object(sandbox, "execute", return_value=(0, "")) as execute, patch.object(sandbox.subprocess, "run") as run:
            run.side_effect = [SimpleNamespace(stdout=s) for s in ["bad"] + ['{"shell":"Rscript run.R"}'] * 12 + ['{"reply":"ok"}']]
            live = []
            self.assertEqual(sandbox.turn("", "test", "test", 3600, lambda: False, live.append), {"reply": "ok"})
            self.assertEqual(execute.call_count, 12)
            self.assertTrue(3590 < execute.call_args.args[2] <= sandbox.COMMAND_LIMIT)
            self.assertEqual(live[-1]["steps"][0]["label"], "Rscript · 12/12")
            run.side_effect = [SimpleNamespace(stdout="bad")] * 2
            with self.assertRaises(ValueError):
                sandbox.turn("", "test", "test", 3600, lambda: False)
            self.assertEqual(execute.call_count, 12)
