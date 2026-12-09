"""This repository obeys what it imposes (ADR 0029): Cargo, uv, uvx and pip never execute here, whether in
development, bootstrapping, dependency resolution, tests, CI, provisioning or release publication.

The platform's own static check (`dev-platform no-cargo`) reads the repository. Three kinds of file are outside it, by
name and for a stated reason, and a test pins each exclusion so that it cannot grow unnoticed:

- history (`docs/adr`, `CHANGELOG.md`, `releases/`): what was run then;
- negative controls: projects whose purpose is to attempt a forbidden command so that the platform refuses it
  (`qualification/consumers/`, `fixtures-real/`). They are built only through the launcher, never run by this
  repository;
- the prevention code, its tests and the documents that describe it name Cargo in strings and tables without running
  it. For Cargo only; no such exemption exists for uv, uvx and pip.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import unittest

from dev_platform import nocargo
from tests.helpers import ROOT

HISTORY = re.compile(r"^(?:releases/|docs/adr/|CHANGELOG\.md$)")
NEGATIVE_CONTROLS = ("qualification/consumers/", "fixtures-real/")
CARGO_RULES_NAME_ONLY = re.compile(r"^(?:src/|tests/|docs/)")
#: A finding that names uv, uvx, pip, pipx or their installers is a package-manager finding; every other finding is
#: a Cargo finding. A finding that names both counts as a package-manager finding (the stricter reading).
PM_FINDING = re.compile(
    r"\buvx?\b|\bpipx?\d*(?:\.\d+)*\b|\bensurepip\b|get-pip|astral[.-]sh|python3?-pip|`(?:pip|uv)`|\[tool\.uv\]|cache runs pip"
    r"|uv lock file|package[- ]manager",
    re.IGNORECASE,
)


def tracked() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    return sorted(f for f in out.split("\0") if f and (ROOT / f).is_file())


def is_package_manager(finding: dict) -> bool:
    return bool(PM_FINDING.search(f"{finding['rule']} {finding['text']}"))


FORBIDDEN_TOOLS = frozenset({"uv", "uvx", "pip", "pipx", "cargo", "rustup"})


def manifest_offenders(manifest: dict) -> list[tuple[str, str]]:
    """(profile, tool) of every pinned tool that is a package manager, is probed through one, is a Cargo, or
    pins a Cargo archive."""
    return [
        (name, tool)
        for name, profile in manifest["profiles"].items()
        for tool, spec in profile["tools"].items()
        if tool in FORBIDDEN_TOOLS
        or any(
            nocargo.is_pm_word(a) or nocargo.is_cargo_word(a)
            for a in [(spec.get("probe") or {}).get("argv", [""])[0]]
        )
        or str(spec.get("purl", "")).startswith(("pkg:pypi/uv@", "pkg:pypi/pip@"))
        or any(
            re.match(r"cargo(?:-|\.|$)", c.get("archive", ""))
            for src in (spec.get("source") or {}).values()
            for c in src.get("components", [])
        )
    ]


def findings() -> list[dict]:
    files = [f for f in tracked() if not HISTORY.match(f) and not f.startswith(NEGATIVE_CONTROLS)]
    return nocargo.scan(files, lambda p: (ROOT / p).read_text(encoding="utf-8"))


class Architecture(unittest.TestCase):
    """The repository is what ADR 0028, 0029 and 0031 say it is: one Bazel delivery path, one dependency
    authority, no generated project files and no package manager."""

    def sources(self):
        for f in tracked():
            if f.startswith("src/") and f.endswith((".py", ".bzl", ".frag", ".tmpl", ".sh")):
                yield f, (ROOT / f).read_text(encoding="utf-8")

    def test_no_materialization_remains(self):
        for f, text in self.sources():
            with self.subTest(file=f):
                self.assertNotIn("toolchain materialize", text)
        bazel_dir = {
            f.split("/", 3)[3]
            for f in tracked()
            if f.startswith("src/dev_platform/bazel/") and f.count("/") >= 3
        }
        self.assertFalse(
            {n for n in bazel_dir if n.startswith(("module.", "bazelrc.", "BUILD.base", "BUILD.python"))}
        )

    def test_one_dependency_authority_for_python(self):
        names = [
            f for f in tracked() if "python_lock" in f or f.endswith(("requirements.txt", "requirements.in"))
        ]
        self.assertEqual([f for f in names if not f.startswith(NEGATIVE_CONTROLS)], [])
        for f, text in self.sources():
            if f.endswith(("rules_python_pip_refuse.bzl.frag", "rules_python_uv_refuse.bzl.frag")):
                continue
            with self.subTest(file=f):
                # only rules_python's own tags may name pip.parse; the platform's overlay adds none
                self.assertNotIn("requirements_lock =", text)

    def test_the_platform_tools_are_locked_by_its_own_lifecycle(self):
        lock = json.loads((ROOT / "src/dev_platform/bazel/pytools/dependencies.lock").read_text())
        self.assertEqual(lock["schema"], "dev-platform.dependencies-lock/v1")
        self.assertTrue((ROOT / "src/dev_platform/bazel/pytools/dependencies.toml").is_file())


class RepositoryCompliance(unittest.TestCase):
    def test_no_package_manager_is_invoked_anywhere(self):
        bad = [f for f in findings() if is_package_manager(f)]
        self.assertEqual(bad, [], "uv, uvx and pip never run in this repository (ADR 0029)")

    def test_cargo_is_not_executed_by_any_execution_surface(self):
        bad = [
            f for f in findings() if not is_package_manager(f) and not CARGO_RULES_NAME_ONLY.match(f["path"])
        ]
        self.assertEqual(bad, [], "Cargo never runs in this repository (ADR 0029)")

    def test_what_names_cargo_without_running_it_is_only_prevention_code_tests_and_docs(self):
        paths = {
            f["path"]
            for f in findings()
            if not is_package_manager(f) and CARGO_RULES_NAME_ONLY.match(f["path"])
        }
        self.assertLessEqual(
            paths,
            {
                "docs/uniffi.md",
                "docs/verification.md",
                "src/dev_platform/bazel/uniffi.bzl",
                "src/dev_platform/bazel/verify.bzl",
                "src/dev_platform/bazel_launch.py",
                "tests/test_bazel_launch.py",
            },
            "a new file names Cargo in a way the check reads as an invocation: reword it, or justify it here",
        )

    def test_negative_controls_are_only_these(self):
        flagged = {
            f["path"].split("/")[0] + "/" + f["path"].split("/")[1] + "/"
            for f in nocargo.scan(
                [p for p in tracked() if p.startswith(NEGATIVE_CONTROLS)],
                lambda p: (ROOT / p).read_text(encoding="utf-8"),
            )
        }
        self.assertLessEqual(flagged, {"qualification/consumers/", "fixtures-real/verify/"})

    def test_the_pinned_tools_have_no_package_manager(self):
        manifest = json.loads((ROOT / "toolchains/manifest.json").read_text())
        self.assertEqual(manifest_offenders(manifest), [])

    def test_dependabot_proposes_no_package_manager_upgrades(self):
        text = (ROOT / ".github/dependabot.yml").read_text()
        self.assertEqual(re.findall(r"package-ecosystem:\s*(\S+)", text), ["github-actions"])

    def test_no_uv_lock_pip_requirements_tooling_is_tracked(self):
        for f in tracked():
            name = f.rsplit("/", 1)[-1]
            if f.startswith(NEGATIVE_CONTROLS) or HISTORY.match(f):
                continue
            with self.subTest(file=f):
                self.assertNotIn(
                    name, ("uv.lock", "requirements.in", "Pipfile", "Pipfile.lock", "poetry.lock")
                )
                if name.startswith("requirements") and name.endswith(".txt"):
                    self.fail(f"{f}: a pip requirements file")

    def test_a_regression_would_be_caught(self):
        """Seeded violations: the same scan and classification as above must flag each one."""
        seeded = {
            "pip": [
                (
                    ".github/workflows/ci.yml",
                    "jobs:\n  a:\n    steps:\n      - uses: astral-sh/setup-uv@v10\n",
                ),
                (".github/workflows/ci.yml", "jobs:\n  a:\n    steps:\n      - run: uv run pytest\n"),
                (".github/workflows/ci.yml", "jobs:\n  a:\n    steps:\n      - run: pip install ruff\n"),
                ("tools/setup_env.py", 'subprocess.run(["uv", "pip", "install", "-r", "r.txt"])\n'),
                ("tools/setup_env.py", 'subprocess.run([sys.executable, "-m", "pip", "install", "x"])\n'),
                ("tools/release.py", 'sh(["uvx", "--from", "ruff==0.17.0", "ruff", "check", "."])\n'),
                ("dev-platform.toml", '[[check]]\nid = "lint"\nargv = ["uvx", "ruff", "check", "."]\n'),
                (".github/dependabot.yml", "updates:\n  - package-ecosystem: pip\n    directory: /tools\n"),
                ("docs/dev.md", "```sh\nuv pip compile x.in\n```\n"),
                ("uv.lock", "version = 1\n"),
            ],
            "cargo": [
                (".github/workflows/ci.yml", "jobs:\n  a:\n    steps:\n      - run: cargo test\n"),
                ("tools/build.sh", "cargo build --release\n"),
                ("tools/x.py", 'subprocess.run(["cargo", "metadata"])\n'),
            ],
        }
        for kind, cases in seeded.items():
            for path, text in cases:
                with self.subTest(path=path, text=text):
                    found = nocargo.scan([path], lambda _p, s=text: s)
                    self.assertTrue(found)
                    if kind == "pip":
                        self.assertTrue(all(is_package_manager(f) for f in found), found)
                    else:
                        self.assertFalse(any(is_package_manager(f) for f in found), found)
                        self.assertFalse(CARGO_RULES_NAME_ONLY.match(path))

    def test_a_manifest_with_uv_would_be_caught(self):
        manifest = json.loads((ROOT / "toolchains/manifest.json").read_text())
        manifest["profiles"]["dev-platform"]["tools"]["uv"] = {
            "version": "0.13.4",
            "probe": {"argv": shlex.split("uv --version"), "pattern": "uv (\\S+)"},
            "purl": "pkg:pypi/uv@0.13.4",
        }
        manifest["profiles"]["dev-platform"]["tools"]["ruff"]["probe"]["argv"][:0] = shlex.split(
            "uvx --from ruff==0.17.0"
        )
        self.assertEqual(
            sorted(manifest_offenders(manifest)), [("dev-platform", "ruff"), ("dev-platform", "uv")]
        )

    def test_a_manifest_pinning_a_cargo_archive_would_be_caught(self):
        manifest = json.loads((ROOT / "toolchains/manifest.json").read_text())
        src = manifest["profiles"]["rust-bazel-9.3"]["tools"]["rust-dev"]["source"]["darwin-arm64"]
        src["components"].append(
            {
                "archive": "cargo-1.99.1-aarch64-apple-darwin.tar.xz",
                "url": "https://static.rust-lang.org/dist/x/cargo.tar.xz",
                "sha256": "0" * 64,
                "bazel_only": True,
            }
        )
        self.assertEqual(manifest_offenders(manifest), [("rust-bazel-9.3", "rust-dev")])


if __name__ == "__main__":
    unittest.main()
