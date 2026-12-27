import base64
import hashlib
import io
import json
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from ymir import selfupdate as su

try:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
except ImportError:
    Ed25519PrivateKey = None


@unittest.skipUnless(Ed25519PrivateKey, "desktop extra")
class Signed(unittest.TestCase):
    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        key = base64.b64encode(self.key.public_key().public_bytes_raw()).decode()
        keys = patch.object(su, "KEYS", (key,))
        keys.start()
        self.addCleanup(keys.stop)
        self.data = dict(version="0.1.3", platform="win-x64", size=10,
                         filename="Ymir-0.1.3-win-x64.zip", sha256="a"*64)

    def check(self, current="0.1.2", system="win-x64", key=None):
        raw = json.dumps(self.data).encode()
        return su.verify(raw, (key or self.key).sign(raw), "0.1.3", system, current)

    def test_valid(self):
        self.assertEqual(self.data, self.check())

    def test_signature(self):
        with self.assertRaises(ValueError):
            self.check(key=Ed25519PrivateKey.generate())

    def test_downgrade(self):
        for version in ("0.1.3", "0.1.4"):
            with self.assertRaises(ValueError):
                self.check(version)

    def test_platform(self):
        with self.assertRaises(ValueError):
            self.check(system="mac-arm64")

    def test_bound(self):
        self.data["size"] = su.LIMIT + 1
        with self.assertRaises(ValueError):
            self.check()

    def test_substitution(self):
        self.data["sha256"] = hashlib.sha256(b"0123456789").hexdigest()
        with self.assertRaisesRegex(ValueError, "digest"):
            su.unpack(b"0123456780", self.check(), Path("."))


class Install(unittest.TestCase):
    def test_paths(self):
        for name, link in [("Ymir.app/../escape", False), ("Ymir.app/link", True)]:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as archive:
                info = zipfile.ZipInfo(name)
                if link:
                    info.external_attr = stat.S_IFLNK << 16
                archive.writestr(info, "../outside")
            blob = buf.getvalue()
            data = dict(size=len(blob), sha256=hashlib.sha256(blob).hexdigest(), platform="mac-arm64")
            with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
                (Path(tmp) / "outside").touch()
                su.unpack(blob, data, Path(tmp))

    def test_restore_on_crash(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(su.subprocess, "Popen") as start:
            live, staged = Path(tmp)/"live", Path(tmp)/"staged"
            live.mkdir()
            staged.mkdir()
            (live/"old").touch()
            start.return_value.poll.return_value = 1
            self.assertFalse(su.reboot(live, staged, "0.1.3", su.tree_digest(staged)))
            self.assertTrue((live/"old").exists())
            self.assertEqual(start.call_count, 2)

    def test_swap_after_verification_never_launches_replacement(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(su.subprocess, "Popen") as start:
            live, staged = Path(tmp)/"live", Path(tmp)/"staged"
            live.mkdir()
            staged.mkdir()
            (live/"old").touch()
            (staged/"binary").write_bytes(b"good")
            expected = su.tree_digest(staged)
            (staged/"binary").write_bytes(b"fake")
            start.side_effect = lambda *a, **kw: self.assertTrue((live/"old").exists())
            self.assertFalse(su.reboot(live, staged, "0.1.3", expected))
            start.assert_called_once()

    def test_windows_restore(self):
        with patch.object(su.sys, "platform", "win32"):
            live, staged, spare = Mock(), Mock(), Mock()
            staged.parent.__truediv__ = Mock(return_value=spare)
            staged.rename.side_effect = PermissionError
            with self.assertRaises(PermissionError):
                su.exchange(live, staged)
            spare.rename.assert_called_once_with(live)
