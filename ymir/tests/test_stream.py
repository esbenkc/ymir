"""Tests for ymir.stream (the claude driver) and the driver seam in ymir.llm.

Run: python -m unittest ymir.tests.test_stream
No real claude: _once and run() drive tiny Python scripts that print stream-json lines, and YMIR_CLAUDE_BIN
points at a fake `claude` written into a temp dir.
"""
from __future__ import annotations

import gzip
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ymir import llm, stream


def delta(i, kind, **kw):
    return {"type": "stream_event", "event": {"type": "content_block_delta", "index": i, "delta": {"type": kind, **kw}}}


class PartialReply(unittest.TestCase):
    def test_reads_the_reply_as_far_as_written(self):
        self.assertEqual(stream.partial_reply('{"reply": "Bookings are u'), "Bookings are u")

    def test_decodes_escapes_and_stops_at_the_closing_quote(self):
        self.assertEqual(stream.partial_reply('{"reply": "a\\n\\"b\\" \\u2014", "actions": []}'), 'a\n"b" \u2014')

    def test_drops_a_half_written_escape(self):
        self.assertEqual(stream.partial_reply('{"reply": "ok \\'), "ok ")
        self.assertEqual(stream.partial_reply('{"reply": "ok \\u00'), "ok ")

    def test_uses_the_last_reply_key_when_the_model_drafts_twice(self):
        self.assertEqual(stream.partial_reply('{"reply": "first"} ```json\n{"reply": "sec'), "sec")

    def test_no_reply_key_gives_empty(self):
        self.assertEqual(stream.partial_reply("Let me check the payout ledger before answering."), "")


class LiveFold(unittest.TestCase):
    def test_tool_step_from_stream_then_done_on_result(self):
        lv = stream.Live()
        lv.feed({"type": "stream_event", "event": {"type": "content_block_start", "index": 1,
                                                   "content_block": {"type": "tool_use", "id": "t1", "name": "Read"}}})
        lv.feed({"type": "stream_event", "event": {"type": "content_block_delta", "index": 1, "delta": {
            "type": "input_json_delta", "partial_json": '{"file_path": "/x/payout_batch.md"}'}}})
        self.assertTrue(lv.feed({"type": "stream_event", "event": {"type": "content_block_stop", "index": 1}}))
        # the full assistant message repeats the tool_use: no second step
        lv.feed({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Read",
                                                               "input": {"file_path": "/x/payout_batch.md"}}]}})
        self.assertEqual([s["label"] for s in lv.view()["steps"]], ["Reading payout_batch.md"])
        self.assertFalse(lv.view()["steps"][0]["done"])
        lv.feed({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1"}]}})
        self.assertTrue(lv.view()["steps"][0]["done"])

    def test_text_and_thinking_deltas(self):
        lv = stream.Live()
        lv.feed({"type": "stream_event", "event": {"type": "content_block_start", "index": 0,
                                                   "content_block": {"type": "thinking"}}})
        lv.feed(delta(0, "thinking_delta", thinking="Let me scan the support queue."))
        self.assertIn("scan the support queue", lv.view()["think"])
        lv.feed({"type": "stream_event", "event": {"type": "content_block_stop", "index": 0}})
        self.assertEqual(lv.view()["think"], "")
        lv.feed(delta(1, "text_delta", text='{"reply": "Forge handles '))
        lv.feed(delta(1, "text_delta", text='it."}'))
        self.assertEqual(lv.view()["reply"], "Forge handles it.")

    def test_result_event_is_kept(self):
        lv = stream.Live()
        lv.feed({"type": "result", "subtype": "success", "result": '{"reply": "x"}', "is_error": False})
        self.assertEqual(lv.result["result"], '{"reply": "x"}')

    def test_only_steer_replays_count_as_steered(self):
        lv = stream.Live()
        self.assertFalse(lv.feed({"type": "user", "isReplay": True, "message": {"content": "the task text"}}))
        self.assertTrue(lv.feed({"type": "user", "isReplay": True,
                                 "message": {"content": stream.STEER_PREFIX + "\n#5 You: hold on"}}))
        self.assertEqual(lv.steered, 1)
        self.assertEqual([s["kind"] for s in lv.view()["steps"]], ["steer"])


class ToolLabels(unittest.TestCase):
    def test_bash_shows_the_command_on_one_line(self):
        self.assertEqual(stream.tool_label("Bash", {"command": "ls   -la\n /tmp"}), "Running ls -la /tmp")

    def test_web_fetch_shows_host_and_path_not_query(self):
        self.assertEqual(stream.tool_label("WebFetch", {"url": "https://example.com/promo/spring?key=hidden"}),
                         "Fetching example.com/promo/spring")

    def test_unknown_tool_is_its_name(self):
        self.assertEqual(stream.tool_label("mcp__notes__search", {"q": "x"}), "mcp__notes__search")


class HomeCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"YMIR_HOME": str(self.d / "home")})
        self.env.start()
        for k in ("YMIR_CLAUDE_ARGS", "YMIR_MOCK_SCRIPT", "YMIR_MOCK_FILE"):
            os.environ.pop(k, None)

    def tearDown(self) -> None:
        self.env.stop()
        self.tmp.cleanup()


class TraceTest(HomeCase):
    def test_every_raw_line_is_saved_with_a_header(self):
        lines = [json.dumps(delta(0, "thinking_delta", thinking="weighing the demo-unit price")),
                 json.dumps({"type": "result", "result": "{}"})]
        script = "import sys; sys.stdin.readline(); print(%r)" % "\n".join(lines)
        rc, live, _ = stream._once([sys.executable, "-c", script], "the task text", str(self.d), None, 30, None,
                                   {"tag": "odin-71", "agent": "odin"})
        files = list((self.d / "home" / "traces").rglob("*.jsonl.gz"))
        self.assertEqual(len(files), 1)
        rows = [json.loads(x) for x in gzip.open(files[0], "rt").read().splitlines()]
        self.assertEqual(rc, 0)
        self.assertEqual(rows[0]["type"], "ymir_trace")
        self.assertEqual(rows[0]["prompt"], "the task text")
        self.assertEqual(rows[0]["meta"]["agent"], "odin")
        self.assertEqual(rows[1]["event"]["delta"]["thinking"], "weighing the demo-unit price")
        self.assertEqual(rows[-1]["type"], "ymir_trace_end")

    def test_no_trace_meta_saves_nothing(self):
        script = "import sys, json; sys.stdin.readline(); print(json.dumps({'type': 'result', 'result': 'x'}))"
        rc, live, _ = stream._once([sys.executable, "-c", script], "p", str(self.d), None, 30, None, None)
        self.assertEqual((rc, live.result["result"]), (0, "x"))
        self.assertFalse((self.d / "home" / "traces").exists())


class OnceTest(unittest.TestCase):
    def test_live_view_reaches_on_live_and_stderr_is_returned(self):
        events = [{"type": "stream_event", "event": {"type": "content_block_start", "index": 0,
                                                     "content_block": {"type": "tool_use", "id": "t1",
                                                                       "name": "Grep"}}},
                  delta(0, "input_json_delta", partial_json='{"pattern": "TODO"}'),
                  {"type": "stream_event", "event": {"type": "content_block_stop", "index": 0}},
                  delta(1, "text_delta", text='{"reply": "Found 3."}'),
                  {"type": "result", "result": '{"reply": "Found 3."}'}]
        script = ("import sys; sys.stdin.readline(); sys.stderr.write('warn\\n'); print(%r)"
                  % "\n".join(json.dumps(e) for e in events))
        views = []
        with tempfile.TemporaryDirectory() as d:
            rc, live, err = stream._once([sys.executable, "-c", script], "p", d, None, 30, views.append)
        self.assertEqual((rc, err), (0, "warn\n"))
        self.assertEqual(views[-1]["reply"], "Found 3.")
        self.assertEqual([s["label"] for s in views[-1]["steps"]], ["Searching for \u201cTODO\u201d"])

    def test_a_hung_process_is_killed_at_the_timeout(self):
        script = "import sys, time; sys.stdin.readline(); time.sleep(30)"
        with tempfile.TemporaryDirectory() as d:
            rc, live, _ = stream._once([sys.executable, "-c", script], "p", d, None, 1, None)
        self.assertNotEqual(rc, 0)
        self.assertIsNone(live.result)


class SteerTest(unittest.TestCase):
    """A fake claude: reads the prompt line, waits for a steer line, replays it (like --replay-user-messages),
    then answers. stdin must stay open until the steer is read, and the steer's "sent" callback fires once."""

    SCRIPT = r"""
import sys, json
first = json.loads(sys.stdin.readline())
print(json.dumps({"type": "user", "isReplay": True, "message": first["message"]}), flush=True)
steer = json.loads(sys.stdin.readline())
print(json.dumps({"type": "user", "isReplay": True, "message": steer["message"]}), flush=True)
print(json.dumps({"type": "result", "result": "saw: " + steer["message"]["content"].splitlines()[-1]}), flush=True)
rest = sys.stdin.read()  # EOF must come after the result
print(json.dumps({"type": "fake_eof", "rest": rest}), flush=True)
"""

    def test_steer_goes_into_the_running_turn_once(self):
        sent, calls = [], [0]

        def steer():
            calls[0] += 1
            if sent:
                return []
            return [{"text": "#14 Juno: pause, ship the promo first", "sent": lambda: sent.append(1)}]
        with tempfile.TemporaryDirectory() as d:
            rc, live, _ = stream._once([sys.executable, "-c", self.SCRIPT], "the task text", d, None, 30, None, None,
                                       steer)
        self.assertEqual(rc, 0)
        self.assertEqual(sent, [1])
        self.assertEqual(live.steered, 1)
        self.assertEqual(live.result["result"], "saw: #14 Juno: pause, ship the promo first")
        self.assertTrue(any(s["kind"] == "steer" for s in live.steps))

    def test_no_steer_closes_stdin_at_once(self):
        script = ("import sys, json; sys.stdin.readline(); r = sys.stdin.read(); "
                  "print(json.dumps({'type': 'result', 'result': 'eof:' + repr(r)}))")
        with tempfile.TemporaryDirectory() as d:
            rc, live, _ = stream._once([sys.executable, "-c", script], "p", d, None, 30, None, None, None)
        self.assertEqual(live.result["result"], "eof:''")


FAKE_CLAUDE = """#!{python}
import json, os, sys
argv = sys.argv[1:]
if "--output-format" in argv and argv[argv.index("--output-format") + 1] == "text":
    sys.stdout.write("bare: " + sys.stdin.read().strip())
    sys.exit(0)
prompt = json.loads(sys.stdin.readline())["message"]["content"]
mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
if mode == "error":
    print(json.dumps({{"type": "result", "is_error": True, "result": "You've hit your limit"}}))
    sys.exit(0)
with open(os.environ["FAKE_CLAUDE_ARGV"], "w") as f:
    json.dump({{"argv": argv, "cwd": os.getcwd()}}, f)
print(json.dumps({{"type": "result", "result": "  echo: " + prompt + "  "}}))
"""


class FakeClaudeTest(HomeCase):
    def setUp(self) -> None:
        super().setUp()
        b = self.d / "claude"
        b.write_text(FAKE_CLAUDE.format(python=sys.executable))
        b.chmod(b.stat().st_mode | stat.S_IXUSR)
        if os.name == "nt":  # no shebang on Windows: a .cmd shim, like the one npm installs for Claude Code
            b = self.d / "claude.cmd"
            b.write_text(f'@"{sys.executable}" "%~dp0claude" %*\r\n')
        self.argv_file = self.d / "argv.json"
        os.environ.update({"YMIR_CLAUDE_BIN": str(b), "FAKE_CLAUDE_ARGV": str(self.argv_file),
                           "YMIR_DRIVER": "claude"})
        os.environ.pop("FAKE_CLAUDE_MODE", None)

    def seen(self) -> dict:
        return json.loads(self.argv_file.read_text())

    def test_scoped_run_allows_only_the_read_tools_plus_grants(self):
        out = stream.run("hello", tag="ymir.scout", model="sonnet", extra_tools=("Bash(curl -s *)",),
                         cwd=self.d)
        self.assertEqual(out, "echo: hello")
        argv = self.seen()["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], "sonnet")
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
        twin = ["PowerShell(curl -s *)"] if os.name == "nt" else []     # Claude Code's shell tool on Windows
        self.assertEqual(argv[argv.index("--allowedTools") + 1].split(","),
                         list(stream.READ_TOOLS) + ["Bash(curl -s *)"] + twin)
        self.assertNotIn("--dangerously-skip-permissions", argv)
        self.assertEqual(Path(self.seen()["cwd"]).resolve(), self.d.resolve())

    def test_full_run_skips_permissions_and_extra_args_are_added(self):
        os.environ["YMIR_CLAUDE_ARGS"] = "--setting-sources project"
        stream.run("hi", tag="ymir.odin", model="opus", full=True, cwd=self.d)
        argv = self.seen()["argv"]
        self.assertIn("--dangerously-skip-permissions", argv)
        self.assertNotIn("--allowedTools", argv)
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "project")

    def test_an_error_result_raises(self):
        os.environ["FAKE_CLAUDE_MODE"] = "error"
        with self.assertRaisesRegex(RuntimeError, "hit your limit"):
            stream.run("hi", tag="ymir.odin", cwd=self.d)

    def test_llm_run_uses_the_claude_driver_for_turns_and_bare_calls(self):
        self.assertEqual(llm.run("ping", tag="ymir.odin", cwd=self.d), "echo: ping")
        self.assertEqual(llm.run("sum this", tag="ymir.compact", bare=True, cwd=self.d), "bare: sum this")

    def test_missing_claude_names_the_mock_driver(self):
        os.environ["YMIR_CLAUDE_BIN"] = ""
        with mock.patch.object(stream.shutil, "which", return_value=None), \
                mock.patch.object(stream, "claude_places", return_value=[]):    # never a real install on this machine
            with self.assertRaisesRegex(RuntimeError, "YMIR_DRIVER=mock"):
                stream.run("hi", tag="ymir.odin")

    def test_claude_is_found_where_its_installers_put_it_without_path(self):
        home = self.d / "user"
        (home / ".local" / "bin").mkdir(parents=True)
        exe = home / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude")
        exe.write_text("")
        os.environ["YMIR_CLAUDE_BIN"] = ""
        with mock.patch.object(stream.shutil, "which", return_value=None), \
                mock.patch.object(Path, "home", return_value=home):              # a Finder start: PATH has no claude
            self.assertEqual(stream.claude_bin(), str(exe))


class MockDriverTest(HomeCase):
    def setUp(self) -> None:
        super().setUp()
        os.environ.update({"YMIR_DRIVER": "mock", "YMIR_CLAUDE_BIN": str(self.d / "no-such-claude")})
        llm.set_responder(None)
        llm.reset_script()

    def test_mock_never_imports_stream_or_spawns_a_process(self):
        fake = self.d / "fake.json"
        fake.write_text(json.dumps({"ymir.odin": '{"reply": "from the file"}', "ymir.compact": "## Summary"}))
        os.environ["YMIR_MOCK_FILE"] = str(fake)
        boom = mock.Mock(side_effect=AssertionError("the mock driver started a process"))
        with mock.patch.dict(sys.modules), mock.patch.object(subprocess, "Popen", boom), \
                mock.patch.object(subprocess, "run", boom):
            sys.modules.pop("ymir.stream", None)
            self.assertEqual(llm.run("YOUR TASK: answer message #1", tag="ymir.odin", on_live=lambda v: None),
                             '{"reply": "from the file"}')
            self.assertEqual(llm.run("text", tag="ymir.compact", bare=True, cwd=self.d), "## Summary")
            self.assertNotIn("ymir.stream", sys.modules)
        boom.assert_not_called()

    def test_without_a_file_the_mock_gives_a_generic_answer(self):
        out = json.loads(llm.run("<<< ANSWER THIS\n  hello there\n", tag="ymir.odin"))
        self.assertIn("mock driver", out["reply"])
        self.assertIn("hello there", out["reply"])

    def test_a_responder_wins_and_none_falls_through(self):
        llm.set_responder(lambda prompt, tag: "R:" + tag if tag == "ymir.scout" else None)
        try:
            self.assertEqual(llm.run("p", tag="ymir.scout"), "R:ymir.scout")
            self.assertEqual(llm.run("p", tag="ymir.focus"), "Mock thread")
        finally:
            llm.set_responder(None)

    def test_unknown_driver_is_refused(self):
        os.environ["YMIR_DRIVER"] = "gpt"
        with self.assertRaisesRegex(RuntimeError, "unknown YMIR_DRIVER"):
            llm.run("p", tag="ymir.odin")


if __name__ == "__main__":
    unittest.main()
