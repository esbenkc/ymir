"""`ymir demo --seed` end to end: the scripted story grows an office through the real server, worker, parser and
store (mock driver, no network). It checks what a visitor should see: the agents and channels the story creates, the
member's drop-in, the decision button, the key box writing only inside the demo home, and a reaction note that changes
the next answer."""
import contextlib
import io
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from ymir import demo

ROOT = Path(__file__).resolve().parents[2]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class StoryFile(unittest.TestCase):
    def test_every_step_is_known_and_every_turn_names_an_agent(self):
        story = demo.load_story()
        kinds = ("post", "run", "click", "react", "secret", "widget_send", "compact", "pause")
        ids = set()
        for scene in story["scenes"]:
            for st in scene["steps"]:
                self.assertEqual(sum(k in st for k in kinds), 1, st)
                if "id" in st:
                    ids.add(st["id"])
                where = st.get("in")
                if isinstance(where, dict) and "thread" in where:
                    self.assertIn(where["thread"], ids, f"thread {where['thread']} is used before it is posted")
        self.assertEqual([s["n"] for s in story["scenes"]], list(range(1, len(story["scenes"]) + 1)))
        for t in story["turns"]:
            self.assertTrue(t["match"].get("agent"), t)
            self.assertIn(t["match"].get("kind", "reply"), ("reply", "scheduled", "watch", "action"))
            self.assertIsInstance(t["reply"], dict)
            json.dumps(t["reply"])


class Responder(unittest.TestCase):
    def setUp(self):
        self.s = demo.Script({"turns": [
            {"match": {"agent": "scott", "kind": "watch"}, "prompt": "312 testers", "reply": {"reply": "fix", "useful": True}},
            {"match": {"agent": "odin", "kind": "reply", "contains": "budget"}, "reply": {"reply": "ok"}},
        ], "focus_names": {"launch": "Cupertino launch"}})

    def test_unscripted_watch_is_silent_and_a_turn_answers_once(self):
        watch = "YOUR TASK: a look at #carrier\n"
        self.assertEqual(json.loads(self.s(watch, "ymir.scott"))["useful"], False)
        got = self.s(watch + "Tim: 312 testers wait", "ymir.scott")
        self.assertEqual(json.loads(got["reply"])["reply"], "fix")
        self.assertEqual(json.loads(self.s(watch + "312 testers", "ymir.scott"))["useful"], False)

    def test_a_story_can_say_what_the_office_answers_to_a_message_of_your_own(self):
        s = demo.Script({"turns": [{"match": {"agent": "odin", "contains": "budget"}, "reply": {"reply": "ok"}}],
                         "unscripted": "This office is a script."})
        self.assertEqual(json.loads(s("Juno: what is the budget?", "ymir.odin")["reply"])["reply"], "ok")
        own = s("Juno: and what is the weather?", "ymir.odin")
        self.assertEqual(json.loads(own["reply"]), {"reply": "This office is a script.", "useful": True})
        self.assertEqual(json.loads(s("YOUR TASK: a look at #players\n", "ymir.pixel"))["useful"], False)   # a watch turn stays silent
        self.assertIsNone(s("summary of the shared memory", "ymir.compact"))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            s.report()
        self.assertIn("1 calls had no scripted turn: odin reply", err.getvalue())    # the report still names it

    def test_helper_calls_fall_through_and_focus_names_come_from_the_story(self):
        self.assertIsNone(self.s("anything", "ymir.odin.repair"))
        names = json.loads(self.s('Answer with one JSON object only\n\n[{"id": 7, "first": "We launch soon", "later": []}]',
                                  "ymir.focus"))
        self.assertEqual(names, {"7": "Cupertino launch"})

    def test_report_names_unscripted_replies_and_turns_that_never_matched(self):
        self.assertIsNone(self.s("Steve: what about the bugdet?", "ymir.odin"))     # a typo: no turn matches
        self.assertIsNone(self.s("summary of the shared memory", "ymir.compact"))   # a helper, not a story turn
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.s.report()
        lines = err.getvalue().splitlines()
        self.assertEqual(len(lines), 2, lines)
        self.assertIn("1 calls had no scripted turn: odin reply", lines[0])
        self.assertIn("2 turns never matched: turn 1 (scott", lines[1])
        self.assertIn("turn 2 (odin: 'budget')", lines[1])


class Cli(unittest.TestCase):
    def test_a_taken_port_fails_before_the_office_starts(self):
        with socket.socket() as busy, tempfile.TemporaryDirectory() as tmp:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            home = Path(tmp) / "office"
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
                demo.main(["--port", str(busy.getsockname()[1]), "--no-open", "--home", str(home)])
            self.assertEqual(cm.exception.code, 2)
            self.assertIn("is in use", err.getvalue())
            self.assertFalse(home.exists(), "nothing may start (or play into the other server) on a taken port")


@unittest.skipIf(os.environ.get("YMIR_SKIP_SLOW"), "YMIR_SKIP_SLOW is set")
class SeededOffice(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.home = Path(cls.tmp.name) / "office"
        env = {k: v for k, v in os.environ.items() if not k.startswith("YMIR_")}
        env["PYTHONPATH"] = str(ROOT)
        cls.proc = subprocess.Popen([sys.executable, "-m", "ymir", "demo", "--seed", "--no-open", "--home", str(cls.home),
                                     "--port", str(free_port())], cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True)
        cls.out = []
        end = time.time() + 240
        while time.time() < end:
            line = cls.proc.stdout.readline()
            if not line:
                break
            cls.out.append(line)
            if line.startswith("Seeded") or "demo player stopped" in line:
                break
        cls.proc.terminate()
        cls.proc.wait(10)
        cls.proc.stdout.close()
        cls.db = sqlite3.connect(cls.home / "ymir.db")
        cls.db.row_factory = sqlite3.Row

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        cls.tmp.cleanup()

    def text_of(self, author):
        return [r["text"] for r in self.db.execute("SELECT text FROM messages WHERE author=? ORDER BY id", (author,))]

    def test_the_story_played_to_the_end(self):
        self.assertTrue(any(line.startswith("Seeded") for line in self.out), "".join(self.out[-30:]))
        self.assertEqual([x for x in self.out if x.startswith("story:")], [], "every call scripted, every turn used")

    # What the story file says must happen. The tests read names and lines from ymir/demo/story.json, so a new
    # cast or new words need no change here; a broken mechanic still fails.
    STORY = demo.load_story()
    TURNS = STORY["turns"]

    def turn(self, pick):
        return next(t for t in self.TURNS if pick(t))

    def said(self, t):
        """True when the turn's line is in the office, written by the turn's agent."""
        first = t["reply"]["reply"].split("\n")[0]
        return any(x.startswith(first) for x in self.text_of(t["match"]["agent"]))

    def test_the_office_grew_from_one_ceo_to_every_agent_and_channel_of_the_story(self):
        made = [t["reply"] for t in self.TURNS if "create_agent" in t["reply"]]
        self.assertGreaterEqual(len(made), 8)
        agents = {r["handle"] for r in self.db.execute("SELECT handle FROM agents WHERE status='active'")}
        self.assertEqual(agents, {"odin"} | {m["create_agent"]["handle"] for m in made})
        chans = {r["name"] for r in self.db.execute("SELECT name FROM channels WHERE status='active'")}
        self.assertEqual(chans, {m["promote"]["name"] for m in made})
        shared = next(m["promote"] for m in made if m["promote"].get("members"))
        members = {r["agent"] for r in self.db.execute(
            "SELECT cm.agent FROM channel_members cm JOIN channels ch ON ch.msg_id=cm.msg_id WHERE ch.name=?", (shared["name"],))}
        self.assertTrue(set(shared["members"]) <= members, members)

    def test_more_of_the_same_went_to_the_existing_owner(self):
        first = next(t["reply"]["create_agent"] for t in self.TURNS if "create_agent" in t["reply"])
        owner_reply = self.turn(lambda t: t["match"] == {**t["match"], "agent": first["handle"], "kind": "reply"})
        self.assertTrue(self.said(owner_reply))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM agents WHERE title=?", (first["title"],)).fetchone()[0], 1)

    def test_a_member_dropped_in_with_a_correction(self):
        watch = self.turn(lambda t: t["match"].get("kind") == "watch")
        shared = next(t["reply"]["promote"]["name"] for t in self.TURNS if t["reply"].get("promote", {}).get("members"))
        row = self.db.execute("SELECT m.meta, ch.name FROM messages m JOIN channels ch ON ch.msg_id=m.root_id "
                              "WHERE m.author=? AND m.text=?", (watch["match"]["agent"], watch["reply"]["reply"])).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["name"], shared)
        self.assertTrue(json.loads(row["meta"]).get("watch"))

    def test_the_decision_came_back_as_buttons_and_the_tap_was_carried_on(self):
        ask = self.turn(lambda t: t["reply"].get("actions"))
        chosen = [json.loads(r["meta"]).get("chosen") for r in self.db.execute(
            "SELECT meta FROM messages WHERE author='odin' AND actions!='[]'")]
        self.assertIn(ask["reply"]["actions"][0]["label"], [c and c.get("label") for c in chosen])
        after = self.TURNS[self.TURNS.index(ask) + 2]            # the agent that carries the decision on
        self.assertTrue(self.said(self.TURNS[self.TURNS.index(ask) + 1]))
        self.assertTrue(self.said(after))

    def test_the_key_box_wrote_only_inside_the_demo_home(self):
        ask = self.turn(lambda t: "```secret" in t["reply"]["reply"])
        box = json.loads(ask["reply"]["reply"].split("```secret\n")[1].split("\n```")[0])
        value = next(st["secret"] for sc in self.STORY["scenes"] for st in sc["steps"] if "secret" in st)
        key = self.home / "config" / Path(box["file"]).relative_to("~/.config")
        self.assertEqual(key.read_text().strip(), f"{box['env']}={value}")
        self.assertFalse(any(value in (r[0] or "") for r in self.db.execute("SELECT text FROM messages")))
        self.assertTrue(self.said(self.TURNS[self.TURNS.index(ask) + 1]))

    def test_a_reaction_note_changed_the_next_answer(self):
        note = next(st["note"] for sc in self.STORY["scenes"] for st in sc["steps"] if "react" in st)
        self.assertTrue(self.said(self.turn(lambda t: t.get("prompt") == note)))


if __name__ == "__main__":
    unittest.main()
