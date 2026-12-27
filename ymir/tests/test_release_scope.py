import unittest
from pathlib import Path


class SigningScope(unittest.TestCase):
    def test_tag_only(self):
        workflow = Path(__file__).resolve().parents[2] / ".github/workflows/desktop.yml"
        build, rest = workflow.read_text().split("\n  proof:")
        gate = "github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')"
        self.assertIn("environment: ${{ " + gate + " && 'release' || 'unsigned' }}", build)
        self.assertIn("RELEASE_BUILD: ${{ " + gate + " }}", build)
        self.assertIn("if: " + gate, rest)
        self.assertNotIn("secrets.APPLE_", rest)
        self.assertEqual(build.count("if: runner.os == 'macOS' && env.RELEASE_BUILD == 'true'"), 3)
        for step in build.split("\n      - "):
            if "secrets.APPLE_" in step:
                self.assertIn("env.RELEASE_BUILD == 'true'", step)
        self.assertIn('test -n "$identity"', build)
        self.assertIn('xcrun stapler validate "$f"', build)

    def test_gatekeeper_matches_release_job(self):
        root = Path(__file__).resolve().parents[2]
        smoke = (root / "packaging/desktop/smoke.py").read_text()
        workflow = (root / ".github/workflows/desktop.yml").read_text()
        self.assertIn('signed = os.environ.get("RELEASE_BUILD") == "true"', smoke)
        self.assertNotIn("RELEASE_BUILD:", workflow.split("\n  proof:")[1])
        self.assertIn('"accepted" if signed else "rejected"', smoke)
