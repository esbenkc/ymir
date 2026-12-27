import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ymir import agents, sandbox, store, worker
from ymir.tests.test_worker import WorkerCase


class DenialTest(unittest.TestCase):
    def test_denied(self):
        obj = worker.denial({"handle": "lab", "name": "Lab"}, {"level": "scoped"}, ["Bash"])
        self.assertIn("Ymir blocked Bash", obj["reply"])
        self.assertTrue(obj["actions"][0]["payload"]["new_project_agent"])
        self.assertEqual(obj["actions"][0]["payload"]["access"], {"level": "sandboxed"})


@unittest.skipUnless(sys.platform == "darwin", "macOS only")
class ApprovalTest(WorkerCase):
    def test_project_click(self):
        with patch.dict(os.environ, HOME=str(self.t)):
            m = self.you("New analysis")
            self.answer("odin", reply="Ready", create_agent={"handle": "lab", "name": "Lab",
                        "charter": "Work", "access": {"level": "sandboxed"}})
            self.drain()
            msg = self.kids(m["id"])[0]
            self.assertEqual(agents.access("lab")["level"], "sandboxed")
            self.assertIsNone(agents.access("lab")["project"])
            act = msg["actions"][0]
            with self.assertRaises(ValueError):
                store.click(self.c, msg["id"], act["id"], note="../bad")
            store.click(self.c, msg["id"], act["id"], note="Study")
            self.drain()
            self.assertEqual(agents.access("lab")["project"], "Study")
            with self.assertRaises(agents.NeedsApproval):
                agents.set_access("lab", {"level": "read"}, by="odin")


@unittest.skipUnless(sys.platform == "darwin", "macOS only")
class IsolationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "project"
        self.root.mkdir()

    def test_folder_and_env(self):
        with patch.dict(os.environ, HOME=str(self.home), PRIVATE_TEST_VALUE="fixture"):
            for name in ("/", "..", "../x", str(self.home), "~/Documents", "~/Library"):
                with self.assertRaises(ValueError):
                    sandbox.project(name, create=True)
            (self.home / "YmirProjects").symlink_to(self.root)
            with self.assertRaises(ValueError):
                sandbox.project("study", create=True)
            code, result = sandbox.execute(self.root, 'test -z "$PRIVATE_TEST_VALUE" && test "$HOME" = "$PWD"')
            self.assertEqual(code, 0, result)

    def test_private_files(self):
        for folder in (".ssh", "Documents", ".ymir"):
            parent = self.home / folder
            parent.mkdir()
            (parent / "sample").write_text("outside")
            (self.root / folder).symlink_to(parent)
            for cmd in [f"HOME={shlex.quote(str(self.home))}; cat ~/{folder}/*",
                        f"cat {folder}/sample", f"cat ../{folder}/sample", f"echo bad > ../{folder}/sample"]:
                code, result = sandbox.execute(self.root, cmd)
                self.assertNotEqual(code, 0, cmd)
                self.assertNotIn("outside", result)
            self.assertEqual((parent / "sample").read_text(), "outside")

    def test_homebrew_read_only(self):
        import uuid
        for prefix in (Path(sandbox.BREW), self.home / "brew"):
            for folder in ("bin", "lib/R/site-library"):
                parent = prefix / folder
                if prefix == self.home / "brew":
                    parent.mkdir(parents=True)
                    (parent / "sample").write_text("readable")
                target = parent / ("ymir-test-" + uuid.uuid4().hex)
                with self.subTest(parent=parent), patch.object(sandbox, "BREW", str(prefix)):
                    if prefix == self.home / "brew":
                        self.assertEqual(sandbox.execute(self.root, "cat " + shlex.quote(str(parent / "sample"))),
                                         (0, "readable"))
                    name = shlex.quote(str(target))
                    cmd = "touch " + name if folder == "bin" else "echo x > " + name
                    try:
                        code, result = sandbox.execute(self.root, cmd)
                        self.assertNotEqual(code, 0)
                        if parent.is_dir():
                            self.assertIn("Operation not permitted", result)
                        self.assertFalse(target.exists())
                    finally:
                        if target.exists():
                            target.unlink()

    def test_other_run_survives(self):
        import subprocess
        import uuid
        run = uuid.uuid4().hex
        with subprocess.Popen(["/bin/sh", "-c", "exec /bin/sleep 10", "YMIR_RUN=" + run],
                              cwd=self.root, env={"YMIR_RUN": uuid.uuid4().hex}, start_new_session=True) as other:
            try:
                self.assertIn(other.pid, sandbox._project_pids(self.root))
                sandbox.execute(self.root, "true")
                self.assertIsNone(other.poll())
            finally:
                other.kill()

    def test_detached(self):
        import signal
        import time
        pidfile = self.root / "child"
        for mode in ("exit", "stop", "timeout", "clean", "open"):
            with self.subTest(mode=mode):
                pidfile.unlink(missing_ok=True)
                program = ("import os,time; p=os.fork()\n"
                           "if not p:\n os.setsid(); open('child','w').write(str(os.getpid())); time.sleep(900)\n"
                           "while not os.path.exists('child'): time.sleep(.01)\n"
                           + ("" if mode in ("exit", "clean", "open") else "time.sleep(900)"))
                if mode == "open":
                    program = program.replace("os.setsid();", "os.setsid(); f=open('held','w');").replace(
                        "; time.sleep(900)", "; os.chdir('/usr'); time.sleep(900)")
                prefix = f"env -i {sandbox.PYTHON}/bin/python3" if mode in ("clean", "open") else "python3"
                cmd = prefix + " -c " + shlex.quote(program)
                try:
                    if mode in ("exit", "clean", "open"):
                        self.assertEqual(sandbox.execute(self.root, cmd, timeout=5)[0], 0)
                    else:
                        with self.assertRaisesRegex(sandbox.SandboxError, "Stopped" if mode == "stop" else "was stopped"):
                            sandbox.execute(self.root, cmd, timeout=2 if mode == "timeout" else 5,
                                            stopped=lambda: mode == "stop" and pidfile.exists())
                    pid = int(pidfile.read_text())
                    for _ in range(50):
                        try:
                            os.kill(pid, 0)
                        except ProcessLookupError:
                            break
                        time.sleep(.01)
                    else:
                        self.fail("Detached child survived")
                finally:
                    if pidfile.exists():
                        try:
                            os.kill(int(pidfile.read_text()), signal.SIGKILL)
                        except ProcessLookupError:
                            pass

    def test_ancestors_metadata_only(self):
        # R's normalizePath and /bin/sh need this; listing or reading a parent must still fail.
        (self.home / "secret").write_text("outside")
        (self.home / ".ssh").mkdir()
        (self.home / ".ssh" / "id").write_text("outside")
        code, result = sandbox.execute(self.root, "stat ../.ssh; stat ../.ssh/id")
        self.assertNotEqual(code, 0, result)
        self.assertIn("not permitted", result)
        code, result = sandbox.execute(self.root, """python3 -c 'import os,pathlib; [os.lstat(p) for p in pathlib.Path.cwd().parents]; print("ok")'""")
        self.assertEqual(code, 0, result)
        for cmd in ("ls ..", "cat ../secret", "ls /Users", "touch ../x"):
            code, result = sandbox.execute(self.root, cmd)
            self.assertNotEqual(code, 0, cmd)
            self.assertNotIn("secret", result if cmd != "cat ../secret" else result.replace("../secret", ""))
            self.assertNotIn("outside", result)
        self.assertFalse((self.home / "x").exists())

    def test_homebrew_prefix_metadata_only(self):
        # Homebrew python3 runs realpath on {prefix}/bin, which stats /opt and /opt/homebrew (CI #5794).
        prefix = self.home / "opt" / "homebrew"
        (prefix / "bin").mkdir(parents=True)
        (prefix / "etc").mkdir()
        (prefix / "etc" / "conf").write_text("outside")
        chain = [prefix.parent, prefix, prefix / "bin"]
        probe = "import os; [os.lstat(p) for p in %r]; print('ok')" % [str(p) for p in chain]
        with patch.object(sandbox, "BREW", str(prefix)):
            code, result = sandbox.execute(self.root, f"{sandbox.PYTHON}/bin/python3 -c " + shlex.quote(probe))
            self.assertEqual(code, 0, result)
            for cmd in (f"ls {prefix}", f"ls {prefix.parent}", f"cat {prefix}/etc/conf", f"touch {prefix}/x"):
                code, result = sandbox.execute(self.root, cmd)
                self.assertNotEqual(code, 0, cmd)
                self.assertNotIn("outside", result)
        self.assertFalse((prefix / "x").exists())

    def test_both_pythons(self):
        found = [p for p in (f"{sandbox.BREW}/bin/python3", f"{sandbox.PYTHON}/bin/python3") if os.path.exists(p)]
        if not found:
            self.skipTest("no python3")
        for exe in found:
            with self.subTest(exe=exe):
                code, result = sandbox.execute(self.root, exe + """ -c 'import sys; print(sys.version_info[0])'""")
                self.assertEqual((code, result.strip()), (0, "3"), result)
                print(f"\nsandbox python ran: {exe}", file=sys.__stderr__, flush=True)  # CI evidence (#5799)
        print(f"\nsandbox pythons not present: {[p for p in (f'{sandbox.BREW}/bin/python3', f'{sandbox.PYTHON}/bin/python3') if p not in found]}",
              file=sys.__stderr__, flush=True)

    def test_sh_starts_clean(self):
        code, result = sandbox.execute(self.root, "/bin/sh -c 'echo ok'")
        self.assertEqual(code, 0, result)
        self.assertNotIn("/private/var/select/sh", result)
        self.assertEqual(result.strip(), "ok")

    def test_python(self):
        code, result = sandbox.execute(self.root, """python3 -c 'open("ok","w").write("42")'""")
        self.assertEqual(code, 0, result)
        self.assertEqual((self.root / "ok").read_text(), "42")

    def test_loopback_connect(self):
        import socket
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            command = f"""python3 -c 'import socket; socket.create_connection(("127.0.0.1",{port}), 2)'"""
            code, result = sandbox.execute(self.root, command)
            self.assertNotEqual(code, 0)
            self.assertIn("Operation not permitted", result)

    def test_socket(self):
        code, result = sandbox.execute(self.root, """python3 -c 'import socket; socket.socket().bind(("127.0.0.1",0))'""")
        self.assertNotEqual(code, 0)
        self.assertIn("Operation not permitted", result)

    @unittest.skipUnless(Path(sandbox.R, "Resources/bin/Rscript").exists(), "R missing")
    def test_r(self):
        code, result = sandbox.execute(self.root, """Rscript --vanilla -e 'dir.create("Rlib"); invisible(normalizePath("Rlib")); system("true"); writeLines("42","ok")'""")
        self.assertEqual(code, 0, result)
        self.assertEqual((self.root / "ok").read_text().strip(), "42")


class DriverTest(WorkerCase):
    def test_ceo_click_keeps_ceo_scoped(self):
        with patch.dict(os.environ, HOME=str(self.t)), patch.object(sandbox, "project") as project:
            def fake(*args, **kwargs):
                kwargs["trace"]["denied"] = ["Bash"]
                return "wrong explanation"
            with patch("ymir.llm.run", side_effect=fake):
                msg = self.you("Analyze")
                self.drain()
            reply = self.kids(msg["id"])[0]
            self.assertNotIn("wrong explanation", reply["text"])
            store.click(self.c, reply["id"], reply["actions"][0]["id"], note="Study")
            self.drain()
            project.assert_called_once_with("Study", create=True)
            self.assertEqual(agents.access("odin")["level"], "scoped")
            self.assertEqual(agents.access("lab" + str(reply["id"]))["project"], "Study")

    @patch("ymir.keybox.sandbox_login", return_value="fixture")
    def test_text_only(self, login):
        with patch.dict(os.environ, YMIR_DRIVER="claude", CLAUDE_CODE_OAUTH_TOKEN="fixture"), patch("ymir.stream.claude_bin", return_value=sys.executable), \
                patch("ymir.sandbox.subprocess.run") as run:
            run.return_value.stdout = '{"reply":"ok"}'
            self.assertEqual(sandbox.turn("task", "model", "test", 10, lambda: False), {"reply": "ok"})
            cmd = run.call_args.args[0]
            self.assertEqual(cmd[0], sandbox.EXEC)
            self.assertIn("(deny default)", cmd[2])
            self.assertNotIn("fixture", str(cmd))
            self.assertNotIn("USER", run.call_args.kwargs["env"])
            self.assertEqual(run.call_args.kwargs["env"]["CLAUDE_CODE_TMPDIR"], run.call_args.kwargs["cwd"])
            self.assertEqual(cmd[cmd.index("--tools")+1], "")
            self.assertIn("--strict-mcp-config", cmd)
            for tool in ("WebFetch", "WebSearch", "Grep", "Glob"):
                self.assertIn(tool, cmd[cmd.index("--settings")+1])
            self.assertNotIn("--dangerously-skip-permissions", cmd)
            run.return_value.stdout = '{"files":["outside"]}'
            with self.assertRaises(ValueError):
                sandbox.turn("task", "model", "test", 10, lambda: False)


    @patch("ymir.keybox.sandbox_login", return_value="fixture")
    def test_live_status_has_time_and_stop(self, login):
        views = []

        def fake_execute(root, command, timeout, stopped, tick):
            self.assertLessEqual(timeout, sandbox.COMMAND_LIMIT)
            tick(75)
            return 0, "done"
        with patch.dict(os.environ, YMIR_DRIVER="claude"), patch("ymir.stream.claude_bin", return_value=sys.executable), \
                patch("ymir.sandbox.subprocess.run") as run, patch("ymir.sandbox.execute", side_effect=fake_execute), \
                patch("ymir.sandbox.project", return_value=Path("/nonexistent")):
            run.side_effect = [type("R", (), {"stdout": '{"shell":"Rscript scenario.R real"}'})(),
                               type("R", (), {"stdout": '{"reply":"ok"}'})()]
            self.assertEqual(sandbox.turn("task", "model", "test", 3600, lambda: False, views.append), {"reply": "ok"})
        labels = [v["steps"][0]["label"] for v in views]
        self.assertEqual(labels, ["Rscript · 1/12 · 0:00", "Rscript · 1/12 · 1:15", "Rscript · 1/12"])
        self.assertTrue(all(v["stop"] for v in views))


@unittest.skipUnless(sys.platform == "darwin", "macOS only")
class DriverBoundaryTest(unittest.TestCase):
    def test_files_and_network(self):
        import socket
        import subprocess
        with tempfile.TemporaryDirectory() as tmp, sandbox.tunnel() as port:
            root = Path(tmp).resolve()
            wd = root / "private"
            wd.mkdir()
            def run(binary, *args):
                return subprocess.run(sandbox.driver_command(binary, wd, port) + list(args),
                                      env={"HOME": str(wd), "OPENSSL_CONF": "/dev/null"}, cwd=wd, capture_output=True, timeout=5)
            sample = wd / "sample"
            sample.write_text("inside")
            self.assertEqual(run("/bin/cat", str(sample)).stdout, b"inside")
            for folder in (".ssh", "Documents", "Library/CloudStorage", "Library/Mail", "Library/Keychains"):
                target = root / folder / "sample"
                target.parent.mkdir(parents=True)
                target.write_text("outside")
                link = wd / target.parent.name
                link.symlink_to(target)
                for path in (target, link):
                    for binary, args in (("/bin/cat", []), ("/usr/bin/grep", ["outside"])):
                        result = run(binary, *args, str(path))
                        self.assertIn(b"Operation not permitted", result.stderr)
            for path in ("/Users/Shared", "/Volumes"):
                if Path(path).exists():
                    self.assertNotEqual(run("/bin/ls", path).returncode, 0)
            def connect(number):
                return run("/usr/bin/curl", "-sS", "--max-time", "2", "-x",
                           f"http://127.0.0.1:{number}", "https://denied.invalid/")
            with patch("ymir.model_proxy.socket.create_connection") as upstream:
                self.assertIn(b"403", connect(port).stderr)
                upstream.assert_not_called()
            with socket.socket() as other:
                other.bind(("127.0.0.1", 0))
                other.listen()
                self.assertEqual(connect(other.getsockname()[1]).returncode, 7)

    def test_missing_login(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, YMIR_HOME=tmp, CLAUDE_CODE_OAUTH_TOKEN="ignored"):
            with self.assertRaises(sandbox.LoginError) as caught:
                sandbox.driver_env("/tmp", 1234)
            from ymir import worker
            self.assertEqual(worker._short(caught.exception), str(caught.exception))
            self.assertTrue(worker._short(RuntimeError("other")).startswith("RuntimeError:"))


class LimitTest(unittest.TestCase):
    def test_limit_and_status(self):
        self.assertEqual(sandbox.COMMAND_LIMIT, 3600)
        self.assertEqual([sandbox.elapsed(x) for x in (0, 59, 61, 825.4, 3600)], ["0:00", "0:59", "1:01", "13:45", "60:00"])

    def test_timeout_text_matches_limit(self):
        # Blaek's text names 60 minutes; it is only true while the limit is exactly 3600 s (#5837).
        self.assertIn("60 minutes", sandbox.TIMEOUT_TEXT)
        self.assertEqual(sandbox.COMMAND_LIMIT, 60 * 60)
        self.assertNotIn("60 minutes", sandbox.TURN_LIMIT_TEXT.replace("60-minute", ""))

    @unittest.skipUnless(sys.platform == "darwin" and Path(sandbox.EXEC).exists(), "macOS sandbox")
    def test_short_timeout_is_turn_limit_not_60_minutes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            with self.assertRaises(sandbox.SandboxError) as e:
                sandbox.execute(root, "sleep 30", timeout=1)
            self.assertEqual(str(e.exception), sandbox.TURN_LIMIT_TEXT)
