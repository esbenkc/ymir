from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path

from ymir import keybox, store

FENCE = '```secret\n{"name": "maptiles", "label": "Map tiles", "file": "~/.config/maptiles/key"}\n```'
ENVF = '```secret\n{"name": "sms", "file": "~/.config/sms-gw/sms.env", "env": "SMS_TOKEN"}\n```'


class Keybox(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["YMIR_HOME"] = self.tmp.name
        self.root = Path(self.tmp.name) / "cfg"
        self.root.mkdir()
        os.environ["YMIR_KEYBOX_ROOT"] = str(self.root)
        self.c = store.connect()
        self.q = store.post(self.c, text="token please?", author="you", author_kind="human")

    def tearDown(self):
        self.c.close()                       # Windows cannot delete a database that is still open
        os.environ.pop("YMIR_HOME", None)
        os.environ.pop("YMIR_KEYBOX_ROOT", None)
        self.tmp.cleanup()

    def agent(self, text):
        return store.post(self.c, text=text, author="odin", author_kind="agent", parent_id=self.q["id"], route_jobs=False)

    def test_value_goes_to_the_file_and_never_to_the_db(self):
        m = self.agent("Paste it below:\n" + FENCE)
        r = keybox.save(self.c, m["id"], 0, "  pk-SPOKEVAL-9917\n")
        f = self.root / "maptiles" / "key"
        self.assertEqual(f.read_text(), "pk-SPOKEVAL-9917\n")
        if os.name != "nt":                  # Windows has no file modes: the user profile's ACL keeps others out
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        self.assertEqual(r["chars"], 16)
        self.assertEqual(store.get(self.c, m["id"])["meta"]["secrets"]["maptiles"]["chars"], 16)
        self.assertIn("Saved: Map tiles (16 chars)", r["message"]["text"])
        self.c.commit()
        dump = "\n".join(self.c.iterdump())
        for name in os.listdir(self.tmp.name):
            p = Path(self.tmp.name) / name
            if p.is_file():
                self.assertNotIn(b"SPOKEVAL", p.read_bytes(), name)
        self.assertNotIn("SPOKEVAL", dump)
        job = self.c.execute("SELECT agent, kind, payload FROM jobs ORDER BY id DESC").fetchone()
        self.assertEqual((job[0], job[1]), ("odin", "action"))
        self.assertIn("secret_saved", job[2])

    def test_env_line_replaces_only_its_own_line_and_backs_up(self):
        m = self.agent(FENCE + "\n" + ENVF)
        d = self.root / "sms-gw"
        d.mkdir()
        (d / "sms.env").write_text("REGION=pt\nexport SMS_TOKEN=stale\n")
        keybox.save(self.c, m["id"], 1, "fresh")
        self.assertEqual((d / "sms.env").read_text(), "REGION=pt\nSMS_TOKEN=fresh\n")
        baks = [p for p in d.iterdir() if ".bak-" in p.name]
        self.assertEqual(len(baks), 1)
        self.assertIn("SMS_TOKEN=stale", baks[0].read_text())

    def test_refuses_bad_slots(self):
        for bad in ('{"name": "a", "file": "~/.ssh/config"}', '{"name": "a", "file": "~/.config/b/../../q/r"}',
                    '{"name": "a", "file": "~/.config/token"}', '{"name": "Bad Name", "file": "~/.config/a/b"}',
                    '{"name": "a", "file": "~/.config/a/b", "env": "two words"}', '{"name": "a", "file": "/etc/shadow"}', "not json"):
            self.assertEqual(keybox.specs("```secret\n" + bad + "\n```"), [None], bad)
        m = self.agent(FENCE)
        with self.assertRaises(ValueError):
            keybox.save(self.c, m["id"], 1, "x")
        with self.assertRaises(ValueError):
            keybox.save(self.c, m["id"], 0, "   ")
        mine = store.post(self.c, text=FENCE, author="you", author_kind="human")
        with self.assertRaises(ValueError):
            keybox.save(self.c, mine["id"], 0, "x")

    def test_symlink_out_of_config_is_refused(self):
        out = Path(self.tmp.name) / "outside"
        out.mkdir()
        (self.root / "maptiles").symlink_to(out)
        m = self.agent(FENCE)
        with self.assertRaises(ValueError):
            keybox.save(self.c, m["id"], 0, "x")
        self.assertEqual(list(out.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
