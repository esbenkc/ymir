"""ymir/update.py: the "new version" notice. A local feed (a tiny HTTP server on 127.0.0.1) stands in for GitHub; no
test touches the network."""
from __future__ import annotations

import http.server
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from ymir import update


class Feed:
    """Serves whatever `self.answer` holds: (status, body bytes). Counts the requests and keeps the headers."""

    def __init__(self) -> None:
        feed = self
        self.answer = (200, b"{}")
        self.hits = 0
        self.headers: dict = {}

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                feed.hits += 1
                feed.headers = dict(self.headers)
                status, body = feed.answer
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a) -> None:
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/latest.json"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def release(self, tag: str, url: str = "https://github.com/esbenkc/ymir/releases/tag/x", **more) -> None:
        self.answer = (200, json.dumps({"tag_name": tag, "html_url": url, **more}).encode())

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.feed = Feed()
        self.env = mock.patch.dict(os.environ, {"YMIR_HOME": self.tmp.name, "YMIR_DESKTOP": "1", "YMIR_UPDATE_FEED": self.feed.url})
        self.env.start()
        os.environ.pop("YMIR_UPDATE_CHECK", None)
        self.ver = mock.patch.object(update, "current", return_value="0.1.0")
        self.ver.start()

    def tearDown(self) -> None:
        self.wait_idle()
        self.ver.stop()
        self.env.stop()
        self.feed.close()
        self.tmp.cleanup()

    def wait_idle(self) -> None:
        end = time.time() + 10
        while update._running and time.time() < end:
            time.sleep(0.02)

    def view(self) -> dict:
        """What the UI gets once the background check has ended."""
        update.view()
        self.wait_idle()
        return update.view()


class VersionTest(unittest.TestCase):
    def test_newer_compares_numbers_not_text(self) -> None:
        self.assertTrue(update.newer("0.1.1", "0.1.0"))
        self.assertTrue(update.newer("v0.10.0", "0.9.9"))
        self.assertTrue(update.newer("1.0", "0.99.99"))
        self.assertFalse(update.newer("0.1.0", "0.1.0"))
        self.assertFalse(update.newer("0.1", "0.1.0"))
        self.assertFalse(update.newer("0.0.9", "0.1.0"))

    def test_a_prerelease_or_a_word_is_never_newer(self) -> None:
        for tag in ("0.2.0rc1", "0.2.0-beta", "nightly-20261225", "", "9.9.9; rm -rf /", 7, None, ["9"], "v\u0660.\u0661.\u0661", "\uff19.9.9"):
            self.assertFalse(update.newer(tag, "0.1.0"), tag)

    def test_the_page_is_built_from_a_plain_tag_only(self) -> None:
        self.assertEqual(update.page("v0.1.1"), update.RELEASES + "/tag/v0.1.1")
        self.assertEqual(update.page(" 0.2 "), update.RELEASES + "/tag/0.2")
        for tag in ("v0.1.1/../../../evil/repo", "v0.1.1?x=1", "v0.1.1#frag", "0.1.1%2e%2e", "..", "v0.1.1\\evil", "", None, 7):
            with self.assertRaises(ValueError, msg=tag):
                update.page(tag)


class NoticeTest(Case):
    def test_a_newer_release_gives_a_notice_with_its_number_and_link(self) -> None:
        self.feed.release("v0.1.1")
        with self.assertLogs("ymir.update", "INFO") as logs:
            v = self.view()
        self.assertEqual((v["on"], v["newer"], v["latest"], v["current"]), (True, True, "0.1.1", "0.1.0"))
        self.assertEqual(v["url"], update.RELEASES + "/tag/v0.1.1")
        self.assertIn("feed=local", "\n".join(logs.output))

    def test_the_same_version_gives_no_notice(self) -> None:
        self.feed.release("v0.1.0")
        v = self.view()
        self.assertEqual((v["newer"], v["latest"], v["url"]), (False, None, None))
        self.assertIsNotNone(v["checked"])

    def test_the_first_answer_does_not_wait_for_the_feed(self) -> None:
        self.feed.release("v0.1.1")
        gate = threading.Event()
        real = update.fetch
        with mock.patch.object(update, "fetch", side_effect=lambda url: (gate.wait(5), real(url))[1]):
            t0 = time.time()
            v = update.view()
            self.assertLess(time.time() - t0, 0.5)
            self.assertEqual((v["newer"], v["checked"]), (False, None))
            gate.set()
            self.wait_idle()
        self.assertTrue(update.view()["newer"])

    def test_no_release_yet_is_silent_with_one_log_line(self) -> None:
        self.feed.answer = (404, b'{"message": "Not Found"}')
        with self.assertLogs("ymir.update", "INFO") as logs:
            v = self.view()
        self.assertFalse(v["newer"])
        self.assertEqual(len(logs.output), 1)
        self.assertIn("no release (404)", logs.output[0])
        self.assertNotIn("WARNING", logs.output[0])

    def test_offline_is_silent_with_one_warning(self) -> None:
        with socket.socket() as s:                      # a port nobody listens on
            s.bind(("127.0.0.1", 0))
            dead = s.getsockname()[1]
        os.environ["YMIR_UPDATE_FEED"] = f"http://127.0.0.1:{dead}/latest.json"
        with self.assertLogs("ymir.update", "WARNING") as logs:
            v = self.view()
        self.assertEqual((v["on"], v["newer"]), (True, False))
        self.assertEqual(len(logs.output), 1)
        self.assertIn("update check failed", logs.output[0])

    def test_a_broken_feed_gives_no_notice(self) -> None:
        for body in (b"<html>captive portal</html>", b"[]", b'{"html_url": "x"}', b'{"tag_name": 7}', b"\xff\xfe", b""):
            self.feed.answer = (200, body)
            (Path(self.tmp.name) / "update.json").unlink(missing_ok=True)
            with self.assertLogs("ymir.update", "INFO"):
                self.assertFalse(self.view()["newer"], body)
        self.feed.answer = (200, b'{"tag_name": "v9.9.9", "pad": "' + b"x" * (update.MAX_BYTES + 10) + b'"}')
        (Path(self.tmp.name) / "update.json").unlink(missing_ok=True)
        with self.assertLogs("ymir.update", "WARNING"):
            self.assertFalse(self.view()["newer"])

    def test_a_draft_or_prerelease_in_the_feed_is_not_offered(self) -> None:
        for more in ({"draft": True}, {"prerelease": True}):
            self.feed.release("v0.2.0", **more)
            (Path(self.tmp.name) / "update.json").unlink(missing_ok=True)
            with self.assertLogs("ymir.update", "INFO"):
                self.assertFalse(self.view()["newer"], more)

    def test_a_feed_cannot_send_the_user_to_another_site(self) -> None:
        hostile = ("https://evil.example/Ymir.dmg",
                   "https://github.com/esbenkc/ymir/../../evil/repo/releases",
                   "https://github.com/esbenkc/ymir/%2e%2e/%2e%2e/evil/repo/releases",
                   "https://github.com/esbenkc/ymir/.%2E/%2E./evil/repo/releases",
                   "https://github.com/esbenkc/ymir/..\\..\\evil\\repo",
                   "https://github.com/esbenkc/ymir/\t../../evil/repo",
                   "https://github.com/esbenkc/ymir/\n../../evil/repo",
                   "https://github.com/esbenkc/ymir/releases/../../../evil/repo/releases/download/v9/Ymir.dmg",
                   "javascript:alert(1)", "file:///etc/passwd", None, 7, ["x"])
        for link in hostile:
            self.feed.release("v0.1.1", link)
            (Path(self.tmp.name) / "update.json").unlink(missing_ok=True)
            v = self.view()
            self.assertEqual((v["newer"], v["url"]), (True, update.RELEASES + "/tag/v0.1.1"), link)

    def test_a_tag_that_carries_a_path_is_not_offered(self) -> None:
        for tag in ("v9.9.9/../../../evil/repo", "v9.9.9?download=1", "9.9.9%2f..", "v9.9.9#x"):
            self.feed.release(tag)
            (Path(self.tmp.name) / "update.json").unlink(missing_ok=True)
            with self.assertLogs("ymir.update", "INFO"):
                self.assertFalse(self.view()["newer"], tag)

    def test_a_changed_update_file_cannot_plant_a_link(self) -> None:
        self.feed.release("v0.1.1")
        self.assertTrue(self.view()["newer"])
        f = Path(self.tmp.name) / "update.json"
        d = json.loads(f.read_text())
        d.update(url="https://evil.example/x", tag="v0.1.1/../../../evil/repo")
        f.write_text(json.dumps(d))
        v = update.view()
        self.assertEqual((v["newer"], v["url"]), (False, None))

    def test_settings_json_switches_the_check_off_without_a_request(self) -> None:
        self.feed.release("v0.1.1")
        (Path(self.tmp.name) / "settings.json").write_text('{"update_check": false}', encoding="utf-8")
        self.assertEqual(update.view(), {"on": False, "newer": False})
        self.wait_idle()
        self.assertEqual(self.feed.hits, 0)
        os.environ["YMIR_UPDATE_CHECK"] = "1"            # the env switch wins over the file
        self.assertTrue(self.view()["newer"])

    def test_the_feed_is_asked_once_in_six_hours_and_again_after(self) -> None:
        self.feed.release("v0.1.1")
        for _ in range(5):
            self.assertTrue(self.view()["newer"])
        self.assertEqual(self.feed.hits, 1)
        f = Path(self.tmp.name) / "update.json"
        d = json.loads(f.read_text())
        d["checked"] -= update.EVERY_S + 1
        f.write_text(json.dumps(d))
        self.feed.release("v0.1.2")
        self.assertEqual(self.view()["latest"], "0.1.2")
        self.assertEqual(self.feed.hits, 2)

    def test_after_the_update_the_old_answer_is_dropped(self) -> None:
        self.feed.release("v0.1.1")
        self.assertTrue(self.view()["newer"])
        self.ver.stop()
        self.ver = mock.patch.object(update, "current", return_value="0.1.1")
        self.ver.start()
        self.assertFalse(update.view()["newer"])       # at once, before the new check ends
        self.assertFalse(self.view()["newer"])

    def test_the_request_names_only_the_version(self) -> None:
        self.feed.release("v0.1.1")
        self.view()
        h = {k.lower(): v for k, v in self.feed.headers.items()}
        self.assertEqual(h["user-agent"], "ymir/0.1.0")
        self.assertEqual(sorted(h), ["accept", "accept-encoding", "connection", "host", "user-agent"])

    def test_off_outside_the_desktop_app_and_by_switch(self) -> None:
        self.feed.release("v0.1.1")
        os.environ.pop("YMIR_DESKTOP")
        self.assertEqual(update.view(), {"on": False, "newer": False})
        os.environ["YMIR_UPDATE_CHECK"] = "1"
        self.assertTrue(self.view()["newer"])
        os.environ.update(YMIR_DESKTOP="1", YMIR_UPDATE_CHECK="0")
        self.assertEqual(update.view(), {"on": False, "newer": False})
        self.assertEqual(self.feed.hits, 1)

    def test_a_plain_http_feed_on_another_machine_is_refused(self) -> None:
        self.assertIn("https", update.fetch("http://example.com/latest.json")["error"])
        self.assertIn("https", update.fetch("file:///etc/passwd")["error"])

    def test_the_request_uses_the_checked_tls_settings(self) -> None:
        from unittest import mock
        from ymir import osdep
        seen = {}

        def fake(req, timeout=None, context=None):
            seen.update(url=req.full_url, context=context)
            raise OSError("stop here")
        with mock.patch("urllib.request.urlopen", fake):
            self.assertIn("OSError", update.fetch("https://api.github.com/repos/esbenkc/ymir/releases/latest")["error"])
        self.assertIs(seen["context"], osdep.tls_context())

    def test_a_damaged_update_file_is_just_a_new_check(self) -> None:
        (Path(self.tmp.name) / "update.json").write_text("{not json")
        self.feed.release("v0.1.1")
        self.assertTrue(self.view()["newer"])


if __name__ == "__main__":
    unittest.main()
