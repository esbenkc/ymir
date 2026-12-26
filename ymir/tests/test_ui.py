"""static/lib.js, the UI's pure logic, run in node: the light markdown must escape before it formats (agent text is
untrusted), links stay on safe schemes, mentions only match real @Names, widgets are sandboxed and key boxes only
accept paths under ~/.config. Skipped when node is not installed."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

LIB = Path(__file__).resolve().parent.parent / "static" / "lib.js"
NODE = shutil.which("node")

HARNESS = r"""
const k = require(process.argv[1]);
const names = [["Odin", "agent"], ["You", "me"]];
const out = { md: {}, misc: {}, sched: {} };
out.md.script = k.md("<script>alert(1)</script> <img src=x onerror=alert(1)>");
k.setChannels([{ name: "lab", msg_id: 130 }]);
out.md.refs = k.md("See #55 in #lab, not #unknown, PR #96, `#7`, colour #fff.");
out.md.widget = k.md("Before\n```widget\n<button onclick=\"ymir.send('yes')\">Yes</button>\n```\nAfter");
out.md.secret = k.md("Before\n```secret\n{\"name\": \"acme\", \"label\": \"Acme <b>key\", \"file\": \"~/.config/acme/key\"}\n```\n```secret\n{\"name\": \"x\", \"file\": \"~/.config/x/y.env\", \"env\": \"X_KEY\"}\n```");
out.md.secretBad = [k.md("```secret\n{\"name\": \"t\", \"file\": \"~/.ssh/authorized_keys\"}\n```"), k.md("```secret\n{\"name\": \"t\", \"file\": \"~/.config/a/../../.ssh/x\"}\n```"), k.md("```secret\nnot json\n```"), k.md("```secret\n{\"name\": \"t\", \"file\": \"~/.config/key\"}\n```")];
out.md.widgetOpen = k.md("```widget\n<div>half");
out.md.widgetBig = k.md("```widget\n" + "x".repeat(k.WIDGET_MAX + 1) + "\n```");
out.md.paste = k.md("See here:\n\n" + k.pasteFence("<b>line 1</b>\n```\ncode\n```\n**end**") + "\n\nAfter");
out.misc.bigPaste = [k.isBigPaste("short text"), k.isBigPaste("word ".repeat(100)), k.isBigPaste("a\n".repeat(12)), k.isBigPaste("x".repeat(800))];
out.md.jsLink = k.md("[click](javascript:alert(1))");
out.md.dataLink = k.md("[click](data:text/html,hi)");
out.md.urlTail = k.md("See https://example.com/a?b=1&c=2. Thanks");
out.md.local = k.md("[thread](/#m12)");
out.md.attr = k.md('[x](https://example.com/"onmouseover="alert(1))');
out.md.code = k.md("`**not bold** <b>` and **bold**");
out.md.block = k.md("```\n<b>x</b>\n**y**\n```");
out.md.lists = k.md("- a\n- b\n\n1. c\n2. d");
out.md.table = k.md("Before\n| Role | Model |\n|---|--:|\n| Ana <b> | **Opus** |\n| `a|b` |\nAfter");
out.md.noTable = k.md("a | b\nc | d");
out.md.mentions = k.md("@Odin and @you, not mail@Odin or @Odinsen", names);
out.md.quoteEsc = k.md('He said "hi" & left', names);
out.sched = { h1: k.schedText("every:60"), h2: k.schedText("every:120"), m15: k.schedText("every:15"), m90: k.schedText("every:90"),
  wd: k.schedText("weekdays:08:00"), daily: k.schedText("daily:07:30"), bad: k.schedText("hourly"), empty: k.schedText("") };
out.misc.secMs = [k.secMs(1797551568.5), k.secMs(1797551568500), Number.isFinite(k.secMs("2026-12-17T10:00:00.123456+00:00"))];
out.misc.safeHref = ["https://example.com", "mailto:a@example.com", "/x", "//evil.com", "javascript:1", "#m12", "#evil"].map(k.safeHref);
const seen = (hidden, focused, notchShown, notchPage, notchMode) => k.seenNow({ hidden, focused, notchShown, notchPage, notchMode });
out.seen = { old: [seen(false, true, false), seen(false, false, false), seen(true, true, false)],
  shown: [seen(false, true, true), seen(false, false, true), seen(true, true, true)],
  notch: [seen(false, true, true, true, "full"), seen(false, true, true, true, "strip"), seen(false, false, true, true, "full"), seen(false, true, true, true, "pill")] };
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(NODE, "node is not installed")
class LibTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r = subprocess.run([NODE, "-e", HARNESS, str(LIB)], capture_output=True, text=True, encoding="utf-8",
                           timeout=30)
        if r.returncode:
            raise AssertionError(r.stderr)
        cls.o = json.loads(r.stdout)

    # ---- when the open thread counts as seen ----

    def test_seen_rule_without_the_notch_is_the_rule_of_0_1_0(self):
        # Windows, Linux, a browser, a Mac with the notch off: visible = seen, with or without the keyboard.
        self.assertEqual(self.o["seen"]["old"], [True, True, False])

    def test_seen_rule_where_the_notch_is_shown(self):
        # The big window: visible and with the keyboard. The notch's own page: only while its column shows the thread.
        self.assertEqual(self.o["seen"]["shown"], [True, False, False])
        self.assertEqual(self.o["seen"]["notch"], [True, False, False, False])

    # ---- markdown: escape first, then format ----

    def test_references_open_messages_and_channels(self):
        h = self.o["md"]["refs"]
        self.assertIn('<a class="ref" href="#m55">#55</a>', h)
        self.assertIn('<a class="ref" href="#t130">#lab</a>', h)
        self.assertIn("not #unknown", h)
        self.assertIn("PR #96", h)
        self.assertIn("<code>#7</code>", h)
        self.assertIn("colour #fff", h)

    def test_html_is_escaped(self):
        h = self.o["md"]["script"]
        self.assertNotIn("<script", h)
        self.assertNotIn("<img", h)
        self.assertIn("&lt;script&gt;", h)

    def test_big_paste_is_a_folded_block(self):
        h = self.o["md"]["paste"]
        self.assertIn('<details class="paste">', h)
        self.assertIn("Pasted text \u00b7 6 words \u00b7 5 lines", h)
        self.assertIn("&lt;b&gt;line 1&lt;/b&gt;", h)          # escaped, never formatted
        self.assertNotIn("<strong>end", h)
        self.assertIn("**end**</pre></details><p>After</p>", h)   # the inner ``` did not end the block
        self.assertTrue(h.startswith("<p>See here:</p>"))
        self.assertEqual(self.o["misc"]["bigPaste"], [False, True, True, True])

    def test_widget_is_a_sandboxed_srcdoc_frame(self):
        h = self.o["md"]["widget"]
        self.assertEqual(h.count("<iframe"), 1)
        self.assertIn('sandbox="allow-scripts"', h)
        self.assertNotIn("allow-same-origin", h)
        self.assertNotIn("<button", h)                           # the widget's own markup lives escaped inside srcdoc
        self.assertIn("&lt;button", h)
        self.assertIn("connect-src &#39;none&#39;", h)
        self.assertTrue(h.startswith("<p>Before</p>") and h.endswith("<p>After</p>"))

    def test_secret_fence_is_a_masked_field_with_its_slot_number(self):
        h = self.o["md"]["secret"]
        self.assertEqual(h.count('type="password"'), 2)
        self.assertIn('data-sec="0" data-name="acme"', h)
        self.assertIn('data-sec="1" data-name="x"', h)
        self.assertIn("Acme &lt;b&gt;key", h)
        self.assertNotIn("<pre>", h)

    def test_secret_fence_outside_config_is_refused(self):
        for h in self.o["md"]["secretBad"]:
            self.assertIn("Key box rejected", h)
            self.assertNotIn("password", h)

    def test_open_or_huge_widget_does_not_render(self):
        self.assertIn("Building widget", self.o["md"]["widgetOpen"])
        self.assertNotIn("<iframe", self.o["md"]["widgetOpen"])
        self.assertNotIn("<iframe", self.o["md"]["widgetBig"])

    def test_unsafe_link_schemes_stay_text(self):
        self.assertNotIn("<a", self.o["md"]["jsLink"])
        self.assertNotIn("<a", self.o["md"]["dataLink"])

    def test_link_cannot_break_out_of_href(self):
        h = self.o["md"]["attr"]
        self.assertRegex(h, r'<a href="[^"]*" target="_blank" rel="noopener noreferrer">x</a>')
        self.assertNotIn('"onmouseover', h)

    def test_external_links_open_safely_and_drop_trailing_punctuation(self):
        h = self.o["md"]["urlTail"]
        self.assertIn('href="https://example.com/a?b=1&amp;c=2"', h)
        self.assertIn('rel="noopener noreferrer"', h)
        self.assertIn('target="_blank"', h)
        self.assertIn("</a>. Thanks", h)

    def test_same_origin_links_stay_in_the_tab(self):
        h = self.o["md"]["local"]
        self.assertIn('href="/#m12"', h)
        self.assertNotIn("_blank", h)

    def test_code_is_literal(self):
        h = self.o["md"]["code"]
        self.assertIn("<code>**not bold** &lt;b&gt;</code>", h)
        self.assertIn("<strong>bold</strong>", h)
        b = self.o["md"]["block"]
        self.assertIn("<pre><code>&lt;b&gt;x&lt;/b&gt;\n**y**</code></pre>", b)

    def test_table(self):
        h = self.o["md"]["table"]
        self.assertTrue(h.startswith('<p>Before</p><div class="tbl"><table><thead><tr><th>Role</th><th style="text-align:right">Model</th>'))
        self.assertIn('<td>Ana &lt;b&gt;</td><td style="text-align:right"><strong>Opus</strong></td>', h)
        self.assertIn('<td><code>a|b</code></td><td style="text-align:right"></td>', h)   # | in code stays; short row is padded
        self.assertTrue(h.endswith("</table></div><p>After</p>"))
        self.assertNotIn("<table", self.o["md"]["noTable"])                  # no |---| line, no table

    def test_lists(self):
        h = self.o["md"]["lists"]
        self.assertIn("<ul><li>a</li><li>b</li></ul>", h)
        self.assertIn("<ol><li>c</li><li>d</li></ol>", h)

    def test_mentions_match_whole_known_names_only(self):
        h = self.o["md"]["mentions"]
        self.assertIn('<span class="mention">@Odin</span> and', h)
        self.assertIn('<span class="mention me">@you</span>', h)
        self.assertIn("mail@Odin", h)                       # an address, not a tag
        self.assertIn("@Odinsen", h)
        self.assertNotIn('">@Odinsen', h)
        self.assertEqual(h.count('class="mention'), 2)
        self.assertIn("&quot;hi&quot; &amp; left", self.o["md"]["quoteEsc"])

    # ---- words ----

    def test_schedule_words(self):
        s = self.o["sched"]
        self.assertEqual(s["h1"], "every hour")
        self.assertEqual(s["h2"], "every 2 h")
        self.assertEqual(s["m15"], "every 15 min")
        self.assertEqual(s["m90"], "every 90 min")
        self.assertEqual(s["wd"], "weekdays 08:00")
        self.assertEqual(s["daily"], "daily 07:30")
        self.assertEqual((s["bad"], s["empty"]), ("", ""))

    def test_times_and_hrefs(self):
        a, b, iso_ok = self.o["misc"]["secMs"]
        self.assertEqual(a, 1797551568500)
        self.assertEqual(b, 1797551568500)
        self.assertTrue(iso_ok)
        self.assertEqual(self.o["misc"]["safeHref"], ["https://example.com", "mailto:a@example.com", "/x", "", "", "#m12", ""])


if __name__ == "__main__":
    unittest.main()
