"""Tests for ymir.worker / ymir.agents / ymir.cli: agent turns, button ops, schedules, retire, budget,
notifications, the kill switch, the mock script and bridges.

Run: python -m unittest ymir.tests.test_worker
A temp YMIR_HOME and the mock driver. YMIR_MOCK_FILE answers by tag (ymir.<handle>,
ymir.<handle>.repair); a missing tag raises KeyError, so a test without an answer proves that no LLM ran.
"""
from __future__ import annotations

import contextlib
import importlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from ymir import agents, bridges, cli, llm, store, worker

CLEARED = ("YMIR_MOCK_SCRIPT", "YMIR_MOCK_SPEED", "YMIR_NOTIFY_CMD", "YMIR_USER",
           "YMIR_CEO_NAME", "YMIR_CEO_ACCESS", "YMIR_BRIDGES", "YMIR_URL", "YMIR_AGENT")


class WorkerCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.home = self.t / "home"
        self.fake = self.t / "mock.json"
        self.fake.write_text("{}")
        self.env = mock.patch.dict(os.environ, {
            "YMIR_HOME": str(self.home), "YMIR_DRIVER": "mock", "YMIR_MOCK_FILE": str(self.fake)})
        self.env.start()
        for k in CLEARED:
            os.environ.pop(k, None)
        llm.set_responder(None)
        llm.reset_script()
        self.c = store.connect()
        self.budget = worker.Budget()

    def tearDown(self) -> None:
        self.c.close()
        llm.reset_script()
        self.env.stop()
        self.tmp.cleanup()

    # ------------------------------------------------------------ helpers

    def answer(self, handle: str, raw: str = None, tag: str = None, **out) -> None:
        d = json.loads(self.fake.read_text())
        d[tag or f"ymir.{handle}"] = raw if raw is not None else json.dumps(out)
        self.fake.write_text(json.dumps(d))

    def drain(self) -> int:
        n = 0
        while True:
            job = worker.claim_next(self.c, self.budget)
            if not job:
                return n
            worker.run_job(job, self.budget)
            n += 1

    def drain_one(self) -> None:
        worker.run_job(worker.claim_next(self.c, self.budget), self.budget)

    def you(self, text: str, parent: int = None, route: bool = True) -> dict:
        return store.post(self.c, text=text, author=store.USER, author_kind="human", parent_id=parent,
                          route_jobs=route)

    def kids(self, parent) -> list:
        return store.children(self.c, parent)

    def jobs(self, **where) -> list:
        q = "SELECT * FROM jobs" + (" WHERE " + " AND ".join(f"{k}=?" for k in where) if where else "") + \
            " ORDER BY id"
        return [store.row(r) for r in self.c.execute(q, tuple(where.values()))]

    def sol(self, home: int, schedule: str = "", **kw) -> dict:
        return store.create_agent(self.c, handle="sol", name="Sol", title="builds",
                                  charter="## Goal\nBuilds.", home_msg_id=home, schedule=schedule, **kw)

    def flag(self, on: bool) -> None:
        f = store.flag_path(worker.KILL)
        if on:
            f.touch()
        elif f.exists():
            f.unlink()

    def notified(self) -> list:
        f = self.home / "logs" / "notify.log"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


class TurnTest(WorkerCase):
    def test_reply_replaces_the_placeholder(self):
        m = self.you("Odin, how did the weekend bookings land?")
        self.answer("odin", reply="Bookings are steady.", actions=[])
        self.drain()
        kids = self.kids(m["id"])
        self.assertEqual(len(kids), 1)
        r = kids[0]
        self.assertEqual((r["author"], r["author_kind"], r["depth"]), ("odin", "agent", 1))
        self.assertEqual((r["text"], r["status"]), ("Bookings are steady.", "done"))
        self.assertEqual(self.jobs()[0]["status"], "done")
        self.assertEqual(json.loads((self.home / "budget.json").read_text())["turns"], 1)

    def test_answer_to_a_subthread_message_stays_in_the_subthread(self):
        root = self.you("How many cracked-screen jobs came in?")
        self.answer("odin", reply="Thirty-one so far.")
        self.drain()
        first = self.kids(root["id"])[0]
        sub = self.you("Split them by city", parent=first["id"])
        self.answer("odin", reply="Harbour 22, Austin 9.")
        self.drain()
        under = self.kids(first["id"])
        self.assertEqual([x["text"] for x in under], ["Split them by city", "Harbour 22, Austin 9."])
        self.assertEqual(under[1]["depth"], 2)
        self.assertEqual(len(self.kids(root["id"])), 1)
        self.assertEqual(sub["depth"], 2)

    def test_rerun_after_a_crash_reuses_the_placeholder(self):
        m = self.you("Hi")
        job = store.claim(self.c)
        agents.placeholder(self.c, store.get_agent(self.c, "odin"), job, m["id"])
        self.c.execute("UPDATE jobs SET status='running', started=? WHERE id=?", (time.time() - 9000, job["id"]))
        self.assertEqual(store.reset_stale(self.c, worker.STALE_S), 1)
        self.answer("odin", reply="Booking count ready.")
        self.drain()
        kids = self.kids(m["id"])
        self.assertEqual([(k["text"], k["status"]) for k in kids], [("Booking count ready.", "done")])

    def test_actions_are_capped_and_an_unknown_op_click_becomes_context_for_the_author(self):
        m = self.you("Which demo-unit price do we test?")
        self.answer("odin", reply="Choose a tier.", actions=[
            {"label": "A", "payload": {"choice": "A"}}, {"label": "B", "payload": "b"}, {"label": ""},
            {"label": "C"}, {"label": "D", "style": "danger"}, {"label": "E"}])
        self.drain()
        r = self.kids(m["id"])[0]
        self.assertEqual([a["label"] for a in r["actions"]], ["A", "B", "C", "D"])
        self.assertEqual([a["id"] for a in r["actions"]], ["a0", "a1", "a2", "a3"])
        self.assertEqual(r["actions"][1]["payload"], {"choice": "b"})
        self.assertEqual(r["actions"][3]["style"], "danger")
        store.click(self.c, r["id"], "a0")
        self.answer("odin", reply="Tier A goes live Monday.")
        self.drain()
        texts = [k["text"] for k in self.kids(m["id"])]
        self.assertEqual(texts, ["Choose a tier.", "\u25b8 A", "Tier A goes live Monday."])
        self.assertEqual([j["kind"] for j in self.jobs()], ["reply", "action"])

    def test_an_agent_tag_in_the_answer_routes_a_job_to_that_agent(self):
        m = self.you("Check the engineer applications")
        self.sol(home=None)
        self.answer("odin", reply="@Sol handles the applications.")
        self.drain_one()
        reply = self.kids(m["id"])[0]
        scout_jobs = self.jobs(agent="sol")
        self.assertEqual([(j["msg_id"], j["status"]) for j in scout_jobs], [(reply["id"], "queued")])
        self.assertEqual(reply["meta"]["mentions"], [{"kind": "agent", "handle": "sol"}])


class NotifyTest(WorkerCase):
    def test_tag_user_adds_the_mention_and_notifies_once_per_two_minutes(self):
        m = self.you("Do we extend the spring promo?")
        self.answer("odin", reply="The promo budget is **yours** to approve.", tag_user=True)
        self.drain()
        r = self.kids(m["id"])[0]
        self.assertTrue(r["text"].endswith("@You"))
        self.assertIn({"kind": "user"}, r["meta"]["mentions"])
        now = time.time()
        self.assertEqual(worker.notify(self.c, now), 1)
        p = self.notified()
        self.assertEqual(len(p), 1)
        self.assertIn(f"#m{r['id']}", p[0]["text"])
        self.assertNotIn("**", p[0]["text"])
        self.assertNotIn("@You", p[0]["text"])
        self.assertIn(' in "', p[0]["text"])
        self.assertEqual(worker.notify(self.c, now + 7), 0)  # nothing pending
        for q in ("What about Austin testers?", "And the referral bonus?"):
            self.you(q, parent=m["id"])
            self.answer("odin", reply="Needs your sign-off too.", tag_user=True)
            self.drain()
        self.assertEqual(worker.notify(self.c, now + 95), 0)  # throttled, still pending
        self.assertEqual(worker.notify(self.c, now + 140), 2)  # one batched message
        self.assertEqual(len(self.notified()), 2)
        self.assertIn("2 messages", self.notified()[1]["text"])
        self.assertEqual(store.pending_notifications(self.c), [])

    def test_the_notification_starts_at_the_line_addressed_to_you(self):
        self.assertEqual(worker._for_user("Nice launch copy, Hugo.\n\nTweak the hero line.\n\n@You quick check: can I ship the banner?"),
                         "@You quick check: can I ship the banner?")
        self.assertEqual(worker._for_user("Promo spend needs approval. @You"), "Promo spend needs approval. @You")
        with mock.patch.dict(os.environ, {"YMIR_USER": "Juno"}):
            self.assertEqual(worker._for_user("Hugo, hold the banner.\n@Juno approve the payout batch.\nCheers."),
                             "@Juno approve the payout batch.\nCheers.")

    def test_tag_user_uses_the_configured_name(self):
        os.environ["YMIR_USER"] = "Juno"
        m = self.you("Choose a engineer tier")
        self.answer("odin", reply="Up to you.", tag_user=True)
        self.drain()
        r = self.kids(m["id"])[0]
        self.assertTrue(r["text"].endswith("@Juno"))
        self.assertIn({"kind": "user"}, r["meta"]["mentions"])
        self.assertEqual(len(store.pending_notifications(self.c)), 1)

    def test_notify_cmd_gets_the_text_on_stdin(self):
        out = self.t / "notified.txt"
        save = "import sys; open(sys.argv[1], 'w', encoding='utf-8').write(sys.stdin.read())"   # sh and cmd.exe
        os.environ["YMIR_NOTIFY_CMD"] = f'"{sys.executable}" -c "{save}" "{out}"'
        bridges.notify("Ymir: Odin wants a payout decision")
        self.assertEqual(out.read_text(), "Ymir: Odin wants a payout decision")
        self.assertEqual([x["text"] for x in self.notified()], ["Ymir: Odin wants a payout decision"])


class OfficeTest(WorkerCase):
    def test_tick_touches_the_heartbeat_file(self):
        hb = store.home() / "worker.alive"
        self.assertFalse(hb.exists())
        with mock.patch.object(worker, "_call"), mock.patch.object(worker, "notify"):
            worker.tick(self.c)
        self.assertTrue(hb.exists())

    def test_odin_creates_an_agent_and_promotes_the_thread_to_a_channel(self):
        m = self.you("Track engineer applications each weekday")
        self.answer("odin", reply="Sol takes it.", create_agent={
            "handle": "Sol", "name": "Sol", "title": "builds", "charter": "## Goal\nBuilds.",
            "schedule": "weekdays:06:45", "model": "haiku", "kind": "task"}, promote={"name": "Engineer Applications"})
        self.drain()
        a = store.get_agent(self.c, "sol")
        self.assertEqual((a["status"], a["home_msg_id"], a["schedule"]), ("active", m["id"], "weekdays:06:45"))
        ch = store.channel_of(self.c, m["id"])
        self.assertEqual((ch["name"], ch["agent"], ch["status"]), ("engineer-applications", "sol", "active"))
        self.assertIn("#engineer-applications", self.kids(m["id"])[0]["text"])

    def test_another_agent_cannot_create_agents_but_gets_an_approve_button(self):
        m = self.you("Sol, the application queue keeps growing", route=False)
        self.sol(home=m["id"])
        self.you("@Sol hand some of it off", parent=m["id"])
        self.answer("sol", reply="Forge could vet the engineers.", create_agent={
            "handle": "forge", "name": "Forge", "title": "engineers", "charter": "## Goal\nVet engineers."})
        self.drain()
        self.assertIsNone(store.get_agent(self.c, "forge"))
        r = [k for k in self.kids(m["id"]) if k["author"] == "sol"][0]
        self.assertEqual(r["actions"][0]["payload"]["op"], "approve_agent")
        store.click(self.c, r["id"], r["actions"][0]["id"])
        self.drain()  # no mock answer for sol: an LLM call here would fail the job
        forge = store.get_agent(self.c, "forge")
        self.assertEqual((forge["status"], forge["created_by"], forge["home_msg_id"]), ("active", store.USER, m["id"]))
        self.assertTrue(all(j["status"] == "done" for j in self.jobs()))

    def test_schedule_empty_stops_the_agent_and_demotes_its_channel(self):
        m = self.you("Austin pilot recap", route=False)
        self.sol(home=m["id"], schedule="daily:05:50")
        store.promote(self.c, m["id"], "austin-pilot", "sol")
        self.you("The pilot wrapped up", parent=m["id"])  # channel stream -> the channel's agent
        self.answer("sol", reply="Pausing the recap now.", schedule="")
        self.drain()
        a = store.get_agent(self.c, "sol")
        self.assertEqual((a["schedule"], a["next_run"]), ("", None))
        self.assertEqual(store.channel_of(self.c, m["id"])["status"], "dormant")
        self.assertIn("Schedule stopped", self.kids(m["id"])[-1]["text"])

    def test_button_ops_run_deterministically_with_a_confirmation(self):
        m = self.you("Tester builds", route=False)
        self.sol(home=m["id"])

        def odin_button(payload: dict) -> dict:
            b = store.post(self.c, text="?", author="odin", author_kind="agent", parent_id=m["id"],
                           actions=[{"label": "Apply", "payload": payload}], route_jobs=False)
            return store.click(self.c, b["id"], "a0")

        odin_button({"op": "promote", "name": "purple", "agent": "sol", "schedule": "daily:10:15"})
        self.drain()
        self.assertEqual(store.channel_of(self.c, m["id"])["status"], "active")
        self.assertEqual(store.get_agent(self.c, "sol")["schedule"], "daily:10:15")
        conf = self.kids(m["id"])[-1]
        self.assertEqual(conf["author_kind"], "system")
        self.assertIn("#purple is now a channel", conf["text"])

        odin_button({"op": "run_now", "agent": "sol"})
        self.drain_until_scheduled()
        self.assertEqual([(j["kind"], j["payload"]) for j in self.jobs(agent="sol")],
                         [("scheduled", {"run_now": True})])

        odin_button({"op": "retire", "agent": "odin"})
        odin_button({"op": "retire", "agent": "sol"})
        odin_button({"op": "demote"})
        self.drain_until_scheduled()
        texts = [k["text"] for k in self.kids(m["id"]) if k["author_kind"] == "system"]
        self.assertTrue(texts[2].startswith("Could not run retire"))
        self.assertEqual(texts[3], "Sol is retired.")
        self.assertEqual(store.get_agent(self.c, "sol")["status"], "retired")
        self.assertEqual(store.channel_of(self.c, m["id"])["status"], "dormant")
        self.assertFalse([j for j in self.jobs() if j["status"] == "failed"])

    def drain_until_scheduled(self) -> None:
        """Run every job except scheduled ones (no mock answer for them here)."""
        while True:
            job = store.claim(self.c, agents=["odin"])
            if not job:
                return
            worker.run_job(job, self.budget)

    def test_a_scheduled_run_posts_only_when_useful(self):
        m = self.you("Tester builds", route=False)
        self.sol(home=m["id"], schedule="every:75")
        old = time.time() - 4 * 86400
        store.update_agent(self.c, "sol", next_run=time.time() - 1, last_activity=old)
        self.assertEqual(len(worker.schedule(self.c, self.budget)), 1)
        self.assertEqual(len(worker.schedule(self.c, self.budget)), 1)  # deduped: still one queued run
        self.answer("sol", reply="", useful=False)
        self.drain()
        self.assertEqual(self.kids(m["id"]), [])
        a = store.get_agent(self.c, "sol")
        self.assertGreater(a["next_run"], time.time() + 4000)
        self.assertAlmostEqual(a["last_activity"], old, places=3)

        store.update_agent(self.c, "sol", next_run=time.time() - 1)
        worker.schedule(self.c, self.budget)
        self.answer("sol", reply="Tester build via the spring promo link.", useful=True)
        self.drain()
        posted = self.kids(m["id"])
        self.assertEqual([(p["author"], p["text"], p["depth"]) for p in posted],
                         [("sol", "Tester build via the spring promo link.", 1)])
        self.assertGreater(store.get_agent(self.c, "sol")["last_activity"], old + 86400)

    def test_remember_writes_a_dated_line(self):
        m = self.you("Keep updates to three bullets")
        self.answer("odin", reply="Noted.", remember="Juno prefers three-bullet updates")
        self.drain()
        mem = (self.home / "agents" / "odin" / "memory.md").read_text()
        self.assertIn(f"{date.today().isoformat()}: Juno prefers three-bullet updates", mem)
        r = self.kids(m["id"])[0]
        self.assertEqual((r["text"], r["attachments"]), ("Noted.", []))

    def test_remember_does_not_double_the_date(self):
        agents.remember("sol", "2026-11-03: Juno prefers three-bullet updates")
        line = agents.memory_file("sol").read_text().splitlines()[-1]
        self.assertEqual(line.count("2026-11-03"), 1 if date.today().isoformat() == "2026-11-03" else 0)
        self.assertTrue(line.endswith(": Juno prefers three-bullet updates"))

    def test_memory_is_capped_and_keeps_the_newest(self):
        for i in range(30):
            agents.remember("sol", f"note {i} " + "spoke " * 100)
        text = agents.memory_file("sol").read_text()
        self.assertLessEqual(len(text.split()), agents.MEMORY_WORDS)
        self.assertIn("note 29 ", text)
        self.assertNotIn("note 0 ", text)


class UserContextTest(WorkerCase):
    def prompt(self) -> str:
        q = self.you("Where do builds stand?", route=False)
        return agents.build_prompt(self.c, store.get_agent(self.c, "odin"), {"id": 1, "kind": "reply", "payload": {}},
                                   q)

    def test_about_me_and_rules_land_in_the_ceo_prompt(self):
        (self.home / "ABOUT_ME.md").write_text("I am building a phone in Harbour.\n")
        (self.home / "RULES.md").write_text("Never change engineer payouts without asking.\n")
        p = self.prompt()
        self.assertIn("I am building a phone", p)
        self.assertIn("Never change engineer payouts without asking.", p)
        self.assertIn("<<< ABOUT_ME.md", p)
        self.assertIn("<<< RULES.md", p)
        self.assertEqual([x.split()[0] for x in agents.user_context()[1]], ["ABOUT_ME.md", "RULES.md"])

    def test_missing_files_are_fine(self):
        p = self.prompt()
        self.assertNotIn("<<< ABOUT_ME.md", p)
        self.assertNotIn("'S CONTEXT", p)
        self.assertEqual(agents.user_context(), ("", []))
        (self.home / "RULES.md").write_text("Use euros.")
        self.assertIn("Use euros.", self.prompt())
        self.assertNotIn("<<< ABOUT_ME.md", self.prompt())


class AccessTest(WorkerCase):
    def test_ceo_is_scoped_by_default_and_full_only_on_request(self):
        odin = store.get_agent(self.c, "odin")
        self.assertEqual(agents.access("odin")["level"], "scoped")
        self.assertFalse(agents.full_access(odin))
        self.assertTrue(any(t.startswith("Write(") for t in agents.tools(odin)))
        os.environ["YMIR_CEO_ACCESS"] = "full"
        self.assertTrue(agents.full_access(odin))
        self.assertEqual(agents.tools(odin), ())
        os.environ["YMIR_CEO_ACCESS"] = "root"  # unknown value: back to the safe default
        self.assertFalse(agents.full_access(odin))

    def test_other_agents_default_to_read_only(self):
        a = self.sol(home=None)
        self.assertEqual(agents.access("sol")["level"], "read")
        self.assertFalse(agents.full_access(a))
        os.environ["YMIR_CEO_ACCESS"] = "full"  # only the CEO follows this setting
        self.assertFalse(agents.full_access(a))

    def test_a_scoped_agent_cannot_write_its_own_access_profile(self):
        # Every path a scoped agent may write (its Write/Edit grants) must miss the file that holds its access.
        home = self.you("Tester builds", route=False)
        store.create_agent(self.c, handle="forge", name="Forge", title="builds", charter="## Goal\nRead.",
                           home_msg_id=home["id"])
        agents.set_access("forge", {"level": "scoped", "tools": []})
        grants = [t[len("Write(/"):-len("/**)")] for t in agents.tools(store.get_agent(self.c, "forge"))
                  if t.startswith("Write(")]
        self.assertEqual(len(grants), 1)
        prof = agents.access_file("forge").resolve()
        self.assertTrue(prof.exists())
        self.assertNotIn(Path(grants[0]).resolve(), prof.parents)

    def test_exceeds_compares_level_then_scoped_tools(self):
        own = {"level": "scoped", "tools": ["Bash(curl -s *)"]}
        self.assertTrue(agents.exceeds({"level": "full"}, own))
        self.assertFalse(agents.exceeds({"level": "read", "tools": ["Bash(*)"]}, own))
        self.assertFalse(agents.exceeds({"level": "scoped", "tools": ["Bash(curl -s *)"]}, own))
        self.assertTrue(agents.exceeds({"level": "scoped", "tools": ["Bash(*)"]}, own))
        self.assertFalse(agents.exceeds({"level": "full", "tools": ["Bash(*)"]}, {"level": "full", "tools": []}))

    def test_an_agent_cannot_grant_more_than_its_own_access(self):
        self.sol(home=None)
        with self.assertRaises(agents.NeedsApproval):
            agents.set_access("sol", {"level": "full"}, by="odin")
        with self.assertRaises(agents.NeedsApproval):
            agents.set_access("sol", {"level": "scoped", "tools": ["Bash(*)"]}, by="odin")
        self.assertEqual(agents.access("sol")["level"], "read")  # nothing was written
        self.assertEqual(agents.set_access("sol", {"level": "scoped"}, by="odin")["level"], "scoped")
        self.assertEqual(agents.set_access("sol", {"level": "full"}, by=store.USER)["level"], "full")
        self.assertEqual(agents.set_access("sol", {"level": "full", "tools": []})["level"], "full")
        os.environ["YMIR_CEO_ACCESS"] = "full"
        store.create_agent(self.c, handle="hugo", name="Hugo", title="launch", charter="## Goal\nLaunch Harbour.",
                          home_msg_id=None)
        self.assertEqual(agents.set_access("hugo", {"level": "full"}, by="odin")["level"], "full")

    def create_turn(self, acc: dict) -> dict:
        m = self.you("Set up an agent for the Harbour launch page")
        self.answer("odin", reply="Hugo takes it.", create_agent={
            "handle": "hugo", "name": "Hugo", "title": "launch", "charter": "## Goal\nLaunch Harbour.", "access": acc})
        self.drain()
        return self.kids(m["id"])[0]

    def test_odin_asking_for_full_access_creates_a_read_agent_and_a_grant_button(self):
        r = self.create_turn({"level": "full", "can": ["publish the launch page"]})
        self.assertEqual(store.get_agent(self.c, "hugo")["status"], "active")
        self.assertEqual(agents.access("hugo")["level"], "read")
        self.assertEqual(agents.access("hugo")["can"], ["publish the launch page"])
        grant = [a for a in r["actions"] if a["payload"].get("op") == "grant_access"]
        self.assertEqual([g["payload"]["access"]["level"] for g in grant], ["sandboxed", "full"])
        grant = grant[1:]
        self.assertEqual((grant[0]["payload"]["agent"], grant[0]["payload"]["access"]["level"]), ("hugo", "full"))
        self.assertIn("asks for full access", r["text"])
        store.click(self.c, r["id"], grant[0]["id"])
        self.drain()  # a button op: no mock answer needed
        self.assertEqual(agents.access("hugo")["level"], "full")
        self.assertIn("Hugo now has full access.", self.kids(r["parent_id"])[-1]["text"])

    def test_odin_asking_for_tools_beyond_its_own_is_also_pending(self):
        r = self.create_turn({"level": "scoped", "tools": ["Bash(*)"]})
        self.assertEqual(agents.access("hugo")["level"], "read")
        self.assertTrue([a for a in r["actions"] if a["payload"].get("op") == "grant_access"])

    def test_odin_asking_within_its_own_access_applies_at_once(self):
        r = self.create_turn({"level": "scoped", "tools": []})
        self.assertEqual(agents.access("hugo")["level"], "scoped")
        self.assertFalse([a for a in r["actions"] if a["payload"].get("op") == "grant_access"])

    def test_an_approve_button_click_applies_the_spec_as_written(self):
        m = self.you("Launch page", route=False)
        self.sol(home=m["id"])
        b = store.post(self.c, text="?", author="sol", author_kind="agent", parent_id=m["id"], route_jobs=False,
                       actions=[{"label": "Add Hugo", "payload": {
                           "op": "approve_agent", "handle": "hugo", "name": "Hugo", "charter": "## Goal\nLaunch Harbour.",
                           "access": {"level": "full"}}}])
        store.click(self.c, b["id"], "a0")
        self.drain()
        self.assertEqual(store.get_agent(self.c, "hugo")["created_by"], store.USER)
        self.assertEqual(agents.access("hugo")["level"], "full")

    def test_cli_access_from_an_agent_shell_is_capped(self):
        self.sol(home=None)
        os.environ["YMIR_AGENT"] = "odin"
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["access", "sol", '{"level": "full"}']), 3)
        self.assertIn("grant_access", err.getvalue())
        self.assertEqual(agents.access("sol")["level"], "read")
        os.environ.pop("YMIR_AGENT")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["access", "sol", '{"level": "full"}']), 0)
        self.assertEqual(json.loads(out.getvalue())["level"], "full")
        self.assertEqual(agents.access("sol")["level"], "full")


class MockScriptTest(WorkerCase):
    def script(self, entries: list) -> None:
        p = self.t / "script.json"
        p.write_text(json.dumps(entries))
        os.environ["YMIR_MOCK_SCRIPT"] = str(p)

    def test_scripted_turns_match_once_and_go_through_parse_and_apply(self):
        create = {"reply": "Sol takes it.", "create_agent": {
            "handle": "sol", "name": "Sol", "title": "builds", "charter": "## Goal\nBuilds.",
            "schedule": "weekdays:06:45"}, "promote": {"name": "purple"}}
        self.script([
            {"match": {"agent": "odin", "kind": "scheduled"}, "reply": json.dumps({"reply": "Not a scheduled run."})},
            {"match": {"agent": "sol"}, "reply": json.dumps({"reply": "Not for sol."})},
            {"match": {"agent": "odin", "contains": "BUILDS", "kind": "reply"}, "reply": json.dumps(create),
             "live": ["Opening applications.csv", "Checking engineer ratings"], "delay_s": 0},
            {"match": {"agent": "odin"}, "reply": json.dumps({"reply": "Applications re-checked."})},
        ])
        m = self.you("Review builds from engineers each weekday")
        self.drain()
        a = store.get_agent(self.c, "sol")
        self.assertEqual((a["status"], a["home_msg_id"], a["schedule"]), ("active", m["id"], "weekdays:06:45"))
        ch = store.channel_of(self.c, m["id"])
        self.assertEqual((ch["name"], ch["agent"], ch["status"]), ("purple", "sol", "active"))
        r = self.kids(m["id"])[0]
        self.assertTrue(r["text"].startswith("Sol takes it."))
        self.assertEqual(r["meta"].get("trace"), ["Opening applications.csv", "Checking engineer ratings"])  # live steps landed
        self.assertIsNone(r["meta"].get("live"))
        # the matched entry is used up: the same words now fall through to the next entry for odin
        n = self.you("Look at the builds once more")
        self.drain()
        self.assertEqual(self.kids(n["id"])[0]["text"], "Applications re-checked.")
        # nothing left that fits a reply by odin: YMIR_MOCK_FILE has no tag, so the turn fails
        last = self.you("Anything on payouts?")
        self.drain()
        self.assertEqual(self.kids(last["id"])[0]["status"], "failed")
        self.assertIn("KeyError", self.jobs(msg_id=last["id"])[0]["error"])

    def test_live_steps_reach_on_live_in_order(self):
        self.script([{"match": {"agent": "odin"}, "reply": "{\"reply\": \"ok\"}", "live": ["One", "Two"],
                      "delay_s": 0}])
        views = []
        out = llm.run("YOUR TASK: answer message #1", tag="ymir.odin", on_live=views.append)
        self.assertEqual(out, "{\"reply\": \"ok\"}")
        self.assertEqual([[(s["label"], s["done"]) for s in v["steps"]] for v in views],
                         [[("One", False)], [("One", True), ("Two", False)], [("One", True), ("Two", True)]])
        self.assertRaises(KeyError, llm.run, "YOUR TASK: answer message #2", tag="ymir.odin")


class BridgeTest(WorkerCase):
    def setUp(self) -> None:
        super().setUp()
        d = self.t / "mods"
        d.mkdir()
        self.modname = f"ymir_test_bridge_{os.getpid()}"
        (d / f"{self.modname}.py").write_text("SEEN = []\n\ndef on_message(c, msg):\n    SEEN.append(msg['id'])\n")
        sys.path.insert(0, str(d))
        self.addCleanup(sys.path.remove, str(d))
        self.addCleanup(sys.modules.pop, self.modname, None)
        os.environ["YMIR_BRIDGES"] = self.modname

    def seen(self) -> list:
        return importlib.import_module(self.modname).SEEN

    def test_on_message_once_per_new_message_and_no_replay_on_first_run(self):
        self.you("booking 1", route=False)
        self.you("booking 2", route=False)
        bridges.tick(self.c)
        self.assertEqual(self.seen(), [])  # first run starts from now
        a = self.you("booking 3", route=False)
        b = self.you("booking 4", route=False)
        bridges.tick(self.c)
        self.assertEqual(self.seen(), [a["id"], b["id"]])
        bridges.tick(self.c)
        self.assertEqual(self.seen(), [a["id"], b["id"]])

    def test_a_reply_still_working_is_delivered_once_it_is_done(self):
        bridges.tick(self.c)
        q = self.you("is the payout batch out?", route=False)
        ph = store.post(self.c, text="", author="odin", author_kind="agent", parent_id=q["id"], status="working",
                        route_jobs=False)
        later = self.you("support backlog note", route=False)
        bridges.tick(self.c)
        self.assertEqual(self.seen(), [q["id"]])  # waits for the reply in progress
        store.edit(self.c, ph["id"], text="Batch sent.", status="done")
        bridges.tick(self.c)
        self.assertEqual(self.seen(), [q["id"], ph["id"], later["id"]])

    def test_a_failing_bridge_does_not_stop_the_tick(self):
        os.environ["YMIR_BRIDGES"] = f"ymir_no_such_bridge,{self.modname}"
        bridges.tick(self.c)
        m = self.you("hello", route=False)
        with self.assertLogs("ymir", level="ERROR"):
            bridges.tick(self.c)
        self.assertEqual(self.seen(), [m["id"]])


class RetireTest(WorkerCase):
    def setUp(self) -> None:
        super().setUp()
        self.home_msg = self.you("Sol applications", route=False)
        self.sol(home=self.home_msg["id"], schedule="daily:05:50")
        store.promote(self.c, self.home_msg["id"], "sol", "sol")
        store.update_agent(self.c, "sol", last_activity=time.time() - (store.RETIRE_DAYS + 2) * 86400)

    def test_warning_then_retire_after_24_hours(self):
        now = time.time()
        self.assertEqual(worker.retire_pass(self.c, now), ["sol"])
        warn = self.kids(self.home_msg["id"])[-1]
        self.assertEqual(warn["author"], "odin")
        self.assertTrue(warn["text"].startswith(f"@Sol has done nothing useful in {store.RETIRE_DAYS} days"))
        self.assertEqual([(a["label"], a["payload"]["op"]) for a in warn["actions"]],
                         [("Keep alive", "keep_alive"), ("Retire now", "retire")])
        self.assertEqual(self.jobs(agent="sol"), [])  # the warning's @Sol does not start a turn
        self.assertEqual(worker.retire_pass(self.c, now + 5400), [])  # warned once
        self.assertEqual(worker.retire_grace(self.c, now + 22 * 3600), [])
        self.assertEqual(store.get_agent(self.c, "sol")["status"], "active")
        self.assertEqual(worker.retire_grace(self.c, now + 24 * 3600 + 30), ["sol"])
        self.assertEqual(store.get_agent(self.c, "sol")["status"], "retired")
        self.assertEqual(store.channel_of(self.c, self.home_msg["id"])["status"], "dormant")
        self.assertIn("is retired", self.kids(self.home_msg["id"])[-1]["text"])

    def test_keep_alive_click_cancels_the_retire(self):
        now = time.time()
        worker.retire_pass(self.c, now)
        warn = self.kids(self.home_msg["id"])[-1]
        store.click(self.c, warn["id"], "a0")
        self.drain()  # keep_alive is a button op: no LLM
        self.assertEqual(self.kids(self.home_msg["id"])[-1]["text"], "Sol keeps running.")
        self.assertEqual(worker.retire_grace(self.c, now + 26 * 3600), [])
        self.assertEqual(store.get_agent(self.c, "sol")["status"], "active")
        self.assertEqual(worker.load_state("retire.json")["warned"], {})

    def test_pass_runs_once_a_day_from_nine(self):
        day = datetime.now().replace(hour=8, minute=59, second=0, microsecond=0)
        self.assertFalse(worker.retire_due(day.timestamp()))
        nine = day + timedelta(minutes=1)
        self.assertTrue(worker.retire_due(nine.timestamp()))
        worker.retire_pass(self.c, nine.timestamp())
        self.assertFalse(worker.retire_due((nine + timedelta(hours=5)).timestamp()))
        self.assertTrue(worker.retire_due((nine + timedelta(days=1)).timestamp()))


class GuardTest(WorkerCase):
    def test_budget_cap_pauses_llm_jobs_until_midnight(self):
        bf = self.home / "budget.json"
        bf.write_text(json.dumps({"date": date.today().isoformat(), "turns": worker.DAILY_TURNS - 1}))
        a = self.you("Cracked screen in Harbour")
        b = self.you("Dead pixel in Austin")
        self.answer("odin", reply="Batch sent.")
        self.drain()
        self.assertEqual([k["text"] for k in self.kids(a["id"])], ["Batch sent."])
        self.assertEqual(self.kids(b["id"]), [])
        self.assertEqual(self.jobs(msg_id=b["id"])[0]["status"], "queued")
        self.assertIsNone(worker.claim_next(self.c, self.budget))
        lines = [x for x in self.kids(None) if x["author"] == "odin"]
        self.assertEqual(len(lines), 1)
        self.assertIn("budget", lines[0]["text"])
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        bf.write_text(json.dumps({"date": yesterday, "turns": worker.DAILY_TURNS, "announced": True}))
        self.drain()
        self.assertEqual([k["text"] for k in self.kids(b["id"])], ["Batch sent."])

    def test_kill_switch_holds_agent_jobs_and_schedules(self):
        self.flag(True)
        self.assertEqual(store.flag_path(worker.KILL), self.home / "flags" / "stop")
        m = self.you("Hi")
        self.sol(home=m["id"], schedule="every:45")
        store.update_agent(self.c, "sol", next_run=time.time() - 1)
        self.assertEqual(worker.schedule(self.c, self.budget), [])
        self.assertEqual(self.drain(), 0)  # no mock answer: an LLM call would fail the job
        self.assertEqual(self.kids(m["id"]), [])
        self.assertEqual([j["status"] for j in self.jobs()], ["queued"])
        self.flag(False)
        self.answer("odin", reply="Queue resumed.")
        self.drain()
        self.assertEqual([k["text"] for k in self.kids(m["id"])], ["Queue resumed."])

    def test_kill_switch_defers_an_already_claimed_button_op(self):
        m = self.you("Tester builds", route=False)
        self.sol(home=m["id"])
        b = store.post(self.c, text="?", author="odin", author_kind="agent", parent_id=m["id"],
                       actions=[{"label": "Retire", "payload": {"op": "retire", "agent": "sol"}}],
                       route_jobs=False)
        store.click(self.c, b["id"], "a0")
        job = store.claim(self.c)
        self.flag(True)
        worker.run_job(job, self.budget)
        self.assertEqual(self.jobs()[0]["status"], "queued")
        self.assertEqual(store.get_agent(self.c, "sol")["status"], "active")

    def test_prose_is_repaired_once(self):
        m = self.you("Hi")
        self.answer("odin", raw="The payout batch looks fine to me.")
        self.answer("odin", tag="ymir.odin.repair", reply="Payout batch confirmed.")
        self.drain()
        r = self.kids(m["id"])[0]
        self.assertEqual((r["text"], r["status"]), ("Payout batch confirmed.", "done"))

    def test_unparsable_answer_marks_the_placeholder_failed(self):
        m = self.you("Hi")
        self.answer("odin", raw="Reviews look mixed.")
        self.answer("odin", raw="Mostly four stars.", tag="ymir.odin.repair")
        self.drain()
        r = self.kids(m["id"])[0]
        self.assertEqual(r["status"], "failed")
        self.assertTrue(r["text"].startswith("The turn failed: ValueError"))
        job = self.jobs()[0]
        self.assertEqual(job["status"], "failed")
        self.assertIn("ValueError", job["error"])


class CliTest(WorkerCase):
    def run_cli(self, *argv: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(list(argv)), 0)
        return out.getvalue()

    def test_post_as_you_routes_to_odin_and_read_shows_the_thread(self):
        mid = int(self.run_cli("post", "--as", store.USER, "Odin:", "spring", "promo").strip().lstrip("#"))
        self.assertEqual([(j["agent"], j["msg_id"]) for j in self.jobs()], [("odin", mid)])
        self.answer("odin", reply="Promo runs to May.")
        self.drain()
        msgs = json.loads(self.run_cli("read", str(mid), "--json"))
        self.assertEqual([(m["author"], m["text"]) for m in msgs],
                         [(store.USER, "Odin: spring promo"), ("odin", "Promo runs to May.")])
        self.assertIn("Promo runs to May.", self.run_cli("read", str(mid)))

    def test_post_as_unknown_agent_is_refused(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["post", "--as", "nobody", "hi"]), 2)
        self.assertEqual(store.children(self.c, None), [])


class RestartTest(WorkerCase):
    """Hard worker restarts used to kill and re-run turns. Drain, restart.request and the requeue cap."""

    def test_requeue_counts_and_caps(self) -> None:
        j = store.enqueue(self.c, "odin", None, "scheduled")
        for i in range(worker.MAX_REQUEUES):
            self.c.execute("UPDATE jobs SET status='running' WHERE id=?", (j,))
            n, dead = worker.requeue_left_running(self.c)
            self.assertEqual((n, dead), (1, []))
        self.c.execute("UPDATE jobs SET status='running' WHERE id=?", (j,))
        n, dead = worker.requeue_left_running(self.c)
        self.assertEqual((n, dead), (0, [j]))
        r = self.c.execute("SELECT status, error FROM jobs WHERE id=?", (j,)).fetchone()
        self.assertEqual(r[0], "failed")
        self.assertIn("restarts", r[1])

    def test_restart_request_hands_off_without_waiting_for_running_turns(self) -> None:
        import threading
        w = worker.Worker()
        spawned = []
        w.spawn = lambda: spawned.append(1) or 5150
        gate = threading.Event()
        jid = store.enqueue(self.c, "odin", None, "scheduled")
        self.c.execute("UPDATE jobs SET status='running' WHERE id=?", (jid,))
        f = w.pool.submit(gate.wait, 5)
        w.running[f] = "odin"
        w.job_ids[f] = jid
        self.assertEqual(cli.main(["restart-worker"]), 0)
        w.claim()
        self.assertEqual(spawned, [1])                 # the new worker starts now, not when the old one is idle
        self.assertTrue(w.stop.is_set())               # the old one claims nothing more
        self.assertFalse(worker.restart_flag().exists())
        self.assertFalse(f.done())                     # the running turn keeps going in the old worker
        pid = self.c.execute("SELECT json_extract(payload,'$.pid') FROM jobs WHERE id=?", (jid,)).fetchone()[0]
        self.assertEqual(pid, os.getpid())
        gate.set()
        f.result(2)
        w.pool.shutdown()
        w.c.close()

    def test_new_worker_leaves_jobs_of_a_live_draining_worker_alone(self) -> None:
        alive = store.enqueue(self.c, "odin", None, "scheduled")
        gone = store.enqueue(self.c, "sol", None, "scheduled")
        self.c.execute("UPDATE jobs SET status='running', payload=json_set(payload,'$.pid',?) WHERE id=?",
                       (os.getppid(), alive))
        self.c.execute("UPDATE jobs SET status='running', payload=json_set(payload,'$.pid',987654) WHERE id=?",
                       (gone,))
        n, _ = worker.requeue_left_running(self.c)
        self.assertEqual(n, 1)
        st = dict(self.c.execute("SELECT id, status FROM jobs WHERE id IN (?,?)", (alive, gone)).fetchall())
        self.assertEqual(st, {alive: "running", gone: "queued"})

    def test_drain_waits_for_running_turns(self) -> None:
        w = worker.Worker()
        f = w.pool.submit(time.sleep, 0.25)
        w.running[f] = "odin"
        self.assertEqual(w.drain(5), 0)
        self.assertTrue(f.done())
        w2 = worker.Worker()
        f2 = w2.pool.submit(time.sleep, 1.2)
        w2.running[f2] = "odin"
        self.assertEqual(w2.drain(0.1), 1)
        f2.result(3)
        w.c.close()
        w2.c.close()


if __name__ == "__main__":
    unittest.main()
