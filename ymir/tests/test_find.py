"""ymir.find: searching threads by title, reply text, focus name and channel."""
from __future__ import annotations

import os
import tempfile
import unittest

from ymir import find, store


class FindCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["YMIR_HOME"] = self.tmp.name
        self.c = store.connect()

    def tearDown(self):
        self.c.close()
        os.environ.pop("YMIR_HOME", None)
        self.tmp.cleanup()

    def say(self, text, parent=None, author="you", kind="human"):
        return store.post(self.c, text=text, author=author, author_kind=kind, parent_id=parent, route_jobs=False)["id"]

    def test_empty_query_lists_newest_activity_first(self):
        a = self.say("First thread about payouts")
        b = self.say("Second thread about the Austin pilot")
        self.say("one more note", parent=a)
        rows = find.threads(self.c, "")
        self.assertEqual([r["id"] for r in rows], [a, b])
        self.assertEqual(rows[0]["replies"], 1)

    def test_title_match_beats_a_match_deep_in_another_thread(self):
        a = self.say("Can you price the demounit bundle?")
        b = self.say("Support backlog today")
        r = self.say("Remember the demounit test in Austin", parent=b, author="odin", kind="agent")
        rows = find.threads(self.c, "demounit")
        self.assertEqual([x["id"] for x in rows], [a, b])
        self.assertEqual(rows[1]["hit_id"], r)
        self.assertIn("Austin", rows[1]["hit"])
        self.assertEqual(rows[0]["hit"], "")

    def test_one_row_per_thread_and_reply_in_subthread_counts(self):
        a = self.say("Review replies")
        r = self.say("drafted", parent=a, author="odin", kind="agent")
        self.say("sprocket fix posted", parent=r)
        self.say("sprocket again", parent=a)
        rows = find.threads(self.c, "sprocket")
        self.assertEqual([x["id"] for x in rows], [a])

    def test_prefix_and_substring(self):
        a = self.say("Batterypacks and cables")
        b = self.say("Unrelated chat")
        self.say("we compare batterypacks here", parent=b)
        self.assertEqual(find.threads(self.c, "packs")[0]["id"], a)       # substring in the opening text
        self.assertEqual({x["id"] for x in find.threads(self.c, "battery")}, {a, b})   # prefix in a reply
        self.assertEqual(find.threads(self.c, "nosuchword"), [])

    def test_focus_name_and_channel_name_are_titles(self):
        a = self.say("Can you list the engineer interviews on my calendar?")
        self.c.execute("INSERT INTO focus(root_id, name) VALUES (?, 'Engineer interviews')", (a,))
        b = self.say("Cupertino launch: one fixed channel")
        now = 1.0
        self.c.execute("INSERT INTO channels(msg_id,name,agent,status,created,changed,last_activity,rev) "
                       "VALUES (?, 'carrier', 'tim', 'active', ?, ?, ?, 0)", (b, now, now, now))
        self.c.commit()
        r = find.threads(self.c, "interv")[0]
        self.assertEqual((r["id"], r["title"], r["focus"]), (a, "Engineer interviews", True))
        self.assertIn("calendar", r["line"])
        r = find.threads(self.c, "cupertino")[0]
        self.assertEqual((r["id"], r["title"], r["channel"]), (b, "#carrier", "carrier"))

    def test_odd_input_does_not_crash(self):
        self.say("spokes")
        for q in ['"', "a AND", "NEAR(", "*", "\u00e9 \u00fc \u00f1", "x" * 320]:
            find.threads(self.c, q)

    def test_first_line_skips_paste_blocks_and_markdown(self):
        self.assertEqual(find.first_line("```paste\npasted log\n```\n**Which** engineer [booked](http://example.com)?"), "Which engineer booked?")
        self.assertTrue(find.first_line("x" * 320).endswith("\u2026"))


if __name__ == "__main__":
    unittest.main()
