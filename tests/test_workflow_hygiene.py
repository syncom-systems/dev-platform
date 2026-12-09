"""This repository's own workflows meet the rules it imposes (ADR 0014, 0018): actions pinned by commit, no persisted
checkout credentials, an explicit top-level token scope, and no caches in the trust paths."""

from __future__ import annotations

import re
import unittest

from tests.helpers import ROOT

WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))


class WorkflowHygiene(unittest.TestCase):
    def test_there_are_workflows(self):
        self.assertTrue(WORKFLOWS)

    def test_every_action_is_pinned_by_commit(self):
        for wf in WORKFLOWS:
            for n, line in enumerate(wf.read_text().splitlines(), 1):
                m = re.match(r"^\s*-?\s*uses:\s*([^\s#]+)", line)
                if m and not m[1].startswith("./"):
                    with self.subTest(workflow=wf.name, line=n):
                        self.assertRegex(m[1], r"@[0-9a-f]{40}$")

    def test_checkouts_do_not_persist_credentials(self):
        for wf in WORKFLOWS:
            lines = wf.read_text().splitlines()
            for n, line in enumerate(lines):
                if "actions/checkout@" in line:
                    with self.subTest(workflow=wf.name, line=n + 1):
                        self.assertIn("persist-credentials: false", " ".join(lines[n : n + 8]))

    def test_every_workflow_scopes_its_token_at_the_top(self):
        for wf in WORKFLOWS:
            with self.subTest(workflow=wf.name):
                self.assertRegex(wf.read_text(), re.compile(r"^permissions:", re.M))

    def test_no_cache_action_or_cache_input(self):
        for wf in WORKFLOWS:
            with self.subTest(workflow=wf.name):
                self.assertIsNone(
                    re.search(r"actions/cache@|^\s*(?:with:\s*\{[^}]*)?cache:", wf.read_text(), re.M)
                )


if __name__ == "__main__":
    unittest.main()
