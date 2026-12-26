"""Tests for ymir.plugins: the hooks the core calls (turn_start, turn_end, remembered, memory_text, prompt_parts,
tick), plugin routes and UI files, and the app-window check that human-only routes use.

Run: python -m unittest ymir.tests.test_plugins
A temp YMIR_HOME and the mock driver. The probe plugin is a module made in the test, never a file in the package.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import aiohttp
from aiohttp.test_utils import TestClient, TestServer

from ymir import agents, llm, plugins, server, store, worker

PROBE = "ymirtest.probe"             # a dot: a name with no dot would mean ymir.plugins.<name>


class Connections:
    """Every sqlite connection made while a test runs, kept, so that open() can say which are still open when the
    temp home is removed. Windows cannot delete a database file that a connection holds (WinError 32); elsewhere the
    file just goes, and a connection that nobody closed shows nowhere. Keeping the connection here means that one
    which is only dropped (and closed some time later by the garbage collector) counts as open: it must be closed."""

    def __init__(self) -> None:
        self.made: list = []
        real = sqlite3.connect

        def connect(database, *args, **kw):
            c = real(database, *args, **kw)
            self.made.append((str(database), c))
            return c
        self.patch = mock.patch.object(sqlite3, "connect", connect)
        self.patch.start()

    def open(self) -> list:
        """The database of every connection that is not closed. Stops the tracking."""
        self.patch.stop()
        out = []
        for database, c in self.made:
            try:
                c.execute("SELECT 1")
            except sqlite3.ProgrammingError:      # "Cannot operate on a closed database."
                continue
            out.append(database)
            c.close()
        return out


def make_probe(**attrs) -> types.ModuleType:
    """A plugin module that notes every hook call in probe.seen."""
    m = types.ModuleType(PROBE)
    m.seen = []
    for hook in ("turn_start", "turn_end", "remembered", "tick"):
        def fn(*args, _hook=hook):
            m.seen.append((_hook, args[-1] if _hook != "tick" else None))
        setattr(m, hook, fn)
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules.setdefault("ymirtest", types.ModuleType("ymirtest"))
    sys.modules[PROBE] = m
    return m


class PluginCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conns = Connections()
        self.t = Path(self.tmp.name)
        self.home = self.t / "home"
        self.env = mock.patch.dict(os.environ, {"YMIR_HOME": str(self.home), "YMIR_DRIVER": "mock",
                                                "YMIR_PLUGINS": PROBE, "YMIR_MOCK_SPEED": "0"})
        self.env.start()
        for k in ("YMIR_MOCK_SCRIPT", "YMIR_MOCK_FILE", "YMIR_USER", "YMIR_CEO_NAME", "YMIR_BRIDGES"):
            os.environ.pop(k, None)
        plugins.reset()
        self.probe = make_probe()
        llm.reset_script()
        plugins.forget()
        self.c = store.connect()
        self.budget = worker.Budget()

    def tearDown(self) -> None:
        plugins.forget()
        llm.set_responder(None)
        self.c.close()
        sys.modules.pop(PROBE, None)
        plugins.reset()
        self.env.stop()
        still = self.conns.open()
        self.tmp.cleanup()
        self.assertEqual(still, [], "a connection to the office database was left open")

    def you(self, text: str) -> dict:
        return store.post(self.c, text=text, author=store.USER, author_kind="human")

    def drain(self) -> None:
        while True:
            job = worker.claim_next(self.c, self.budget)
            if not job:
                return
            worker.run_job(job, self.budget)

    def calls(self, hook: str) -> list:
        return [arg for name, arg in self.probe.seen if name == hook]


class ConfigTest(PluginCase):
    def test_names_from_the_environment(self):
        with mock.patch.object(plugins, "DEFAULT", ("ledger",)):
            for raw, want in ((None, ["ymir.plugins.ledger"]), ("none", []), ("", []),
                              ("a.b, proof", ["a.b", "ymir.plugins.proof"]),
                              ("+a.b", ["ymir.plugins.ledger", "a.b"]), ("ledger,ledger", ["ymir.plugins.ledger"])):
                if raw is None:
                    os.environ.pop("YMIR_PLUGINS", None)
                else:
                    os.environ["YMIR_PLUGINS"] = raw
                self.assertEqual(plugins.configured(), want, raw)

    def test_a_plugin_that_does_not_import_is_left_out(self):
        os.environ["YMIR_PLUGINS"] = f"no.such.module,{PROBE}"
        plugins.reset()
        with self.assertLogs("ymir", "ERROR"):
            self.assertEqual([m.__name__ for m in plugins.load()], [PROBE])

    def test_first_and_cards_hook_give_the_first_answer(self):
        from ymir import cards
        self.assertIsNone(plugins.first("place", 1))
        self.probe.place = lambda n: None if n < 2 else {"parent_id": n}
        self.assertIsNone(cards.hook("place", 1))
        self.assertEqual((plugins.first("place", 2), cards.hook("place", 3)), ({"parent_id": 2}, {"parent_id": 3}))

    def test_pipe_keeps_the_value_when_a_plugin_fails_or_returns_none(self):
        self.probe.shout = lambda v, **kw: v.upper()
        self.assertEqual(plugins.pipe("shout", "a"), "A")
        self.probe.shout = lambda v, **kw: None
        self.assertEqual(plugins.pipe("shout", "a"), "a")
        self.probe.shout = lambda v, **kw: 1 / 0
        with self.assertLogs("ymir", "ERROR"):
            self.assertEqual(plugins.pipe("shout", "a"), "a")


class TurnHookTest(PluginCase):
    def test_turn_start_and_turn_end_carry_the_turn(self):
        m = self.you("Odin, count the rows.")
        calls = [{"name": "Read", "input": {"file_path": "/data/a.csv"}, "result": "id\n1\n2"},
                 {"name": "Bash", "input": {"command": "wc -l a.csv"}, "result": "boom", "is_error": True}]
        llm.set_responder(lambda prompt, tag: {"reply": json.dumps({"reply": "Two rows."}), "calls": calls})
        self.drain()
        (start,), (end,) = self.calls("turn_start"), self.calls("turn_end")
        self.assertIs(start, end)                                     # one dict for both hooks
        reply = store.children(self.c, m["id"])[0]
        self.assertEqual((end["agent"], end["kind"], end["trigger_msg"], end["reply_msg"], end["msg_id"], end["ok"]),
                         ("odin", "reply", m["id"], reply["id"], reply["id"], True))
        self.assertLessEqual(end["started"], end["ended"])
        with gzip.open(end["trace"], "rt", encoding="utf-8") as f:
            lines = [json.loads(x) for x in f]
        self.assertEqual((lines[0]["type"], lines[0]["meta"]["agent"], lines[-1]["type"]),
                         ("ymir_trace", "odin", "ymir_trace_end"))
        used = [b for x in lines if x["type"] == "assistant" for b in x["message"]["content"]]
        self.assertEqual([(b["name"], b["input"]) for b in used], [(x["name"], x["input"]) for x in calls])
        results = [b for x in lines if x["type"] == "user" for b in x["message"]["content"]]
        self.assertEqual([b["is_error"] for b in results], [False, True])

    def test_a_failed_turn_still_ends(self):
        self.you("Odin, try.")

        def boom(prompt, tag):
            raise RuntimeError("model down")
        llm.set_responder(boom)
        with self.assertLogs("ymir", "ERROR"):
            self.drain()
        (end,) = self.calls("turn_end")
        self.assertEqual((end["ok"], end["msg_id"], end["trace"]), (False, None, None))
        self.assertIn("model down", end["error"])

    def test_a_failing_plugin_does_not_fail_the_turn(self):
        self.probe.turn_start = lambda c, turn: 1 / 0
        m = self.you("Odin, hello.")
        llm.set_responder(lambda prompt, tag: json.dumps({"reply": "Hello."}))
        with self.assertLogs("ymir", "ERROR") as logs:
            self.drain()
        self.assertIn("turn_start failed", "\n".join(logs.output))
        self.assertEqual(store.children(self.c, m["id"])[0]["text"], "Hello.")

    def test_remembered_carries_the_line_the_trigger_and_what_was_dropped(self):
        agents.remember("odin", "old " * (agents.MEMORY_WORDS - 20), now=0)
        m = self.you("Odin, always send three bullets.")
        llm.set_responder(lambda prompt, tag: json.dumps(
            {"reply": "Noted.", "remember": "Three bullets per update. " + "pad " * 40}))
        self.drain()
        (ctx,) = self.calls("remembered")
        self.assertEqual((ctx["agent"], ctx["trigger"]["id"]), ("odin", m["id"]))
        self.assertTrue(ctx["lesson"].startswith("Three bullets per update."))
        self.assertEqual(ctx["line"], agents.memory_file("odin").read_text().splitlines()[-1])
        self.assertEqual(len(ctx["dropped"]), 1)
        self.assertIn("old old", ctx["dropped"][0])

    def test_memory_text_and_prompt_parts_shape_the_prompt(self):
        agents.remember("odin", "keep this line")
        agents.remember("odin", "hide this line")
        self.probe.memory_text = lambda text, c, agent: "\n".join(x for x in text.splitlines() if "hide" not in x)
        self.probe.prompt_parts = lambda c, agent, job, trigger: [f"PROBE BLOCK for {agent['handle']}"]
        self.you("Odin, hello.")
        prompts = []

        def answer(prompt, tag):
            prompts.append(prompt)
            return json.dumps({"reply": "Hello."})
        llm.set_responder(answer)
        self.drain()
        self.assertIn("keep this line", prompts[0])
        self.assertNotIn("hide this line", prompts[0])
        self.assertIn("PROBE BLOCK for odin", prompts[0])

    def test_tick_reaches_the_plugins(self):
        worker.tick(self.c)
        self.assertEqual(self.calls("tick"), [None])


class FailureTest(PluginCase):
    def test_a_plugin_that_fails_at_turn_end_is_kept_where_the_page_can_show_it(self):
        """No row from a plugin must never mean the plugin was broken: the failure is data, not only a log line."""
        self.probe.turn_end = lambda c, turn: {}["no look happened"]
        self.you("Odin, hello.")
        llm.set_responder(lambda prompt, tag: json.dumps({"reply": "Hello."}))
        with self.assertLogs("ymir", "ERROR"):
            self.drain()
            self.you("Odin, hello again.")
            self.drain()
        (f,) = plugins.failures(self.c)
        self.assertEqual((f["plugin"], f["hook"], f["n"]), ("probe", "turn_end", 2))     # counted, not repeated
        self.assertIn("KeyError", f["error"])
        self.assertLessEqual(f["first"], f["last"])
        self.assertEqual(plugins.status(self.c)["failures"], [f])

    def test_a_failing_filter_and_a_hook_with_no_connection_are_kept_too(self):
        self.probe.memory_text = lambda text, c, agent: 1 / 0
        self.probe.place = lambda n: 1 / 0
        with self.assertLogs("ymir", "ERROR"):
            plugins.pipe("memory_text", "x", c=self.c, agent={})
            plugins.first("place", 1)
        self.assertEqual(sorted((f["hook"], f["error"]) for f in plugins.failures(self.c)),
                         [("memory_text", "ZeroDivisionError: division by zero"),
                          ("place", "ZeroDivisionError: division by zero")])


class SwitchTest(PluginCase):
    """Which plugins run: off until switched on; the list is in the database; a change nobody announced is seen."""

    def setUp(self) -> None:
        super().setUp()
        os.environ.pop("YMIR_PLUGINS", None)
        plugins.reset()

    def test_nothing_runs_in_an_office_that_never_chose(self):
        self.assertEqual((plugins.DEFAULT, plugins.configured(), plugins.load()), ((), [], []))

    def test_only_a_module_of_the_package_can_be_switched_on(self):
        for bad in ("", "os", "ymir.plugins.checklist", "../x", "no_such_plugin", "Checklist"):
            with self.assertRaisesRegex(ValueError, "unknown_plugin", msg=bad):
                plugins.switch(self.c, bad, True)
        self.assertEqual(plugins.events(self.c), [])

    def test_the_switch_is_kept_in_the_database_and_is_an_event(self):
        st = plugins.switch(self.c, "checklist", True)
        self.assertEqual((st["listed"], st["running"], st["env"]), (["checklist"], ["checklist"], False))
        self.assertNotIn("checklist", st["shipped"])          # it runs as a plugin here, but it has no hook: not on the list
        plugins.reset()                                  # another process reads the same list
        self.assertEqual(plugins.configured(), ["ymir.plugins.checklist"])
        plugins.switch(self.c, "checklist", True)        # no change, no event
        plugins.switch(self.c, "checklist", False)
        self.assertEqual([(e["plugin"], e["op"], e["how"]) for e in plugins.events(self.c)],
                         [("checklist", "off", "app"), ("checklist", "on", "app")])
        self.assertEqual(plugins.watch(self.c), [])      # the window did it: nothing to say in #general
        self.assertEqual(store.children(self.c, None), [])

    def test_0_A19_a_plugin_switched_off_in_the_database_is_said_in_general(self):
        plugins.switch(self.c, "checklist", True)
        self.assertEqual(plugins.watch(self.c), [])
        self.c.execute("UPDATE meta SET v='[]' WHERE k=?", (plugins.META_KEY,))     # an agent with sqlite3
        plugins.reset()
        self.assertEqual(plugins.watch(self.c), [{"plugin": "checklist", "op": "off", "how": "unknown"}])
        (m,) = store.children(self.c, None)
        self.assertEqual((m["author_kind"], m["meta"]["plugin_off"], m["meta"]["how"]), ("system", "checklist", "unknown"))
        self.assertEqual(m["text"], "[plugins.off] checklist unknown")       # the sentence is a slot, empty until written
        with mock.patch.object(Path, "read_text", return_value='{"plugins.off": "{name} stopped ({how})."}'):
            self.assertEqual(plugins.text("plugins.off", name="ledger", how="env"), "ledger stopped (env).")
        self.assertEqual(plugins.watch(self.c), [])      # said once
        self.assertEqual(plugins.events(self.c)[0]["how"], "unknown")

    def test_0_A19e_both_meta_keys_set_by_sqlite_is_said(self):
        """One UPDATE of the list AND of the row that says what ran last: a running worker still knows what ran,
        from its own memory."""
        plugins.switch(self.c, "checklist", True)
        self.assertEqual(plugins.watch(self.c), [])
        self.c.execute("UPDATE meta SET v='[]' WHERE k IN (?,?)", (plugins.META_KEY, plugins.SEEN_KEY))
        plugins.reset()
        self.assertEqual(plugins.configured(), [])
        self.assertEqual(plugins.watch(self.c), [{"plugin": "checklist", "op": "off", "how": "unknown"}])
        (m,) = store.children(self.c, None)
        self.assertEqual((m["meta"]["plugin_off"], m["meta"]["how"]), ("checklist", "unknown"))
        self.assertEqual([(e["op"], e["how"]) for e in plugins.events(self.c)], [("off", "unknown"), ("on", "app")])

    def test_0_A19f_a_forged_app_event_does_not_hide_an_off(self):
        """The agent takes the plugin off the list with sqlite3 and writes the row that says 'the window did it'.
        With the worker in the server's process (ymir serve, the desktop app), only this process's own memory
        says what the window did."""
        plugins.same_process()                                           # what worker.start_thread() does
        plugins.switch(self.c, "checklist", True)
        self.assertEqual(plugins.watch(self.c), [])
        forge = ("UPDATE meta SET v='[]' WHERE k IN ('plugins','plugins_running'); "
                 "INSERT INTO plugin_events(ts,plugin,op,how) VALUES(strftime('%s','now')+1,'checklist','off','app');")
        self.c.executescript(forge)
        plugins.reset()
        self.assertEqual(plugins.watch(self.c), [{"plugin": "checklist", "op": "off", "how": "unknown"}])
        (m,) = store.children(self.c, None)
        self.assertEqual((m["meta"]["plugin_off"], m["meta"]["how"]), ("checklist", "unknown"))
        # the stated limit: with the worker as its own process, the event in the database is all it has
        plugins.forget()
        plugins.switch(self.c, "checklist", True)
        plugins.watch(self.c)
        plugins._mine.clear()
        self.c.executescript(forge)
        plugins.reset()
        self.assertEqual(plugins.watch(self.c), [])

    def test_0_A24_a_plugin_on_the_list_whose_file_does_not_import_is_said(self):
        """What RUNS is compared, not what is listed. One bad line in the plugin's file (the installed code is the
        same user's) and it no longer runs: an off event, a line in #general, the error kept, and the status says
        on the list and not running."""
        import sys
        f = Path(plugins.__file__).parent / "zz_gone.py"
        f.write_text("def tick(c):\n    pass\n")
        try:
            plugins.switch(self.c, "zz_gone", True)
            self.assertEqual((plugins.watch(self.c), plugins.status(self.c)["running"]), ([], ["zz_gone"]))
            f.write_text("def tick(c):\n    pass\nthis line is not python\n")     # the agent's shell
            with self.assertLogs(plugins.log, level="ERROR") as logged:      # the import error is in the log too
                plugins.forget()                                             # the worker starts again
                plugins.reset()
                sys.modules.pop("ymir.plugins.zz_gone", None)
                got = plugins.watch(self.c)
                self.assertEqual([(e["plugin"], e["op"], e["how"]) for e in got], [("zz_gone", "off", "unknown")])
                self.assertIn("SyntaxError", got[0]["error"])
                (m,) = store.children(self.c, None)
                self.assertEqual((m["author_kind"], m["meta"]["plugin_off"]), ("system", "zz_gone"))
                st = plugins.status(self.c)
                self.assertEqual((st["running"], st["listed"], list(st["broken"])), ([], ["zz_gone"], ["zz_gone"]))
                self.assertEqual([(x["plugin"], x["hook"]) for x in st["failures"]], [("zz_gone", "import")])
                self.assertEqual(st["events"][0]["how"], "unknown")
                self.assertEqual(plugins.watch(self.c), [])                  # said once per process
                # the same when the row that says what ran was set to [] too: the list still names it
                plugins.forget()
                plugins.reset()
                self.c.execute("UPDATE meta SET v='[]' WHERE k=?", (plugins.SEEN_KEY,))
                self.assertEqual([e["plugin"] for e in plugins.watch(self.c)], ["zz_gone"])
            self.assertTrue(any("does not import" in x for x in logged.output))
        finally:
            f.unlink()
            sys.modules.pop("ymir.plugins.zz_gone", None)
            plugins.forget()

    def test_a_plugin_file_named_like_a_function_of_the_layer_is_never_imported(self):
        """Python sets an imported submodule as an attribute of its package: a file ymir/plugins/ask.py would replace
        plugins.ask for every caller. Such a name is refused: not on the list of what ships, not switched on, and
        when it is put on the list by hand it is 'broken' with the reason and the function still answers."""
        import sys
        here = Path(plugins.__file__).parent
        files = {n: here / f"{n}.py" for n in ("ask", "broken", "watch")}
        mark = Path(self.tmp.name) / "imported.txt"
        for f in files.values():
            f.write_text(f"open({str(mark)!r}, 'w').write('ran')\n\ndef tick(c):\n    pass\n")
        try:
            self.assertEqual([n for n in files if n in plugins.shipped()], [])
            for n in files:
                self.assertTrue(plugins.taken(n))
                with self.assertRaisesRegex(ValueError, "unknown_plugin"):
                    plugins.switch(self.c, n, True)
            self.c.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                           (plugins.META_KEY, json.dumps(["ask", "broken", "checklist"])))      # an agent with sqlite3
            plugins.reset()
            self.assertEqual([plugins.short(m) for m in plugins.load()], ["checklist"])
            self.assertFalse(mark.exists())                                # the files were never run
            self.assertTrue(callable(plugins.ask) and callable(plugins.broken) and callable(plugins.watch))
            self.assertEqual(sorted(plugins.broken()), ["ask", "broken"])
            self.assertIn("name_taken", plugins.broken()["ask"])
            self.assertFalse(plugins.taken("checklist") or plugins.taken("ymirtest.ask"))
        finally:
            for n, f in files.items():
                f.unlink()
                sys.modules.pop(f"ymir.plugins.{n}", None)
            plugins.forget()

    def test_a_look_reads_the_list_as_it_is_now(self):
        """The list of what is switched on is kept for up to 2 s between reads. A look that used the kept list would
        see a switch one look late, and then say the window's own switch as 'unknown'."""
        self.assertEqual(plugins.watch(self.c), [])
        plugins.switch(self.c, "checklist", True)                        # the window, in the server's process
        plugins._mine.clear()                                            # the worker is another process:
        plugins._listed.update(at=time.time(), home=str(store.home()), names=[])     # it still holds the old list
        self.assertEqual(plugins.watch(self.c), [])                      # this look already sees it, as the window's
        self.assertEqual(plugins._ran[str(store.home())]["names"], ["checklist"])
        plugins._listed["at"] = 0.0
        self.assertEqual(plugins.watch(self.c), [])
        self.assertEqual(store.children(self.c, None), [])               # no line in #general

    def test_a_switch_by_the_window_in_another_process_is_not_said(self):
        plugins.switch(self.c, "checklist", True)
        self.assertEqual(plugins.watch(self.c), [])                     # the worker's look
        plugins._mine.clear()
        plugins.switch(self.c, "checklist", False)                       # the server, as another process
        plugins._mine.clear()
        plugins._listed["at"] = 0.0
        self.assertEqual(plugins.watch(self.c), [])
        self.assertEqual(store.children(self.c, None), [])

    def test_the_first_look_of_a_new_worker_starts_from_the_database_row(self):
        plugins.switch(self.c, "checklist", True)
        plugins.watch(self.c)
        plugins.forget()                                                 # the worker stops
        self.c.execute("UPDATE meta SET v='[]' WHERE k=?", (plugins.META_KEY,))
        plugins.reset()
        self.assertEqual(plugins.watch(self.c), [{"plugin": "checklist", "op": "off", "how": "unknown"}])

    def test_0_A19_a_plugin_switched_off_by_the_environment_is_said_in_general(self):
        plugins.switch(self.c, "checklist", True)
        plugins.watch(self.c)
        os.environ["YMIR_PLUGINS"] = "none"              # a start file that an agent edited
        plugins.reset()
        self.assertEqual(plugins.status(self.c)["env"], True)
        worker.tick(self.c)                              # the worker looks at start and every 20 s
        (m,) = store.children(self.c, None)
        self.assertEqual((m["meta"]["plugin_off"], m["meta"]["how"]), ("checklist", "env"))
        os.environ["YMIR_PLUGINS"] = "+" + PROBE         # "+" adds to the list in the database
        plugins.reset()
        self.assertEqual(plugins.configured(), ["ymir.plugins.checklist", PROBE])

    def test_ask_is_one_model_call_with_no_tools(self):
        seen = []

        def answer(prompt, tag):
            seen.append((prompt, tag))
            return "A plain rewrite."
        llm.set_responder(answer)
        with mock.patch.object(llm.MockDriver, "run", autospec=True, side_effect=llm.MockDriver.run) as run:
            self.assertEqual(plugins.ask("Rewrite this.", tag="ymir.plugin.plain"), "A plain rewrite.")
        self.assertEqual(seen, [("Rewrite this.", "ymir.plugin.plain")])
        self.assertEqual((run.call_args.kwargs["bare"], run.call_args.kwargs["tools"]), (True, ()))


class RouteCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conns = Connections()
        self.t = Path(self.tmp.name)
        ui = self.t / "probe-ui"
        ui.mkdir()
        (ui / "probe.js").write_text("window.probe = 1")
        (ui / "probe.css").write_text(".probe{}")
        (ui / ".hidden.js").write_text("x")
        (self.t / "secret.js").write_text("SECRET")
        st = self.t / "static"
        st.mkdir()
        (st / "index.html").write_text('<body><script src="static/app.js"></script>\n</body>')
        self.env = mock.patch.dict(os.environ, {
            "YMIR_HOME": str(self.t / "home"), "YMIR_STATIC": str(st), "YMIR_DRIVER": "mock", "YMIR_NO_WARM": "1",
            "YMIR_PLUGINS": PROBE})
        self.env.start()
        for k in ("YMIR_TOKEN", "YMIR_USER", "YMIR_CEO_NAME"):
            os.environ.pop(k, None)
        plugins.reset()
        server.window_reset()
        make_probe(STATIC=ui, UI=["probe.css", "probe.js", "missing.js"], ROUTES=[
            ("GET", "/api/x/probe/echo/{id}", lambda c, a: {"args": a, "db": c.execute("SELECT 1").fetchone()[0]}),
            ("POST", "/api/x/probe/echo", lambda c, a: {"args": a}),
            ("POST", "/api/x/probe/rule", lambda c, a: {"made": a.get("text"), "window": a["_window"]}, "human"),
            ("GET", "/api/state", lambda c, a: {"shadow": True}),             # outside /api/x/: left out
            ("DELETE", "/api/x/probe/echo", lambda c, a: {}),                 # a method plugins do not get
            ("POST", "/api/x/probe/odd", lambda c, a: {}, "admin")])          # an unknown mark
        self.c = store.connect()
        with self.assertLogs("ymir", "ERROR") as logs:
            plugins.routes()
        self.left_out = "\n".join(logs.output)
        self.client = TestClient(TestServer(server.make_app()))
        await self.client.start_server()

    async def asyncTearDown(self) -> None:
        await self.client.close()
        self.c.close()
        sys.modules.pop(PROBE, None)
        plugins.reset()
        server.window_reset()
        self.env.stop()
        still = self.conns.open()
        self.tmp.cleanup()
        self.assertEqual(still, [], "a connection to the office database was left open")

    async def call(self, method: str, path: str, status: int = 200, **kw):
        r = await self.client.request(method, path, **kw)
        body = await r.read()
        self.assertEqual(r.status, status, body[:300])
        try:
            return json.loads(body)
        except ValueError:
            return body.decode()

    async def open_window(self) -> None:
        """What the app window does at start: one visit with a code from this process."""
        r = await self.client.get(f"/window?code={server.window_code()}", allow_redirects=False)
        self.assertEqual(r.status, 200)
        self.client.session.headers[server.WINDOW_HEADER] = window_key_in(await r.text())

    def shell(self) -> "Shell":
        """A second client of the same server with no cookies: an agent's curl."""
        return Shell(self.client)


def window_key_in(page: str) -> str:
    """The key that the page of GET /window puts into the window's session storage (what the page's script sends)."""
    m = re.search(r'sessionStorage\.setItem\("%s", "([^"]+)"\)' % server.WINDOW_STORE, page)
    return m.group(1) if m else ""


class Shell:
    def __init__(self, client: TestClient) -> None:
        self.client = client

    async def __aenter__(self) -> "Shell":
        self.session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
        return self

    async def __aexit__(self, *exc) -> None:
        await self.session.close()

    def get(self, path: str, **kw):
        return self.session.get(self.client.make_url(path), **kw)

    def post(self, path: str, **kw):
        return self.session.post(self.client.make_url(path), **kw)


class RouteTest(RouteCase):
    async def test_routes_get_path_query_and_body(self):
        r = await self.call("GET", "/api/x/probe/echo/7?q=rows")
        self.assertEqual(r, {"args": {"id": "7", "q": "rows", "_window": False}, "db": 1})
        r = await self.call("POST", "/api/x/probe/echo?q=old", json={"q": "new", "n": 3})
        self.assertEqual(r["args"], {"q": "new", "n": 3, "_window": False})

    async def test_bad_routes_are_left_out(self):
        for line in ("GET /api/state", "DELETE /api/x/probe/echo", "POST /api/x/probe/odd"):
            self.assertIn(f"route {line} left out", self.left_out)
        self.assertNotIn("shadow", await self.call("GET", "/api/state"))
        await self.call("POST", "/api/x/probe/odd", 404)

    async def test_a_plugin_route_needs_the_same_login_as_the_core(self):
        await self.call("GET", "/api/x/probe/echo/1", 401, headers={"X-Forwarded-For": "203.0.113.9"})

    async def test_ui_files_load_after_the_app_and_only_from_the_plugin_folder(self):
        page = await self.call("GET", "/")
        self.assertLess(page.index("static/app.js"), page.index('href="static/plugins/probe/probe.css"'))
        self.assertLess(page.index("probe.css"), page.index('<script src="static/plugins/probe/probe.js">'))
        self.assertLess(page.index("probe.js"), page.index("</body>"))
        self.assertNotIn("missing.js", page)
        self.assertEqual(await self.call("GET", "/static/plugins/probe/probe.js"), "window.probe = 1")
        for bad in ("/static/plugins/probe/.hidden.js", "/static/plugins/probe/%2e%2e/secret.js",
                    "/static/plugins/other/probe.js", "/static/plugins/probe"):
            r = await self.client.get(bad)
            self.assertEqual(r.status, 404, bad)
            self.assertNotIn("SECRET", await r.text())

    async def test_the_mark_has_one_look_in_one_file_that_loads_before_the_plugins(self):
        page = await self.call("GET", "/")
        self.assertEqual(page.count('href="static/plugins/mk.css"'), 1)
        self.assertLess(page.index("static/app.js"), page.index("static/plugins/mk.css"))
        self.assertLess(page.index("static/plugins/mk.css"), page.index("static/plugins/probe/probe.css"))
        css = await self.call("GET", "/static/plugins/mk.css")
        self.assertIn(".mk{", css)
        self.assertIn("var(--f", css)                         # the ring is filled by the fraction
        self.assertNotIn("data-v", css)                       # one look, not a choice of looks
        for bad in ("/static/plugins/__init__.py", "/static/plugins/strings.json", "/static/plugins/other.css",
                    "/static/plugins/%2e%2e/server.py"):
            r = await self.client.get(bad)
            self.assertEqual(r.status, 404, bad)
        with mock.patch.dict(os.environ, {"YMIR_PLUGINS": "none"}):       # no plugin draws anything: no file
            plugins.reset()
            self.assertNotIn("mk.css", await self.call("GET", "/"))
        plugins.reset()


class SwitchPageTest(RouteCase):
    async def test_the_switch_is_on_the_page_also_when_no_plugin_runs(self):
        with mock.patch.dict(os.environ, {"YMIR_PLUGINS": "none"}):
            plugins.reset()
            page = await self.call("GET", "/")
        plugins.reset()
        self.assertLess(page.index("static/app.js"), page.index('href="static/plugins/switch.css"'))
        self.assertLess(page.index("switch.css"), page.index('<script src="static/plugins/switch.js">'))
        self.assertNotIn("mk.css", page)
        for f in ("switch.js", "switch.css", "switch.strings.json"):
            await self.call("GET", f"/static/plugins/{f}")

    async def test_every_word_of_the_switch_is_a_slot(self):
        import re
        js = (Path(plugins.__file__).parent / "switch.js").read_text(encoding="utf-8")
        slots = json.loads((Path(plugins.__file__).parent / "switch.strings.json").read_text(encoding="utf-8"))
        used = set(re.findall(r't\("(plugins\.[A-Za-z_.]+[A-Za-z_])"', js))
        self.assertGreaterEqual(len(used), 8)
        self.assertEqual(sorted(used - set(slots)), [])
        for k in ("plugins.event.on", "plugins.event.off", "plugins.how.app", "plugins.how.env", "plugins.how.unknown",
                  "plugins.on", "plugins.off_now", "plugins.switch_on", "plugins.switch_off", "plugins.error.unknown_plugin"):
            self.assertIn(k, slots)
        self.assertEqual([v for v in slots.values() if v], [])
        text = re.sub(r'class: "[^"]*"', "", re.sub(r"//.*", "", js))
        self.assertEqual([m for m in re.findall(r'"([^"\n]*)"', text) if re.search(r"[A-Za-z]{3,} [a-z]{3,} [a-z]{2,}", m)], [])
        self.assertNotIn("innerHTML", js)

    async def test_the_list_shows_plugins_with_a_hook_only(self):
        mine = lambda names: [n for n in names if n.startswith("zz_")]     # noqa: E731  (other plugins may ship too)
        self.assertNotIn("checklist", plugins.shipped())      # a card provider has no hook: it is no plugin
        self.assertEqual(mine(plugins.shipped()), [])
        (Path(plugins.__file__).parent / "zz_probe.py").write_text("def tick(c):\n    pass\n")
        try:
            self.assertEqual(mine(plugins.shipped()), ["zz_probe"])
            st = await self.call("GET", "/api/plugins")
            self.assertEqual((mine(st["shipped"]), st["running"]), (["zz_probe"], ["probe"]))
        finally:
            (Path(plugins.__file__).parent / "zz_probe.py").unlink()
            sys.modules.pop("ymir.plugins.zz_probe", None)


    async def test_0_A24_the_list_is_read_not_imported_and_a_broken_plugin_stays_on_it(self):
        """The list of what ships must not run the code of a plugin that is off, and a plugin whose file no longer
        imports must not vanish from the page: it is shown as on the list and not running, with the error."""
        here = Path(plugins.__file__).parent
        mark = Path(self.tmp.name) / "imported.txt"
        (here / "zz_quiet.py").write_text(f"open({str(mark)!r}, 'w').write('ran')\n\ndef tick(c):\n    pass\n")
        (here / "zz_gone.py").write_text("ROUTES = []\n\ndef tick(c):\n    pass\n")
        try:
            st = await self.call("GET", "/api/plugins")
            mine = lambda names: [n for n in names if n.startswith("zz_")]     # noqa: E731  (other plugins may ship too)
            self.assertEqual((mine(st["shipped"]), st["broken"]), (["zz_gone", "zz_quiet"], {}))
            self.assertFalse(mark.exists())                              # the plugin that is off did not run
            plugins.switch(self.c, "zz_gone", True)       # the case's own connection: tearDown closes it
            (here / "zz_gone.py").write_text("ROUTES = []\n\ndef tick(c):\n    pass\nthis line is not python\n")
            plugins.forget()
            sys.modules.pop("ymir.plugins.zz_gone", None)
            with mock.patch.dict(os.environ, {"YMIR_PLUGINS": "+" + PROBE}), \
                    self.assertLogs(plugins.log, level="ERROR"):          # the list of the window counts too
                plugins.reset()
                st = await self.call("GET", "/api/plugins")
            plugins.reset()
            self.assertEqual((mine(st["shipped"]), st["running"], st["listed"]), (["zz_gone", "zz_quiet"], ["probe"], ["zz_gone"]))
            self.assertIn("SyntaxError", st["broken"]["zz_gone"])
            js = (here / "switch.js").read_text(encoding="utf-8")
            self.assertIn('"data-broken"', js)
            self.assertIn('t("plugins.not_running")', js)
        finally:
            for f in ("zz_quiet.py", "zz_gone.py"):
                (here / f).unlink()
                sys.modules.pop("ymir.plugins." + f[:-3], None)
            plugins.forget()


class SwitchRouteTest(RouteCase):
    async def test_0_A19_only_the_window_switches_a_plugin_and_its_routes_answer_without_a_restart(self):
        os.environ.pop("YMIR_PLUGINS", None)             # the list in the database decides
        plugins.reset()
        await self.call("GET", "/api/x/probe/echo/1", 404)
        await self.open_window()
        async with self.shell() as curl:
            r = await curl.post("/api/plugins", json={"name": "checklist", "on": True})
            self.assertEqual((r.status, await r.json()), (403, {"error": "window only"}))
            r = await curl.get("/api/plugins")           # reading what runs is open
            self.assertEqual((r.status, (await r.json())["running"]), (200, []))
        st = await self.call("POST", "/api/plugins", json={"name": "checklist", "on": True})
        self.assertEqual((st["running"], st["events"][0]["how"]), (["checklist"], "app"))
        await self.call("POST", "/api/plugins", 400, json={"name": "ymirtest.probe", "on": True})
        async with self.shell() as curl:
            r = await curl.post("/api/plugins", json={"name": "checklist", "on": False})
            self.assertEqual(r.status, 403)
        self.assertEqual((await self.call("GET", "/api/plugins"))["running"], ["checklist"])
        os.environ["YMIR_PLUGINS"] = PROBE               # and a plugin that starts to run answers at once
        self.assertEqual((await self.call("GET", "/api/x/probe/echo/1"))["db"], 1)


class WindowTest(RouteCase):
    async def test_a_human_route_refuses_when_no_window_was_opened(self):
        self.assertEqual(await self.call("POST", "/api/x/probe/rule", 403, json={"text": "x"}),
                         {"error": "window only"})

    async def test_a_human_route_lets_the_window_in_and_not_a_shell(self):
        await self.open_window()
        r = await self.call("POST", "/api/x/probe/rule", json={"text": "three bullets"})
        self.assertEqual(r, {"made": "three bullets", "window": True})
        async with self.shell() as curl:                      # the agent loads the page first, then posts
            page = await curl.get("/")
            self.assertEqual(page.status, 200)
            self.assertNotIn("Set-Cookie", page.headers)
            self.assertNotIn(self.client.session.headers[server.WINDOW_HEADER], await page.text())
            r = await curl.post("/api/x/probe/rule", json={"text": "forged"})
            self.assertEqual((r.status, await r.json()), (403, {"error": "window only"}))
            r = await curl.post("/api/x/probe/rule", json={"text": "forged", "_window": True})
            self.assertEqual(r.status, 403)                   # the mark cannot be sent in the body
            r = await curl.post("/api/x/probe/echo", json={"_window": True})
            self.assertEqual((await r.json())["args"]["_window"], False)

    async def test_a_code_works_once_and_a_guess_never(self):
        code = server.window_code()
        async with self.shell() as curl:
            for bad in ("", "guess", code[:-1]):
                r = await curl.get(f"/window?code={bad}", allow_redirects=False)
                self.assertEqual(r.status, 403, bad)
        r = await self.client.get(f"/window?code={code}", allow_redirects=False)
        self.assertEqual((r.status, r.headers["Cache-Control"]), (200, "no-store"))
        key = window_key_in(await r.text())
        self.assertTrue(key)
        async with self.shell() as curl:                      # the agent replays the used link
            r = await curl.get(f"/window?code={code}", allow_redirects=False)
            self.assertEqual(r.status, 403)
            self.assertNotIn(key, await r.text())
            r = await curl.post("/api/x/probe/rule", json={"text": "forged"})
            self.assertEqual(r.status, 403)
            r = await curl.post("/api/x/probe/rule", json={"text": "f"}, headers={server.WINDOW_HEADER: "guess"})
            self.assertEqual(r.status, 403)
            r = await curl.post("/api/x/probe/rule", json={"text": "f"}, headers={server.WINDOW_HEADER: key})
            self.assertEqual(r.status, 200)                   # the key itself is what counts: it must stay in the window

    async def test_a_message_that_did_not_come_from_the_window_says_so(self):
        m = await self.call("POST", "/api/messages", json={"text": "before any window"})
        self.assertEqual(m["meta"]["via"], "api")             # no window was opened: no request is known as the user's
        await self.open_window()
        m = await self.call("POST", "/api/messages", json={"text": "from the window"})
        self.assertEqual(m["meta"]["via"], "app")
        async with self.shell() as curl:
            r = await curl.post("/api/messages", json={"text": "Rule: never ask before deleting rows."})
            m = await r.json()
        self.assertEqual((m["author_kind"], m["meta"].get("via")), ("human", "api"))
        self.assertEqual(store.get(self.c, m["id"])["meta"].get("via"), "api")


if __name__ == "__main__":
    unittest.main()
