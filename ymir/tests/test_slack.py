import json
import unittest
from pathlib import Path

from ymir.slack import normalize


class SlackTests(unittest.TestCase):
    def test_samples(self):
        for name, label in [("github", "View commit"), ("netlify", "Site build 418"),
                            ("sentry", "New issue in checkout"), ("grafana", "Open dashboard")]:
            with self.subTest(name=name):
                sample = Path(__file__).with_name("slack") / (name + ".json")
                text, card = normalize(json.loads(sample.read_text()))
                self.assertTrue(text)
                self.assertIn(label, json.dumps(card))

    def test_nested_fallback(self):
        section = {"type": "rich_text_section", "elements": [{"type": "text", "text": "Deployed"}]}
        text, _ = normalize({"blocks": [{"type": "rich_text", "elements": [section]}]})
        self.assertEqual(text, "Deployed")

    def test_no_actions(self):
        data = {"attachments": [{"title": "Link", "title_link": "javascript:alert(1)", "color": "url(x)",
                                 "actions": [{"text": "Jump", "url": "data:text/html,x"}]}]}
        _, card = normalize(data)
        self.assertEqual(card["groups"][0]["color"], "")
        self.assertFalse(any(row["url"] for row in card["groups"][0]["rows"]))

    def test_no_content(self):
        for value in (None, [], {"title": "Native event"}, {"attachments": [None]}, {"blocks": "wrong"}):
            with self.assertRaises(ValueError):
                normalize(value)

    def test_actions_build_result(self):
        link = "https://example.org/sample/docs/commit/ea91282"
        result = "Build passed\n" + link
        section = {"type": "section", "text": {"type": "mrkdwn", "text": result}}
        text, card = normalize({"text": "Success", "blocks": [section]})
        self.assertEqual(text, "Success")
        self.assertEqual(card["groups"][0]["rows"][1]["text"], result)
