import hashlib
import io
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from ymir import local_voice as lv
from ymir import voice


class LocalVoice(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for p in (patch.dict(os.environ, YMIR_HOME=temp.name, YMIR_DESKTOP="1"),
                  patch.object(lv, "cli", return_value=Path(__file__)),
                  patch.object(lv, "hardware", return_value=("amd64", 8 * lv.GIB)),
                  patch.object(lv, "fetch")):
            self.addCleanup(p.stop)
            self.fetch = p.start()
        self.m = lv.Model()
        self.m.spec = ("test.bin", 4, hashlib.sha256(b"test").hexdigest())

    def wait(self):
        for _ in range(200):
            phase = self.m.status()["phase"]
            if phase not in ("downloading", "checking"):
                return phase
            time.sleep(0.01)
        self.fail("transfer timed out")

    def test_capacity_includes_reserve(self):
        for ram, phase, spec in [(4, "unsupported", lv.SMALL), (8, "space", lv.SMALL), (16, "space", lv.FULL)]:
            with patch.object(lv, "hardware", return_value=("arm64", ram * lv.GIB)), \
                    patch.object(lv.sys, "platform", "darwin"), patch.object(lv.shutil, "disk_usage") as disk:
                disk.return_value.free = spec[1]
                info = lv.Model().status("download")
                self.assertEqual(info["phase"], phase)
                self.assertEqual(info["reserve"], lv.GIB)
                self.assertEqual(info["required"], spec[1] + lv.GIB)
        self.fetch.assert_not_called()

    def test_choice(self):
        with patch.object(lv.sys, "platform", "darwin"):
            self.assertEqual(lv.select("arm64", 16 * lv.GIB), lv.FULL)
            self.assertEqual(lv.select("arm64", 8 * lv.GIB), lv.SMALL)
        self.assertIsNone(lv.select("amd64", 4 * lv.GIB))
        self.assertEqual(lv.select("amd64", 16 * lv.GIB), lv.SMALL)

    def test_click_verify_delete(self):
        self.assertEqual(self.wait(), "idle")
        self.fetch.assert_not_called()
        self.fetch.return_value = io.BytesIO(b"test")
        self.m.status("download")
        self.assertEqual(self.wait(), "ready")
        self.assertEqual(self.m.path.read_bytes(), b"test")
        self.m.path.write_bytes(b"oops")
        self.assertEqual(self.wait(), "error")
        self.m.status("delete")
        self.assertFalse(self.m.path.exists())
        self.fetch.assert_called_once()

    def test_bad_transfers(self):
        for data in (b"tes", b"test5", b"fail"):
            self.fetch.return_value = io.BytesIO(data)
            self.m.status("download")
            self.assertEqual(self.wait(), "error")
            self.assertFalse(self.m.path.exists())

    def test_disk(self):
        with patch.object(lv.shutil, "disk_usage") as usage:
            usage.return_value.free = 1
            self.assertEqual(self.m.status("download")["phase"], "space")
            self.fetch.assert_not_called()

    def test_remote_disabled(self):
        with patch.dict(os.environ, YMIR_WHISPER_URL="https://example.org/inference"):
            self.assertEqual(voice.whisper_url(), "")
        with patch.dict(os.environ, YMIR_WHISPER_URL="http://127.0.0.1:8080/inference"):
            self.assertTrue(voice.whisper_url())

    def test_cancel_before_install(self):
        def cancel_at_eof(*args):
            self.m.status("cancel")
            return io.BytesIO(b"test")
        self.fetch.side_effect = cancel_at_eof
        self.m.status("download")
        self.assertEqual(self.wait(), "idle")
        self.assertFalse(self.m.path.exists())
        self.assertEqual(list(self.m.path.parent.iterdir()), [])

    def test_capacity_and_engine(self):
        self.assertEqual(self.m.status()["required"], 4 + lv.GIB)
        with patch.object(lv, "cli", return_value=self.m.path):
            self.assertEqual(self.m.status("download")["phase"], "missing")
        self.fetch.assert_not_called()
