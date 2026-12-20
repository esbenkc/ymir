"""file_attachment, embeds_of and media_path in ymir.agents.

Run: python -m unittest ymir.tests.test_artifacts
"""
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ymir import agents


class ArtifactTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.media = Path(self.tmp.name) / "media"
        self.media.mkdir()
        p = mock.patch.object(agents.store, "media_dir", return_value=self.media)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def _file(self, rel, data=b"%PDF-1.4 spokewise"):
        root = Path("/tmp") / f"ymir-test-{os.getpid()}"
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        self.addCleanup(lambda: f.unlink(missing_ok=True))
        return str(f)

    def test_pdf_becomes_media(self):
        a = agents.file_attachment({"path": self._file("payouts.pdf"), "name": "Payout batch"})
        self.assertEqual(a["type"], "file")
        self.assertEqual(a["name"], "Payout batch")
        self.assertEqual(a["mime"], "application/pdf")
        self.assertRegex(a["url"], r"^media/[0-9a-f]{16}\.pdf$")
        self.assertTrue((self.media / a["url"].rsplit("/", 1)[1]).is_file())
        self.assertEqual(agents.media_path(a["url"]), str(self.media / a["url"].rsplit("/", 1)[1]))

    def test_same_content_is_stored_once(self):
        a = agents.file_attachment(self._file("a/quotes.pdf"))
        b = agents.file_attachment(self._file("b/quotes-copy.pdf"))
        self.assertEqual(a["url"], b["url"])
        self.assertEqual(len([p for p in self.media.iterdir() if not p.name.startswith(".")]), 1)

    def test_image_type(self):
        self.assertEqual(agents.file_attachment(self._file("bookings.png", b"\x89PNG..."))["type"], "image")

    def test_refuses_secrets_and_dotdirs(self):
        for rel in (".ssh/id_rsa", "app/.env", "app/sms-token.txt", "app/tls.pem"):
            with self.assertRaises(ValueError, msg=rel):
                agents.file_attachment(self._file(rel))
        with self.assertRaises(ValueError):
            agents.file_attachment("/etc/shells")

    def test_embeds_from_text_and_field(self):
        out = {"embeds": [{"url": "https://docs.example.com/d/pilot-brief", "name": "Pilot brief"}]}
        text = ("Live at https://spokewise-promo.pages.dev/spring. Also https://example.com/riders and once more "
                "https://spokewise-promo.pages.dev/spring")
        e = agents.embeds_of(out, text)
        self.assertEqual([x["url"] for x in e],
                         ["https://docs.example.com/d/pilot-brief", "https://spokewise-promo.pages.dev/spring"])
        self.assertEqual(e[0]["name"], "Pilot brief")
        self.assertTrue(all(x["type"] == "embed" for x in e))

    def test_media_path_leaves_other_urls_alone(self):
        self.assertEqual(agents.media_path("https://example.com/bike.png"), "https://example.com/bike.png")
        self.assertFalse(re.match(r"^/", agents.media_path("media/../etc.png")))


if __name__ == "__main__":
    unittest.main()
