"""Run: python -m unittest discover tests"""
import contextlib
import io
import json
import os
import sys
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import mdlinkcheck  # noqa: E402

FIXTURE = os.path.join(HERE, "fixture")


def run_json(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = mdlinkcheck.main([FIXTURE, "--root", FIXTURE, "--offline", "--no-git", "--format", "json", *args])
    return code, json.loads(out.getvalue())


class FixtureTest(unittest.TestCase):
    def test_finds_exactly_the_planted_dead_links(self):
        code, data = run_json()
        self.assertEqual(code, 1)
        broken = sorted(r["target"] for r in data["results"] if r["status"] == "broken")
        self.assertEqual(broken, sorted([
            "docs/missing.md", "docs/Guide.md#nope", "#nothing-here", "docs/guide.md",
            "", "no-such-ref", "img/gone.png", "img/nope.svg", "nowhere.md",
        ]))
        self.assertEqual(data["summary"]["warn"], 0)

    def test_ignore_flag(self):
        code, data = run_json("--ignore", ".", "--exclude", "README.md")
        self.assertEqual(code, 0)
        self.assertEqual(data["summary"]["broken"], 0)


class InteractiveTest(unittest.TestCase):
    """Double-click mode: prompts are answered by a scripted input()."""

    def run_interactive(self, answers, dropped=()):
        it = iter(answers)

        def fake_input(prompt=""):
            try:
                return next(it)
            except StopIteration:
                raise EOFError

        out = io.StringIO()
        with unittest.mock.patch("builtins.input", fake_input), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = mdlinkcheck.interactive(list(dropped))
        return code, out.getvalue()

    def test_prompts_for_folder_and_reports(self):
        # quoted path as produced by drag-and-drop, then "n" = offline, then window closed
        code, out = self.run_interactive([f'"{FIXTURE}"', "n"])
        self.assertEqual(code, 1)
        self.assertIn("broken", out)
        self.assertIn("skipped", out)

    def test_bad_path_reprompts(self):
        code, out = self.run_interactive([r"C:\definitely\not\here", "", f"{FIXTURE}", "n", ""])
        self.assertIn("Not found", out)
        self.assertIn("broken", out)

    def test_folder_dropped_on_exe(self):
        with unittest.mock.patch.object(mdlinkcheck, "check_url", return_value=("ok", "")):
            code, out = self.run_interactive([], dropped=[FIXTURE])
        self.assertEqual(code, 1)
        self.assertIn("docs/missing.md", out)

    def test_not_interactive_when_piped(self):
        self.assertFalse(mdlinkcheck.launched_in_own_window())


class UnitTest(unittest.TestCase):
    def test_slugify(self):
        self.assertEqual(mdlinkcheck.slugify("FAQ and Tips!"), "faq-and-tips")
        self.assertEqual(mdlinkcheck.slugify("Use `foo_bar()` [here](x.md)"), "use-foo_bar-here")
        self.assertEqual(mdlinkcheck.slugify("Café Ñandú"), "café-ñandú")

    def test_bare_url_trailing_punctuation(self):
        links = mdlinkcheck.extract_links("a.md", "See (https://x.org/a_(b)). Or https://y.org/.")
        self.assertEqual([l.target for l in links], ["https://x.org/a_(b)", "https://y.org/"])

    def test_code_is_ignored(self):
        text = "`[a](b.md)`\n\n````\n```\n[c](d.md)\n```\n````\n<!-- [e](f.md) -->"
        self.assertEqual(mdlinkcheck.extract_links("a.md", text), [])


if __name__ == "__main__":
    unittest.main()
