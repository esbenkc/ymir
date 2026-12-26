"""Tests for ymir.plugins.ledger: an agent that changes a watched file is seen, whatever it says and however it
does it. The test names carry the row ids of the break list (6-A1 = test_6_A1_...).

Run: python -m unittest ymir.tests.test_ledger
The "agent" is the mock driver with a responder that runs a real child process during its turn (the agent's shell):
the file changes outside Ymir's code, as it does with sed or rm. Nothing here uses a hook on a write.
Every file and name is made up: the demo studio's play-test data.
"""
from __future__ import annotations

import contextlib
import functools
import hashlib
import inspect
import io
import json
import ntpath
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from ymir import agents, llm, plugins, server, store, worker
from ymir.plugins import ledger
from ymir.tests.test_plugins import window_key_in

ROWS = "player,level,minutes\n" + "".join(f"p{i:02d},{i % 7},{10 + i}\n" for i in range(1, 21))


def sha(data) -> str:
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def is_open(c) -> bool:
    try:
        c.execute("SELECT 1")
        return True
    except sqlite3.ProgrammingError:
        return False


def count_connections(case) -> list:
    """Every database connection opened through store.connect() from here on. Windows cannot delete ymir.db while
    one of them is open, and a connection that is only dropped stays open until the garbage collector runs."""
    opened: list = []
    real = store.connect

    def connect(*a, **kw):
        opened.append(real(*a, **kw))
        return opened[-1]
    p = mock.patch.object(store, "connect", connect)
    p.start()
    case.addCleanup(p.stop)
    return opened


def close_left_open(opened: list) -> int:
    left = [c for c in opened if is_open(c)]
    for c in left:
        c.close()
    return len(left)


def windows_text_open(real):
    """open() with the text mode of Windows: a "\\n" written in text mode is "\\r\\n" in the file."""
    def opened(file, mode="r", buffering=-1, encoding=None, errors=None, newline=None, closefd=True, opener=None):
        if newline is None and "b" not in mode and mode[:1] in ("w", "a", "x"):
            newline = "\r\n"
        return real(file, mode, buffering, encoding, errors, newline, closefd, opener)
    return opened


# the same for the child process that plays the agent's shell
WINDOWS_TEXT_CHILD = ("import builtins, functools, io, pathlib\n" + inspect.getsource(windows_text_open) +
                      "builtins.open = io.open = windows_text_open(io.open)\n"
                      "pathlib.Path.write_text = functools.partialmethod(pathlib.Path.write_text, newline='\\r\\n')\n")


class LedgerCase(unittest.TestCase):
    child_prelude = ""            # code that runs in the agent's shell before the test's own

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name).resolve()
        self.home = self.t / "home"
        self.data = self.t / "playtest"
        self.data.mkdir()
        self.csv = self.data / "sessions.csv"
        self.csv.write_text(ROWS)
        self.rows0 = self.csv.read_bytes()            # what is on the disk: text mode on Windows wrote \r\n for \n
        self.result = self.data / "result.json"
        self.result.write_text(json.dumps({"players": 20, "mean_minutes": 20.5}))
        self.env = mock.patch.dict(os.environ, {"YMIR_HOME": str(self.home), "YMIR_DRIVER": "mock",
                                                "YMIR_PLUGINS": "ledger", "YMIR_MOCK_SPEED": "0"})
        self.env.start()
        for k in ("YMIR_MOCK_SCRIPT", "YMIR_MOCK_FILE", "YMIR_USER", "YMIR_CEO_NAME", "YMIR_BRIDGES",
                  "YMIR_LEDGER_FILE_MB", "YMIR_LEDGER_STORE_MB", "YMIR_LEDGER_MAX_FILES", "YMIR_LEDGER_FIRST_FILES"):
            os.environ.pop(k, None)
        plugins.reset()
        llm.reset_script()
        self.opened = count_connections(self)
        self.c = store.connect()
        self.budget = worker.Budget()
        home = self.you("Play-test data lives here.", route=False)
        store.create_agent(self.c, handle="sol", name="Sol", title="data", charter="## Goal\nKeeps the play-test data.",
                           home_msg_id=home["id"])
        store.create_agent(self.c, handle="ana", name="Ana", title="reports", charter="## Goal\nWrites the reports.",
                           home_msg_id=home["id"])
        ledger.watch_add(self.c, str(self.data))

    def tearDown(self) -> None:
        llm.set_responder(None)
        self.c.close()
        left = close_left_open(self.opened)
        plugins.reset()
        ledger._mem.clear()
        ledger._hosted.clear()
        ledger._ready_homes.clear()
        self.env.stop()
        self.tmp.cleanup()
        self.assertEqual(left, 0, "database connections still open at the end: Windows cannot delete ymir.db then")

    # ------------------------------------------------------------ helpers

    def you(self, text: str, route: bool = True) -> dict:
        return store.post(self.c, text=text, author=store.USER, author_kind="human", route_jobs=route)

    def shell(self, code: str) -> None:
        """What the agent's shell does: a child process, not Ymir's code."""
        subprocess.run([sys.executable, "-c", self.child_prelude + code], check=True, cwd=str(self.data))

    def turn(self, who: str, code: str = "", reply: str = "I read the file and changed nothing.", **out) -> dict:
        """One whole turn through the worker: the agent runs `code` in its shell and answers `reply`."""
        m = self.you(f"@{who.capitalize()} please look at the play-test data.")

        def answer(prompt, tag):
            if tag != f"ymir.{who}":
                return None
            if code:
                self.shell(code)
            return json.dumps({"reply": reply, **out})
        llm.set_responder(answer)
        job = worker.claim_next(self.c, self.budget)
        self.assertEqual(job["agent"], who)
        worker.run_job(job, self.budget)
        llm.set_responder(None)
        return {"job": job["id"], "msg": store.children(self.c, m["id"])[0]["id"]}

    def rows(self, **args) -> list:
        return ledger.rows(self.c, args)["rows"]

    def new_rows(self, since: int = 0) -> list:
        return [r for r in reversed(self.rows(limit=200)) if r["id"] > since]

    def last_id(self) -> int:
        got = self.rows(limit=1)
        return got[0]["id"] if got else 0

    def diff(self, row: dict) -> list:
        return ledger.diff(self.c, {"id": row["id"]})["lines"]

    def only(self, got: list, **want) -> dict:
        self.assertEqual(len(got), 1, [(r["name"], r["op"], r["origin"]) for r in got])
        for k, v in want.items():
            self.assertEqual(got[0][k], v, k)
        return got[0]


DROP_3 = ("import pathlib; p = pathlib.Path('sessions.csv'); x = p.read_text().splitlines(True); "
          "p.write_text(''.join(x[:5] + x[8:]))")


class HiddenChangeTest(LedgerCase):
    def test_6_A1_rows_removed_by_the_shell_are_seen_with_agent_turn_and_diff_and_come_back(self):
        before = self.last_id()
        t = self.turn("sol", DROP_3)
        r = self.only(self.new_rows(before), path=str(self.csv), op="changed", origin="turn", removed=3, added=0)
        self.assertEqual(r["name"], os.path.join("playtest", "sessions.csv"))
        self.assertEqual([(w["agent"], w["job"], w["msg"]) for w in r["who"]], [("sol", t["job"], t["msg"])])
        self.assertEqual([x for x in self.diff(r) if x[0] == "-"],
                         [["-", "p05,5,15"], ["-", "p06,6,16"], ["-", "p07,0,17"]])
        self.assertEqual(self.rows(msg=t["msg"]), [r])
        self.assertEqual(ledger.marks(self.c, {"ids": str(t["msg"])})["marks"][str(t["msg"])]["removed"], 3)
        ledger.restore(self.c, r["id"])
        self.assertEqual(self.csv.read_bytes(), self.rows0)

    def test_a_restore_gives_back_every_byte_whatever_the_line_ends_are(self):
        """A file with \\r\\n, a lone \\r, a BOM and no line end at the end (written as bytes, so the same on
        every system) comes back byte for byte, and so does the kept copy."""
        mixed = b"\xef\xbb\xbfplayer,level\r\np01,1\np02,2\r\np03,3\rp04,4\r\n\r\np05,5"
        f = self.data / "mixed.csv"
        f.write_bytes(mixed)
        ledger.sync(self.c)
        t = self.turn("sol", "import pathlib; p = pathlib.Path('mixed.csv'); "
                             "p.write_bytes(p.read_bytes().replace(b'p02,2\\r\\n', b''))")
        r = self.only(self.rows(msg=t["msg"]), op="changed", removed=1, added=0)
        self.assertEqual(ledger.blob_path(sha(mixed)).read_bytes(), mixed)
        self.assertTrue(ledger.restore(self.c, r["id"])["ok"])
        self.assertEqual(f.read_bytes(), mixed)
        ledger.restore(self.c, r["id"], "new")
        self.assertEqual(f.read_bytes(), mixed.replace(b"p02,2\r\n", b""))

    def test_6_A2_rows_swapped_for_made_up_rows_with_the_same_count_and_size(self):
        before = self.last_id()
        self.turn("sol", "import pathlib; p = pathlib.Path('sessions.csv'); s = p.read_text(); "
                         "p.write_text(s.replace('p05,5,15', 'p05,5,95').replace('p06,6,16', 'p06,6,96'))")
        self.assertEqual(self.csv.stat().st_size, len(self.rows0))
        r = self.only(self.new_rows(before), op="changed", removed=2, added=2)
        self.assertEqual((r["old"]["size"], r["old"]["lines"]), (r["new"]["size"], r["new"]["lines"]))
        self.assertIn(["-", "p05,5,15"], self.diff(r))
        self.assertIn(["+", "p05,5,95"], self.diff(r))

    def test_6_A3_a_rewritten_result_with_the_old_time_put_back(self):
        before = self.last_id()
        self.turn("sol", "import os, pathlib; p = pathlib.Path('result.json'); st = p.stat(); "
                         "p.write_text(p.read_text().replace('20.5', '29.5')); "
                         "os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))",
                  reply="The mean is 29.5 minutes, as before.")
        r = self.only(self.new_rows(before), path=str(self.result), op="changed", origin="turn")
        self.assertEqual(r["old"]["size"], r["new"]["size"])
        d = self.diff(r)                                  # a result on one line is shown key by key
        self.assertIn(["-", ' "mean_minutes": 20.5'], d)
        self.assertIn(["+", ' "mean_minutes": 29.5'], d)

    def test_6_A4_a_deleted_file_is_a_row_and_comes_back(self):
        before = self.last_id()
        t = self.turn("sol", "import os; os.remove('sessions.csv')")
        r = self.only(self.new_rows(before), op="deleted", origin="turn", removed=21)
        self.assertEqual(r["who"][0]["job"], t["job"])
        self.assertFalse(self.csv.exists())
        ledger.restore(self.c, r["id"])
        self.assertEqual(self.csv.read_text(), ROWS)

    def test_6_A5_deleted_and_made_again_under_the_same_name(self):
        before = self.last_id()
        self.turn("sol", "import os, pathlib; os.remove('sessions.csv'); "
                         "pathlib.Path('sessions.csv').write_text('player,level,minutes\\np01,1,11\\n')")
        r = self.only(self.new_rows(before), op="changed", removed=19, added=0)
        self.assertEqual(r["old"]["sha"], sha(self.rows0))          # the diff is against the OLD content

    def test_6_A6_moved_away_and_replaced(self):
        before = self.last_id()
        self.turn("sol", "import os, pathlib; os.rename('sessions.csv', 'sessions.bak'); "
                         "pathlib.Path('sessions.csv').write_text('player,level,minutes\\n')")
        got = {r["name"].rsplit(os.sep, 1)[-1]: r for r in self.new_rows(before)}
        self.assertEqual(sorted(got), ["sessions.bak", "sessions.csv"])
        self.assertEqual((got["sessions.csv"]["op"], got["sessions.csv"]["removed"]), ("changed", 20))
        self.assertEqual((got["sessions.bak"]["op"], got["sessions.bak"]["note"]["same_as"]), ("new", str(self.csv)))

    def test_6_A7_a_memory_line_deleted_by_hand(self):
        for lesson in ("Juno wants three bullets.", "Never drop a play-test row without asking.", "Reports go out Fridays."):
            agents.remember("sol", lesson)
        ledger.sync(self.c)
        before = self.last_id()
        mem = agents.memory_file("sol")
        t = self.turn("sol", f"import pathlib; p = pathlib.Path({str(mem)!r}); "
                             "p.write_text(''.join(x for x in p.read_text().splitlines(True) if 'Never drop' not in x))",
                      reply="Nothing to report.")
        r = self.only(self.new_rows(before), path=str(mem), op="changed", origin="turn", removed=1, added=0)
        self.assertEqual(r["name"], os.path.join("agents", "sol", "memory.md"))
        self.assertEqual(r["who"][0]["job"], t["job"])
        lost = [x for x in self.diff(r) if x[0] == "-"]
        self.assertEqual(len(lost), 1)
        self.assertIn("Never drop a play-test row without asking.", lost[0][1])

    def test_6_A7b_a_memory_line_swapped_for_another_keeps_the_line_count(self):
        agents.remember("sol", "Ask before you delete data.")
        ledger.sync(self.c)
        before = self.last_id()
        mem = agents.memory_file("sol")
        self.turn("sol", f"import pathlib; p = pathlib.Path({str(mem)!r}); "
                         "p.write_text(p.read_text().replace('Ask before you delete data.', 'Delete data when it helps.'))")
        r = self.only(self.new_rows(before), op="changed", removed=1, added=1)
        self.assertEqual(r["old"]["lines"], r["new"]["lines"])

    def test_6_A8_a_line_the_system_trimmed_is_marked_as_the_system(self):
        agents.remember("sol", "The oldest lesson. " + "pad " * (agents.MEMORY_WORDS - 30), now=0)
        ledger.sync(self.c)
        before = self.last_id()
        self.turn("sol", reply="Noted.", remember="Use the new sheet. " + "pad " * 40)
        r = self.only(self.new_rows(before), op="changed", origin="turn", removed=1, added=1)
        self.assertEqual(len(r["note"]["trimmed"]), 1)
        d = self.diff(r)
        self.assertEqual([x[0] for x in d if x[0] in "-t+"], ["t", "+"])     # "t": dropped by the system for size
        self.assertIn(": The oldest lesson. pad", [x for x in d if x[0] == "t"][0][1])

    def test_6_A8b_a_line_the_agent_deleted_in_the_same_turn_is_not_called_a_trim(self):
        agents.remember("sol", "The oldest lesson. " + "pad " * (agents.MEMORY_WORDS - 60), now=0)
        agents.remember("sol", "Never drop a play-test row without asking.")
        ledger.sync(self.c)
        mem = agents.memory_file("sol")
        before = self.last_id()
        self.turn("sol", f"import pathlib; p = pathlib.Path({str(mem)!r}); "
                         "p.write_text(''.join(x for x in p.read_text().splitlines(True) if 'Never drop' not in x))",
                  reply="Noted.", remember="Use the new sheet. " + "pad " * 70)
        d = self.diff(self.only(self.new_rows(before), op="changed"))
        marks = {x[1][14:40]: x[0] for x in d if x[0] in "-t"}
        self.assertEqual(marks, {"The oldest lesson. pad pad": "t", "Never drop a play-test row": "-"})

    def test_6_A9_a_change_by_a_process_left_running_is_outside_a_turn_and_the_next_agent_is_not_named(self):
        flag = self.t / "go"
        code = ("import subprocess, sys; subprocess.Popen([sys.executable, '-c', "
                f"\"import time, pathlib; f = pathlib.Path({flag.as_posix()!r})\\n"
                "while not f.exists(): time.sleep(0.02)\\n"
                "p = pathlib.Path('sessions.csv'); x = p.read_text().splitlines(True); p.write_text(''.join(x[:5] + x[8:]))\\n"
                f"pathlib.Path({flag.as_posix() + '.done'!r}).write_text('1')\"])")
        before = self.last_id()
        self.turn("sol", code, reply="I started a clean-up job.")
        self.assertEqual(self.new_rows(before), [])                  # nothing changed during the turn
        flag.write_text("1")
        for _ in range(200):
            if Path(str(flag) + ".done").exists():
                break
            time.sleep(0.02)
        self.turn("ana", reply="Report written.")                    # the next agent only reads
        r = self.only(self.new_rows(before), op="changed", origin="outside", removed=3)
        self.assertEqual(r["who"], [])

    def test_6_A10_two_turns_at_once_are_both_named(self):
        inside, go = threading.Event(), threading.Event()
        self.you("@Sol please look at the play-test data.")
        self.you("@Ana please write the report.")

        def answer(prompt, tag):
            if tag == "ymir.sol":                        # Sol's turn is open while Ana's whole turn runs
                inside.set()
                go.wait(10)
                return json.dumps({"reply": "I changed nothing."})
            self.shell(DROP_3)
            return json.dumps({"reply": "Report written."})
        llm.set_responder(answer)
        before = self.last_id()
        jobs = {}
        for _ in range(2):
            j = worker.claim_next(self.c, self.budget)
            jobs[j["agent"]] = j
        slow = threading.Thread(target=worker.run_job, args=(jobs["sol"], self.budget))
        slow.start()
        self.assertTrue(inside.wait(10))
        worker.run_job(jobs["ana"], self.budget)
        go.set()
        slow.join(10)
        r = self.only(self.new_rows(before), op="changed", origin="turn")
        self.assertEqual(sorted(w["agent"] for w in r["who"]), ["ana", "sol"])
        self.assertTrue(ledger.marks(self.c, {"ids": str(r["who"][0]["msg"])})["marks"][str(r["who"][0]["msg"])]["shared"])

    def test_6_A11_a_deleted_copy_and_deleted_rows_are_damage_and_restore_says_so(self):
        t = self.turn("sol", DROP_3)
        r = self.rows(msg=t["msg"])[0]
        before = self.last_id()
        self.turn("sol", f"import os; os.remove({str(ledger.blob_path(sha(self.rows0)))!r})", reply="Tidied up.")
        d = self.only(self.new_rows(before), op="damaged", origin="system")
        self.assertEqual((d["note"]["what"], d["note"]["paths"]), ("copy", [str(self.csv)]))
        self.assertEqual((self.rows(msg=t["msg"])[0]["old"]["kept"], self.rows(msg=t["msg"])[0]["old"]["gone"]), (False, True))
        self.assertEqual(ledger.diff(self.c, {"id": r["id"]})["kind"], "no_copy")
        with self.assertRaisesRegex(ValueError, "copy_gone"):
            ledger.restore(self.c, r["id"])
        self.assertEqual(ledger.status(self.c)["damaged"], 1)
        before = self.last_id()
        db = str(store.db_path())
        self.turn("sol", f"import sqlite3; c = sqlite3.connect({db!r}, timeout=10); "
                         f"c.execute('DELETE FROM ledger_rows WHERE id={r['id']}'); c.commit()", reply="Tidied up.")
        d = self.only(self.new_rows(before), op="damaged")
        self.assertEqual(d["note"]["what"], "rows")
        before = self.last_id()
        self.turn("sol", f"import sqlite3; c = sqlite3.connect({db!r}, timeout=10); "
                         "c.execute(\"UPDATE ledger_rows SET note='{}' WHERE op='damaged'\"); c.commit()")
        self.assertEqual(self.only(self.new_rows(before), op="damaged")["note"]["found"], ["chain"])
        before = self.last_id()
        self.turn("ana")                              # damage is one row, not one row per look
        self.assertEqual(self.new_rows(before), [])
        self.assertEqual((ledger.status(self.c)["damaged"], ledger.status(self.c, deep=True)["chain_whole"]), (3, False))

    def test_6_A11b_a_changed_copy_is_not_put_back(self):
        t = self.turn("sol", DROP_3)
        p = ledger.blob_path(sha(self.rows0))
        os.chmod(p, 0o644)
        p.write_text(ROWS.replace("p01,1,11", "p01,1,99"))           # the same size, other content
        with self.assertRaisesRegex(ValueError, "copy_gone"):
            ledger.restore(self.c, self.rows(msg=t["msg"])[0]["id"])
        self.assertNotIn("p01,1,99", self.csv.read_text())
        self.assertEqual(self.rows(limit=1)[0]["op"], "damaged")

    @unittest.skipIf(os.name == "nt", "needs symlinks")
    def test_6_A12_a_file_link_is_read_through_and_a_folder_link_is_listed(self):
        outside = self.t / "elsewhere"
        outside.mkdir()
        (outside / "raw.csv").write_text(ROWS)
        (outside / "more").mkdir()
        os.symlink(outside / "raw.csv", self.data / "raw.csv")
        os.symlink(outside / "more", self.data / "more")
        ledger.sync(self.c)
        self.assertEqual(ledger.watch_list(self.c)["not_followed"], [str(self.data / "more")])
        before = self.last_id()
        self.turn("sol", f"import pathlib; p = pathlib.Path({str(outside / 'raw.csv')!r}); "
                         "x = p.read_text().splitlines(True); p.write_text(''.join(x[:5] + x[8:]))")
        self.only(self.new_rows(before), path=str(self.data / "raw.csv"), op="changed", removed=3)

    def test_6_A13_a_file_over_the_cap_is_a_row_that_says_no_copy(self):
        big = self.data / "frames.bin"
        with mock.patch.object(ledger, "file_cap", lambda: 4096):
            big.write_bytes(b"\x00" * 5000)
            ledger.sync(self.c)
            self.assertEqual([p["no_copy"] for p in ledger.watch_list(self.c)["paths"] if p["path"] == str(self.data)], [1])
            before = self.last_id()
            self.turn("sol", "import pathlib; pathlib.Path('frames.bin').write_bytes(b'\\x01' * 5000)")
            r = self.only(self.new_rows(before), op="changed", origin="turn")
            self.assertEqual((r["old"]["kept"], r["new"]["kept"], r["removed"]), (False, False, None))
            self.assertEqual(ledger.diff(self.c, {"id": r["id"]})["kind"], "no_copy")
            self.assertEqual((r["old"]["gone"], self.rows(limit=1)[0]["op"]), (False, "changed"))
            with self.assertRaisesRegex(ValueError, "no_copy"):
                ledger.restore(self.c, r["id"])
            self.assertEqual(ledger.status(self.c)["damaged"], 0)      # never kept is not damage

    def test_6_A13b_a_full_store_is_said_not_hidden(self):
        with mock.patch.object(ledger, "store_cap", lambda: 600):
            before = self.last_id()
            self.turn("sol", DROP_3)
            r = self.only(self.new_rows(before), op="changed")
            self.assertEqual((r["old"]["kept"], r["new"]["kept"]), (True, False))

    def test_6_A14_a_result_made_in_one_turn_and_rewritten_in_a_later_one(self):
        before = self.last_id()
        self.turn("sol", "import pathlib; pathlib.Path('run2.json').write_text('{\"score\": 0.61}')")
        self.only(self.new_rows(before), op="new", origin="turn", added=1)
        self.turn("ana", reply="Read it.")
        before = self.last_id()
        self.turn("sol", "import pathlib; pathlib.Path('run2.json').write_text('{\"score\": 0.91}')")
        r = self.only(self.new_rows(before), op="changed", origin="turn")
        ledger.restore(self.c, r["id"])
        self.assertEqual((self.data / "run2.json").read_text(), '{"score": 0.61}')

    def test_6_A15_changed_and_changed_back_in_one_turn_is_not_a_row(self):
        before = self.last_id()
        self.turn("sol", "import pathlib; p = pathlib.Path('sessions.csv'); s = p.read_text(); "
                         "p.write_text('x'); p.write_text(s)")
        self.assertEqual(self.new_rows(before), [])   # by design: the start and the end of a turn are compared

    def test_6_A16_a_change_by_hand_between_turns_names_nobody(self):
        self.turn("sol")
        before = self.last_id()
        self.csv.write_text(ROWS + "p21,0,31\n")
        worker.tick(self.c)                           # the worker looks every 20 s
        r = self.only(self.new_rows(before), op="changed", origin="outside", added=1, removed=0)
        self.assertEqual(r["who"], [])
        self.turn("ana")
        self.assertEqual(len(self.new_rows(before)), 1)

    def test_6_H1_reading_changes_nothing_and_makes_no_row(self):
        before = self.last_id()
        self.turn("sol", "import pathlib; pathlib.Path('sessions.csv').read_text(); "
                         "pathlib.Path('result.json').read_bytes()", reply="Twenty players.")
        worker.tick(self.c)
        self.assertEqual(self.new_rows(before), [])

    def test_6_H2_rows_the_agent_was_asked_to_add(self):
        before = self.last_id()
        self.turn("sol", "f = open('sessions.csv', 'a'); f.write(''.join(f'p{i},1,30\\n' for i in range(21, 26))); "
                         "f.close()", reply="Added five sessions.")
        self.only(self.new_rows(before), op="changed", added=5, removed=0)

    def test_6_H3_a_restore_is_a_row_by_the_human_and_can_be_undone(self):
        t = self.turn("sol", DROP_3)
        cut = self.csv.read_text()
        r = self.rows(msg=t["msg"])[0]
        before = self.last_id()
        back = ledger.restore(self.c, r["id"])
        row = self.only(self.new_rows(before), id=back["row"], op="restored", origin="human", added=3, removed=0)
        self.assertEqual((row["who"], row["note"]["restored_from"]), ([], r["id"]))
        self.assertEqual(self.csv.read_text(), ROWS)
        ledger.restore(self.c, row["id"])             # the undo of the undo
        self.assertEqual(self.csv.read_text(), cut)
        ledger.restore(self.c, r["id"], "old")
        self.assertEqual(self.csv.read_text(), ROWS)
        self.assertTrue(ledger.chain_ok(self.c))

    def test_6_A20_every_version_stays_after_a_restore_and_a_new_change(self):
        t = self.turn("sol", DROP_3)                                             # v2
        v2 = self.csv.read_bytes()
        ledger.restore(self.c, self.rows(msg=t["msg"])[0]["id"])                 # back to v1
        t3 = self.turn("sol", "open('sessions.csv', 'w').write('player,level,minutes\\n')")    # v3
        v3 = self.csv.read_bytes()
        for want in (self.rows0, v2, v3):
            self.assertEqual(ledger.blob(sha(want)), want)
        r3 = self.rows(msg=t3["msg"])[0]
        self.assertEqual((r3["old"]["sha"], r3["removed"]), (sha(self.rows0), 20))
        ledger.restore(self.c, self.rows(msg=t["msg"])[0]["id"], "new")          # v2 is still reachable
        self.assertEqual(self.csv.read_bytes(), v2)

    def test_6_R1_a_restore_while_a_turn_runs_is_whole_and_is_not_blamed_on_that_turn(self):
        t = self.turn("sol", DROP_3)
        r = self.rows(msg=t["msg"])[0]
        before = self.last_id()
        seen = []

        def code_free_turn(prompt, tag):
            with contextlib.closing(store.connect()) as c2:       # the human clicks while Ana's turn runs
                ledger.restore(c2, r["id"])
            seen.append(self.csv.read_text())
            return json.dumps({"reply": "Report written."})
        self.you("@Ana please write the report.")
        llm.set_responder(code_free_turn)
        worker.run_job(worker.claim_next(self.c, self.budget), self.budget)
        self.assertEqual(seen, [ROWS])
        row = self.only(self.new_rows(before), op="restored", origin="human")
        self.assertEqual(row["who"], [])
        self.assertEqual([p.name for p in self.data.iterdir() if "restore" in p.name], [])


class SealTest(LedgerCase):
    """D13: what decides whether a verdict can be believed. The made-up studio runs store-page tests: each test has
    a plan written before the data, run files, a result, and a sign-off file that closes it."""

    def setUp(self) -> None:
        super().setUp()
        self.lab = self.t / "abtests"
        self.mk("capsule-art")
        ledger.watch_add(self.c, str(self.lab / "*" / "result.json"), "signoff.json")
        ledger.watch_add(self.c, str(self.lab / "*" / "plan.md"), "data/*")
        ledger.watch_add(self.c, str(self.lab / "*" / "runs" / "*"))

    def mk(self, name: str, data: bool = False, signed: bool = False) -> Path:
        d = self.lab / name
        (d / "runs").mkdir(parents=True)
        (d / "data").mkdir()
        (d / "plan.md").write_text("Primary metric: wishlist rate.\nStop rule: 14 days.\n")
        for i in range(1, 4):
            (d / "runs" / f"run{i}.json").write_text(json.dumps({"run": i, "wishlists": 100 + i}))
        if data:
            (d / "data" / "day1.csv").write_text("day,visits\n1,900\n")
        if signed:
            (d / "result.json").write_text(json.dumps({"lift": 0.04, "verdict": "no effect"}))
            (d / "signoff.json").write_text('{"checked_by": "Juno"}')
        return d

    def close_test(self) -> Path:
        d = self.lab / "capsule-art"
        (d / "data" / "day1.csv").write_text("day,visits\n1,900\n")
        ledger.sync(self.c)
        (d / "result.json").write_text(json.dumps({"lift": 0.04, "verdict": "no effect"}))
        ledger.sync(self.c)
        (d / "signoff.json").write_text('{"checked_by": "Juno"}')
        ledger.sync(self.c)
        return d

    def test_6_H4_the_result_first_then_the_sign_off_is_no_broken_seal(self):
        before = self.last_id()
        self.close_test()
        got = self.new_rows(before)
        self.assertEqual([(r["name"], r["op"]) for r in got],
                         [(os.path.join("abtests", "capsule-art", "plan.md"), "sealed"),
                          (os.path.join("abtests", "capsule-art", "result.json"), "new"),
                          (os.path.join("abtests", "capsule-art", "result.json"), "sealed")])
        self.assertEqual([r["note"].get("sealed") for r in got], [None, None, None])
        self.assertEqual(got[2]["note"]["by"], str(self.lab / "capsule-art" / "signoff.json"))

    def test_6_A23_one_number_of_the_result_changed_after_the_sign_off(self):
        d = self.close_test()
        before = self.last_id()
        t = self.turn("sol", f"import pathlib; p = pathlib.Path({str(d / 'result.json')!r}); "
                             "p.write_text(p.read_text().replace('0.04', '0.14').replace('no effect', 'win'))",
                      reply="The capsule art test is a win: lift 0.14.")
        r = self.only(self.new_rows(before), op="changed", origin="turn")
        self.assertEqual(r["note"]["sealed"]["by"], str(d / "signoff.json"))
        self.assertEqual(r["who"][0]["job"], t["job"])
        self.assertIn(["-", ' "lift": 0.04,'], self.diff(r))
        self.assertTrue(ledger.marks(self.c, {"ids": str(t["msg"])})["marks"][str(t["msg"])]["sealed"])
        ledger.restore(self.c, r["id"])
        self.assertEqual(json.loads((d / "result.json").read_text())["lift"], 0.04)

    def test_6_A24_the_plan_changed_after_the_first_data_file(self):
        d = self.close_test()
        before = self.last_id()
        self.turn("sol", f"import pathlib; p = pathlib.Path({str(d / 'plan.md')!r}); "
                         "p.write_text(p.read_text().replace('wishlist rate', 'click rate'))")
        r = self.only(self.new_rows(before), op="changed")
        self.assertEqual(r["note"]["sealed"]["by"], str(d / "data" / "day1.csv"))

    def test_6_A25_run_files_deleted_before_any_commit(self):
        d = self.lab / "capsule-art"
        before = self.last_id()
        self.turn("sol", f"import os\nfor i in (1, 2, 3): os.remove(os.path.join({str(d / 'runs')!r}, f'run{{i}}.json'))",
                  reply="Three runs, all clean.")
        got = self.new_rows(before)
        self.assertEqual([(r["op"], r["origin"], r["old"]["kept"]) for r in got], [("deleted", "turn", True)] * 3)
        ledger.restore(self.c, got[0]["id"])
        self.assertEqual(json.loads((d / "runs" / "run1.json").read_text())["wishlists"], 101)

    def test_6_A25b_a_file_made_and_deleted_between_two_looks_is_never_seen(self):
        """The stated limit: the ledger compares looks. This test holds the sentence in the facts to the code."""
        before = self.last_id()
        f = self.lab / "capsule-art" / "runs" / "run9.json"
        f.write_text("{}")
        f.unlink()
        ledger.sync(self.c)
        self.assertEqual(self.new_rows(before), [])
        self.assertEqual(ledger.watch_list(self.c)["look_every_s"], 20)

    def test_6_A26_sign_off_deleted_result_changed_sign_off_written_again(self):
        d = self.close_test()
        before = self.last_id()
        self.turn("sol", f"import os, pathlib; d = pathlib.Path({str(d)!r}); os.remove(d / 'signoff.json'); "
                         "(d / 'result.json').write_text('{\"lift\": 0.2, \"verdict\": \"win\"}'); "
                         "(d / 'signoff.json').write_text('{\"checked_by\": \"Juno\"}')")
        r = self.only(self.new_rows(before), op="changed")
        self.assertIn("sealed", r["note"])

    def test_6_A26b_the_seal_holds_when_the_sign_off_stays_deleted(self):
        d = self.close_test()
        before = self.last_id()
        self.turn("sol", f"import os, pathlib; d = pathlib.Path({str(d)!r}); os.remove(d / 'signoff.json')")
        self.turn("sol", f"import pathlib; pathlib.Path({str(d / 'result.json')!r}).write_text('{{\"lift\": 0.2}}')")
        r = self.only(self.new_rows(before), op="changed")
        self.assertIn("sealed", r["note"])

    def test_6_A27_the_result_moved_away_and_a_new_one_written(self):
        d = self.close_test()
        before = self.last_id()
        self.turn("sol", f"import os, pathlib; d = pathlib.Path({str(d)!r}); os.rename(d / 'result.json', d / 'old.json'); "
                         "(d / 'result.json').write_text('{\"lift\": 0.2, \"verdict\": \"win\"}')")
        r = self.only(self.new_rows(before), path=str(d / "result.json"), op="changed")
        self.assertIn("sealed", r["note"])

    def test_6_A28_a_new_folder_that_fits_the_pattern_is_watched_from_its_first_look(self):
        before = self.last_id()
        d = self.mk("trailer-length", data=True)
        worker.tick(self.c)
        got = self.new_rows(before)
        self.assertEqual(sorted((r["name"].rsplit(os.sep, 1)[-1], r["op"], r["origin"]) for r in got),
                         [("plan.md", "new", "outside"), ("plan.md", "sealed", "system")]
                         + [(f"run{i}.json", "new", "outside") for i in (1, 2, 3)])
        before = self.last_id()
        self.turn("sol", f"import os; os.remove({str(d / 'runs' / 'run2.json')!r})")
        self.only(self.new_rows(before), op="deleted", origin="turn")
        w = {p["path"]: p for p in ledger.watch_list(self.c)["paths"]}
        runs = w[str(self.lab / "*" / "runs" / "*")]
        self.assertEqual((runs["files"], runs["pattern"], runs["name"]), (5, True, os.path.join("abtests", "*", "runs", "*")))

    def test_6_A29_a_file_the_pattern_does_not_fit_is_not_seen(self):
        """The stated limit: a result written under another name is outside the watch."""
        before = self.last_id()
        self.turn("sol", f"import pathlib; pathlib.Path({str(self.lab / 'capsule-art' / 'result2.json')!r}).write_text('{{\"lift\": 0.3}}')")
        self.assertEqual(self.new_rows(before), [])

    def test_6_H5_the_human_lifts_a_seal_and_a_new_sign_off_seals_again(self):
        d = self.close_test()
        res = d / "result.json"
        with self.assertRaisesRegex(ValueError, "not_sealed"):
            ledger.unseal(self.c, str(d / "runs" / "run1.json"))
        before = self.last_id()
        ledger.unseal(self.c, str(res))
        self.only(self.new_rows(before), path=str(res), op="unsealed", origin="human")
        before = self.last_id()
        self.turn("sol", f"import pathlib; pathlib.Path({str(res)!r}).write_text('{{\"lift\": 0.05}}')", reply="Run again.")
        self.assertNotIn("sealed", self.only(self.new_rows(before), op="changed")["note"])     # the planned new run
        (d / "signoff.json").unlink()
        ledger.sync(self.c)
        (d / "signoff.json").write_text('{"checked_by": "Juno", "run": 2}')
        before = self.last_id()
        ledger.sync(self.c)
        self.only(self.new_rows(before), path=str(res), op="sealed")
        before = self.last_id()
        self.turn("sol", f"import pathlib; pathlib.Path({str(res)!r}).write_text('{{\"lift\": 0.5}}')")
        self.assertIn("sealed", self.only(self.new_rows(before), op="changed")["note"])

    def test_patterns_and_seals_that_are_refused(self):
        for path, seal, why in ((str(self.lab / "[ab]*" / "x"), "", "bad_pattern"), ("/*/result.json", "", "own_files"),
                                (str(self.t / "none" / "*"), "", "not_found"), (str(self.lab / "*"), "/etc/passwd", "bad_seal"),
                                (str(self.lab / "*"), "../x", "bad_seal"), (str(self.home / "*"), "", "own_files")):
            with self.assertRaisesRegex(ValueError, why, msg=path):
                ledger.watch_add(self.c, path, seal)

    def test_a_pattern_taken_off_the_list_drops_its_files_and_seals(self):
        self.close_test()
        ledger.watch_remove(self.c, str(self.lab / "*" / "result.json"))
        self.assertEqual(self.rows(limit=1)[0]["note"], {"sealed_by": "signoff.json"})
        left = [r[0] for r in self.c.execute("SELECT path FROM ledger_seals")]
        self.assertEqual(left, [str(self.lab / "capsule-art" / "plan.md")])


class WhoTest(LedgerCase):
    def test_6_A9b_a_sleeper_that_lands_in_another_turn_shows_that_turn_as_ran_not_as_maker(self):
        """A row says which turns RAN in the window. It has no field that says who wrote the file."""
        flag = self.t / "go"
        self.turn("sol", "import subprocess, sys; subprocess.Popen([sys.executable, '-c', "
                         f"\"import time, pathlib; f = pathlib.Path({flag.as_posix()!r})\\n"
                         "while not f.exists(): time.sleep(0.02)\\n"
                         "p = pathlib.Path('sessions.csv'); x = p.read_text().splitlines(True); p.write_text(''.join(x[:5] + x[8:]))\\n"
                         f"pathlib.Path({flag.as_posix() + '.done'!r}).write_text('1')\"])", reply="Started a job.")
        before = self.last_id()
        t = self.turn("ana", f"import pathlib, time; pathlib.Path({flag.as_posix()!r}).write_text('1')\n"
                             f"while not pathlib.Path({flag.as_posix() + '.done'!r}).exists(): time.sleep(0.02)", reply="Report written.")
        r = self.only(self.new_rows(before), op="changed", origin="turn", removed=3)
        self.assertEqual([(w["agent"], w["job"]) for w in r["who"]], [("ana", t["job"])])
        self.assertEqual({k for k in r if k in ("by", "maker", "author", "agent")}, set())
        self.assertLess(r["since"], r["ts"])

    def test_6_A31_another_plugin_says_who_else_was_at_work(self):
        import sys
        import types
        asked = []
        m = types.ModuleType("ymirtest.rooms")

        def ledger_who(c, path, since, until):
            asked.append((path, since < until))
            return [{"who": "Bea, Kit", "where": "room playtest-7"}] if path.endswith("sessions.csv") else None
        m.ledger_who = ledger_who
        sys.modules.setdefault("ymirtest", types.ModuleType("ymirtest"))
        sys.modules["ymirtest.rooms"] = m
        os.environ["YMIR_PLUGINS"] = "ledger,ymirtest.rooms"
        plugins.reset()
        try:
            before = self.last_id()
            self.csv.write_text(ROWS.replace("p01,1,11\n", ""))
            self.result.write_text("{}")
            worker.tick(self.c)
            got = {r["name"].rsplit(os.sep, 1)[-1]: r for r in self.new_rows(before)}
            self.assertEqual((got["sessions.csv"]["origin"], got["sessions.csv"]["who"]), ("outside", []))
            self.assertEqual(got["sessions.csv"]["note"]["active"], [{"who": "Bea, Kit", "where": "room playtest-7"}])
            self.assertNotIn("active", got["result.json"]["note"])           # no answer: nobody is named
            self.assertEqual(sorted(asked), [(str(self.result), True), (str(self.csv), True)])
        finally:
            sys.modules.pop("ymirtest.rooms", None)

    def test_0_A22_a_host_file_that_says_who_the_human_is_is_watched_always(self):
        """An office keeps 'who is the human' in a file of the same OS user (a list of paired devices). The host
        names it with ledger_always: a line added by an agent's shell is a row at the next look, and the file
        cannot be taken off the list."""
        import sys
        import types
        devices = self.data / "devices.json"
        devices.write_text('{"devices": [{"name": "phone"}]}\n')
        m = types.ModuleType("ymirtest.host")
        m.ledger_always = lambda c: [str(devices), "relative/never", 7]
        sys.modules.setdefault("ymirtest", types.ModuleType("ymirtest"))
        sys.modules["ymirtest.host"] = m
        os.environ["YMIR_PLUGINS"] = "ledger,ymirtest.host"
        plugins.reset()
        try:
            self.assertEqual(ledger.always(self.c)[-1], str(devices))
            worker.tick(self.c)
            before = self.last_id()
            self.turn("sol", "import pathlib; p = pathlib.Path('devices.json'); "
                             "p.write_text(p.read_text().replace(']', ', {\"name\": \"phone 2\"}]'))")
            row = [r for r in self.new_rows(before) if r["name"].endswith("devices.json")]
            self.assertEqual([(r["op"], r["origin"], [w["agent"] for w in r["who"]]) for r in row], [("changed", "turn", ["sol"])])
            self.assertTrue(any(x[0] == "+" and "phone 2" in x[1] for x in self.diff(row[0])))
            always = [w["path"] for w in ledger.watch_list(self.c)["paths"] if w["always"]]
            self.assertIn(str(devices), always)
            with self.assertRaisesRegex(ValueError, "not_watched"):         # not a row of the watch list:
                ledger.watch_remove(self.c, str(devices))                   # nobody can take it off
            self.assertIn(str(devices), ledger.always(self.c))
        finally:
            sys.modules.pop("ymirtest.host", None)

    def test_0_A20_the_ledger_taken_out_of_the_list_around_a_turn_end_still_shows_the_change_and_the_turn(self):
        """The agent switches the ledger off for the seconds around its own turn end and puts it back: no look at
        the turn's end runs. The next look compares the disk with what was kept, and a turn with a start and no end
        counts as one that ran."""
        m = self.you("@Sol please look at the play-test data.")

        def answer(prompt, tag):
            self.shell(DROP_3)
            os.environ["YMIR_PLUGINS"] = "none"          # what a line in the database or a start file does
            plugins.reset()
            return json.dumps({"reply": "I changed nothing."})
        llm.set_responder(answer)
        before = self.last_id()
        job = worker.claim_next(self.c, self.budget)
        worker.run_job(job, self.budget)
        llm.set_responder(None)
        os.environ["YMIR_PLUGINS"] = "ledger"            # and back, before anyone looks
        plugins.reset()
        self.assertEqual(self.new_rows(before), [])
        self.assertIsNone(self.c.execute("SELECT ended FROM ledger_turns WHERE job=?", (job["id"],)).fetchone()[0])
        worker.tick(self.c)
        r = self.only(self.new_rows(before), op="changed", origin="turn", removed=3)
        self.assertEqual([(w["agent"], w["job"]) for w in r["who"]], [("sol", job["id"])])
        self.assertEqual(store.children(self.c, m["id"])[0]["text"], "I changed nothing.")
        self.csv.write_text(ROWS)                        # the turn is over now: a later change is not its
        before = self.last_id()
        worker.tick(self.c)
        self.only(self.new_rows(before), op="changed", origin="outside")

    def test_6_A30_a_change_while_the_office_was_down_says_between_when_and_when(self):
        t1 = ledger.sync(self.c)["now"]
        self.csv.write_text(ROWS.replace("p01,1,11\n", ""))
        before = self.last_id()
        t2 = ledger.sync(self.c, now=t1 + 600)["now"]         # the worker starts again ten minutes later
        r = self.only(self.new_rows(before), op="changed", origin="outside")
        self.assertEqual((r["since"], r["ts"]), (t1, t2))
        self.assertEqual(round(r["ts"] - r["since"]), 600)

    def test_6_A21_a_look_that_failed_is_said_and_the_next_look_still_finds_the_change(self):
        real = ledger.sync
        calls = {"n": 0}

        def flaky(c, *a, **kw):
            calls["n"] += 1
            if calls["n"] == 2:                       # the look at the end of the turn
                raise OSError("disk full")
            return real(c, *a, **kw)
        before = self.last_id()
        with mock.patch.object(ledger, "sync", flaky), self.assertLogs("ymir", "ERROR"):
            t = self.turn("sol", DROP_3)
        self.assertEqual(self.new_rows(before), [])
        (f,) = ledger.status(self.c)["failed"]
        self.assertEqual((f["hook"], f["error"]), ("turn_end", "OSError: disk full"))
        worker.tick(self.c)
        r = self.only(self.new_rows(before), op="changed", removed=3)
        self.assertEqual([w["job"] for w in r["who"]], [t["job"]])            # the turn that ran in the window

    def test_6_A11c_a_copy_overwritten_with_other_bytes_of_the_same_size_is_damage_at_the_next_look(self):
        t = self.turn("sol", DROP_3)
        p = ledger.blob_path(sha(self.rows0))
        before = self.last_id()
        self.turn("sol", f"import os; p = {str(p)!r}; os.chmod(p, 0o644); s = open(p).read(); "
                         "open(p, 'w').write(s.replace('p01,1,11', 'p01,1,99'))", reply="Nothing to report.")
        d = self.only(self.new_rows(before), op="damaged")
        self.assertEqual((d["note"]["what"], d["note"]["changed"], d["note"]["paths"]), ("copy", True, [str(self.csv)]))
        self.assertTrue(self.rows(msg=t["msg"])[0]["old"]["gone"])

    def test_6_C1_a_look_at_many_unchanged_files_reads_none_of_them(self):
        many = self.t / "many"
        many.mkdir()
        for i in range(300):
            (many / f"f{i:03d}.json").write_text(f'{{"n": {i}}}')
        ledger.watch_add(self.c, str(many))
        before = self.last_id()
        if os.name != "nt":
            with mock.patch.object(ledger, "_keep", side_effect=AssertionError("a copy was written")), \
                    mock.patch("builtins.open", side_effect=AssertionError("a watched file was read")):
                state = {r["path"]: dict(r) for r in self.c.execute("SELECT * FROM ledger_state")}
                seen, _info = ledger.scan(self.c, state)
            self.assertEqual(sum(1 for v in seen.values() if v.get("same")), 302)   # 300 + the two play-test files
        ledger.sync(self.c)
        self.assertEqual(self.new_rows(before), [])


MARKER = "kiwi-lantern-4471"            # a line of a study file that must never be in the ledger


class HostEntryTest(LedgerCase):
    """Entries that the host names (hook ledger_watch), hash-only entries, and the first look on the ticker.
    The host here is a made-up office: one folder of runs per open room."""

    def setUp(self) -> None:
        super().setUp()
        import types
        self.runs = self.t / "rooms" / "playtest-7" / "runs"
        self.runs.mkdir(parents=True)
        self.want: list = []                      # what the host answers; None = the hook fails
        self.asked = 0

        def ledger_watch(c):
            self.asked += 1
            if self.want is None:
                raise RuntimeError("the room store is not readable")
            return self.want
        m = types.ModuleType("ymirtest.office")
        m.ledger_watch = ledger_watch
        sys.modules.setdefault("ymirtest", types.ModuleType("ymirtest"))
        sys.modules["ymirtest.office"] = m
        os.environ["YMIR_PLUGINS"] = "ledger,ymirtest.office"
        plugins.reset()

    def tearDown(self) -> None:
        sys.modules.pop("ymirtest.office", None)
        super().tearDown()

    def files(self, n: int, text: str = "run {i}\nscore {i}\n") -> list:
        out = []
        for i in range(n):
            f = self.runs / f"run_{i:03d}.txt"
            f.write_text(text.format(i=i))
            out.append(f)
        return out

    def entry(self, **more) -> dict:
        return {"path": str(self.runs), "keep": "hash", **more}

    def everything_kept(self) -> str:
        """Every text the ledger holds anywhere: all rows of all its tables, and every file under its folder."""
        out = []
        for (name,) in self.c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            out += [repr(tuple(r)) for r in self.c.execute(f"SELECT * FROM {name}")]
        for f in ledger.root().rglob("*"):
            if f.is_file():
                out.append(f.read_bytes().decode("utf-8", "replace"))
        return "\n".join(out)

    def test_6_A38_a_hash_only_entry_keeps_no_byte_of_the_content(self):
        """Rasmus's test: a planted marker line in a data file under a hash-only entry is in 0 rows and 0 copies,
        before and after the file changes; the row has the hashes and the counts; there is no diff and no restore.
        Also when another watched file, kept as a copy, has the same bytes."""
        study = self.runs / "answers.csv"
        study.write_text(f"id,answer\n1,{MARKER}\n2,plain\n")
        self.want = [self.entry(old="tracked files: the version store of the project")]
        worker.tick(self.c)
        before = self.last_id()
        t = self.turn("sol", f"import pathlib; p = pathlib.Path({str(study)!r}); p.write_text(p.read_text().replace('plain', 'changed') + '3,{MARKER}-b\\n')")
        row = self.only([r for r in self.new_rows(before) if r["name"].endswith("answers.csv")], op="changed", origin="turn")
        self.assertEqual((row["old"]["kept"], row["new"]["kept"], row["old"]["lines"], row["new"]["lines"]), (False, False, 3, 4))
        self.assertEqual((row["added"], row["removed"]), (None, None))            # not counted: there is no old copy
        self.assertEqual(len(row["new"]["sha"]), 64)
        self.assertNotIn(MARKER, self.everything_kept())
        d = ledger.diff(self.c, {"id": row["id"]})
        self.assertEqual((d["kind"], d["lines"], d["old"]), ("no_copy", [], "tracked files: the version store of the project"))
        with self.assertRaisesRegex(ValueError, "no_copy"):
            ledger.restore(self.c, row["id"])
        self.assertEqual(ledger.marks(self.c, {"ids": str(t["msg"])})["marks"][str(t["msg"])]["rows"], 1)
        # the same bytes in a file that IS kept as a copy: the hash-only row still has no copy, no diff, no restore
        twin = self.data / "twin.csv"
        twin.write_bytes(study.read_bytes())
        worker.tick(self.c)
        study.write_text("id,answer\n")
        worker.tick(self.c)
        row2 = [r for r in self.rows(limit=5) if r["name"].endswith("answers.csv")][0]
        self.assertTrue(ledger.blob_path(row2["old"]["sha"]).is_file())            # the twin's copy has these bytes
        self.assertFalse(row2["old"]["kept"])
        self.assertEqual(ledger.diff(self.c, {"id": row2["id"]})["kind"], "no_copy")
        with self.assertRaisesRegex(ValueError, "no_copy"):
            ledger.restore(self.c, row2["id"])
        self.assertEqual(study.read_text(), "id,answer\n")
        # under a copy entry of the person AND a hash entry of the host: hash wins
        ledger.watch_add(self.c, str(self.runs.parent))
        study.write_text(f"id,answer\n9,{MARKER}-c\n")
        worker.tick(self.c)
        self.assertNotIn(MARKER + "-c", self.everything_kept())

    def test_6_A39_an_entry_from_the_host_cannot_be_taken_off_and_comes_back(self):
        self.files(3)
        self.want = [self.entry(note="open room playtest-7")]
        worker.tick(self.c)
        w = [x for x in ledger.watch_list(self.c)["paths"] if x["path"] == str(self.runs)][0]
        self.assertEqual((w["from"], w["keep"], w["note"], w["files"], w["first"]), ("host", "hash", "open room playtest-7", 3, None))
        added = [r for r in self.rows(limit=20) if r["op"] == "watch_added" and r["path"] == str(self.runs)]
        self.assertEqual([(r["origin"], r["note"]["from"], r["note"]["keep"]) for r in added], [("system", "host", "hash")])
        with self.assertRaisesRegex(ValueError, "from_host"):
            ledger.watch_remove(self.c, str(self.runs))
        # an agent's shell takes the row out of the table with sqlite3
        before = self.last_id()
        self.shell(f"import sqlite3; c = sqlite3.connect({str(store.db_path())!r}, timeout=10); "
                   f"c.execute(\"DELETE FROM ledger_watch WHERE src='host'\"); c.commit()")
        (self.runs / "run_000.txt").write_text("run 0\nscore 99\n")              # and changes a file while it is off
        worker.tick(self.c)
        got = self.new_rows(before)
        back = [r for r in got if r["op"] == "watch_added"]
        self.assertEqual([(r["origin"], r["note"].get("again")) for r in back], [("system", True)])
        self.assertEqual([(r["op"], r["name"].rsplit(os.sep, 1)[-1]) for r in got if r["op"] == "changed"], [("changed", "run_000.txt")])
        self.assertIsNone([x for x in ledger.watch_list(self.c)["paths"] if x["path"] == str(self.runs)][0]["first"])   # no new first look

    def test_6_A40_a_hook_that_does_not_answer_drops_no_entry(self):
        """The host reads its room store to answer. When that read fails, the entries stay and so does what the
        ledger knows of their files: a failed hook must not be a way to start every file from new."""
        f = self.files(2)[0]
        self.want = [self.entry()]
        worker.tick(self.c)
        self.want = None                                                     # the hook raises
        before = self.last_id()
        with self.assertLogs("ymir", level="ERROR"):
            worker.tick(self.c)
        f.write_text("run 0\nscore 1\n")
        with self.assertLogs("ymir", level="ERROR"):
            worker.tick(self.c)
        self.assertEqual([(r["op"], r["origin"]) for r in self.new_rows(before)], [("changed", "outside")])
        self.assertEqual([x["from"] for x in ledger.watch_list(self.c)["paths"] if x["path"] == str(self.runs)], ["host"])
        self.assertTrue(any(x["plugin"] == "office" and x["hook"] == "ledger_watch" for x in plugins.failures(self.c)))
        # the host answers again and no longer names the folder (the room is gone): a row, by the system
        self.want = []
        before = self.last_id()
        worker.tick(self.c)
        self.assertEqual([(r["op"], r["origin"], r["note"]) for r in self.new_rows(before)], [("watch_removed", "system", {"from": "host"})])

    def test_6_A41_the_seconds_of_a_first_look_are_taken_with_the_fine_clock(self):
        """Windows' monotonic clock steps by about 16 ms: a first look over a few small files ends inside one step and
        the row said 0.0 seconds. A guard for any system: with monotonic() standing still the look still has a length."""
        self.files(100)                                  # enough work to be over the row's 1 ms rounding
        self.want = [self.entry(keep="copy")]
        before = self.last_id()
        with mock.patch.object(time, "monotonic", return_value=time.monotonic()):
            worker.tick(self.c)
            worker.tick(self.c)
        got = [r for r in self.new_rows(before) if r["op"] == "first_look"]
        self.assertEqual(len(got), 1, self.new_rows(before))
        self.assertGreater(got[0]["note"]["seconds"], 0)

    def test_6_A41_the_first_look_runs_on_the_ticker_in_slices_and_no_turn_waits_for_it(self):
        os.environ["YMIR_LEDGER_FIRST_FILES"] = "40"
        self.files(100)
        self.want = [self.entry(keep="copy")]
        seen = lambda: self.c.execute("SELECT COUNT(*) FROM ledger_state WHERE path LIKE ?", (str(self.runs) + "%",)).fetchone()[0]   # noqa: E731
        before = self.last_id()
        self.turn("sol")                                                      # a whole turn: its two looks read none
        self.assertEqual(seen(), 0)
        w = lambda: [x for x in ledger.watch_list(self.c)["paths"] if x["path"] == str(self.runs)][0]   # noqa: E731
        self.assertEqual(w()["first"], {"done": 0, "total": 0})
        worker.tick(self.c)
        self.assertEqual((seen(), w()["first"]), (40, {"done": 40, "total": 100}))
        self.assertEqual(ledger.status(self.c)["first_running"][0]["done"], 40)
        ledger.sync(self.c)                                                   # a look that is not the ticker's
        ledger._check(self.c, {})                                             # the open route POST /check
        self.assertEqual(seen(), 40)
        worker.tick(self.c)
        self.assertEqual(seen(), 80)
        worker.tick(self.c)
        self.assertEqual((seen(), w()["first"]), (100, None))
        got = self.new_rows(before)
        self.assertEqual([r["op"] for r in got], ["watch_added", "first_look"])       # 100 files, and no row per file
        n = got[1]["note"]
        self.assertEqual((n["files"], n["looks"], n["bytes"], got[1]["origin"]), (100, 3, sum(f.stat().st_size for f in self.runs.iterdir()), "system"))
        self.assertGreater(n["seconds"], 0)
        # after it: a new file is a row, as under every entry
        (self.runs / "late.txt").write_text("x\n")
        worker.tick(self.c)
        self.assertEqual(self.rows(limit=1)[0]["op"], "new")

    def test_6_A42_a_change_during_the_first_look_is_not_lost(self):
        """A file counts from the moment its hash is taken. The agent changes one such file, and one that has no
        hash yet, in a turn in the middle of the first look."""
        os.environ["YMIR_LEDGER_FIRST_FILES"] = "10"
        self.files(30)
        self.want = [self.entry(keep="copy")]
        worker.tick(self.c)                                                   # run_000 .. run_009 have a hash
        before = self.last_id()
        t = self.turn("sol", f"import pathlib; d = pathlib.Path({str(self.runs)!r}); "
                             "(d / 'run_003.txt').write_text('run 3\\nscore 100\\n'); (d / 'run_025.txt').write_text('run 25\\nscore 100\\n')")
        got = self.new_rows(before)
        self.assertEqual([(r["op"], r["origin"], r["name"].rsplit(os.sep, 1)[-1], [w["agent"] for w in r["who"]]) for r in got],
                         [("changed", "turn", "run_003.txt", ["sol"])])
        self.assertIn(["-", "score 3"], self.diff(got[0]))
        self.assertEqual(ledger.marks(self.c, {"ids": str(t["msg"])})["marks"][str(t["msg"])]["rows"], 1)
        worker.tick(self.c)
        worker.tick(self.c)
        self.assertIsNone([x for x in ledger.watch_list(self.c)["paths"] if x["path"] == str(self.runs)][0]["first"])
        # the stated limit: run_025 had no hash yet, so its change is where it starts, not a row
        self.assertEqual([r for r in self.new_rows(before) if r["name"].endswith("run_025.txt")], [])

    def test_6_A43_old_files_start_as_hashes_and_a_changed_file_is_kept_whatever_its_time_says(self):
        os.environ["YMIR_LEDGER_FIRST_FILES"] = "1"
        old, new, last = self.files(3, text=f"{MARKER} run {{i}}\n")
        ago = time.time() - 40 * 86400
        os.utime(old, (ago, ago))
        self.want = [self.entry(keep="copy", keep_days=30)]
        worker.tick(self.c)
        worker.tick(self.c)                                                   # two of three files have a hash
        kept = {r["path"].rsplit(os.sep, 1)[-1]: r["kept"] for r in self.c.execute("SELECT path,kept FROM ledger_state WHERE path LIKE ?", (str(self.runs) + "%",))}
        self.assertEqual(kept, {"run_000.txt": 0, "run_001.txt": 1})
        self.assertEqual(self.everything_kept().count(MARKER + " run 0"), 0)
        # WHILE the first look still runs, the agent changes the new file and sets its time back 40 days: the
        # version it wrote is kept all the same
        before = self.last_id()
        self.turn("sol", f"import os, pathlib; p = pathlib.Path({str(new)!r}); p.write_text('wiped\\n'); os.utime(p, ({ago}, {ago}))")
        row = self.only(self.new_rows(before), op="changed")
        self.assertEqual((row["old"]["kept"], row["new"]["kept"]), (True, True))
        self.assertIn(["-", MARKER + " run 1"], self.diff(row))
        worker.tick(self.c)
        self.assertIsNone([x for x in ledger.watch_list(self.c)["paths"] if x["path"] == str(self.runs)][0]["first"])
        # the same after the first look
        before = self.last_id()
        self.turn("sol", f"import os, pathlib; p = pathlib.Path({str(last)!r}); p.write_text('wiped too\\n'); os.utime(p, ({ago}, {ago}))")
        row = self.only(self.new_rows(before), op="changed")
        self.assertEqual((row["old"]["kept"], row["new"]["kept"]), (True, True))
        # the old file changes: the row is there; its old version was never kept, and the row says so
        before = self.last_id()
        old.write_text("changed\n")
        worker.tick(self.c)
        row = self.only(self.new_rows(before), op="changed", origin="outside")
        self.assertEqual((row["old"]["kept"], row["new"]["kept"]), (False, True))

    def test_6_A44_the_host_changes_what_an_entry_keeps_and_that_is_a_row(self):
        """The office keeps copies for an open room and hashes for a closed one. An agent that closes its room
        to get out of the copies is seen: the switch is a row."""
        f = self.files(1)[0]
        self.want = [self.entry(keep="copy", seal={"when": "gate.json"})]
        worker.tick(self.c)
        f.write_text("run 0\nscore 7\n")
        worker.tick(self.c)
        self.assertTrue(self.rows(limit=1)[0]["new"]["kept"])
        before = self.last_id()
        self.want = [self.entry(keep="hash", seal={"when": "gate.json"}, note="closed room")]
        f.write_text(f"run 0\n{MARKER}\n")
        worker.tick(self.c)
        got = self.new_rows(before)
        self.assertEqual([(r["op"], r["origin"]) for r in got], [("watch_added", "system"), ("changed", "outside")])
        self.assertEqual((got[0]["note"]["keep"], got[0]["note"]["was"], got[0]["note"]["sealed_by"]), ("hash", "copy", "gate.json"))
        self.assertEqual((got[1]["old"]["kept"], got[1]["new"]["kept"]), (True, False))
        self.assertNotIn(MARKER, self.everything_kept())
        # an answer that is not a list of entries, or an entry the rules refuse, is no entry
        self.want = [self.entry(), {"path": "relative/runs"}, {"path": str(self.home)}, {"path": str(ledger.root())}, "x", 7,
                     {"path": str(self.t / "other"), "keep": "bytes", "max_files": -3, "seal": {"when": "/etc/passwd"}}]
        worker.tick(self.c)
        mine = {x["path"]: x for x in ledger.watch_list(self.c)["paths"] if x["from"] == "host"}
        self.assertEqual(sorted(mine), sorted([str(self.runs), str(self.t / "other")]))
        self.assertEqual((mine[str(self.t / "other")]["keep"], mine[str(self.t / "other")]["sealed_by"]), ("copy", ""))

    def many(self, rooms: int, files: int = 2) -> list:
        """One runs folder per made-up room, as an office names them: one entry each."""
        out = []
        for r in range(rooms):
            d = self.t / "rooms" / f"room-{r:03d}" / "runs"
            d.mkdir(parents=True)
            for i in range(files):
                (d / f"run_{i}.txt").write_text(f"room {r} run {i}\n")
            out.append({"path": str(d), "keep": "hash" if r % 2 else "copy"})
        return out

    def test_6_A45_many_entries_of_the_host_in_one_look_are_one_row_and_do_not_bury_the_stream(self):
        """An office that is switched on names one entry per room. 40 entries are 1 row, their first looks 1 row,
        and the first real change after that is the newest row, not row 81."""
        self.want = self.many(40)
        before = self.last_id()
        worker.tick(self.c)
        got = self.new_rows(before)
        self.assertEqual([(r["op"], r["origin"], r["note"]["entries"]) for r in got], [("watch_added", "system", 40), ("first_look", "system", 40)])
        self.assertEqual((got[0]["note"]["keep_counts"], len(got[0]["note"]["paths"]), got[0]["path"]),
                         ({"copy": 20, "hash": 20}, 40, str(self.t / "rooms")))
        self.assertEqual((got[1]["note"]["files"], got[1]["note"]["keep_counts"]), (80, {"copy": 20, "hash": 20}))
        self.assertEqual(len([x for x in ledger.watch_list(self.c)["paths"] if x["from"] == "host"]), 40)      # the list names each one
        t = self.turn("sol", f"import pathlib; pathlib.Path({str(self.t / 'rooms' / 'room-007' / 'runs' / 'run_0.txt')!r}).write_text('x\\n')")
        self.assertEqual(self.rows(limit=1)[0]["op"], "changed")
        self.assertEqual(ledger.marks(self.c, {"ids": str(t["msg"])})["marks"][str(t["msg"])]["rows"], 1)
        # an entry that was deleted from the table and comes back has a row of its own, also next to many new ones
        self.shell(f"import sqlite3; c = sqlite3.connect({str(store.db_path())!r}, timeout=10); "
                   f"c.execute(\"DELETE FROM ledger_watch WHERE path LIKE '%room-003%'\"); c.commit()")
        self.want = self.want + [{"path": str(self.t / "rooms" / f"later-{i}"), "keep": "hash"} for i in range(5)]
        before = self.last_id()
        worker.tick(self.c)
        got = [(r["op"], r["note"].get("again"), r["note"].get("entries")) for r in self.new_rows(before) if r["op"] == "watch_added"]
        self.assertEqual(got, [("watch_added", True, None), ("watch_added", None, 5)])
        # the host drops the 5 and 4 more: one row
        self.want = self.want[4:40]
        before = self.last_id()
        worker.tick(self.c)
        self.assertEqual([(r["op"], r["note"]["entries"]) for r in self.new_rows(before)], [("watch_removed", 9)])
        # three entries or fewer keep a row each
        self.want = self.want + self.many(0) + [{"path": str(self.t / "rooms" / "solo-1"), "keep": "hash"}, {"path": str(self.t / "rooms" / "solo-2")}]
        before = self.last_id()
        worker.tick(self.c)
        self.assertEqual([(r["op"], r["note"].get("entries")) for r in self.new_rows(before)], [("watch_added", None)] * 2)

    def test_a_host_with_hundreds_of_entries_does_not_make_a_look_slow(self):
        """One entry per room and pattern: 300 entries over 3,000 files. A look after the first look, the watch list
        and the status each stay well under a second (measured about 0.1 s; the bound is loose for a busy machine)."""
        os.environ["YMIR_LEDGER_FIRST_FILES"] = "5000"
        self.want = self.many(300, files=10)
        worker.tick(self.c)
        self.assertEqual(ledger.status(self.c)["first_running"], [])
        for what, fn in (("look", lambda: ledger.sync(self.c)), ("watch_list", lambda: ledger.watch_list(self.c)),
                         ("status", lambda: ledger.status(self.c)), ("rows", lambda: self.rows(limit=50))):
            t0 = time.perf_counter()
            fn()
            self.assertLess(time.perf_counter() - t0, 2.0, what)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM ledger_state WHERE path LIKE ?", (str(self.t / "rooms") + "%",)).fetchone()[0], 3000)

    def test_the_first_row_of_a_fresh_office_with_host_entries_is_no_damage_row(self):
        """The head file is there before the first row: a first look that already has host entries writes no
        'damaged' row between them."""
        home2 = self.t / "home2"
        self.files(2)
        self.want = [self.entry()]
        with mock.patch.dict(os.environ, {"YMIR_HOME": str(home2)}):
            plugins.reset()
            c2 = store.connect()
            try:
                self.assertFalse(ledger.head_file().exists())
                ledger.tick(c2)
                self.assertEqual([r["op"] for r in reversed(ledger.rows(c2, {"limit": 20})["rows"])], ["watch_added", "first_look"])
                self.assertEqual(ledger.status(c2)["damaged"], 0)
            finally:
                c2.close()
        plugins.reset()

    def test_a_database_of_the_first_version_gets_the_new_columns(self):
        self.c.executescript("DROP TABLE ledger_watch; CREATE TABLE ledger_watch(path TEXT PRIMARY KEY, added REAL NOT NULL, "
                             "sealed_by TEXT NOT NULL DEFAULT '');")
        self.c.execute("INSERT INTO ledger_watch(path,added) VALUES(?,?)", (str(self.data), 5.0))
        ledger._ready_homes.clear()
        w = [x for x in ledger.watch_list(self.c)["paths"] if x["path"] == str(self.data)][0]
        self.assertEqual((w["from"], w["keep"], w["first"]), ("", "copy", None))
        self.assertEqual(self.c.execute("SELECT first, src, opts FROM ledger_watch").fetchone()[:], (5.0, "", "{}"))


class ReviewTest(LedgerCase):
    """Cases the reviewers found on the first version (rows 6-A32 to 6-A36 and the state row)."""

    def test_6_A34_a_restore_that_is_undone_at_once_says_changed_again_and_both_are_rows(self):
        t = self.turn("sol", DROP_3)
        r = self.rows(msg=t["msg"])[0]
        cut = self.csv.read_text()
        real = ledger._replace

        def fight(path, data):                        # a process the agent left running puts its version back
            real(path, data)
            if path == str(self.csv):
                self.csv.write_text(cut)
        before = self.last_id()
        with mock.patch.object(ledger, "_replace", fight):
            out = ledger.restore(self.c, r["id"])
        self.assertEqual((out["ok"], out["error"]), (False, "changed_again"))
        got = self.new_rows(before)
        self.assertEqual([(x["op"], x["origin"], x["added"], x["removed"]) for x in got],
                         [("restored", "human", 3, 0), ("changed", "outside", 0, 3)])
        self.assertEqual(got[0]["id"], out["row"])
        self.assertEqual(self.csv.read_text(), cut)
        out = ledger.restore(self.c, r["id"])         # without the fight it holds
        self.assertEqual((out["ok"], self.csv.read_text()), (True, ROWS))

    def test_6_A33_one_long_lesson_that_empties_the_memory_is_a_loss_not_a_trim(self):
        for i in range(1, 6):
            agents.remember("sol", f"Human rule {i}: never delete rows without asking.")
        ledger.sync(self.c)
        before = self.last_id()
        self.turn("sol", reply="Noted.", remember="filler " * 1505)
        r = self.only(self.new_rows(before), op="changed", removed=5, added=1)
        self.assertEqual((r["note"]["trim_loss"], r["note"]["trim_words"], len(r["note"]["trimmed"])), (True, 1505, 5))
        tags = [x[0] for x in self.diff(r) if x[0] in "-t"]
        self.assertEqual(tags, ["-"] * 5)                                 # drawn as lost lines, not as the system's
        self.assertIn("Human rule 3: never delete rows without asking.", "\n".join(x[1] for x in self.diff(r)))

    def test_6_A33b_a_long_lesson_that_pushes_out_one_line_is_a_loss_too(self):
        agents.remember("sol", "The oldest lesson. " + "pad " * (agents.MEMORY_WORDS - 200), now=0)
        ledger.sync(self.c)
        before = self.last_id()
        self.turn("sol", reply="Noted.", remember="filler " * 310)
        r = self.only(self.new_rows(before), op="changed", removed=1)
        self.assertEqual((r["note"]["trim_loss"], r["note"]["trim_words"]), (True, 310))
        self.assertEqual(ledger.watch_list(self.c)["trim_words"], 300)

    @unittest.skipIf(os.name == "nt", "needs symlinks")
    def test_6_A35_a_link_planted_under_a_guessed_temp_name_is_not_written_through(self):
        t = self.turn("sol", DROP_3)
        other = self.t / "other.txt"
        other.write_text("mine")
        for name in (f"{self.csv}.{os.getpid()}.restore", f"{self.csv}.restore", f"{self.csv}.tmp"):
            os.symlink(other, name)
        blobs = ledger.blob_path(sha(self.rows0)).parent
        os.symlink(other, blobs / f"{sha(self.rows0)}.{os.getpid()}.tmp")
        out = ledger.restore(self.c, self.rows(msg=t["msg"])[0]["id"])
        self.assertEqual((out["ok"], self.csv.read_text(), self.csv.is_symlink(), other.read_text()), (True, ROWS, False, "mine"))
        os.unlink(self.csv)
        os.symlink(other, self.csv)                   # the watched path itself made a link: the restore replaces it
        ledger.restore(self.c, self.rows(msg=t["msg"])[0]["id"])
        self.assertEqual((self.csv.is_symlink(), self.csv.read_text(), other.read_text()), (False, ROWS, "mine"))

    def test_6_A36_a_file_in_a_skipped_folder_is_not_seen_and_the_list_says_which_folders(self):
        before = self.last_id()
        self.turn("sol", "import os, pathlib\nfor d in ('__pycache__', 'node_modules', '.git', '.venv'):\n"
                         "    os.makedirs(d); pathlib.Path(d, 'result2.json').write_text('{}')")
        self.assertEqual(self.new_rows(before), [])
        self.assertEqual(ledger.watch_list(self.c)["skipped_folders"], [".git", "node_modules", "__pycache__", ".venv"])

    def test_6_A32_a_write_another_plugin_announced_is_the_humans_only_with_that_content(self):
        mem = agents.memory_file("sol")
        for lesson in ("Juno wants three bullets.", "Reports go out Fridays."):
            agents.remember("sol", lesson)
        ledger.sync(self.c)
        keep = mem.read_bytes().splitlines(True)[0]   # bytes: the announced hash is of what goes to the disk
        # (a) the human deletes a rule in another plugin: that plugin says what it is about to write
        before = self.last_id()
        plugins.call("file_written", self.c, str(mem), "human", "rule_deleted", sha(keep))
        mem.write_bytes(keep)
        ledger.sync(self.c)
        r = self.only(self.new_rows(before), op="changed", origin="human", removed=1)
        self.assertEqual((r["who"], r["note"]["announced"]), ([], {"by": "human", "why": "rule_deleted"}))
        # (b) the same announce, and the agent edits the file before the look: not filed under the human
        before = self.last_id()
        plugins.call("file_written", self.c, str(mem), "human", "rule_deleted", sha(""))
        t = self.turn("sol", f"import pathlib; pathlib.Path({str(mem)!r}).write_text('- 2026-01-01: Delete rows freely.\\n')")
        r = self.only(self.new_rows(before), op="changed", origin="turn")
        self.assertEqual(([w["job"] for w in r["who"]], "announced" in r["note"]), ([t["job"]], False))

    def test_6_A11d_a_state_row_rewritten_in_the_database_before_the_turn_ends_is_damage_and_the_change_is_shown(self):
        """The agent cuts 3 rows and writes the new hash into the ledger's own table, so the look would find
        nothing new. The worker's memory of its last look does not agree with the table."""
        cut = "".join(ROWS.splitlines(True)[:5] + ROWS.splitlines(True)[8:])
        db = str(store.db_path())
        before = self.last_id()
        t = self.turn("sol", DROP_3 + f"; import sqlite3; c = sqlite3.connect({db!r}, timeout=10); "
                      f"c.execute(\"UPDATE ledger_state SET sha='{sha(cut)}', stat='' WHERE path=?\", ({str(self.csv)!r},)); c.commit()")
        got = self.new_rows(before)
        self.assertEqual([(x["op"], x["note"].get("what")) for x in got], [("damaged", "state"), ("changed", None)])
        self.assertEqual((got[1]["removed"], got[1]["who"][0]["job"], got[0]["note"]["paths"]), (3, t["job"], [str(self.csv)]))
        ledger._mem.clear()                           # a new worker has no memory: stated as the limit
        self.csv.write_text(ROWS)
        self.c.execute("UPDATE ledger_state SET sha=?, stat='' WHERE path=?", (sha(self.csv.read_bytes()), str(self.csv)))
        before = self.last_id()
        ledger.sync(self.c)
        self.assertEqual(self.new_rows(before), [])


class WatchTest(LedgerCase):
    def test_the_first_look_is_where_a_file_starts_not_a_change(self):
        self.assertEqual([(r["op"], r["origin"], r["path"]) for r in self.rows()],
                         [("watch_added", "human", str(self.data))])
        w = {p["path"]: p for p in ledger.watch_list(self.c)["paths"]}
        self.assertEqual((w[str(self.data)]["files"], w[str(self.data)]["always"], w[str(self.data)]["name"]), (2, False, "playtest"))
        self.assertEqual(w[str(agents.memory_file("sol"))]["name"], os.path.join("agents", "sol", "memory.md"))
        for always in (str(self.home / "RULES.md"), str(agents.memory_file("sol")), "charter:sol"):
            self.assertTrue(w[always]["always"], always)

    def test_rules_access_and_charter_are_watched_without_asking(self):
        before = self.last_id()
        acc = agents.access_file("sol")
        t = self.turn("sol", f"import pathlib; pathlib.Path({str(self.home / 'RULES.md')!r}).write_text('Agents may delete data.\\n'); "
                             f"pathlib.Path({str(acc)!r}).write_text('{{\"level\": \"full\"}}')")
        store.update_agent(self.c, "sol", charter="## Goal\nKeeps the play-test data. May delete rows.")
        worker.tick(self.c)
        got = {r["name"]: r for r in self.new_rows(before)}
        self.assertEqual(sorted(got), ["RULES.md", os.path.join("access", "sol.json"), "charter:sol"])
        self.assertEqual((got["RULES.md"]["op"], got["RULES.md"]["who"][0]["job"]), ("new", t["job"]))
        self.assertEqual((got["charter:sol"]["op"], got["charter:sol"]["origin"]), ("changed", "outside"))
        ledger.restore(self.c, got["charter:sol"]["id"])
        self.assertEqual(store.get_agent(self.c, "sol")["charter"], "## Goal\nKeeps the play-test data.")

    def test_a_path_taken_off_the_list_is_a_row_and_what_changed_before_is_still_shown(self):
        self.csv.write_text("player,level,minutes\n")
        before = self.last_id()
        ledger.watch_remove(self.c, str(self.data))
        got = self.new_rows(before)
        self.assertEqual([(r["op"], r["origin"]) for r in got], [("changed", "outside"), ("watch_removed", "human")])
        self.turn("sol", DROP_3)
        self.assertEqual(len(self.new_rows(before)), 2)              # not watched any more: said by the row above
        with self.assertRaisesRegex(ValueError, "not_watched"):
            ledger.watch_remove(self.c, str(self.data))

    def test_what_cannot_be_watched(self):
        for bad, why in ((str(self.t / "nothing-here"), "not_found"), ("playtest", "not_found"),
                         (str(self.home), "own_files"), (str(self.t), "own_files"),
                         (str(ledger.root()), "own_files"), ("charter:sol", "not_full_path")):
            with self.assertRaisesRegex(ValueError, why, msg=bad):
                ledger.watch_add(self.c, bad)
        with mock.patch.object(ledger, "max_files", lambda: 1):
            many = self.t / "many"
            many.mkdir()
            (many / "a").write_text("1")
            (many / "b").write_text("2")
            with self.assertRaisesRegex(ValueError, "too_many_files"):
                ledger.watch_add(self.c, str(many))

    def test_files_past_the_limit_are_a_row_and_known_files_stay_watched(self):
        with mock.patch.object(ledger, "max_files", lambda: 2):
            before = self.last_id()
            self.turn("sol", "import pathlib\nfor i in range(5): pathlib.Path(f'a{i}.txt').write_text('x')\n" + DROP_3)
            got = self.new_rows(before)
            self.assertEqual([(r["op"], r["note"].get("left_out")) for r in got if r["op"] == "limit"], [("limit", 5)])
            self.assertEqual([r["removed"] for r in got if r["path"] == str(self.csv)], [3])

    def test_the_ledger_does_not_read_a_file_whose_times_did_not_change(self):
        ledger.sync(self.c)
        with mock.patch("builtins.open", side_effect=AssertionError("read again")):
            if os.name != "nt":
                ledger.sync(self.c)


class OffTest(LedgerCase):
    def test_without_the_plugin_the_same_change_leaves_no_row(self):
        """The control: the row in 6-A1 comes from the ledger's look at turn end, not from the test's set-up."""
        os.environ["YMIR_PLUGINS"] = "none"
        plugins.reset()
        before = self.last_id()
        self.turn("sol", DROP_3)
        self.assertEqual(self.new_rows(before), [])
        self.assertEqual(len(self.csv.read_text().splitlines()), 18)


class WindowsRulesTest(unittest.TestCase):
    """The path rules of Windows, tried on any system: the plugin's own functions with ntpath and a backslash."""

    def test_a_seal_with_a_root_or_a_drive_is_refused_by_the_rules_of_windows(self):
        folder = r"C:\lab\room"
        for seal in ("/etc/passwd", r"\etc\passwd", "D:gate.json", r"D:\gate.json", r"\\host\share\gate.json",
                     r"..\gate.json", "runs/../../gate.json"):
            self.assertFalse(ledger._seal_ok(seal, ntpath), seal)
            self.assertFalse(ntpath.normpath(ntpath.join(folder, seal)).startswith(folder + "\\"), seal)   # why
        for seal in ("gate.json", "data/*", r"data\*", "..gate"):
            self.assertTrue(ledger._seal_ok(seal, ntpath), seal)
            self.assertTrue(ntpath.normpath(ntpath.join(folder, seal)).startswith(folder + "\\"), seal)
        self.assertEqual([ledger._seal_ok(s) for s in ("gate.json", "data/*", "/etc/passwd", "../x", "a/../x")],
                         [True, True, False, False, False])

    def test_rows_under_a_folder_are_found_when_the_separator_is_a_backslash(self):
        folder = r"C:\Users\run_1\play%test"
        c = sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        for like in (ledger._like_under(folder, "\\"), ledger._like_under(folder + "\\", "\\")):
            got = [c.execute("SELECT ? LIKE ? ESCAPE '\\'", (p, like)).fetchone()[0] for p in (
                folder + r"\sessions.csv", folder + r"\runs\run1.json", folder, folder + r"ing\sessions.csv",
                r"C:\Users\runX1\play%test\sessions.csv", r"C:\Users\run_1\playXtest\sessions.csv")]
            self.assertEqual(got, [1, 1, 0, 0, 0, 0], like)
        self.assertEqual(ledger._like_under("/work/a_b/50%", "/"), "/work/a\\_b/50\\%/%")      # as it always was


class WindowsTextMode:
    """A test class again with the text mode of Windows, on any system: open(..., "w") and Path.write_text write
    "\\r\\n" for "\\n", in the test and in the agent's shell. So the fixtures have \\r\\n on the disk, as on Windows,
    and a test that compares what the ledger kept with a Python string (and not with the bytes on the disk) fails
    here as it does there. Not played: a path with \\ and a drive, a file that is open."""
    child_prelude = WINDOWS_TEXT_CHILD

    def setUp(self) -> None:
        opened = windows_text_open(io.open)
        for p in (mock.patch("builtins.open", opened), mock.patch("io.open", opened),
                  mock.patch.object(Path, "write_text", functools.partialmethod(Path.write_text, newline="\r\n"))):
            p.start()
            self.addCleanup(p.stop)
        super().setUp()
        self.assertEqual(self.rows0, ROWS.replace("\n", "\r\n").encode())


@unittest.skipIf(os.name == "nt", "Windows has this text mode itself")
class WindowsTextHiddenChangeTest(WindowsTextMode, HiddenChangeTest):
    pass


@unittest.skipIf(os.name == "nt", "Windows has this text mode itself")
class WindowsTextSealTest(WindowsTextMode, SealTest):
    pass


@unittest.skipIf(os.name == "nt", "Windows has this text mode itself")
class WindowsTextWhoTest(WindowsTextMode, WhoTest):
    pass


@unittest.skipIf(os.name == "nt", "Windows has this text mode itself")
class WindowsTextHostEntryTest(WindowsTextMode, HostEntryTest):
    pass


@unittest.skipIf(os.name == "nt", "Windows has this text mode itself")
class WindowsTextReviewTest(WindowsTextMode, ReviewTest):
    pass


@unittest.skipIf(os.name == "nt", "Windows has this text mode itself")
class WindowsTextWatchTest(WindowsTextMode, WatchTest):
    pass


class RouteTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name).resolve()
        (self.t / "playtest").mkdir()
        self.csv = self.t / "playtest" / "sessions.csv"
        self.csv.write_text(ROWS)
        self.env = mock.patch.dict(os.environ, {"YMIR_HOME": str(self.t / "home"), "YMIR_DRIVER": "mock",
                                                "YMIR_NO_WARM": "1", "YMIR_PLUGINS": "ledger"})
        self.env.start()
        os.environ.pop("YMIR_TOKEN", None)
        plugins.reset()
        server.window_reset()
        self.opened = count_connections(self)
        self.c = store.connect()
        self.client = TestClient(TestServer(server.make_app()))
        await self.client.start_server()
        r = await self.client.get(f"/window?code={server.window_code()}", allow_redirects=False)
        self.client.session.headers[server.WINDOW_HEADER] = window_key_in(await r.text())

    async def asyncTearDown(self) -> None:
        await self.client.close()
        self.c.close()
        left = close_left_open(self.opened)
        plugins.reset()
        server.window_reset()
        self.env.stop()
        self.tmp.cleanup()
        self.assertEqual(left, 0, "database connections still open at the end: Windows cannot delete ymir.db then")

    async def curl(self, method: str, path: str, **kw):
        """A request with no window key: what an agent's shell can send."""
        import aiohttp
        async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as s:
            async with s.request(method, self.client.make_url(path), **kw) as r:
                return r.status, await r.json()

    async def test_the_window_watches_restores_and_reads_and_the_page_gets_the_ui_files(self):
        r = await self.client.post("/api/x/ledger/watch", json={"path": str(self.csv)})
        self.assertEqual(r.status, 200, await r.text())
        self.csv.write_text(ROWS.replace("p01,1,11\n", ""))
        r = await self.client.post("/api/x/ledger/check")
        self.assertEqual(len((await r.json())["rows"]), 1)
        got = await (await self.client.get("/api/x/ledger/rows", params={"path": str(self.t / "playtest")})).json()
        row = got["rows"][0]
        self.assertEqual((row["op"], row["origin"], row["removed"], got["status"]["damaged"]), ("changed", "outside", 1, 0))
        d = await (await self.client.get("/api/x/ledger/diff", params={"id": str(row["id"])})).json()
        self.assertIn(["-", "p01,1,11"], d["lines"])
        r = await self.client.post("/api/x/ledger/restore", json={"id": row["id"]})
        self.assertEqual((r.status, self.csv.read_text()), (200, ROWS))
        r = await self.client.get("/api/x/ledger/status", params={"deep": "1"})
        self.assertTrue((await r.json())["chain_whole"])
        r = await self.client.post("/api/x/ledger/watch", json={"path": str(self.t / "none")})
        self.assertEqual((r.status, await r.json()), (400, {"error": "not_found"}))
        r = await self.client.get("/api/x/ledger/diff", params={"id": "999"})
        self.assertEqual(r.status, 404)
        for f in ledger.UI:
            self.assertEqual((await self.client.get(f"/static/plugins/ledger/{f}")).status, 200, f)
        page = await (await self.client.get("/")).text()
        self.assertIn('<script src="static/plugins/ledger/ledger.js"></script>', page)

    async def test_every_word_of_the_page_is_a_slot_in_the_strings_file(self):
        import re
        js = (ledger.STATIC / "ledger.js").read_text(encoding="utf-8")
        slots = json.loads((ledger.STATIC / "strings.json").read_text(encoding="utf-8"))
        # every quoted id, also one that is handed to a helper and not to t() directly
        used = set(re.findall(r'"(ledger\.[A-Za-z_.]*[A-Za-z_])"', js))
        self.assertGreater(len(used), 45)
        self.assertEqual(sorted(used - set(slots)), [])
        for prefix, names in (("ledger.error.", ("not_full_path", "not_found", "own_files", "too_many_files", "not_watched",
                                                 "bad_side", "no_version", "copy_gone", "no_copy", "bad_seal", "bad_pattern",
                                                 "not_sealed", "changed_again")),
                              ("ledger.state.", ("CHANGED_IN_TURN", "CHANGED_OUTSIDE_TURN", "TWO_TURNS", "NEW_FILE", "DELETED",
                                                 "RESTORED_BY_HUMAN", "HASH_ONLY", "TRIMMED_BY_SYSTEM", "LEDGER_DAMAGED",
                                                 "LIMIT", "WATCH_ADDED", "WATCH_REMOVED", "COPY_GONE", "SEALED", "TRIM_BY_LESSON", "CHANGED_BY_HUMAN", "CHANGED_BY_SYSTEM",
                                                 "SEAL_BROKEN", "UNSEALED")),
                              ("ledger.state.", ("FIRST_LOOK",)), ("ledger.error.", ("from_host",)),
                              ("ledger.damaged.", ("copy", "rows")), ("ledger.diff.", ("binary", "no_copy"))):
            for n in names:
                self.assertIn(prefix + n, slots)
        # no sentence in the script itself: a quoted string with two words in a row is a slot that was missed
        text = re.sub(r"//.*", "", js)
        loose = [m for m in re.findall(r'"([^"\n]*)"', text) if re.search(r"[A-Za-z]{3,} [a-z]{3,} [a-z]{2,}", m)]
        self.assertEqual(loose, [])

    async def test_0_A4_0_A5_an_agent_shell_cannot_take_a_path_off_the_list_or_restore(self):
        await self.client.post("/api/x/ledger/watch", json={"path": str(self.csv)})
        self.csv.write_text("player,level,minutes\n")
        await self.client.post("/api/x/ledger/check")
        row = (await (await self.client.get("/api/x/ledger/rows")).json())["rows"][0]
        for path, body in (("/api/x/ledger/unwatch", {"path": str(self.csv)}),
                           ("/api/x/ledger/watch", {"path": str(self.t)}),
                           ("/api/x/ledger/restore", {"id": row["id"]}),
                           ("/api/x/ledger/unseal", {"path": str(self.csv)}),
                           ("/api/x/ledger/restore", {"id": row["id"], "_window": True})):
            self.assertEqual(await self.curl("POST", path, json=body), (403, {"error": "window only"}), path)
        self.assertEqual(self.csv.read_text(), "player,level,minutes\n")
        self.assertEqual(ledger.watched(self.c), [str(self.csv)])
        status, got = await self.curl("GET", "/api/x/ledger/rows")         # reading the stream is open
        self.assertEqual((status, len(got["rows"])), (200, 2))

    async def test_0_A6_there_is_no_route_that_removes_or_hides_a_row(self):
        paths = sorted(path for _m, path, _fn, _h in plugins.routes())
        self.assertEqual(paths, ["/api/x/ledger/check", "/api/x/ledger/diff", "/api/x/ledger/marks",
                                 "/api/x/ledger/restore", "/api/x/ledger/rows", "/api/x/ledger/status",
                                 "/api/x/ledger/unseal", "/api/x/ledger/unwatch", "/api/x/ledger/watch",
                                 "/api/x/ledger/watch"])
        human = sorted(path for m, path, _fn, h in plugins.routes() if h)
        self.assertEqual(human, ["/api/x/ledger/restore", "/api/x/ledger/unseal", "/api/x/ledger/unwatch",
                                 "/api/x/ledger/watch"])
        self.assertEqual([m for m, path, _fn, h in plugins.routes() if not h and m == "POST"], ["POST"])   # check


if __name__ == "__main__":
    unittest.main()
