"""ymir/update.py: the "new version" notice. A local feed (a tiny HTTP server on 127.0.0.1) stands in for GitHub; no
test touches the network."""
from __future__ import annotations

import http.server
import json
import os
import socket
import tempfile
import threading
import unittest
from unittest import mock

from ymir import onboarding, store, update


class Feed:
    """Serves whatever `answer` holds: (status, body bytes). Counts the requests and keeps the last headers."""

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

    def release(self, tag, url: str = "https://github.com/esbenkc/ymir/releases/tag/x", **more) -> None:
        self.answer = (200, json.dumps({"tag_name": tag, "html_url": url, **more}).encode())

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


class VersionTest(unittest.TestCase):
    def test_newer_compares_numbers_not_text(self) -> None:
        self.assertTrue(update.newer("0.1.1", "0.1.0"))
        self.assertTrue(update.newer("v0.10.0", "0.9.9"))
        self.assertTrue(update.newer("1.0", "0.99.99"))
        self.assertFalse(update.newer("0.1.0", "0.1.0"))
        self.assertFalse(update.newer("0.1", "0.1.0"))
        self.assertFalse(update.newer("0.0.9", "0.1.0"))

    def test_a_prerelease_a_word_or_a_number_is_never_newer(self) -> None:
        for tag in ("0.2.0rc1", "0.2.0-beta", "nightly-20261225", "desktop-v9", "", "9.9.9; rm -rf /", 7, None, ["9"]):
            self.assertFalse(update.newer(tag, "0.1.0"), tag)

    def test_the_page_is_built_from_a_plain_tag_only(self) -> None:
        self.assertEqual(update.page("v0.1.1"), "https://github.com/esbenkc/ymir/releases/tag/v0.1.1")
        self.assertEqual(update.page(" 0.2 "), "https://github.com/esbenkc/ymir/releases/tag/0.2")
        for tag in ("v0.1.1/../../../evil/repo", "v0.1.1?x=1", "v0.1.1#frag", "0.1.1%2e%2e", "..", "v0.1.1\\evil", ""):
            with self.assertRaises(ValueError, msg=tag):
                update.page(tag)


class CheckTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.feed = Feed()
        self.env = mock.patch.dict(os.environ, {"YMIR_HOME": self.tmp.name, "YMIR_UPDATE_URL": self.feed.url})
        self.env.start()
        os.environ.pop("YMIR_NO_UPDATE_CHECK", None)
        self.ver = mock.patch.object(update, "__version__", "0.1.0")
        self.ver.start()
        update._found.clear()

    def tearDown(self) -> None:
        update._found.clear()
        self.ver.stop()
        self.env.stop()
        self.feed.close()
        self.tmp.cleanup()

    def test_a_newer_release_is_found_with_its_number_and_page(self) -> None:
        self.feed.release("v0.1.1")
        with self.assertLogs("ymir.update", "INFO") as logs:
            got = update.check()
        self.assertEqual(got, {"version": "0.1.1", "url": "https://github.com/esbenkc/ymir/releases/tag/v0.1.1"})
        self.assertEqual(update.found(), got)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("feed=local", logs.output[0])

    def test_the_first_run_screen_and_the_office_get_the_notice(self) -> None:
        self.feed.release("v0.1.1")
        with self.assertLogs("ymir.update", "INFO"), mock.patch.dict(os.environ, {"YMIR_DESKTOP": "1"}):
            update.check()
            c = store.connect()
            try:
                self.assertEqual(onboarding.view(c)["update"]["version"], "0.1.1")
            finally:
                c.close()

    def test_the_same_or_an_older_version_is_not_offered(self) -> None:
        for tag in ("v0.1.0", "0.1", "v0.0.9"):
            self.feed.release(tag)
            with self.assertLogs("ymir.update", "INFO") as logs:
                self.assertIsNone(update.check(), tag)
            self.assertIn("nothing newer", logs.output[0])
            self.assertIsNone(update.found())

    def test_no_release_yet_is_one_quiet_line(self) -> None:
        self.feed.answer = (404, b'{"message": "Not Found"}')
        with self.assertLogs("ymir.update", "INFO") as logs:
            self.assertIsNone(update.check())
        self.assertEqual(len(logs.output), 1)
        self.assertTrue(logs.output[0].startswith("INFO"))
        self.assertIn("no release is published yet", logs.output[0])

    def test_offline_is_one_warning_and_no_notice(self) -> None:
        with socket.socket() as s:                      # a port nobody listens on
            s.bind(("127.0.0.1", 0))
            dead = s.getsockname()[1]
        os.environ["YMIR_UPDATE_URL"] = f"http://127.0.0.1:{dead}/latest.json"
        with self.assertLogs("ymir.update", "WARNING") as logs:
            self.assertIsNone(update.check())
        self.assertEqual(len(logs.output), 1)
        self.assertIn("update check failed", logs.output[0])
        self.assertIn("feed=local", logs.output[0])

    def test_a_server_error_or_a_broken_feed_gives_no_notice(self) -> None:
        big = b'{"tag_name": "v9.9.9", "pad": "' + b"x" * (update.MAX_BYTES + 10) + b'"}'
        for answer in ((500, b"oops"), (200, b"<html>captive portal</html>"), (200, b"[]"), (200, b'"v9.9.9"'),
                       (200, b'{"html_url": "x"}'), (200, b'{"tag_name": 7}'), (200, b"\xff\xfe"), (200, b""), (200, big)):
            self.feed.answer = answer
            with self.assertLogs("ymir.update", "WARNING") as logs:
                self.assertIsNone(update.check(), answer[1][:30])
            self.assertIn("update check failed", logs.output[0])
            self.assertIsNone(update.found())

    def test_a_draft_a_prerelease_or_a_named_build_is_not_offered(self) -> None:
        for tag, more in (("v0.2.0", {"draft": True}), ("v0.2.0", {"prerelease": True}), ("v0.2.0rc1", {}), ("nightly-20261225", {})):
            self.feed.release(tag, **more)
            with self.assertLogs("ymir.update", "INFO"):
                self.assertIsNone(update.check(), (tag, more))

    def test_a_feed_cannot_send_the_user_to_another_site(self) -> None:
        own = "https://github.com/esbenkc/ymir/releases/tag/v0.1.1"
        hostile = ("https://evil.example/Ymir.dmg",
                   "https://github.com/esbenkc/ymir/../../evil/repo/releases",
                   "https://github.com/esbenkc/ymir/%2e%2e/%2e%2e/evil/repo/releases",
                   "https://github.com/esbenkc/ymir/..\\..\\evil\\repo",
                   "https://github.com/esbenkc/ymir/\t../../evil/repo",
                   "https://github.com/esbenkc/ymir/releases/../../../evil/repo/releases/download/v9/Ymir.dmg",
                   "javascript:alert(1)", "file:///etc/passwd", None, 7, ["x"])
        for link in hostile:
            self.feed.release("v0.1.1", link)
            with self.assertLogs("ymir.update", "INFO"):
                self.assertEqual(update.check(), {"version": "0.1.1", "url": own}, link)

    def test_a_tag_that_carries_a_path_is_not_offered(self) -> None:
        for tag in ("v9.9.9/../../../evil/repo", "v9.9.9?download=1", "9.9.9%2f..", "v9.9.9\n"):
            self.feed.release(tag)
            with self.assertLogs("ymir.update", "INFO"):
                got = update.check()
            self.assertTrue(got is None or got["url"] == "https://github.com/esbenkc/ymir/releases/tag/v9.9.9", (tag, got))

    def test_a_failed_check_takes_an_old_notice_away(self) -> None:
        self.feed.release("v0.1.1")
        with self.assertLogs("ymir.update", "INFO"):
            update.check()
        self.assertIsNotNone(update.found())
        self.feed.answer = (500, b"")
        with self.assertLogs("ymir.update", "WARNING"):
            update.check()
        self.assertIsNone(update.found())

    def test_the_request_names_only_the_version(self) -> None:
        self.feed.release("v0.1.1")
        with self.assertLogs("ymir.update", "INFO"):
            update.check()
        h = {k.lower(): v for k, v in self.feed.headers.items()}
        self.assertEqual(h["user-agent"], "Ymir/0.1.0")
        self.assertEqual(sorted(h), ["accept", "accept-encoding", "connection", "host", "user-agent"])

    def test_a_feed_that_is_not_https_is_refused_without_a_request(self) -> None:
        for url in ("http://example.com/latest.json", "file:///etc/passwd", "ftp://127.0.0.1/x", "latest.json", "http://[bad/x"):
            os.environ["YMIR_UPDATE_URL"] = url
            with mock.patch.object(update.urllib.request, "urlopen") as opened, self.assertLogs("ymir.update", "WARNING") as logs:
                self.assertIsNone(update.check(), url)
            opened.assert_not_called()
            self.assertIn("must be https", logs.output[0])

    def test_the_two_switches_stop_the_watch_before_any_request(self) -> None:
        self.feed.release("v0.1.1")
        stop = threading.Event()
        with mock.patch.dict(os.environ, {"YMIR_NO_UPDATE_CHECK": "1"}):
            update.watch(stop)                           # returns at once
        (store.home() / "settings.json").write_text('{"update_check": false}', encoding="utf-8")
        update.watch(stop)
        self.assertEqual(self.feed.hits, 0)

    def test_the_watch_asks_once_then_waits_a_day(self) -> None:
        self.feed.release("v0.1.1")
        waits = []

        class Stop:
            def wait(self, s: float) -> bool:
                waits.append(s)
                return True

        with self.assertLogs("ymir.update", "INFO"):
            update.watch(Stop())
        self.assertEqual((self.feed.hits, waits), (1, [24 * 3600]))


if __name__ == "__main__":
    unittest.main()
