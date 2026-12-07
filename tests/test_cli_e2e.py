"""First milestone: a standalone consumer, a pinned release, no private infrastructure."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from dev_platform import release
from dev_platform.digest import tree_digest
from tests.helpers import ROOT, copy_fixture, tmpdir

TOOLCHAINS = {
    "schema": "dev-platform.toolchains/v1",
    "profiles": {
        "py": {
            "tools": {
                "python": {
                    "version": f"{sys.version_info[0]}.{sys.version_info[1]}.",
                    "compare": "prefix",
                    "probe": {"argv": ["{python}", "--version"], "pattern": "Python (\\S+)"},
                }
            }
        },
        "wrong": {
            "tools": {
                "python": {
                    "version": "2.7.",
                    "compare": "prefix",
                    "probe": {"argv": ["{python}", "--version"], "pattern": "Python (\\S+)"},
                }
            }
        },
    },
}


def make_store(test):
    out = tmpdir(test)
    tc = out / "toolchains.json"
    tc.write_text(json.dumps(TOOLCHAINS))
    vdir = release.build(ROOT / "src", tc, out / "store", "0.1.0", strict_version=False)
    init = vdir / "src" / "dev_platform" / "__init__.py"
    init.write_text(
        re.sub(r'__version__ = "[^"]+"', '__version__ = "0.1.0+store"', init.read_text())
    )  # prove which code runs
    # Re-seal: the manifest digest of src changed, so rebuild release.json/SBOM around it.
    doc = json.loads((vdir / "release.json").read_text())
    doc["platform"]["source_digest"] = tree_digest(vdir / "src")
    (vdir / "release.json").write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    return out / "store", vdir


def _with_project(args, project):
    if args[0] in ("release", "validate", "affected", "digest"):
        return list(args)
    return [args[0], "--project", str(project), *args[1:]]


def run(project, store, *args, env_extra=None):
    env = {k: v for k, v in os.environ.items() if k not in ("CI", "GITHUB_ACTIONS", "PYTHONPATH")}
    env.update({"PYTHONPATH": str(ROOT / "src"), "DEV_PLATFORM_STORE": str(store), **(env_extra or {})})
    return subprocess.run(
        [sys.executable, "-m", "dev_platform", *_with_project(args, project)],
        capture_output=True,
        text=True,
        env=env,
    )


class MilestoneTest(unittest.TestCase):
    def setUp(self):
        self.store, self.vdir = make_store(self)
        self.proj = copy_fixture(self, "python-only")
        self.proj_git = subprocess.run(["git", "init", "-q"], cwd=self.proj).returncode == 0

    def test_end_to_end(self):
        r = run(self.proj, self.store, "detect", "--json")
        self.assertEqual(json.loads(r.stdout)["languages"], {"python": 2})

        r = run(self.proj, self.store, "init", "--platform-version", "0.1.0", "--profile", "py")
        self.assertEqual(r.returncode, 0, r.stderr)
        cfg = (self.proj / "dev-platform.toml").read_text()
        self.assertIn(tree_digest(self.vdir), cfg)
        self.assertIn('assurance = "standard"', cfg)

        r = run(self.proj, self.store, "doctor")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("no private infrastructure required", r.stdout)

        r = run(self.proj, self.store, "explain", "--changed", "app.py")
        self.assertIn("app.py matches input **/*.py", r.stdout)

        out = self.proj.parent / "result.json"  # outside the project: ADR 0027
        r = run(self.proj, self.store, "check", "--changed", "app.py", "--result", str(out))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        doc = json.loads(out.read_text())
        self.assertEqual(doc["schema"], "dev-platform.result/v1")
        self.assertEqual(doc["platform"]["running_version"], "0.1.0+store")  # re-exec'd into the pin
        self.assertEqual(doc["platform"]["mode"], "pinned")
        self.assertEqual(doc["admission"], "admitted")
        self.assertEqual(doc["checks"][0]["state"], "verified")
        env = doc["environment"]
        self.assertEqual((env["profile"], env["conformant"]), ("py", True))
        self.assertEqual(env["release"]["tree_digest"], tree_digest(self.vdir))
        self.assertEqual(len(env["identity_digest"]), 64)

    def test_a_release_run_from_the_checkout_cannot_write_into_it(self):
        """The qualification flow: cwd is the platform checkout (the launcher), the project is pinned to a built
        release that runs as a re-executed child. That release is not the checkout's code, so the checkout is
        as protected as any project; results go outside it. No environment variable changes that."""
        run(self.proj, self.store, "init", "--platform-version", "0.1.0", "--profile", "py")
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        env = {k: v for k, v in os.environ.items() if k not in ("CI", "GITHUB_ACTIONS", "PYTHONPATH")}
        env.update({"PYTHONPATH": str(ROOT / "src"), "DEV_PLATFORM_STORE": str(self.store)})
        argv = [
            sys.executable,
            "-m",
            "dev_platform",
            "check",
            "--project",
            str(self.proj),
            "--changed",
            "app.py",
        ]
        out = work / "result.json"
        r = subprocess.run([*argv, "--result", str(out)], cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(
            json.loads(out.read_text())["platform"]["running_version"], "0.1.0+store"
        )  # re-exec'd
        for dest in (ROOT / ".devenv" / "refused.json", self.proj / "inside.json"):
            for forged in (None, str(ROOT / "src" / "dev_platform")):
                e = {**env, **({"DEV_PLATFORM_LAUNCHER_PACKAGE": forged} if forged else {})}
                r = subprocess.run(
                    [*argv, "--result", str(dest)], cwd=ROOT, env=e, capture_output=True, text=True
                )
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertFalse(dest.exists())

    def test_previous_record_applies_only_while_its_identity_matches(self):
        run(self.proj, self.store, "init", "--platform-version", "0.1.0", "--profile", "py")
        prev = self.proj.parent / "prev.json"  # outside the project: ADR 0027
        r = run(self.proj, self.store, "check", "--changed", "app.py", "--result", str(prev))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        def plan():
            r = run(
                self.proj, self.store, "explain", "--changed", "app.py", "--previous", str(prev), "--json"
            )
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            return json.loads(r.stdout)

        doc = plan()  # another process computes the same identity
        self.assertTrue(doc["previous"]["valid"], doc["previous"])
        self.assertEqual(doc["checks"][0]["reuse"]["applicability"], "current")
        self.assertEqual(doc["checks"][0]["identity"], json.loads(prev.read_text())["checks"][0]["identity"])
        (self.proj / "app.py").write_text("changed = True\n")
        reuse = plan()["checks"][0]["reuse"]
        self.assertEqual((reuse["applicability"], reuse["cause"]), ("stale", "inputs"))
        r = run(self.proj, self.store, "explain", "--changed", "app.py", "--previous", str(prev))
        self.assertIn("previous: verified is stale (inputs)", r.stdout)

    def test_wrong_toolchain_profile_blocks_admission(self):
        run(self.proj, self.store, "init", "--platform-version", "0.1.0", "--profile", "wrong")
        r = run(self.proj, self.store, "check", "--changed", "app.py", "--json")
        self.assertEqual(r.returncode, 1, r.stderr)
        doc = json.loads(r.stdout)
        self.assertFalse(doc["environment"]["conformant"])
        self.assertIn("environment", doc["unsatisfied_obligations"])
        self.assertEqual(doc["admission"], "blocked")

    def test_init_rejects_unknown_profile(self):
        r = run(self.proj, self.store, "init", "--platform-version", "0.1.0", "--profile", "nope")
        self.assertEqual(r.returncode, 2)

    def test_release_cli_roundtrip_and_validate(self):
        r = run(self.proj, self.store, "release", "verify", str(self.vdir))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(tree_digest(self.vdir), r.stdout)
        bad = self.proj / "bad.json"
        bad.write_text(json.dumps({"schema": "dev-platform.authorization/v1"}))
        self.assertEqual(run(self.proj, self.store, "validate", str(bad)).returncode, 2)

    def test_affected_cli(self):
        adv = self.proj / "adv.json"
        adv.write_text(
            json.dumps(
                {
                    "schema": "dev-platform.advisory/v1",
                    "id": "A",
                    "summary": "s",
                    "severity": "high",
                    "affected": [{"component": "dev-platform", "versions": ["0.1.0"]}],
                }
            )
        )
        run(self.proj, self.store, "init", "--platform-version", "0.1.0", "--profile", "py")
        r = run(
            self.proj,
            self.store,
            "affected",
            "--advisory",
            str(adv),
            "--store",
            str(self.store),
            "--json",
            str(self.proj / "dev-platform.toml"),
        )
        self.assertEqual(r.returncode, 1)
        out = json.loads(r.stdout)
        self.assertEqual(out["affected_releases"], {"0.1.0": ["dev-platform@0.1.0"]})
        self.assertEqual(len(out["affected_consumers"]), 1)

    def test_failing_test_blocks_with_exit_1(self):
        run(self.proj, self.store, "init", "--platform-version", "0.1.0", "--profile", "py")
        (self.proj / "app.py").write_text("def add(a, b):\n    return a - b\n")
        r = run(self.proj, self.store, "check", "--changed", "app.py")
        self.assertEqual(r.returncode, 1)
        self.assertIn("admission: blocked", r.stdout)

    def test_tampered_release_exit_3(self):
        run(self.proj, self.store, "init", "--platform-version", "0.1.0", "--profile", "py")
        with open(self.vdir / "src" / "dev_platform" / "model.py", "a") as f:
            f.write("# tampered\n")
        r = run(self.proj, self.store, "check", "--changed", "app.py")
        self.assertEqual(r.returncode, 3)
        self.assertIn("integrity failure", r.stderr)

    def test_override_refused_when_protected(self):
        run(self.proj, self.store, "init", "--platform-version", "0.1.0", "--profile", "py")
        r = run(
            self.proj,
            self.store,
            "explain",
            "--changed",
            "app.py",
            env_extra={"DEV_PLATFORM_OVERRIDE": str(ROOT), "GITHUB_ACTIONS": "true"},
        )
        self.assertEqual(r.returncode, 3)
        r = run(
            self.proj,
            self.store,
            "explain",
            "--changed",
            "app.py",
            env_extra={"DEV_PLATFORM_OVERRIDE": str(ROOT)},
        )
        # The override checkout's own toolchain manifest has no 'py' profile: an override cannot
        # satisfy a consumer's profile by accident.
        self.assertEqual(r.returncode, 2)
        self.assertIn("not defined by this platform release", r.stderr)
        proj2 = copy_fixture(self, "python-only")
        run(proj2, self.store, "init", "--platform-version", "0.1.0", "--profile", "py")
        cfg = proj2 / "dev-platform.toml"
        cfg.write_text(cfg.read_text().replace('profile = "py"', 'profile = "dev-platform"'))
        r = run(
            proj2,
            self.store,
            "explain",
            "--changed",
            "app.py",
            env_extra={"DEV_PLATFORM_OVERRIDE": str(ROOT)},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("override", r.stdout)

    def test_invalid_config_exit_2(self):
        (self.proj / "dev-platform.toml").write_text("schema_version = 7\n")
        r = run(self.proj, self.store, "check")
        self.assertEqual(r.returncode, 2)
        self.assertIn("config error", r.stderr)

    def test_missing_config_exit_2_with_hint(self):
        r = run(self.proj, self.store, "doctor")
        self.assertEqual(r.returncode, 2)
        self.assertIn("dev-platform init", r.stdout)

    def test_init_refuses_overwrite(self):
        run(self.proj, self.store, "init", "--platform-version", "0.1.0", "--profile", "py")
        self.assertEqual(
            run(
                self.proj,
                self.store,
                "init",
                "--platform-version",
                "0.1.0",
                "--profile",
                "py",
                "--profile",
                "py",
            ).returncode,
            2,
        )

    def test_init_bazel_only_never_proposes_cargo(self):
        proj = copy_fixture(self, "rust-bazel")
        r = run(proj, self.store, "init", "--platform-version", "0.1.0", "--profile", "py")
        self.assertEqual(r.returncode, 0, r.stderr)
        cfg = (proj / "dev-platform.toml").read_text()
        self.assertIn("bazel_only = true", cfg)
        self.assertNotIn("cargo", cfg)

    def test_init_cargo_project_is_refused(self):
        proj = copy_fixture(self, "rust-cargo")
        r = run(proj, self.store, "init", "--platform-version", "0.1.0", "--profile", "py")
        self.assertEqual(r.returncode, 2)
        self.assertIn("Cargo never executes", r.stderr)

    def test_doctor_warns_on_undeclared_language(self):
        proj = copy_fixture(self, "mixed-bazel")
        run(proj, self.store, "init", "--platform-version", "0.1.0", "--profile", "py")
        text = (
            (proj / "dev-platform.toml")
            .read_text()
            .replace('languages = ["python", "rust"]', "languages = []")
        )
        (proj / "dev-platform.toml").write_text(text)
        r = run(proj, self.store, "doctor")
        self.assertIn("[warn] detected python is not declared", r.stdout)

    def test_doctor_warns_on_mandatory_check_absent_from_full(self):
        proj = copy_fixture(self, "mixed-bazel")
        run(proj, self.store, "init", "--platform-version", "0.1.0", "--profile", "py")
        cfg = proj / "dev-platform.toml"
        cfg.write_text(
            cfg.read_text() + '\n[[check]]\nid = "late"\nadapter = "exec"\nargv = ["true"]\n'
            'stages = ["pre-merge"]\nobligation = "always"\n'
        )
        r = run(proj, self.store, "doctor")
        self.assertIn("[warn] check late (always) is not defined for stage full", r.stdout)


if __name__ == "__main__":
    unittest.main()
