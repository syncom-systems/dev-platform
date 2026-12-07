"""Static no-Cargo check (ADR 0029): every rule can fail and mentions do not, a project scan, and the CLI."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from dev_platform import nocargo
from tests.helpers import ROOT


class Rules(unittest.TestCase):
    def test_every_case(self):
        for path, text, expect in nocargo.CASES:
            with self.subTest(path=path, text=text):
                found = nocargo.scan([path], lambda _p, t=text: t)
                self.assertEqual(bool(found), expect, found)

    def test_selftest_reports_no_failure(self):
        self.assertEqual(nocargo.selftest(), [])

    def test_findings_name_file_line_and_rule(self):
        [f] = nocargo.scan(["app/ios/build-core.sh"], lambda _p: "set -e\ncargo build --release\n")
        self.assertEqual((f["path"], f["line"], f["rule"]), ("app/ios/build-core.sh", 2, "cargo"))

    def test_history_is_not_read(self):
        self.assertIsNone(nocargo.classify("docs/adr/0001-x.md"))
        self.assertIsNone(nocargo.classify("sub/CHANGELOG.md"))
        self.assertIsNotNone(nocargo.classify("MODULE.bazel"))
        self.assertIsNotNone(nocargo.classify("third_party/x.bzl"))


class ProjectScan(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.p = Path(self.td.name) / "proj"
        self.p.mkdir()

    def tearDown(self):
        self.td.cleanup()

    def _cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "dev_platform", "no-cargo", *args],
            capture_output=True,
            text=True,
            cwd=ROOT,
            env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"},
        )

    def test_clean_and_dirty_project(self):
        (self.p / "MODULE.bazel").write_text('module(name = "p")\n')
        (self.p / "Cargo.toml").write_text('[package]\nname = "p"\n')
        r = self._cli("--project", str(self.p))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        (self.p / "build.rs").write_text('fn main() { let _ = std::env::var("CARGO"); }\n')
        (self.p / "bazel-out").mkdir()
        (self.p / "bazel-out" / "x.sh").write_text("cargo build\n")  # Bazel output links are not read
        rec_path = Path(self.td.name) / "rec.json"
        r = self._cli("--project", str(self.p), "--record", str(rec_path))
        self.assertEqual(r.returncode, 1)
        rec = json.loads(rec_path.read_text())
        self.assertEqual(rec["schema"], nocargo.SCHEMA)
        self.assertEqual(
            [(f["path"], f["rule"]) for f in rec["findings"]], [("build.rs", "reads the Cargo path (CARGO)")]
        )

    def test_record_inside_the_project_is_refused_without_a_pin_file(self):
        r = self._cli("--project", str(self.p), "--record", str(self.p / "rec.json"))
        self.assertEqual(r.returncode, 2)
        self.assertFalse((self.p / "rec.json").exists())

    def test_selftest_cli(self):
        r = self._cli("--selftest")
        self.assertEqual(r.returncode, 0)
        self.assertIn("PASS", r.stdout)


if __name__ == "__main__":
    unittest.main()
