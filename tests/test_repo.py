"""Checks on the vendored skills (adapted from upstream tests/test_repo.py for this repo's layout)."""

import json
import os
import re
import unittest

from _load import ROOT

SKILLS = ["trader-alerts", "trader-analyst", "trader-broker", "trader-budget", "trader-news",
          "trader-rebalance", "trader-risk", "trader-screener"]
# skills that can lead to an order carry the safety block
ORDER_PATH = ["trader-budget", "trader-risk", "trader-broker", "trader-alerts", "trader-rebalance"]
UPSTREAM_COMMIT = "5189e79b9a480755a3733ac9713f5353981dbe18"


def frontmatter(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    return (m.group(1) if m else ""), text


def every_text_file():
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for f in files:
            if f.endswith((".md", ".py", ".json", ".csv", ".txt", ".xml")) or f.startswith("LICENSE"):
                yield os.path.join(base, f)


class Repo(unittest.TestCase):
    def test_the_eight_vendored_skill_folders(self):
        found = sorted(d for d in os.listdir(ROOT)
                       if os.path.isfile(os.path.join(ROOT, d, "SKILL.md")))
        self.assertEqual(found, sorted(SKILLS))

    def test_upstream_source_is_recorded(self):
        with open(os.path.join(ROOT, "UPSTREAM.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn(UPSTREAM_COMMIT, text)
        self.assertTrue(os.path.isfile(os.path.join(ROOT, "LICENSE-trader-skill")))

    def test_frontmatter_name_and_description(self):
        for s in SKILLS:
            fm, text = frontmatter(os.path.join(ROOT, s, "SKILL.md"))
            self.assertIn("name: %s\n" % s, fm + "\n", s)
            self.assertRegex(fm, r"description: ", s)
            self.assertGreater(len(fm), 200, "%s description is too thin" % s)
            self.assertGreater(len(text.splitlines()), 60, s)

    def test_order_path_skills_carry_the_safety_rule(self):
        for s in ORDER_PATH:
            _, text = frontmatter(os.path.join(ROOT, s, "SKILL.md"))
            low = " ".join(text.lower().split())
            self.assertIn("not financial advice", low, s)

    def test_no_em_dashes_and_no_personal_email(self):
        for path in every_text_file():
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            rel = os.path.relpath(path, ROOT)
            self.assertNotIn("—", text, rel)
            self.assertNotIn("jakeschincariol" + "@" + "gmail.com", text, rel)  # built, so this file passes too

    def test_every_python_file_is_tracked_by_git(self):
        """A too-broad .gitignore pattern once hid scripts/secretstore.py: tests passed here, failed on the server."""
        import subprocess
        repo = os.path.dirname(os.path.dirname(ROOT))
        try:
            out = subprocess.run(["git", "ls-files", "--others", "--ignored", "--exclude-standard", "--", "*.py"],
                                 cwd=repo, capture_output=True, text=True, timeout=30).stdout.split()
        except (OSError, subprocess.SubprocessError):
            self.skipTest("git not available")
        self.assertEqual([p for p in out if "__pycache__" not in p], [])

    def test_paper_trading_is_the_default(self):
        with open(os.path.join(ROOT, "trader-budget", "config.example.json")) as fh:
            cfg = json.load(fh)
        self.assertIs(cfg["paper"], True)
        self.assertIs(cfg.get("allow_options", False), False)


if __name__ == "__main__":
    unittest.main()
