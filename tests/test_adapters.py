"""The `bazel` adapter runs the launcher for a profile the launcher delivers (ADR 0028), plain Bazel otherwise."""

import json
import os
import subprocess
import sys
import tomllib
import unittest
from pathlib import Path

from dev_platform import engine
from dev_platform.adapters import PYTHON, command_for
from dev_platform.config import parse
from dev_platform.model import Stage
from dev_platform.resolve import Resolution
from tests.helpers import tmpdir

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = json.loads((ROOT / "toolchains" / "manifest.json").read_text())


def config(profile: str):
    return parse(
        tomllib.loads(
            f"""schema_version = 1
[platform]
version = "0.1.0"
sha256 = "{"a" * 64}"
profile = "{profile}"
[project]
name = "t"
[[check]]
id = "b"
adapter = "bazel"
targets = ["//a:t", "//b/..."]
stages = ["pre-merge", "full"]
inputs = ["**"]
"""
        )
    )


def run(profile: str, code: int = 0) -> tuple[dict, list]:
    seen = []

    def executor(cmd, cwd):
        seen.append(cmd)
        return code

    doc = engine.build(
        config(profile),
        Path("/"),
        Resolution("pinned", "0.1.0", None, "d", {"toolchains": MANIFEST}),
        Stage.PRE_MERGE,
        ("a/x",),
        execute=True,
        executor=executor,
    )
    return doc, seen


class BazelAdapter(unittest.TestCase):
    def test_every_launcher_profile_runs_the_launcher_and_no_other_does(self):
        for name, prof in MANIFEST["profiles"].items():
            with self.subTest(name):
                doc, (cmd,) = run(name)
                argv = list(cmd.argv)
                self.assertEqual(doc["checks"][0]["command"], argv)
                self.assertEqual(argv[-2:], ["//a:t", "//b/..."])
                if "bazel" in prof:
                    self.assertEqual(argv[:6], [PYTHON, "-P", "-B", "-m", "dev_platform", "bazel"])
                    self.assertIn("--symlink_prefix=/", argv)  # no links in the project (ADR 0027)
                else:
                    self.assertEqual(argv[:3], ["bazel", "test", "--lockfile_mode=error"])

    def test_a_run_that_is_not_verified_blocks_admission(self):
        doc, _ = run("rust-bazel-9.3", code=1)
        self.assertEqual((doc["admission"], doc["exit"]), ("blocked", 1))

    def test_the_command_runs_this_release_never_a_module_of_the_project(self):
        d = tmpdir(self)
        (d / "dev_platform").mkdir()
        (d / "dev_platform" / "__init__.py").write_text("raise SystemExit('the project ran')\n")
        cmd = command_for(config("rust-bazel-9.3").checks[0], d, bazel_delivery="launcher")
        argv = [sys.executable if a == PYTHON else a for a in cmd.argv]
        env = {"PATH": os.environ["PATH"], "HOME": str(d), **dict(cmd.env)}
        r = subprocess.run([*argv[:6], "--help"], cwd=d, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--output-user-root", r.stdout)


if __name__ == "__main__":
    unittest.main()
