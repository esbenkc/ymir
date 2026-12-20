"""ymir.shelf: collecting the links and files of a thread, and which of them are shown."""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from ymir import shelf, store

DOC = "https://docs.example.com/d/austin-pilot"


class ShelfCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"YMIR_HOME": self.tmp.name})
        self.env.start()
        self.c = store.connect()

    def tearDown(self):
        self.c.close()
        self.env.stop()
        self.tmp.cleanup()

    def post(self, text, parent=None, atts=(), author="you", kind="human"):
        return store.post(self.c, text=text, author=author, author_kind=kind, parent_id=parent, attachments=list(atts))["id"]

    def shown(self, mid):
        return [i["key"] for i in shelf.view(self.c, mid)["items"] if i["show"]]

    def test_one_page_linked_many_ways_is_one_item(self):
        a = self.post(f"read [the pilot brief]({DOC}/) and {DOC}.")
        b = self.post("noted", parent=a, atts=[{"type": "embed", "url": DOC}], author="odin", kind="agent")
        self.post(f"bump {DOC}", parent=b)
        v = shelf.view(self.c, b)
        self.assertEqual(v["root"], a)
        self.assertEqual([(i["key"], i["n"], i["name"]) for i in v["items"]],
                         [("url:docs.example.com/d/austin-pilot", 3, "the pilot brief")])

    def test_kinds_and_names(self):
        a = self.post("[payout sheet](https://example.com/batch/payouts.pdf) https://example.org/ [jump](#t31) mailto:help@example.com",
                      atts=[{"type": "image", "url": "media/7a1c09e2b4d3f586.png", "name": "bookings.png"},
                            {"type": "file", "url": "media/8b2d1af3c5e40697.csv", "name": "testers.csv"}])
        got = {i["key"]: (i["kind"], i["name"]) for i in shelf.view(self.c, a)["items"]}
        self.assertEqual(got, {"media:7a1c09e2b4d3f586.png": ("image", "bookings.png"),
                               "media:8b2d1af3c5e40697.csv": ("file", "testers.csv"),
                               "url:example.com/batch/payouts.pdf": ("file", "payout sheet"),
                               "url:example.org": ("link", "example.org")})

    def test_name_falls_back_to_the_url_path(self):
        a = self.post("[here](https://www.example.com/docs/setup-guide) https://example.com/a/b/")
        names = [i["name"] for i in shelf.view(self.c, a)["items"]]
        self.assertEqual(names, ["example.com/setup-guide", "example.com/b"])

    def test_links_inside_pasted_text_and_code_do_not_count(self):
        a = self.post("ours https://example.com/live\n```paste\nhttps://example.com/pasted\n```\n`https://example.com/code`")
        self.assertEqual([i["key"] for i in shelf.view(self.c, a)["items"]], ["url:example.com/live"])

    def test_five_or_fewer_all_show(self):
        a = self.post(" ".join(f"https://example.com/job/{i}" for i in range(5)))
        v = shelf.view(self.c, a)
        self.assertEqual((len(self.shown(a)), v["more"]), (5, 0))

    def test_more_than_five_shows_only_the_opened_ones(self):
        a = self.post(" ".join(f"https://example.com/job/{i}" for i in range(11)))
        self.assertEqual(len(self.shown(a)), shelf.FILL)                           # nothing opened yet: the newest few
        for i in (0, 2, 5, 9):
            shelf.mark(self.c, a, "click", url=f"https://example.com/job/{i}")
        v = shelf.view(self.c, a)
        self.assertEqual(self.shown(a), [f"url:example.com/job/{i}" for i in (0, 2, 5, 9)])
        self.assertEqual(v["more"], 7)

    def test_fill_prefers_documents_over_agent_screenshots(self):
        a = self.post(f"{DOC} https://example.com/batch/payouts.pdf")
        self.post("screens", parent=a, author="odin", kind="agent",
                  atts=[{"type": "image", "url": f"media/{i}e5f0a9c3d2b1478.png", "name": f"shot{i}.png"} for i in range(4)])
        s = self.shown(a)
        self.assertIn("url:docs.example.com/d/austin-pilot", s)
        self.assertIn("url:example.com/batch/payouts.pdf", s)
        self.assertEqual(len(s), shelf.FILL)

    def test_hide_and_click_again(self):
        a = self.post("https://example.com/screen/1 https://example.com/screen/2")
        shelf.mark(self.c, a, "hide", key="url:example.com/screen/1")
        self.assertEqual(self.shown(a), ["url:example.com/screen/2"])
        shelf.mark(self.c, a, "click", key="url:example.com/screen/1")
        self.assertEqual(self.shown(a), ["url:example.com/screen/1", "url:example.com/screen/2"])

    def test_a_click_on_something_outside_the_thread_is_ignored(self):
        a = self.post("https://example.com/screen/1")
        shelf.mark(self.c, a, "click", url="https://elsewhere.example.com/promo")
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM shelf").fetchone()[0], 0)

    def test_deleted_messages_drop_out(self):
        a = self.post("kickoff")
        b = self.post("https://example.com/screen/1", parent=a)
        store.delete(self.c, b)
        self.assertEqual(shelf.view(self.c, a)["total"], 0)


if __name__ == "__main__":
    unittest.main()
