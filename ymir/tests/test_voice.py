import os
import unittest
from unittest import mock

from ymir import voice


class RouteRegex(unittest.TestCase):
    def name(self, t):
        m = voice.ROUTE.match(t)
        return m.group("name").strip(" -") if m else None

    def test_named_thread_or_channel(self):
        self.assertEqual(self.name("in the payouts thread, can we retry"), "payouts")
        self.assertEqual(self.name("Uh, in the demo-unit thread, so"), "demo-unit")
        self.assertEqual(self.name("In the reviews thread, reply to them"), "reviews")
        self.assertEqual(self.name("in #support channel: backlog"), "#support")

    def test_no_route(self):
        self.assertIsNone(self.name("remind Sol about the refund queue"))
        self.assertIsNone(self.name("Forge found a engineer in the thread already"))


class Config(unittest.TestCase):
    def test_off_without_a_whisper_url(self):
        with mock.patch.dict(os.environ, {"YMIR_WHISPER_URL": ""}):
            self.assertFalse(voice.enabled())
        with mock.patch.dict(os.environ, {"YMIR_WHISPER_URL": "http://127.0.0.1:8178/inference"}):
            self.assertTrue(voice.enabled())

    def test_clean_keeps_raw_without_a_cleanup_model(self):
        with mock.patch.dict(os.environ, {"YMIR_VOICE_LLM_URL": ""}):
            self.assertEqual(voice.clean("uh book a battery check for Friday"), "uh book a battery check for Friday")

    def test_guard_keeps_raw_when_the_model_rewrites(self):
        raw = "uh so the Austin pilot needs more engineers"
        self.assertEqual(voice._guard(raw, "ok"), raw)
        self.assertEqual(voice._guard(raw, "So the Austin pilot needs more engineers."),
                         "So the Austin pilot needs more engineers.")

    def test_subtitle_credits_on_silence_are_dropped(self):
        self.assertEqual(voice._credits("Subtitles by the community"), "")
        self.assertEqual(voice._credits("Send the payout batch tonight"), "Send the payout batch tonight")


if __name__ == "__main__":
    unittest.main()
