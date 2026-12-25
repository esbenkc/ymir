from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from ymir import store


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"YMIR_HOME": self.tmp.name})
        self.env.start()
        for k in ("YMIR_USER", "YMIR_CEO_NAME"):
            os.environ.pop(k, None)
        self.c = store.connect()

    def tearDown(self):
        self.c.close()
        self.env.stop()
        self.tmp.cleanup()

    def post(self, text, parent=None):
        return store.post(self.c, text=text, author=store.USER, author_kind="human", parent_id=parent)


class Seed(StoreCase):
    def test_ceo_is_seeded_with_a_generic_charter(self):
        odin = store.get_agent(self.c, store.ODIN)
        self.assertEqual((odin["name"], odin["title"], odin["kind"]), ("Odin", "CEO", "permanent"))
        self.assertIn("tag the user only for decisions that are theirs", odin["charter"])
        self.assertEqual([a["handle"] for a in store.agents(self.c)], [store.ODIN])
        self.assertEqual(store.db_path().name, "ymir.db")

    def test_names_come_from_the_environment(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {
                "YMIR_HOME": d, "YMIR_USER": "Juno", "YMIR_CEO_NAME": "Raven"}):
            c = store.connect()
            try:
                self.assertEqual(store.get_agent(c, store.ODIN)["name"], "Raven")
                m = store.post(c, text="hello", author=store.USER, author_kind="human")
                self.assertEqual(m["author_name"], "Juno")
            finally:
                c.close()

    def test_flag_path_is_under_home(self):
        p = store.flag_path("stop")
        self.assertEqual(p.parent, store.home() / "flags")
        self.assertTrue(p.parent.is_dir())


class Mentions(StoreCase):
    def test_at_you_or_the_user_name_tags_the_user_and_queues_a_notification(self):
        with mock.patch.dict(os.environ, {"YMIR_USER": "Juno"}):
            root = self.post("start")
            for text in ("@you please decide", "@juno please decide", "@Juno: decide"):
                m = store.post(self.c, text=text, author="odin", author_kind="agent", parent_id=root["id"],
                               route_jobs=False)
                self.assertEqual(m["meta"]["mentions"], [{"kind": "user"}], text)
            self.assertEqual(len(store.pending_notifications(self.c)), 3)
            self.assertEqual(store.parse_mentions(self.c, "mail juno@example.com or @steven"), [])

    def test_an_agent_name_wins_over_the_user_name(self):
        with mock.patch.dict(os.environ, {"YMIR_USER": "Forge"}):
            store.create_agent(self.c, handle="forge", name="Forge", title="engineers", charter="", home_msg_id=None)
            self.assertEqual(store.parse_mentions(self.c, "@Forge"), [{"kind": "agent", "handle": "forge"}])

    def test_user_mention_counts_as_unread_mention(self):
        root = self.post("start")
        store.post(self.c, text="@you look", author="odin", author_kind="agent", parent_id=root["id"],
                   route_jobs=False)
        u = store.unread(self.c)
        self.assertEqual((u["mentions"], u["at:general"]), (1, 1))


class ClaimParallel(StoreCase):
    def test_odin_runs_turns_in_different_trees_at_once(self):
        a, b = self.post("draft the engineer onboarding guide"), self.post("is Austin live yet")
        self.assertEqual(store.claim(self.c)["msg_id"], a["id"])
        self.assertEqual(store.claim(self.c)["msg_id"], b["id"])

    def test_odin_never_runs_two_turns_in_the_same_tree(self):
        a = self.post("check the payout batch")
        store.claim(self.c)
        self.post("and the fees too", parent=a["id"])
        self.assertIsNone(store.claim(self.c))

    def test_odin_parallel_is_capped(self):
        for i in range(store.PARALLEL + 1):
            self.post(f"p{i}")
        got = [store.claim(self.c) for _ in range(store.PARALLEL + 1)]
        self.assertEqual(sum(1 for g in got if g), store.PARALLEL)

    def test_other_agents_run_in_parallel_in_different_trees(self):
        a, b = self.post("x"), self.post("y")
        store.enqueue(self.c, "pixel", a["id"])
        store.enqueue(self.c, "pixel", b["id"])
        ex = ["odin"]
        self.assertIsNotNone(store.claim(self.c, exclude=ex))
        self.assertIsNotNone(store.claim(self.c, exclude=ex))

    def test_other_agents_never_two_in_the_same_tree(self):
        a = self.post("x")
        r = self.post("two more jobs", parent=a["id"])
        store.enqueue(self.c, "pixel", a["id"])
        store.enqueue(self.c, "pixel", r["id"])
        self.assertIsNotNone(store.claim(self.c, exclude=["odin"]))
        self.assertIsNone(store.claim(self.c, exclude=["odin"]))

    def test_one_scheduled_run_at_a_time(self):
        store.enqueue(self.c, "pixel", None, "scheduled")
        self.c.execute("INSERT INTO jobs(agent,msg_id,kind,payload,status,created) "
                       "VALUES('pixel',NULL,'scheduled','{}','queued',0)")
        self.assertIsNotNone(store.claim(self.c, agents=["pixel"]))
        self.assertIsNone(store.claim(self.c, agents=["pixel"]))

    def test_bridge_agents_stay_serial(self):
        self.c.execute("INSERT INTO agents(handle,name,title,model,kind,last_activity,created) "
                       "VALUES('relay','Relay','bridge','bridge','permanent',0,0)")
        a, b = self.post("x"), self.post("y")
        store.enqueue(self.c, "relay", a["id"])
        store.enqueue(self.c, "relay", b["id"])
        self.assertIsNotNone(store.claim(self.c, agents=["relay"]))
        self.assertIsNone(store.claim(self.c, agents=["relay"]))


class Steer(StoreCase):
    """The user writes in a thread while the agent's turn runs: the new message goes into that turn (steer)."""

    def test_followup_in_the_same_thread_is_a_candidate_and_taken_once(self):
        a = self.post("price demo-units at 23")
        job = store.claim(self.c)
        f = self.post("no, make it 26", parent=a["id"])
        cands = store.steer_candidates(self.c, job, store.get(self.c, a["id"]))
        self.assertEqual([m["id"] for m in cands], [f["id"]])
        self.assertTrue(store.steer_take(self.c, cands[0]["job_id"], job["id"], f["id"], 99))
        self.assertFalse(store.steer_take(self.c, cands[0]["job_id"], job["id"], f["id"], 99))
        self.assertEqual(store.steer_candidates(self.c, job, store.get(self.c, a["id"])), [])
        self.assertEqual(store.get(self.c, f["id"])["meta"]["steered_into"], 99)
        self.assertNotIn("answered_in", store.get(self.c, f["id"])["meta"])      # no check mark before the answer
        self.assertEqual(store.steer_answered(self.c, job["id"], 99), [f["id"]])
        self.assertEqual(store.get(self.c, f["id"])["meta"]["answered_in"], 99)
        self.assertEqual(store.steer_answered(self.c, job["id"] + 1000, 5), [])
        store.finish(self.c, job["id"])
        self.assertIsNone(store.claim(self.c))  # no second turn for the steered message

    def test_other_threads_and_other_agents_are_not_candidates(self):
        a, b = self.post("price demo-units at 23"), self.post("support backlog")
        job = store.claim(self.c)
        self.post("sort by oldest first", parent=b["id"])
        n = store.post(self.c, text="for forge", author=store.USER, author_kind="human", parent_id=a["id"],
                       route_jobs=False)
        store.enqueue(self.c, "pixel", n["id"])  # another agent's job: its own turn
        self.assertEqual(store.steer_candidates(self.c, job, store.get(self.c, a["id"])), [])

    def test_unread_followup_still_runs_after_the_turn(self):
        a = self.post("price demo-units at 23")
        job = store.claim(self.c)
        f = self.post("and test it in Austin", parent=a["id"])
        store.finish(self.c, job["id"])
        self.assertEqual(store.claim(self.c)["msg_id"], f["id"])


class ChannelInfo(StoreCase):
    def test_overview_lists_recurring_jobs_counts_and_posters(self):
        root = self.post("reviews")
        store.create_agent(self.c, handle="echo", name="Echo", title="reviews",
                           charter="## Goal\nAnswer new app-store reviews.\n\n## Recurring (daily 09:15)\n- Reviews on example.com/ios\n"
                                   "- Reviews on example.com/android\n\n## Constraints\n- read-only\n",
                           home_msg_id=root["id"], model="sonnet", kind="task", schedule="daily:09:15",
                           created_by="odin")
        store.promote(self.c, root["id"], "reviews", "echo")
        store.post(self.c, text="ok", author="echo", author_kind="agent", parent_id=root["id"])
        d = store.channel_info(self.c, root["id"])
        self.assertEqual(d["recurring"]["items"], ["Reviews on example.com/ios", "Reviews on example.com/android"])
        self.assertEqual(d["goal"], "Answer new app-store reviews.")
        self.assertGreaterEqual(d["messages"]["total"], 1)
        self.assertIn("echo", [p["author"] for p in d["posters"]])

    def test_charter_section_without_heading_is_empty(self):
        self.assertEqual(store.charter_section("## Goal\nx", "Recurring")["items"], [])


class TitleTags(StoreCase):
    def setUp(self):
        super().setUp()
        for h, n, t, m in (("hugo", "Hugo", "CMO", "opus"), ("ledger", "Ledger", "CFO", "opus"),
                           ("a1", "Fern", "scout", "opus"), ("a2", "Moss", "scout", "opus"),
                           ("relay", "Relay", "bridge", "bridge"), ("tess", "Tess", "tune ups", "opus")):
            self.c.execute("INSERT INTO agents(handle,name,title,model,kind,last_activity,created) "
                           "VALUES(?,?,?,?,?,?,?)", (h, n, t, m, "permanent", 0, 0))

    def handles(self, text):
        return [m.get("handle") for m in store.parse_mentions(self.c, text)]

    def test_a_title_tags_its_agent(self):
        self.assertEqual(self.handles("@CMO and @cfo: is the promo budget set?"), ["hugo", "ledger"])
        self.assertEqual(self.handles("@Hugo"), ["hugo"])

    def test_shared_bridge_and_two_word_titles_do_not_tag(self):
        self.assertEqual(self.handles("@scout @bridge @tune mail to cmo@example.com"), [])


class Reactions(StoreCase):
    def setUp(self):
        super().setUp()
        self.ask = self.post("summarise the payout batch")
        self.ans = store.post(self.c, text="Payout summary is posted.", author="odin", author_kind="agent",
                              author_name="Odin", parent_id=self.ask["id"], route_jobs=False)

    def test_toggle_note_and_exclusive_thumbs(self):
        jobs = self.c.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        m = store.react(self.c, self.ans["id"], "👍")
        self.assertIn("👍", m["meta"]["reactions"])
        m = store.react(self.c, self.ans["id"], "👎")
        self.assertEqual(list(m["meta"]["reactions"]), ["👎"])
        m = store.react(self.c, self.ans["id"], "👎", note="  too  vague ")
        self.assertEqual(m["meta"]["reactions"]["👎"]["note"], "too vague")
        m = store.react(self.c, self.ans["id"], "🎯")
        self.assertEqual(set(m["meta"]["reactions"]), {"👎", "🎯"})
        m = store.react(self.c, self.ans["id"], "👎")
        self.assertEqual(list(m["meta"]["reactions"]), ["🎯"])
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], jobs)  # a reaction starts no turn

    def test_only_finished_agent_messages(self):
        with self.assertRaises(ValueError):
            store.react(self.c, self.ask["id"], "👍")
        with self.assertRaises(ValueError):
            store.react(self.c, self.ans["id"], "🔥")

    def test_reacted_lists_the_ask_and_the_note(self):
        store.react(self.c, self.ans["id"], "👎", note="missing totals")
        got = store.reacted(self.c, "odin")
        self.assertEqual([(r["emoji"], r["note"], r["ask"]) for r in got], [("👎", "missing totals", "summarise the payout batch")])
        self.assertEqual(store.reacted(self.c, "wren"), [])

    def test_agent_reads_its_feedback(self):
        from ymir import agents
        store.react(self.c, self.ans["id"], "👎", note="missing totals")
        odin = store.get_agent(self.c, "odin")
        t = agents.feedback_text(self.c, odin)
        self.assertIn("missing totals", t)
        self.assertIn("summarise the payout batch", t)
        self.assertNotIn("ACROSS THE OFFICE", t)          # own 👎 is not repeated in the office list
        store.create_agent(self.c, handle="wren", name="Wren", title="newsletter", charter="x", home_msg_id=None)
        self.assertEqual(agents.feedback_text(self.c, store.get_agent(self.c, "wren")), "")
        n = store.post(self.c, text="Issue draft is up.", author="wren", author_kind="agent", parent_id=self.ask["id"],
                       route_jobs=False)
        store.react(self.c, n["id"], "👎", note="typo in the subject")
        self.assertIn("ACROSS THE OFFICE", agents.feedback_text(self.c, odin))    # the CEO sees the office pattern
        self.assertNotIn("ACROSS THE OFFICE", agents.feedback_text(self.c, store.get_agent(self.c, "wren")))
        self.assertIn("reacted: 👎", agents.render(store.get(self.c, self.ans["id"])))


class LoopGuard(StoreCase):
    """Agent->agent tags stop after AGENT_TURNS_PER_HOUR agent messages since the user's newest message in the tree,
    and a dropped tag leaves a visible system line."""

    def setUp(self):
        super().setUp()
        for h in ("sol", "echo"):
            store.create_agent(self.c, handle=h, name=h.title(), title="t", charter="c", home_msg_id=None)

    def jobs(self, agent, msg):
        return self.c.execute("SELECT COUNT(*) FROM jobs WHERE agent=? AND msg_id=?", (agent, msg)).fetchone()[0]

    def flood(self, root):
        for i in range(store.AGENT_TURNS_PER_HOUR + 1):
            store.post(self.c, text=f"ping {i}", author="echo", author_kind="agent", parent_id=root)

    def test_self_tag_keeps_the_loop_guard(self):
        root = self.post("start")["id"]
        for i in range(store.AGENT_TURNS_PER_HOUR + 1):
            m = store.post(self.c, text="@Echo next @Echo", author="echo", author_kind="agent", parent_id=root)
            self.assertEqual(self.jobs("echo", m["id"]), int(i < store.AGENT_TURNS_PER_HOUR))

    def test_dropped_tag_leaves_one_system_line(self):
        root = self.post("start")["id"]
        self.flood(root)
        m = store.post(self.c, text="@Sol answer the ticket", author="odin", author_kind="agent", parent_id=root)
        self.assertEqual(self.jobs("sol", m["id"]), 0)
        m2 = store.post(self.c, text="@Sol one more", author="odin", author_kind="agent", parent_id=root)
        self.assertEqual(self.jobs("sol", m2["id"]), 0)
        notes = self.c.execute("SELECT text FROM messages WHERE root_id=? AND author_kind='system'", (root,)).fetchall()
        self.assertEqual(len(notes), 1)
        self.assertIn("sol", notes[0][0])

    def test_another_agent_dropped_soon_after_still_gets_a_line(self):
        root = self.post("start")["id"]
        self.flood(root)
        store.post(self.c, text="@Sol answer the ticket", author="odin", author_kind="agent", parent_id=root)
        m = store.post(self.c, text="@Echo and @Sol: tag the reviews now", author="odin", author_kind="agent",
                       parent_id=root)
        self.assertEqual(self.jobs("echo", m["id"]), 0)
        notes = [r[0] for r in self.c.execute(
            "SELECT text FROM messages WHERE root_id=? AND author_kind='system' ORDER BY id", (root,))]
        self.assertEqual(len(notes), 2)
        self.assertTrue(notes[1].startswith("Loop guard: echo did not get a turn"))

    def test_the_user_writing_starts_a_new_round(self):
        root = self.post("start")["id"]
        self.flood(root)
        self.post("@Odin I am back", parent=root)
        m = store.post(self.c, text="@Sol answer it now", author="odin", author_kind="agent", parent_id=root)
        self.assertEqual(self.jobs("sol", m["id"]), 1)


if __name__ == "__main__":
    unittest.main()
