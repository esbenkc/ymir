import json
import unittest
from unittest.mock import patch

from scripts import release_train as train


class Train(unittest.TestCase):
    def test_paths(self):
        for path in ("docs/a", "web-demo/player.js", "site/index.html", "ymir/tests/test_a.py", "ymir/README.md"):
            self.assertFalse(train.app(path))
        for path in ("ymir/static/app.js", "ymir/demo/story.json", "packaging/desktop/build.py", "pyproject.toml"):
            self.assertTrue(train.app(path))

    def test_order(self):
        with patch.object(train, "git", side_effect=["one\ntwo", "web-demo/a", "ymir/app.py"]), \
             patch.object(train, "run", return_value=json.dumps([{"base": {"ref": "main"},
                                                                     "merged_at": "now",
                                                                     "merge_commit_sha": "two"}])):
            self.assertEqual(train.candidate("base"), "HEAD")

    def test_unmerged_app_commit_stops(self):
        with patch.object(train, "git", side_effect=["one", "ymir/app.py"]), \
             patch.object(train, "run", return_value="[]"):
            with self.assertRaises(ValueError):
                train.candidate("base")

    def test_pre_squash_commit_stops(self):
        with patch.object(train, "git", side_effect=["one", "ymir/app.py"]), \
             patch.object(train, "run", return_value=json.dumps([{"base": {"ref": "main"},
                                                                     "merged_at": "now",
                                                                     "merge_commit_sha": "other"}])):
            with self.assertRaises(ValueError):
                train.candidate("base")

    def simulate(self, conclusion, reject=False, latest="v0.1.2"):
        self.state = {"pending": ["v0.1.3", "abc"], "base": "v0.1.2"}
        self.events = []

        def run(*args):
            if args[1] == "api":
                if "/git/ref/" in args[-1]:
                    return json.dumps({"object": {"type": "commit", "sha": "abc"}})
                if args[-1].endswith("/latest"):
                    return json.dumps({"tag_name": latest})
                return json.dumps({"workflow_runs": [
                    {"head_branch": "v0.1.3", "head_sha": "abc", "conclusion": conclusion}
                ]})
            self.events.append(args[-1] if args[0] == "bash" else "publish")
            if reject:
                raise ValueError("signature")

        with patch.object(train, "run", run):
            train.tick(self.state)

    def test_bad_signature(self):
        with self.assertRaises(ValueError):
            self.simulate("success", True)
        self.assertEqual(self.events, ["draft"])

    def test_red(self):
        with self.assertRaises(ValueError):
            self.simulate("failure")
        self.assertFalse(self.events)

    def test_running(self):
        self.simulate(None)
        self.assertFalse(self.events)

    def test_publish(self):
        self.simulate("success")
        self.assertEqual(self.events, ["draft", "publish", "links"])
        self.assertNotIn("pending", self.state)

    def test_resume(self):
        self.simulate("success", latest="v0.1.3")
        self.assertEqual(self.events, ["links"])
