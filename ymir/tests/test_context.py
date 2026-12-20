"""ymir.context: recording turns, rendering the shared context, folding old entries, search and backfill.

Run: python -m unittest ymir.tests.test_context
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ymir import agents, context, llm, store, worker


class ContextCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.fake = self.t / "fake.json"
        self.fake.write_text(json.dumps({"ymir.compact": "## Standing preferences and decisions\n"
                                                             "- keep the tune-up price at 18 EUR [e1]\n## Open loops\n-"}))
        self.env = mock.patch.dict(os.environ, {
            "YMIR_HOME": str(self.t / "home"), "YMIR_DRIVER": "mock", "YMIR_MOCK_FILE": str(self.fake)})
        self.env.start()
        os.environ.pop("YMIR_MOCK_SCRIPT", None)
        llm.set_responder(None)
        self.c = store.connect()
        self.cc = context.connect()
        context._last_fail = 0.0

    def tearDown(self) -> None:
        self.cc.close()
        self.c.close()
        self.env.stop()
        self.tmp.cleanup()

    def turn(self, ask: str, answer: str, agent: str = "odin"):
        q = store.post(self.c, text=ask, author=store.USER, author_kind="human", route_jobs=False)
        a = store.post(self.c, text=answer, author=agent, author_kind="agent", parent_id=q["id"], route_jobs=False)
        ag = store.get_agent(self.c, agent)
        return context.record(self.c, ag, {"kind": "reply", "payload": {}}, q, a["id"], ["sent the digest"], cc=self.cc)

    def test_record_and_render(self):
        eid = self.turn("how many Porto mechanics signed up?", "Porto has 37 mechanics signed up")
        self.assertIsNotNone(eid)
        out = context.render(self.cc)
        self.assertIn("Porto has 37 mechanics signed up", out)
        self.assertIn("how many Porto mechanics signed up?", out)
        self.assertIn(f"[e{eid}", out)
        self.assertIn("did: sent the digest", out)

    def test_record_is_idempotent(self):
        q = store.post(self.c, text="q", author=store.USER, author_kind="human", route_jobs=False)
        a = store.post(self.c, text="a", author="odin", author_kind="agent", parent_id=q["id"], route_jobs=False)
        ag = store.get_agent(self.c, "odin")
        self.assertIsNotNone(context.record(self.c, ag, {"kind": "reply"}, q, a["id"], cc=self.cc))
        self.assertIsNone(context.record(self.c, ag, {"kind": "reply"}, q, a["id"], cc=self.cc))

    def test_scheduled_run_without_post_is_not_reported(self):
        ag = store.get_agent(self.c, "odin")
        self.assertIsNone(context.record(self.c, ag, {"kind": "scheduled"}, None, None, cc=self.cc))

    def test_no_compaction_below_70_percent(self):
        self.turn("short", "short answer")
        self.assertIsNone(context.compact(self.cc))

    def test_compacts_at_70_percent_and_keeps_tail(self):
        with mock.patch.object(context, "WINDOW_TOKENS", 2400), mock.patch.object(context, "KEEP_TOKENS", 600):
            ids = [self.turn(f"booking query {i}", "reply " + "spoke " * 90) for i in range(14)]
            self.assertTrue(context.needs_compaction(self.cc))
            res = context.compact(self.cc)
            self.assertIsNotNone(res)
            st = context.status(self.cc)
            self.assertLess(st["window_tokens"], 0.7 * 2400)
            self.assertLessEqual(st["tail_tokens"], 600)
            self.assertEqual(st["summary_upto"], res["upto"])
            out = context.render(self.cc)
            self.assertIn("keep the tune-up price at 18 EUR", out)
            self.assertIn(f"[e{ids[-1]}", out)          # newest stays verbatim
            self.assertNotIn(f"[e{ids[0]} ", out)       # oldest folded
            # the full history is still searchable
            self.assertEqual(context.search(self.cc, "booking query 0")[0]["id"], ids[0])

    def test_files_carry_forward_and_newest_entry_stays(self):
        with mock.patch.object(context, "WINDOW_TOKENS", 2400), mock.patch.object(context, "KEEP_TOKENS", 10):
            first = self.turn("draft payouts", "Wrote /tmp/spokewise/payouts.csv and https://example.com/promo/spring-3/ "
                              + "spoke " * 320)
            for i in range(4):
                self.turn(f"t{i}", "reply " + "spoke " * 320)
            context.compact(self.cc)
            last = self.turn("retry", "patched /tmp/spokewise/refunds.py " + "spoke " * 320)
            for i in range(3):
                last = self.turn(f"m{i}", "reply " + "spoke " * 320)
            context.compact(self.cc)
            out = context.render(self.cc)
            self.assertIn(f"[e{last}", out)                 # newest entry is never folded, even when over KEEP_TOKENS
            self.assertNotIn(f"[e{first} ", out)
            files = out.split("FILES AND LINKS TOUCHED", 1)[1]
            for f in ("/tmp/spokewise/payouts.csv", "https://example.com/promo/spring-3/", "/tmp/spokewise/refunds.py"):
                self.assertIn(f, files)                     # survives two compactions without the LLM keeping it

    def test_render_caps_when_compaction_is_late(self):
        with mock.patch.object(context, "WINDOW_TOKENS", 1200):
            for i in range(22):
                self.turn(f"t{i}", "reply " + "spoke " * 90)
            out = context.render(self.cc)
            self.assertLessEqual(context.tokens(out), 1320)
            self.assertIn("left out of this prompt", out)

    def test_failed_compaction_backs_off(self):
        self.fake.write_text("{}")  # no answer for ymir.compact: KeyError
        with mock.patch.object(context, "WINDOW_TOKENS", 600), mock.patch.object(context, "KEEP_TOKENS", 120), \
                self.assertLogs("ymir", level="ERROR"):
            for i in range(11):
                self.turn(f"t{i}", "reply " + "spoke " * 45)
            context.tick()
            self.assertGreater(context._last_fail, 0)
            self.assertEqual(context.status(self.cc)["summaries"], 0)

    def test_summary_only_for_scoped_agents(self):
        with mock.patch.object(context, "WINDOW_TOKENS", 2400), mock.patch.object(context, "KEEP_TOKENS", 320):
            for i in range(14):
                self.turn(f"t{i}", "reply " + "spoke " * 90)
            context.compact(self.cc)
            self.turn("latest", "a fresh payout note")
            out = context.render(self.cc, summary_only=True)
            self.assertIn("keep the tune-up price at 18 EUR", out)
            self.assertNotIn("a fresh payout note", out)

    def test_backfill(self):
        q = store.post(self.c, text="when does the Porto pilot start?", author=store.USER, author_kind="human", route_jobs=False)
        store.post(self.c, text="the pilot starts on the 9th", author="odin", author_kind="agent", parent_id=q["id"], route_jobs=False)
        self.assertEqual(context.backfill(self.c, self.cc), 1)
        self.assertEqual(context.backfill(self.c, self.cc), 0)
        self.assertIn("the pilot starts on the 9th", context.render(self.cc))

    def test_prompt_includes_shared_context(self):
        self.turn("pick a promo code", "we went with SPOKE15")
        q = store.post(self.c, text="is the code live yet?", author=store.USER, author_kind="human", route_jobs=False)
        ag = store.get_agent(self.c, "odin")
        p = agents.build_prompt(self.c, ag, {"kind": "reply", "payload": {}, "id": 1}, q)
        self.assertIn("SHARED CONTEXT", p)
        self.assertIn("we went with SPOKE15", p)

    def test_worker_turn_reports_into_context(self):
        store.post(self.c, text="tidy the support backlog", author=store.USER, author_kind="human")
        job = store.claim(self.c)
        data = json.loads(self.fake.read_text())
        data["ymir.odin"] = json.dumps({"reply": "Backlog is down to 4 tickets.", "actions": []})
        self.fake.write_text(json.dumps(data))
        worker.run_job(job, worker.Budget())
        out = context.render(self.cc)
        self.assertIn("Backlog is down to 4 tickets.", out)
        self.assertIn("tidy the support backlog", out)


class MemoryGuard(unittest.TestCase):
    def test_free_mb_parses_vm_stat(self):
        worker._mem["t"] = 0
        self.assertGreater(worker.free_mb(), 0)

    def test_claim_stops_above_base_when_memory_is_low(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"YMIR_HOME": d}):
            w = worker.Worker.__new__(worker.Worker)
            w.c = store.connect()
            w.budget = worker.Budget()
            w.running = {}
            w.job_ids = {}
            submitted = []

            class Pool:
                def submit(self, *a):
                    f = mock.Mock()
                    f.done.return_value = False
                    submitted.append(a)
                    return f
            w.pool = Pool()
            n = worker.MAX_TURNS
            for i in range(n + 2):
                store.post(w.c, text=f"job {i}", author=store.USER, author_kind="human")
            with mock.patch.object(worker, "free_mb", return_value=120.0):
                w.claim()
            self.assertEqual(len(submitted), worker.BASE_TURNS)
            with mock.patch.object(worker, "free_mb", return_value=88888.0):
                w.claim()
            self.assertEqual(len(submitted), n)  # MAX_TURNS caps it whatever the memory says
            w.c.close()


if __name__ == "__main__":
    unittest.main()
