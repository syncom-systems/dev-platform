"""Static authority check (ADR 0029 decision 1) and its effect on a verified run."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from dev_platform import authority
from tests.helpers import ROOT


def kinds(path: str, text: str) -> list[str]:
    return [f["kind"] for f in authority.file_findings(path, text)]


class Findings(unittest.TestCase):
    def test_definitions_in_bzl(self):
        text = (
            "def _impl(ctx):\n    pass\n\n"
            "my_rule = rule(implementation = _impl)\n"
            "my_aspect = aspect(implementation = _impl)\n"
            "_t = transition(implementation = _impl, inputs = [], outputs = [])\n"
            "my_repo = repository_rule(implementation = _impl)\n"
            "my_ext = module_extension(implementation = _impl)\n"
        )
        self.assertEqual(
            sorted(kinds("tools/defs.bzl", text)),
            ["aspect", "module-extension", "repository-rule", "rule", "transition"],
        )

    def test_macros_and_providers_are_the_projects(self):
        text = (
            'load("@rules_rust//rust:defs.bzl", "rust_library")\n'
            "Info = provider(fields = ['x'])\n"
            "def my_lib(name, **kw):\n    rust_library(name = name, **kw)\n"
        )
        self.assertEqual(kinds("tools/macros.bzl", text), [])
        self.assertEqual(kinds("pkg/BUILD.bazel", 'my_lib(name = "x", srcs = ["a.rs"])\n'), [])

    def test_toolchains(self):
        self.assertEqual(
            kinds("tc/BUILD.bazel", 'toolchain(name = "t", toolchain = ":x", toolchain_type = ":y")\n'),
            ["toolchain"],
        )
        self.assertEqual(kinds("MODULE.bazel", 'register_toolchains("//tc:all")\n'), ["toolchain"])
        # a project's own Lean (the rule also refuses it at analysis, outside the release's Lean repositories)
        self.assertEqual(
            kinds(
                "lean/BUILD.bazel",
                'dp_lean_toolchain(name = "l", lean = ":lean", files = ":f", version = "4.31.0")\n',
            ),
            ["toolchain"],
        )

    def test_module_file(self):
        text = (
            'bazel_dep(name = "rules_rust", version = "0.74.0")\n'
            'rust = use_extension("@rules_rust//rust:extensions.bzl", "rust")\n'
            'rust.toolchain(edition = "2021")\n'
            'crates = use_extension("@rules_rust//dev_platform:crates.bzl", "crates")\n'
            'crates.from_lock(lock = "//:dependencies.lock")\n'
            'verify = use_extension("@rules_rust//dev_platform:verify.bzl", "verify")\n'
            'use_repo(verify, "dp_lean_4_31", "dp_leanpkg_aeneas")\n'
            'python = use_extension("@rules_python//python/extensions:python.bzl", "python")\n'
            'pip = use_extension("@rules_python//python/extensions:pip.bzl", "pip")\n'
            'http_archive = use_repo_rule("@bazel_tools//tools/build_defs/repo:http.bzl", "http_archive")\n'
            'single_version_override(module_name = "rules_rust", version = "0.70.0")\n'
            'single_version_override(module_name = "platforms", version = "1.0.0")\n'
        )
        self.assertEqual(kinds("MODULE.bazel", text), ["extension-use", "repository-fetch", "override"])
        self.assertEqual(
            kinds("third_party/deps.MODULE.bazel", 'x = use_repo_rule("//a:b.bzl", "c")\n'),
            ["repository-fetch"],
        )

    def test_unparsable_and_workspace(self):
        self.assertEqual(kinds("x.bzl", "def (:\n"), ["unparsed"])
        self.assertEqual(kinds("WORKSPACE", ""), ["workspace"])
        self.assertEqual(kinds("src/lib.rs", "rule(x)\n"), [])


class Cli(unittest.TestCase):
    def test_exit_codes_and_record_refusal(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "proj"
            p.mkdir()
            (p / "MODULE.bazel").write_text('module(name = "p")\n')
            env = {"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"}
            run = lambda *a: subprocess.run(
                [sys.executable, "-m", "dev_platform", "authority", *a],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(run("--project", str(p)).returncode, 0)
            (p / "defs.bzl").write_text("r = rule(implementation = None)\n")
            self.assertEqual(run("--project", str(p)).returncode, 1)
            self.assertEqual(run("--project", str(p), "--record", str(p / "r.json")).returncode, 2)
            self.assertFalse((p / "r.json").exists())


if __name__ == "__main__":
    unittest.main()
