"""ymir.focus: the thread tabs over the composer (selection, order, pin/hide) and how they get named."""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from unittest import mock

from ymir import focus, store


class FocusCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"YMIR_HOME": self.tmp.name})
        self.env.start()
        self.c = store.connect()
        self.now = time.time()

    def tearDown(self):
        self.c.close()
        self.env.stop()
        self.tmp.cleanup()

    def post(self, text, parent=None, author="you", kind="human"):
        return store.post(self.c, text=text, author=author, author_kind=kind, parent_id=parent)

    def job(self, msg_id, secs, status="done", ago=0.0):
        start = self.now - ago - secs
        self.c.execute("INSERT INTO jobs(agent,msg_id,kind,payload,status,created,started,finished) VALUES('odin',?,'reply','{}',?,?,?,?)",
                       (msg_id, status, start, start, None if status == "running" else start + secs))

    def ids(self):
        return [x["id"] for x in focus.view(self.c, self.now)]

    def test_a_quick_job_is_not_focus(self):
        a = self.post("is the spring promo live?")
        self.c.execute("DELETE FROM jobs")
        self.job(a["id"], 45)
        self.assertEqual(self.ids(), [])

    def test_three_turns_or_long_work_is_focus(self):
        a, b, q = self.post("sort the cracked-screen bookings"), self.post("pull demo-unit quotes for the price test"), self.post("ping")
        self.c.execute("DELETE FROM jobs")
        for _ in range(3):
            self.job(a["id"], 35)
        self.job(b["id"], 960, status="running")
        self.job(q["id"], 25)
        slow = self.post("slow export of the payout batch")
        self.c.execute("DELETE FROM jobs WHERE msg_id=?", (slow["id"],))
        self.job(slow["id"], 600, status="running")                     # one turn under 15 min: not focus
        v = focus.view(self.c, self.now)
        self.assertEqual(sorted(x["id"] for x in v), [a["id"], b["id"]])
        self.assertEqual(v[0]["id"], b["id"])                           # the working thread comes first
        self.assertTrue(v[0]["working"])
        self.assertFalse(v[1]["working"])

    def test_cold_threads_drop_out_but_pinned_stay(self):
        a = self.post("stale Austin pilot review")
        self.c.execute("DELETE FROM jobs")
        self.job(a["id"], 960)
        self.c.execute("UPDATE messages SET created=?", (self.now - focus.FRESH_S - 60,))
        self.assertEqual(self.ids(), [])
        focus.set_state(self.c, a["id"], "pin")
        v = focus.view(self.c, self.now)
        self.assertEqual([x["id"] for x in v], [a["id"]])
        self.assertTrue(v[0]["pinned"])

    def test_hide_until_the_user_writes_again(self):
        a = self.post("support backlog sweep")
        self.c.execute("DELETE FROM jobs")
        self.job(a["id"], 960)
        r0 = store.rev(self.c)
        focus.set_state(self.c, a["id"], "hide")
        self.assertGreater(store.rev(self.c), r0)                       # other tabs hear about it
        self.assertEqual(self.ids(), [])
        self.post("on it, oldest tickets first", parent=a["id"], author="odin", kind="agent")
        self.assertEqual(self.ids(), [])
        self.post("also tag the refund tickets", parent=a["id"])
        self.assertEqual(self.ids(), [a["id"]])

    def test_a_thread_the_user_came_back_to_is_focus(self):
        a = self.post("check one app-store review")["id"]
        self.c.execute("DELETE FROM jobs")
        self.job(a, 45)
        self.assertNotIn(a, self.ids())
        b = self.post("answer the two-star one too", parent=a)["id"]
        self.c.execute("DELETE FROM jobs")
        self.job(a, 45)
        self.assertIn(a, self.ids())
        self.c.execute("UPDATE messages SET created=? WHERE id IN (?,?)", (self.now - 5 * 3600, a, b))
        self.assertNotIn(a, self.ids())          # only "came back": cools after BACK_FRESH_S

    def test_channels_are_never_focus(self):
        a = self.post("cupertino launch plan")
        self.c.execute("DELETE FROM jobs")
        self.job(a["id"], 960)
        store.create_agent(self.c, handle="tim", name="Tim", title="launch", charter="", schedule="daily:08:30", home_msg_id=a["id"])
        store.promote(self.c, a["id"], "carrier", "tim")
        self.assertEqual(self.ids(), [])

    def test_cap_keeps_working_and_newest(self):
        roots = [self.post(f"build job {i}") for i in range(focus.MAX_SHOWN + 2)]
        self.c.execute("DELETE FROM jobs")
        for i, r in enumerate(roots):
            self.c.execute("UPDATE messages SET created=? WHERE id=?", (self.now - 1100 + i, r["id"]))
            self.job(r["id"], 1100, status="running" if i == 0 else "done")
        got = self.ids()
        self.assertEqual(len(got), focus.MAX_SHOWN)
        self.assertIn(roots[0]["id"], got)                              # the oldest still works: it stays
        self.assertNotIn(roots[1]["id"], got)
        self.assertEqual(got[0], roots[0]["id"])                        # working first
        self.assertEqual(got[1:], sorted(got[1:], reverse=True))        # then newest activity first

    def test_order_is_working_then_last_activity(self):
        a, b, c3 = (self.post(f"booking {n}") for n in ("a", "b", "c"))
        self.c.execute("DELETE FROM jobs")
        for i, r in enumerate((a, b, c3)):
            self.c.execute("UPDATE messages SET created=? WHERE id=?", (self.now - 3200 + i, r["id"]))
            self.job(r["id"], 1100)
        self.assertEqual(self.ids(), [c3["id"], b["id"], a["id"]])
        self.c.execute("UPDATE messages SET created=? WHERE id=?", (self.now - 10, a["id"]))   # activity in the oldest
        self.assertEqual(self.ids(), [a["id"], c3["id"], b["id"]])
        self.c.execute("UPDATE jobs SET status='running', finished=NULL WHERE msg_id=?", (b["id"],))
        self.assertEqual(self.ids()[0], b["id"])

    def test_heuristic_name(self):
        self.assertEqual(focus.heuristic_name("Sort the cracked-screen bookings for Austin this week, so engineers can claim them."),
                         "Sort cracked-screen")
        self.assertLessEqual(len(focus.heuristic_name("x" * 90 + " and more")), focus.NAME_MAX)
        self.assertEqual(focus.heuristic_name(""), "Thread")

    def test_tick_names_once_and_cleans(self):
        a = self.post("Sort the cracked-screen bookings for Austin")
        self.c.execute("DELETE FROM jobs")
        self.job(a["id"], 960)
        with mock.patch.object(focus, "_ask", return_value='here: {"%d": "\\"Cracked-screen bookings.\\""}' % a["id"]) as ask:
            self.assertEqual(focus.tick(self.c, self.now), 1)
            self.assertEqual(focus.tick(self.c, self.now), 0)
            self.assertEqual(ask.call_count, 1)
        self.assertEqual(focus.view(self.c, self.now)[0]["name"], "Cracked-screen bookings")

    def test_tick_failure_keeps_heuristic_and_waits(self):
        a = self.post("Recount the spring promo builds")
        self.c.execute("DELETE FROM jobs")
        self.job(a["id"], 960)
        with mock.patch.object(focus, "_ask", side_effect=RuntimeError("limit")) as ask:
            self.assertEqual(focus.tick(self.c, self.now), 0)
            self.assertEqual(focus.tick(self.c, self.now + 60), 0)
            self.assertEqual(ask.call_count, 1)
        self.assertEqual(focus.view(self.c, self.now)[0]["name"], focus.heuristic_name("Recount the spring promo builds"))

    def test_tick_through_the_mock_driver(self):
        import json
        a = self.post("Sort the cracked-screen bookings for Austin")
        self.c.execute("DELETE FROM jobs")
        self.job(a["id"], 960)
        mf = os.path.join(self.tmp.name, "mock.json")
        with open(mf, "w") as f:
            json.dump({"ymir.focus": json.dumps({str(a["id"]): "Cracked-screen bookings"})}, f)
        with mock.patch.dict(os.environ, {"YMIR_DRIVER": "mock", "YMIR_MOCK_FILE": mf}):
            self.assertEqual(focus.tick(self.c, self.now), 1)
        self.assertEqual(focus.view(self.c, self.now)[0]["name"], "Cracked-screen bookings")

    def named(self, text="Sort the cracked-screen bookings for Austin", name="Cracked-screen bookings"):
        a = self.post(text)
        self.c.execute("DELETE FROM jobs")
        self.job(a["id"], 960)
        with mock.patch.object(focus, "_ask", return_value='{"%d": "%s"}' % (a["id"], name)):
            focus.tick(self.c, self.now)
        return a

    def test_no_name_check_until_the_user_writes_again(self):
        a = self.named()
        self.post("Sorted: nine are still open.", parent=a["id"], author="odin", kind="agent")
        with mock.patch.object(focus, "_ask") as ask:
            self.assertEqual(focus.tick(self.c, self.now + 3600), 0)
            ask.assert_not_called()

    def test_rename_when_the_thread_changed(self):
        a = self.named()
        self.post("Forget it. Can you draft the engineer onboarding email instead?", parent=a["id"])
        with mock.patch.object(focus, "_ask", return_value='{"%d": "Onboarding email"}' % a["id"]) as ask:
            self.assertEqual(focus.tick(self.c, self.now + 60), 0)        # just named: waits RENAME_WAIT_S
            ask.assert_not_called()
            later = self.now + focus.RENAME_WAIT_S + 1
            self.assertEqual(focus.tick(self.c, later), 1)
            self.assertIn("Cracked-screen bookings", ask.call_args[0][0])
            self.assertIn("onboarding", ask.call_args[0][0])
            self.assertEqual(focus.tick(self.c, later + 3600), 0)         # nothing new from the user: no new check
            self.assertEqual(ask.call_count, 1)
        x = focus.view(self.c, self.now)[0]
        self.assertEqual((x["name"], x["was"]), ("Onboarding email", "Cracked-screen bookings"))

    def test_same_name_back_keeps_it_and_waits_for_new_messages(self):
        a = self.named()
        self.post("Add the Cupertino ones as well.", parent=a["id"])
        later = self.now + focus.RENAME_WAIT_S + 1
        with mock.patch.object(focus, "_ask", return_value='{"%d": "cracked-screen bookings"}' % a["id"]) as ask:
            self.assertEqual(focus.tick(self.c, later), 0)
            self.assertEqual(focus.tick(self.c, later + 3600), 0)
            self.assertEqual(ask.call_count, 1)
        x = focus.view(self.c, self.now)[0]
        self.assertEqual((x["name"], x["was"]), ("Cracked-screen bookings", ""))

    def test_rename_failure_keeps_the_name_and_retries(self):
        a = self.named()
        self.post("Switch topic: the onboarding email.", parent=a["id"])
        later = self.now + focus.RENAME_WAIT_S + 1
        with mock.patch.object(focus, "_ask", side_effect=RuntimeError("limit")) as ask:
            self.assertEqual(focus.tick(self.c, later), 0)
            self.assertEqual(focus.tick(self.c, later + 60), 0)
            self.assertEqual(ask.call_count, 1)
        self.assertEqual(focus.view(self.c, self.now)[0]["name"], "Cracked-screen bookings")
        with mock.patch.object(focus, "_ask", return_value='{"%d": "Onboarding email"}' % a["id"]):
            self.assertEqual(focus.tick(self.c, later + focus.RENAME_WAIT_S + 1), 1)

    def test_a_cut_name_does_not_end_on_a_small_word(self):
        self.assertEqual(focus.clean_name("Engineer onboarding in Austin"), "Engineer onboarding")
        self.assertEqual(focus.clean_name("Payout batch and refunds"), "Payout batch and refunds")

    def test_old_table_gets_the_new_columns(self):
        self.c.execute("DROP TABLE focus")
        self.c.execute("CREATE TABLE focus(root_id INTEGER PRIMARY KEY, name TEXT NOT NULL DEFAULT '', "
                       "state TEXT NOT NULL DEFAULT '', mark INTEGER NOT NULL DEFAULT 0, tried REAL)")
        a = self.post("Sort the cracked-screen bookings")
        self.job(a["id"], 960)
        self.assertEqual(focus.view(self.c, self.now)[0]["was"], "")


if __name__ == "__main__":
    unittest.main()
