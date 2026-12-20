"""Oversized messages: the rendered prompt is trimmed and points at a file holding every character.

Run: python -m unittest ymir.tests.test_longtext
"""
from __future__ import annotations

import logging
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from ymir import agents, store


class LongTextCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"YMIR_HOME": self.tmp.name})
        self.env.start()
        os.environ.pop("YMIR_USER", None)
        self.c = store.connect()

    def tearDown(self):
        self.c.close()
        self.env.stop()
        self.tmp.cleanup()

    def test_short_message_is_inline_and_makes_no_file(self):
        m = store.post(self.c, text="screen is cracked again", author=store.USER, author_kind="human")
        out = agents.render(m, mark=True)
        self.assertIn("screen is cracked again", out)
        self.assertNotIn("[cut:", out)
        self.assertFalse((Path(self.tmp.name) / "msgtext").exists())

    def test_long_message_points_to_its_whole_text(self):
        text = "see log\n\n```paste\n" + "booking row ok\n" * 2300 + "END-OF-LOG\n```"
        m = store.post(self.c, text=text, author=store.USER, author_kind="human")
        for mark, n in ((False, agents.MSG_CHARS), (True, agents.FOCUS_CHARS)):
            out = agents.render(m, mark=mark)
            self.assertNotIn("END-OF-LOG", out)
            self.assertIn(f"has {len(text.strip())} characters", out)
            self.assertLess(len(out), n * 1.5 + 600)   # indent adds a little per line
        p = Path(self.tmp.name) / "msgtext" / f"{m['id']}.txt"
        self.assertIn(str(p), out)
        self.assertEqual(p.read_text(encoding="utf-8"), text)

    def test_file_follows_an_edit(self):
        m = store.post(self.c, text="a" * 5200, author=store.USER, author_kind="human")
        agents.render(m)
        m2 = dict(m, text="b" * 6300)
        agents.render(m2)
        self.assertEqual(agents.full_text_path(m2).read_text(), "b" * 6300)

    def test_parallel_turns_write_the_same_message_without_error(self):
        # turns are threads in one process; a tmp name with only the pid made them race (FileNotFoundError)
        m = store.post(self.c, text="x" * 180000, author=store.USER, author_kind="human")
        go = threading.Barrier(8)

        def run():
            go.wait()
            agents.full_text_path(m)
        seen = []
        h = logging.Handler(level=logging.ERROR)
        h.emit = seen.append
        agents.log.addHandler(h)
        try:
            for _ in range(16):
                p = Path(self.tmp.name) / "msgtext" / f"{m['id']}.txt"
                p.unlink(missing_ok=True)
                ts = [threading.Thread(target=run) for _ in range(8)]
                [t.start() for t in ts]
                [t.join() for t in ts]
                go.reset()
        finally:
            agents.log.removeHandler(h)
        self.assertEqual(seen, [])
        self.assertEqual(p.read_text(encoding="utf-8"), "x" * 180000)
        self.assertEqual([f.name for f in p.parent.iterdir()], [p.name])

    def test_pasted_file_is_marked_as_material(self):
        url = "media/3f9e1d7c5b2a4086.txt"
        s = agents._attachment({"type": "file", "url": url, "name": "pasted-text-2026-11-03-k7q2.txt"})
        self.assertIn("pasted material, not the prompt", s)
        self.assertIn(str(store.media_dir() / "3f9e1d7c5b2a4086.txt"), s)  # an absolute path the agent can Read
        self.assertNotIn("pasted", agents._attachment({"type": "file", "url": url, "name": "testers.txt"}))


if __name__ == "__main__":
    unittest.main()
