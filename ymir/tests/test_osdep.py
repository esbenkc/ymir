"""ymir/osdep.py: the lock, pid and child-process helpers behave the same on POSIX and Windows."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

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
        mb = osdep.free_mb()
        self.assertTrue(mb > 0 if sys.platform in ("darwin", "win32") else mb is None)


PARENT = ("import subprocess, sys; from ymir import osdep; print(osdep.die_with_children(), flush=True); "
          "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']); "
          "print(c.pid, flush=True); sys.stdin.read()")


@unittest.skipUnless(osdep.WINDOWS, "the job object is Windows only")
class JobTest(unittest.TestCase):
    def test_a_hard_kill_of_the_app_ends_its_children(self):
        p = subprocess.Popen([sys.executable, "-c", PARENT], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                             cwd=str(Path(__file__).resolve().parents[2]))
        try:
            self.assertEqual(p.stdout.readline().strip(), "True")
            child = int(p.stdout.readline())
            self.assertTrue(osdep.pid_alive(child))
            p.kill()                                      # TerminateProcess: no handler runs in the parent
            p.wait()
            end = time.time() + 10
            while osdep.pid_alive(child) and time.time() < end:
                time.sleep(0.1)
            self.assertFalse(osdep.pid_alive(child))
        finally:
            p.stdout.close()
            p.stdin.close()


class CliTest(unittest.TestCase):
    """Where the agents' `ymir` program is, per kind of installation."""

    def layout(self, *files: str) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "Zoe Program Files"          # a path with a space
        for f in files + ("python",):
            (root / f).parent.mkdir(parents=True, exist_ok=True)
            (root / f).write_text("")
        patch = mock.patch.object(sys, "executable", str(root / "python"))
        patch.start()
        self.addCleanup(patch.stop)
        return root

    def test_next_to_python_or_in_scripts_or_missing(self):
        root = self.layout("ymir")
        self.assertEqual(osdep.cli_dir(), root)
        root = self.layout("Scripts/ymir.exe")
        self.assertEqual(osdep.cli_dir(), root / "Scripts")
        self.layout()
        self.assertIsNone(osdep.cli_dir())

    def test_the_desktop_app_names_only_the_bare_command(self):
        from ymir import agents, worker
        root = self.layout("ymir", "ymir.exe")
        with mock.patch.object(sys, "frozen", True, create=True):
            self.assertEqual(agents.cli(), "ymir")
            self.assertEqual(agents.cli_prefixes(), ["ymir"])
            self.assertEqual(worker.self_cmd(), [str(root / ("ymir.exe" if osdep.WINDOWS else "ymir")), "worker"])

    def test_https_calls_check_the_certificate_and_the_host_name(self):
        import ssl
        ctx = osdep.tls_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        self.assertIs(osdep.tls_context(), ctx)

    @unittest.skipIf(osdep.WINDOWS, "Python reads the Windows certificate store itself")
    def test_a_python_with_no_list_of_authorities_takes_the_systems_file(self):
        """The packaged app: Python's default places are empty on the user's computer."""
        import ssl
        have = [f for f in osdep.CA_FILES if os.path.isfile(f)]
        if not have:
            self.skipTest("this system keeps its certificate authorities somewhere else")
        clean = {k: v for k, v in os.environ.items() if k not in ("SSL_CERT_FILE", "SSL_CERT_DIR")}
        empty = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.assertEqual(empty.cert_store_stats()["x509_ca"], 0)
        with mock.patch.object(osdep, "_tls", []), mock.patch("ssl.create_default_context", return_value=empty), \
                mock.patch.dict(os.environ, clean, clear=True):
            ctx = osdep.tls_context()
        self.assertIs(ctx, empty)
        self.assertGreater(ctx.cert_store_stats()["x509_ca"], 10)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        # nothing to load: the list stays empty, so the call fails closed
        with mock.patch.object(osdep, "_tls", []), mock.patch("ssl.create_default_context", return_value=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)), \
                mock.patch.object(osdep, "CA_FILES", ("/nonexistent/ca.pem",)), mock.patch.dict(os.environ, clean, clear=True):
            self.assertEqual(osdep.tls_context().cert_store_stats()["x509_ca"], 0)
        # your own list (SSL_CERT_FILE) is not widened with the system's
        with mock.patch.object(osdep, "_tls", []), mock.patch("ssl.create_default_context", return_value=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)), \
                mock.patch.dict(os.environ, {**clean, "SSL_CERT_FILE": "/nonexistent/mine.pem"}, clear=True):
            self.assertEqual(osdep.tls_context().cert_store_stats()["x509_ca"], 0)

    def test_bash_rules_get_a_powershell_twin_on_windows_only(self):
        rules = ["Bash(ymir post:*)", "Read", "Bash"]
        with mock.patch.object(osdep, "WINDOWS", True):
            self.assertEqual(osdep.shell_tools(rules), rules + ["PowerShell(ymir post:*)", "PowerShell"])
        with mock.patch.object(osdep, "WINDOWS", False):
            self.assertEqual(osdep.shell_tools(rules), rules)


if __name__ == "__main__":
    unittest.main()
