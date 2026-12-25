"""ymir/osdep.py: the lock, pid and child-process helpers behave the same on POSIX and Windows."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from ymir import osdep

HOLD = ("import sys, time; from pathlib import Path; from ymir import osdep; "
        "f = osdep.lock_file(Path(sys.argv[1])); print('held' if f else 'refused', flush=True); "
        "sys.stdin.read()")


class LockTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "x.lock"

    def test_one_holder_in_a_process(self):
        first = osdep.lock_file(self.path)
        self.addCleanup(first.close)
        self.assertIsNotNone(first)
        self.assertIsNone(osdep.lock_file(self.path))
        osdep.unlock(first)
        second = osdep.lock_file(self.path)
        self.assertIsNotNone(second)
        second.close()

    def test_close_frees_the_lock(self):
        osdep.lock_file(self.path).close()
        again = osdep.lock_file(self.path)
        self.assertIsNotNone(again)
        again.close()

    def child(self) -> subprocess.Popen:
        p = subprocess.Popen([sys.executable, "-c", HOLD, str(self.path)], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True, cwd=str(Path(__file__).resolve().parents[2]))
        self.addCleanup(p.wait)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.stdin.close)
        return p

    def test_another_process_is_refused_and_takes_over_when_the_holder_dies(self):
        holder = self.child()
        self.assertEqual(holder.stdout.readline().strip(), "held")
        self.assertIsNone(osdep.lock_file(self.path))
        late = self.child()
        self.assertEqual(late.stdout.readline().strip(), "refused")
        holder.kill()
        holder.wait()
        mine = osdep.lock_file(self.path, wait=True)   # a dead holder frees the lock
        self.assertIsNotNone(mine)
        mine.close()

    def test_a_lock_does_not_empty_the_file(self):
        self.path.write_text("keep")
        osdep.lock_file(self.path).close()
        self.assertEqual(self.path.read_text(), "keep")


class PidTest(unittest.TestCase):
    def test_alive_then_dead_and_the_check_does_not_end_the_process(self):
        p = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
        try:
            self.assertTrue(osdep.pid_alive(p.pid))
            self.assertTrue(osdep.pid_alive(p.pid))
            self.assertIsNone(p.poll())                  # on Windows os.kill(pid, 0) would have ended it
        finally:
            p.stdin.close()
            p.wait()
        self.assertFalse(osdep.pid_alive(p.pid))
        self.assertTrue(osdep.pid_alive(os.getpid()))

    def test_free_memory_is_a_positive_number_or_unknown(self):
        try:
            mb = osdep.free_mb()
        except OSError:                                   # POSIX without vm_stat (Linux)
            return
        self.assertTrue(mb is None or mb > 0)


if __name__ == "__main__":
    unittest.main()
