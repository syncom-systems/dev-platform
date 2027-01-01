"""`deps import` (ADR 0035 decision 10): a project's crate.spec tags, package.json and Python requirements
become dependencies.toml without losing a feature set, and everything that has no equivalent is said."""

import json
import tomllib
import unittest

from dev_platform import depimport as I
from dev_platform.errors import ConfigError
from tests.helpers import tmpdir

MODULE = """
bazel_dep(name = "rules_rust", version = "0.70.0")
crate = use_extension("@rules_rust//crate_universe:extension.bzl", "crate")
crate.spec(package = "serde", version = "1.0.200", features = ["derive", "alloc"], repositories = ["crates_x"])
crate.spec(
    package = "tokio",
    version = "1.40",
    default_features = False,
    features = ["rt"],
)
crate.spec(package = "rand", version = "0.8")
crate.spec(package = "rand", version = "0.9", features = ["std"])
crate.spec(package = "local", version = "0.1", git = "https://example.invalid/x.git")
[
    crate.annotation(crate = name, build_script_env = {"X": "1"}, repositories = ["crates_x"])
    for name in ("pyo3-ffi",)
]
crate.from_specs(name = "crates_x", cargo_lockfile = "//bazel:crates.lock")
use_repo(crate, "crates_x")
other = use_extension("//:ext.bzl", "other")
other.spec(package = "not-a-crate", version = "1")
"""
CARGO_LOCK = (
    '[[package]]\nname = "serde"\nversion = "1.0.219"\n\n[[package]]\nname = "rand"\nversion = "0.8.5"\n'
)


def project(test):
    d = tmpdir(test)
    (d / "MODULE.bazel").write_text(MODULE)
    (d / "bazel").mkdir()
    (d / "bazel" / "crates.lock").write_text(CARGO_LOCK)
    (d / "web").mkdir()
    (d / "web" / "package.json").write_text(
        json.dumps({"name": "w", "scripts": {"build": "tsc"}, "devDependencies": {"typescript": "^5"}})
    )
    (d / "web" / "package-lock.json").write_text(
        json.dumps(
            {
                "packages": {
                    "": {"name": "w"},
                    "node_modules/typescript": {"version": "5.6.3"},
                    "node_modules/@a/b": {"version": "1.0.0"},
                }
            }
        )
    )
    (d / "video").mkdir()
    (d / "video" / "package.json").write_text(json.dumps({"name": "v", "dependencies": {"x": "1"}}))
    (d / "requirements.txt").write_text(
        "# tools\nidna==3.10 \\\n    --hash=sha256:abc\ncryptography>=43 ; python_version >= '3.9'\n-r other.txt\nPy_Yaml\n"
    )
    (d / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["maturin>=1"]\n[project]\nname = "p"\ndependencies = ["cryptography>=44", "httpx[http2]>=0.27"]\n'
    )
    return d


class Import(unittest.TestCase):
    def test_crates_keep_features_and_defaults(self):
        plan = I.plan(project(self), ["web"])
        crates = tomllib.loads(plan["text"])["crates"]
        self.assertEqual(crates["serde"], {"version": "1.0.200", "features": ["alloc", "derive"]})
        self.assertEqual(crates["tokio"], {"version": "1.40", "features": ["rt"], "default-features": False})
        self.assertEqual(crates["rand"], "0.8")
        self.assertEqual(crates["rand-0"], {"version": "0.9", "features": ["std"], "package": "rand"})
        self.assertNotIn("not-a-crate", crates)
        self.assertEqual(plan["sources"]["crate_specs"], 5)
        self.assertEqual(plan["sources"]["cargo_lock"], "bazel/crates.lock")
        self.assertIn({"name": "serde", "version": "1.0.219"}, plan["previous"]["crates"])

    def test_what_has_no_equivalent_is_said(self):
        text = "\n".join(I.plan(project(self), ["web"])["attention"])
        for needle in (
            "crate.spec(local): git has no equivalent",
            "crate.annotation(?): build_script_env",  # the crate is a loop variable, so it cannot be named
            "@crates_x",
            "a second requirement on rand",
            "web/package.json: scripts (build)",
            "cryptography is also required",
            "build-system (maturin>=1)",
        ):
            self.assertIn(needle, text)

    def test_npm_directories_and_the_old_lock(self):
        d = project(self)
        plan = I.plan(d, ["web"])
        self.assertEqual(tomllib.loads(plan["text"])["npm"], {"directories": ["web"]})
        self.assertEqual(
            plan["previous"]["npm"]["directories"]["web"]["packages"],
            [{"name": "typescript", "version": "5.6.3"}, {"name": "@a/b", "version": "1.0.0"}],
        )
        both = I.plan(d)
        self.assertEqual(tomllib.loads(both["text"])["npm"]["directories"], ["video", "web"])
        self.assertIn("video: no package-lock.json", "\n".join(both["attention"]))
        with self.assertRaises(ConfigError):
            I.plan(d, ["nowhere"])

    def test_python_requirements_in_one_graph(self):
        py = tomllib.loads(I.plan(project(self), ["web"])["text"])["python"]
        self.assertEqual(py["idna"], "==3.10")
        self.assertEqual(py["py-yaml"], ">=0")
        self.assertEqual(py["httpx"], {"version": ">=0.27", "extras": ["http2"]})
        self.assertEqual(py["cryptography"]["version"], ">=44,>=43")  # both requirements apply
        self.assertEqual(py["cryptography"]["marker"], "python_version >= '3.9'")

    def test_a_project_with_nothing_to_import(self):
        d = tmpdir(self)
        (d / "MODULE.bazel").write_text('module(name = "x")\n')
        plan = I.plan(d)
        self.assertEqual(plan["sources"], {"crate_specs": 0, "cargo_lock": None, "npm_directories": [], "python_requirements": 0})  # fmt: skip


if __name__ == "__main__":
    unittest.main()
