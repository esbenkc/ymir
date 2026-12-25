"""ymir/onboarding.py: the desktop app's first run. A fake `claude` (a script on YMIR_CLAUDE_BIN that answers
--version, `auth status --json` and `auth login`) stands in for Claude Code; no model and no network."""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from ymir import llm, onboarding, store, worker

FAKE = """#!{python}
import json, os, sys
from pathlib import Path
state = Path(os.environ["FAKE_CLAUDE_STATE"])
argv = sys.argv[1:]
with open(str(state) + ".calls", "a") as f:
    f.write(" ".join(argv) + "\\n")
if argv == ["--version"]:
    print("2.1.352 (Claude Code)")
elif argv == ["auth", "status", "--json"]:
    signed = state.exists()
    print(json.dumps({{"loggedIn": signed, "authMethod": "claude.ai" if signed else "none", "email": "never read"}}))
    sys.exit(0 if signed else 1)
elif argv == ["auth", "login"]:
    print("Opening browser to sign in. If the browser didn't open, visit: https://claude.ai/oauth/authorize?state=S3")
    state.write_text("signed in")
else:
    sys.stdin.readline()
    print(json.dumps({{"type": "result", "result": json.dumps({{"reply": "a real answer", "useful": True}})}}))
"""


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.home = self.d / "home with space"
        self.home.mkdir()
        self.state = self.d / "claude-state"
        self.env = mock.patch.dict(os.environ, {
            "YMIR_HOME": str(self.home), "YMIR_DESKTOP": "1", "YMIR_DRIVER": "claude",
            "YMIR_CLAUDE_BIN": str(self.d / "nothing-here"), "FAKE_CLAUDE_STATE": str(self.state),
            "PATH": os.pathsep.join(p for p in os.environ.get("PATH", "").split(os.pathsep)
                                    if not (Path(p) / "claude").exists())})
        self.env.start()
        os.environ.pop("YMIR_USER", None)
        home = mock.patch.object(Path, "home", return_value=self.d / "user")     # no real ~/.local/bin/claude
        home.start()
        self.addCleanup(home.stop)
        onboarding._probe.clear()
        self.c = store.connect()

    def tearDown(self) -> None:
        with onboarding._probing:            # a first probe that still runs must not write into the next test
            pass
        onboarding.demo_stop()
        self.c.close()
        self.env.stop()
        onboarding._probe.clear()
        self.tmp.cleanup()

    def install_claude(self) -> None:
        b = self.d / "claude"
        b.write_text(FAKE.format(python=sys.executable))
        b.chmod(b.stat().st_mode | stat.S_IXUSR)
        if os.name == "nt":
            b = self.d / "claude.cmd"
            b.write_text(f'@"{sys.executable}" "%~dp0claude" %*\r\n')
        os.environ["YMIR_CLAUDE_BIN"] = str(b)

    def calls(self) -> list:
        f = Path(str(self.state) + ".calls")
        return f.read_text().splitlines() if f.exists() else []


class StateTest(Case):
    def test_an_empty_office_starts_with_four_open_rows(self):
        v = onboarding.view(self.c)
        self.assertEqual((v["show"], v["todo"]), (True, 4))
        self.assertEqual({s["state"] for s in v["steps"].values()}, {"todo"})
        self.assertTrue(onboarding.path().is_file())

    def test_an_office_with_your_messages_needs_no_first_run(self):
        store.post(self.c, text="from the command line, months ago", author=store.USER, author_kind="human")
        v = onboarding.view(self.c)
        self.assertEqual((v["show"], v["todo"]), (False, 0))
        self.assertIsNotNone(v["finished"])

    def test_outside_the_desktop_app_nothing_shows_and_turns_are_not_held(self):
        del os.environ["YMIR_DESKTOP"]
        self.assertFalse(onboarding.view(self.c)["show"])
        self.assertTrue(onboarding.model_ready())
        self.assertEqual(self.calls(), [])
        self.assertFalse(onboarding.path().exists())                      # `ymir serve` gets no new file

    def test_skip_and_reopen_are_one_mechanism_and_survive_a_restart(self):
        onboarding.step(self.c, "demo", "skip")
        onboarding.step(self.c, "you", "skip")
        v = onboarding.step(self.c, "you", "reopen")
        self.assertEqual([v["steps"][s]["state"] for s in onboarding.STEPS], ["skipped", "todo", "todo", "todo"])
        again = json.loads(onboarding.path().read_text())                 # what a restarted app reads
        self.assertEqual(again["steps"]["demo"]["state"], "skipped")
        for s in ("model", "you", "first"):
            v = onboarding.step(self.c, s, "skip")
        self.assertEqual((v["show"], v["todo"]), (False, 0))
        with self.assertRaises(ValueError):
            onboarding.step(self.c, "demo", "delete")

    def test_a_cut_or_foreign_file_is_kept_as_bak_and_the_app_starts(self):
        for bad in ('{"v": 1, "st', "", '{"v": 99, "steps": {}}', "[]"):
            onboarding.path().write_text(bad)
            v = onboarding.view(self.c)
            self.assertEqual(v["todo"], 4, bad)
            self.assertEqual(onboarding.path().with_name("onboarding.json.bak").read_text(), bad)

    def test_the_first_message_closes_its_row_by_itself(self):
        self.assertEqual(onboarding.view(self.c)["steps"]["first"]["state"], "todo")
        store.post(self.c, text="hello", author=store.USER, author_kind="human")
        self.assertEqual(onboarding.view(self.c)["steps"]["first"]["state"], "done")


class ModelTest(Case):
    def test_missing_then_signed_out_then_ready_without_a_model_turn(self):
        p = onboarding.probe()
        self.assertEqual((p["state"], p["bin"]), ("missing", None))
        self.assertIn({"path": str(self.d / "nothing-here"), "result": "no file"}, p["tried"])
        self.install_claude()
        p = onboarding.probe()
        self.assertEqual((p["state"], p["version"], p["auth"]), ("signed_out", "2.1.352", None))
        self.assertEqual(onboarding.view(self.c)["steps"]["model"]["state"], "todo")
        self.assertTrue(onboarding.login()["started"])
        end = time.time() + 20
        while onboarding._probe.get("state") != "ready" and time.time() < end:
            time.sleep(0.05)                                              # the watcher probes when the sign-in ends
        v = onboarding.view(self.c)
        self.assertEqual((v["probe"]["state"], v["probe"]["auth"], v["steps"]["model"]["state"]),
                         ("ready", "claude.ai", "done"))
        self.assertNotIn("email", json.dumps(v))                          # only loggedIn and authMethod are read
        self.assertFalse((self.home / "sign-in.log").exists())            # nothing the sign-in prints is stored
        self.assertEqual(set(self.calls()), {"--version", "auth status --json", "auth login"})

    def test_a_program_that_is_not_claude_code_is_passed_over(self):
        other = self.d / ("claude.cmd" if os.name == "nt" else "claude")
        other.write_text("@echo Claude 1.0\r\n" if os.name == "nt" else "#!/bin/sh\necho 'Claude 1.0'\n")
        other.chmod(0o755)
        os.environ["YMIR_CLAUDE_BIN"] = str(other)
        p = onboarding.probe()
        self.assertEqual(p["state"], "missing")
        self.assertIn({"path": str(other), "result": "not Claude Code"}, p["tried"])

    def test_a_message_waits_while_no_model_is_ready_and_runs_when_one_is(self):
        m = store.post(self.c, text="the first message", author=store.USER, author_kind="human")
        budget = worker.Budget()
        self.assertEqual(onboarding.view(self.c)["probe"]["state"], "checking")   # the page never waits for a probe
        self.assertIsNone(worker.claim_next(self.c, budget))              # missing: zero turns, nothing raised
        self.assertTrue(onboarding.view(self.c)["model_waits"])
        self.install_claude()
        self.state.write_text("signed in")
        self.assertIsNone(worker.claim_next(self.c, budget))              # still the old probe: no timer re-probes
        onboarding.probe()                                                # "check again"
        job = worker.claim_next(self.c, budget)
        self.assertEqual((job["msg_id"], job["agent"]), (m["id"], store.ODIN))
        self.assertFalse(onboarding.view(self.c)["model_waits"])
        self.assertFalse(llm.is_mock())                                   # the real office never answers as the mock

    def test_nothing_token_like_is_written_under_the_home(self):
        self.install_claude()
        onboarding.probe()
        onboarding.login()
        end = time.time() + 20
        while onboarding._probe.get("state") != "ready" and time.time() < end:
            time.sleep(0.05)
        onboarding.view(self.c)
        text = "".join(f.read_text(errors="replace") for f in self.home.rglob("*") if f.is_file() and f.suffix != ".db")
        for word in ("token", "sk-ant", "oauth", "credential", "authorize", "state=s3"):
            self.assertNotIn(word, text.lower())


class YouTest(Case):
    def test_the_name_is_saved_and_the_environment_still_wins(self):
        onboarding.profile("  Zoe   Ostergard ", "I run a small bakery.\n")
        self.assertEqual(store.user_name(), "Zoe Ostergard")
        self.assertEqual(onboarding.about_file().read_text(), "I run a small bakery.\n")
        v = onboarding.view(self.c)
        self.assertEqual((v["user"], v["about"]), ("Zoe Ostergard", "I run a small bakery.\n"))
        onboarding.profile("Zoe")                                         # no second field: the file stays
        self.assertEqual(onboarding.about_file().read_text(), "I run a small bakery.\n")
        onboarding.profile("Zoe", "I run a small bakery.")                # the same text: no backup
        self.assertEqual(list(self.home.glob("ABOUT_ME.md.bak-*")), [])
        onboarding.profile("Zoe", "Two shops now.")                       # a change keeps the old file
        self.assertEqual(onboarding.about_file().read_text(), "Two shops now.\n")
        self.assertEqual([b.read_text() for b in self.home.glob("ABOUT_ME.md.bak-*")], ["I run a small bakery.\n"])
        with mock.patch.dict(os.environ, {"YMIR_USER": "Steve"}):
            self.assertEqual(store.user_name(), "Steve")
        with self.assertRaises(ValueError):
            onboarding.profile("   ")


class DemoTest(Case):
    def test_the_demo_is_a_second_office_that_leaves_nothing_behind(self):
        (self.home / "demo").mkdir()                                      # a folder of that name that is not ours
        (self.home / "demo" / "mine.txt").write_text("keep")
        before = sorted(p.name for p in self.home.iterdir())
        url = onboarding.demo_start()
        self.assertEqual(onboarding.demo_start(), url)                    # a second click: the same office
        with urllib.request.urlopen(url + "api/state", timeout=10) as r:
            st = json.loads(r.read())
        self.assertEqual(st["ceo"], "odin")
        self.assertTrue((self.home / "demo-2" / onboarding.MARKER).is_file())
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)   # the real office: untouched
        pid = onboarding._demo["proc"].pid
        onboarding.demo_stop()
        from ymir import osdep
        self.assertFalse(osdep.pid_alive(pid))
        self.assertFalse((self.home / "demo-2").exists())
        self.assertEqual((self.home / "demo" / "mine.txt").read_text(), "keep")
        left = sorted(p.name for p in self.home.iterdir() if p.name != "demo.log")
        self.assertEqual(left, before)


if __name__ == "__main__":
    unittest.main()
