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
        code, result = sandbox.execute(self.root, """Rscript --vanilla -e 'writeLines("42","ok")'""")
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
