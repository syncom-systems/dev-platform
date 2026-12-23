"""The Claude Code plugin stays a thin adapter over the CLI (ADR 0007)."""

import json
import re
import unittest
from pathlib import Path

from dev_platform import cli

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "integrations" / "claude-code"


class ClaudeCodePlugin(unittest.TestCase):
    def test_the_marketplace_names_this_plugin(self):
        market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
        (entry,) = market["plugins"]
        manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
        self.assertEqual(entry["name"], manifest["name"])
        self.assertEqual((ROOT / entry["source"]).resolve(), PLUGIN)

    def test_it_holds_skills_and_nothing_that_enforces_or_grants(self):
        files = {p.relative_to(PLUGIN).as_posix() for p in PLUGIN.rglob("*") if p.is_file()}
        self.assertEqual(
            files,
            {".claude-plugin/plugin.json", "README.md", "skills/check/SKILL.md", "skills/explain/SKILL.md"},
        )
        manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
        self.assertLessEqual(set(manifest), {"name", "description", "author", "repository", "license"})
        for skill in PLUGIN.glob("skills/*/SKILL.md"):
            self.assertNotIn("allowed-tools", skill.read_text())

    def test_each_skill_runs_a_command_the_cli_accepts(self):
        for skill in PLUGIN.glob("skills/*/SKILL.md"):
            text = skill.read_text()
            self.assertIn(f"\nname: {skill.parent.name}\n", text)
            commands = re.findall(r"^dev-platform (.+)$", text, re.M)
            self.assertEqual(len(commands), 1)
            argv = commands[0].replace("<stage>", "pre-merge").replace("<ref>", "origin/main").split()
            args = cli.build_parser().parse_args(argv)
            self.assertEqual((args.cmd, args.json, args.stage), (skill.parent.name, True, "pre-merge"))


if __name__ == "__main__":
    unittest.main()
