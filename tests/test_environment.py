"""ADR 0036: a repository's environment and its assignment outside the repository."""

import json
import os
import subprocess
import unittest
from types import SimpleNamespace
from unittest import mock

from dev_platform import cli, config, environment
from dev_platform.digest import tree_digest
from dev_platform.errors import ConfigError
from tests.helpers import copy_fixture, tmpdir
from tests.test_cli_e2e import make_store, run


def platform(version="0.26.0", sha="a" * 64):
    return {
        "version": version,
        "sha256": sha,
        "source_revision": "b" * 40,
        "archive_sha256": "c" * 64,
        "verifier_pins": {"verify_release": "d" * 64, "trust_policy": "e" * 64, "install_release": "f" * 64},
    }


def pins(version):
    p = platform(version)
    return {
        "version": version,
        "tree_digest_pin": p["sha256"],
        "source_revision": p["source_revision"],
        "archive_sha256": p["archive_sha256"],
        "verifier_pins": p["verifier_pins"],
    }


PIN_TOML = """schema_version = 1

[platform]
version = "0.26.0"
sha256 = "{sha}"
profile = "py"
source_revision = "{rev}"
archive_sha256 = "{arc}"

[platform.verifier_pins]
verify_release = "{d}"
trust_policy = "{e}"
install_release = "{f}"

# the project's own
[project]
name = "demo"

[[check]]
id = "unit"
adapter = "python"
targets = ["tests"]
stages = ["pre-merge", "full"]
obligation = "always"
""".format(sha="a" * 64, rev="b" * 40, arc="c" * 64, d="d" * 64, e="e" * 64, f="f" * 64)


class Identity(unittest.TestCase):
    def test_the_identity_is_of_the_release_and_the_profile_only(self):
        a = environment.identity(platform(), "py")
        self.assertRegex(a, r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(a, environment.identity(json.loads(json.dumps(platform())), "py"))
        self.assertNotEqual(a, environment.identity(platform(), "other"))
        self.assertNotEqual(a, environment.identity(platform(sha="9" * 64), "py"))

    def test_a_release_identity_is_all_five_keys(self):
        self.assertEqual(environment.check_platform(platform()), [])
        for key in environment.IDENTITY_KEYS:
            p = platform()
            del p[key]
            self.assertTrue(environment.check_platform(p), key)
        bad = platform() | {"version": "latest"}
        self.assertIn("platform.version", environment.check_platform(bad)[0])
        self.assertTrue(
            environment.check_platform(platform() | {"verifier_pins": {"verify_release": "d" * 64}})
        )
        self.assertEqual(environment.from_pins(pins("0.26.0")), platform())


class RepositoryKey(unittest.TestCase):
    def key(self, url, sub=None):
        d = tmpdir(self).resolve()
        subprocess.run(["git", "init", "-q"], cwd=d, check=True)
        if url:
            subprocess.run(["git", "remote", "add", "origin", url], cwd=d, check=True)
        root = d
        if sub:
            root = d / sub
            root.mkdir(parents=True)
        return environment.repository_key(root), d

    def test_every_form_of_one_origin_is_one_key(self):
        for url in (
            "https://github.com/Syncom-Systems/NGA.git",
            "git@github.com:syncom-systems/nga.git",
            "ssh://git@github.com/syncom-systems/nga",
            "https://token@github.com/syncom-systems/nga/",
        ):
            self.assertEqual(self.key(url)[0], "github.com/syncom-systems/nga", url)

    def test_a_project_below_the_root_and_a_directory_without_an_origin(self):
        self.assertEqual(
            self.key("git@github.com:o/code.git", "projects/nga")[0], "github.com/o/code//projects/nga"
        )
        key, d = self.key(None)
        self.assertEqual(key, f"path:{d}")
        plain = tmpdir(self).resolve()
        self.assertEqual(environment.repository_key(plain), f"path:{plain}")


class History(unittest.TestCase):
    def setUp(self):
        self.store = tmpdir(self) / "environments"
        self.key = "github.com/o/r"

    def file(self):
        return environment._dir(self.store, self.key) / environment.HISTORY

    def test_assign_append_and_read(self):
        self.assertIsNone(environment.current(self.store, self.key))
        a = environment.assign(
            self.store, self.key, platform("0.26.0"), "py", "first", now="2027-01-01T00:00:00Z"
        )
        b = environment.assign(self.store, self.key, platform("0.27.0"), "py", "second")
        self.assertEqual((a.sequence, b.sequence), (1, 2))
        self.assertEqual(environment.current(self.store, self.key).platform["version"], "0.27.0")
        self.assertEqual(a.identity, environment.identity(platform("0.26.0"), "py"))
        lines = self.file().read_text().splitlines()
        self.assertEqual(json.loads(lines[0])["previous_sha256"], None)
        self.assertEqual(json.loads(lines[1])["previous_sha256"], a.line_sha256)
        self.assertEqual(json.loads(lines[0])["assigned_at"], "2027-01-01T00:00:00Z")
        # another repository's history is another file
        self.assertIsNone(environment.current(self.store, "github.com/o/other"))

    def test_rollback_appends_the_earlier_environment(self):
        environment.assign(self.store, self.key, platform("0.26.0"), None, "first")
        environment.assign(self.store, self.key, platform("0.27.0"), None, "second")
        back = environment.rollback(self.store, self.key)
        self.assertEqual((back.sequence, back.platform["version"]), (3, "0.26.0"))
        self.assertEqual(len(environment.history(self.store, self.key)), 3)
        again = environment.rollback(self.store, self.key, to=2)
        self.assertEqual((again.sequence, again.platform["version"]), (4, "0.27.0"))
        with self.assertRaises(ConfigError):
            environment.rollback(self.store, self.key, to=4)  # the current one
        with self.assertRaises(ConfigError):
            environment.rollback(self.store, self.key, to=9)
        with self.assertRaises(ConfigError):
            environment.rollback(self.store, "github.com/o/none")

    def test_a_changed_removed_or_foreign_line_is_refused_and_nothing_is_appended(self):
        environment.assign(self.store, self.key, platform("0.26.0"), None, "first")
        environment.assign(self.store, self.key, platform("0.27.0"), None, "second")
        good = self.file().read_bytes()
        first, second = good.splitlines(keepends=True)

        def refused(data, word):
            self.file().write_bytes(data)
            with self.assertRaises(ConfigError) as c:
                environment.current(self.store, self.key)
            self.assertIn(word, "; ".join(c.exception.problems))
            with self.assertRaises(ConfigError):
                environment.assign(self.store, self.key, platform("0.28.0"), None, "third")
            self.assertEqual(self.file().read_bytes(), data)

        refused(second, "sequence")  # the first line removed
        refused(first + second.replace(b"0.27.0", b"0.25.0"), "identity")  # another release, same line
        refused(first.replace(b'"first"', b'"other"') + second, "previous_sha256")
        refused(good[:-1], "incomplete")
        refused(good + b"{}\n", "not a dev-platform.environment/v1")
        pretty = json.dumps(json.loads(first), indent=1).replace("\n", " ").encode() + b"\n"
        refused(pretty, "canonical")
        other = environment.assign(self.store, "github.com/o/other", platform(), None, "x")
        self.assertTrue(other)
        stolen = (environment._dir(self.store, "github.com/o/other") / environment.HISTORY).read_bytes()
        refused(stolen, "repository")

    def test_an_invalid_identity_is_never_assigned(self):
        with self.assertRaises(ConfigError):
            environment.assign(self.store, self.key, platform() | {"sha256": "short"}, None, "x")
        with self.assertRaises(ConfigError):
            environment.assign(self.store, self.key, platform(), "", "x")
        self.assertFalse(self.file().exists())


class Resolution(unittest.TestCase):
    def assigned(self, version="0.26.0", profile=None):
        store = tmpdir(self)
        return environment.assign(store, "k", platform(version), profile, "t")

    def test_the_repository_pin_alone_and_the_assignment_alone(self):
        table = platform() | {"profile": "py"}
        self.assertEqual(environment.resolve_table(table, None, "f"), (table, "repository"))
        got, source = environment.resolve_table({"profile": "py"}, self.assigned(), "f")
        self.assertEqual((got, source), (platform() | {"profile": "py"}, "assigned"))
        # the project's profile wins over none; the assignment's is used when the project chooses none
        self.assertEqual(environment.resolve_table({}, self.assigned(profile="x"), "f")[0]["profile"], "x")
        self.assertEqual(
            environment.resolve_table({"profile": "py"}, self.assigned(profile="x"), "f")[0]["profile"], "py"
        )

    def test_two_sources_that_differ_and_no_source_are_refused(self):
        with self.assertRaises(ConfigError) as c:
            environment.resolve_table(platform("0.25.0") | {"profile": "py"}, self.assigned("0.26.0"), "f")
        self.assertIn("one source only", c.exception.problems[0])
        with self.assertRaises(ConfigError) as c:
            environment.resolve_table({"profile": "py"}, None, "f")
        self.assertIn("no environment", c.exception.problems[0])
        # the same release in both is one environment (the state between `adopt` and removing the pin)
        same = platform() | {"profile": "py"}
        self.assertEqual(environment.resolve_table(same, self.assigned(), "f")[1], "repository")


class Operations(unittest.TestCase):
    def setUp(self):
        self.root = tmpdir(self).resolve()
        self.store = tmpdir(self) / "environments"
        self.key = environment.repository_key(self.root)

    def use(self, version, profile=None):
        return environment.use(self.root, self.store, version, profile, identity_of=pins)

    def test_platform_content_lists_what_a_repository_holds_of_the_platform(self):
        self.assertEqual(environment.platform_content(self.root), [])
        for rel, text in {
            "dev-platform.toml": '[platform]\nversion = "0.25.0"\nsha256 = "x"\nprofile = "py"\n[infra]\n',
            ".bazelversion": "9.3.1\n",
            "MODULE.bazel": 'bazel_dep(name = "rules_rust", version = "0.74.0")\nbazel_dep(name = "own", version = "1")\n',
            "tools/bazel": '#!/bin/sh\nexec python3 -m dev_platform bazel "$@"\n',
            ".github/workflows/ci.yml": "env:\n  DP_VERSION: 0.25.0\n",
            "tools/own.sh": "#!/bin/sh\necho the project's own\n# sed: dev-platform.toml has the version\n",
            "tools/env.sh": "v=$(sed -n 's/^version = //p' dev-platform.toml)\neval \"$(dp setup --print-env)\"\n",
            "clippy.toml": '# for editors\nmsrv = "1.99.1"\navoid-breaking-exported-api = false\n',
            "rustfmt.toml": "max_width = 120\n",
            "src/app.py": "DP_VERSION = 1  # not where glue lives\n",
        }.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(text)
        before = sorted(p.as_posix() for p in self.root.rglob("*"))
        self.assertEqual(
            [(f["kind"], f["path"], f["what"]) for f in environment.platform_content(self.root)],
            [
                ("release-pin", "dev-platform.toml", "[platform] version, sha256"),
                ("infra-pin", "dev-platform.toml", "[infra]"),
                ("bazel-version", ".bazelversion", "9.3.1"),
                ("module-version", "MODULE.bazel", "rules_rust 0.74.0"),
                ("settings-copy", "clippy.toml", "the platform's own settings"),
                ("launcher", "tools/bazel", "starts the platform itself"),
                ("reads-pin", "tools/env.sh", "parses the release out of dev-platform.toml"),
                ("launcher", "tools/env.sh", "loads the platform's environment into a shell"),
                ("names-release", ".github/workflows/ci.yml", "names the platform's release or revision"),
            ],
        )
        self.assertEqual(sorted(p.as_posix() for p in self.root.rglob("*")), before)

    def test_strip_takes_out_the_platforms_bazel_selections_and_nothing_else(self):
        manifest = {"profiles": {"py": {"tools": {"bazel": {}}}, "old": {"tools": {"bazel": {"declared_in": {"file": ".bazelversion"}}}}}}  # fmt: skip
        module = (
            'module(name = "x", version = "1.0")\n'
            '# bazel_dep(name = "rules_rust", version = "0.1.0")\n'
            'bazel_dep(name = "rules_rust", version = "0.74.0")  # kept comment\n'
            'bazel_dep(name = "rules_python", version = "2.4.5", repo_name = "py")\n'
            'bazel_dep(name = "own", version = "1.2")\n'
            'include("//sub:more.MODULE.bazel")\n'
        )
        (self.root / "sub").mkdir()
        files = {"MODULE.bazel": module, "sub/more.MODULE.bazel": 'bazel_dep(name = "rules_oci", version = "2")\n', ".bazelversion": "9.2.0\n"}  # fmt: skip
        for rel, text in files.items():
            (self.root / rel).write_text(text)
        home = tmpdir(self)
        env = {"DEV_PLATFORM_HOME": str(home)}

        def strip(write):
            return environment.strip_bazel(self.root, manifest, write=write, env=env)

        with self.assertRaisesRegex(ConfigError, "no environment"):  # plain Bazel still reads them
            strip(True)
        environment.assign(home / "environments", self.key, platform(), "old", "t")
        self.assertNotIn(".bazelversion", strip(False)["files"])  # that profile's Bazel is declared there
        environment.assign(home / "environments", self.key, platform(), "py", "t")
        rec = strip(False)
        self.assertEqual(sorted(rec["files"]), [".bazelversion", "MODULE.bazel", "sub/more.MODULE.bazel"])
        self.assertEqual((self.root / "MODULE.bazel").read_text(), module)
        self.assertTrue(strip(True)["written"])
        self.assertEqual(
            (self.root / "MODULE.bazel").read_text(),
            module.replace('"rules_rust", version = "0.74.0"', '"rules_rust"').replace(
                ', version = "2.4.5"', ""
            ),
        )
        self.assertEqual((self.root / "sub/more.MODULE.bazel").read_text(), 'bazel_dep(name = "rules_oci")\n')
        self.assertFalse((self.root / ".bazelversion").exists())
        self.assertEqual(environment.platform_content(self.root), [])
        self.assertFalse(strip(True)["written"])

    def test_use_assigns_a_repository_without_any_platform_file(self):
        a = self.use("0.26.0", "py")
        self.assertEqual((a.platform, a.profile, a.sequence), (platform(), "py", 1))
        self.assertEqual(self.use("0.26.0", "py").sequence, 1)  # the same again: nothing appended
        self.assertEqual(self.use("0.27.0", "py").sequence, 2)
        self.assertEqual(os.listdir(self.root), [])  # nothing is written in the repository
        rec = environment.describe(self.root, self.store)
        self.assertEqual(
            (rec["source"], rec["profile"], rec["platform"]["version"]), ("assigned", "py", "0.27.0")
        )
        self.assertEqual(rec["identity"], environment.identity(platform("0.27.0"), "py"))
        with self.assertRaises(ConfigError) as c:
            environment.use(self.root, self.store, "0.28.0", None, identity_of=pins)
        self.assertIn("--profile is needed", c.exception.problems[0])

    def test_use_refuses_a_release_that_cannot_read_assignments_and_a_second_source(self):
        with self.assertRaises(ConfigError) as c:
            self.use("0.25.0", "py")
        self.assertIn("0.26.0 or later", c.exception.problems[0])
        with self.assertRaises(ConfigError):
            self.use("latest", "py")
        (self.root / "dev-platform.toml").write_text(PIN_TOML)
        with self.assertRaises(ConfigError) as c:
            self.use("0.27.0")
        self.assertIn("env adopt --write", c.exception.problems[0])
        self.assertEqual(environment.history(self.store, self.key), [])

    def test_the_projects_own_profile_is_not_assigned(self):
        (self.root / "dev-platform.toml").write_text('schema_version = 1\n[platform]\nprofile = "py"\n')
        self.assertIsNone(self.use("0.26.0").profile)
        with self.assertRaises(ConfigError):
            self.use("0.27.0", "other")
        self.assertEqual(environment.describe(self.root, self.store)["profile"], "py")

    def test_adopt_proposes_then_moves_the_pin_out_and_keeps_every_other_line(self):
        path = self.root / "dev-platform.toml"
        path.write_text(PIN_TOML)
        rec = environment.adopt(self.root, self.store, write=False)
        self.assertFalse(rec["written"])
        self.assertEqual(path.read_text(), PIN_TOML)
        self.assertEqual(environment.history(self.store, self.key), [])
        self.assertIn('-version = "0.26.0"', rec["diff"])
        # what is announced is the environment the project gets, with the profile its own file chooses
        self.assertEqual(rec["would_assign"], environment.identity(platform(), "py"))
        self.assertEqual(rec["would_assign"], environment.describe(self.root, self.store)["identity"])
        self.assertEqual(rec["pin_readers"], [])
        rec = environment.adopt(self.root, self.store, write=True)
        self.assertTrue(rec["written"])
        after = path.read_text()
        self.assertEqual(
            after,
            'schema_version = 1\n\n[platform]\nprofile = "py"\n\n# the project\'s own\n[project]\nname = "demo"\n'
            '\n[[check]]\nid = "unit"\nadapter = "python"\ntargets = ["tests"]\nstages = ["pre-merge", "full"]\n'
            'obligation = "always"\n',
        )
        now = environment.current(self.store, self.key)
        self.assertEqual((now.platform, now.profile), (platform(), None))
        # the configuration is the same one, from the other source
        cfg = config.load(self.root, env={"DEV_PLATFORM_HOME": str(self.store.parent)})
        self.assertEqual(
            (cfg.environment_source, cfg.platform.version, cfg.platform.profile), ("assigned", "0.26.0", "py")
        )
        self.assertEqual(cfg.environment, environment.identity(platform(), "py"))
        with self.assertRaises(ConfigError):
            environment.adopt(self.root, self.store, write=True)  # nothing left to adopt

    def test_adopt_refuses_an_old_release_a_partial_pin_and_a_different_assignment(self):
        path = self.root / "dev-platform.toml"
        path.write_text(PIN_TOML.replace('version = "0.26.0"', 'version = "0.25.0"'))
        with self.assertRaises(ConfigError) as c:
            environment.adopt(self.root, self.store, write=True)
        self.assertIn("0.26.0 or later", c.exception.problems[0])
        path.write_text(PIN_TOML.replace('source_revision = "' + "b" * 40 + '"\n', ""))
        with self.assertRaises(ConfigError):
            environment.adopt(self.root, self.store, write=True)
        path.write_text(PIN_TOML)
        environment.assign(self.store, self.key, platform("0.27.0"), None, "other")
        with self.assertRaises(ConfigError) as c:
            environment.adopt(self.root, self.store, write=True)
        self.assertIn("decide which", c.exception.problems[0])
        self.assertEqual(path.read_text(), PIN_TOML)

    def test_the_platforms_own_repository_has_no_environment(self):
        (self.root / "dev-platform.toml").write_text("schema_version = 1\n[platform]\nself_hosted = true\n")
        with self.assertRaises(ConfigError):
            self.use("0.26.0", "py")
        self.assertIsNone(
            environment.of_project(self.root, env={"DEV_PLATFORM_HOME": str(self.store.parent)})
        )

    def test_a_project_without_an_environment_is_none_not_an_error(self):
        env = {"DEV_PLATFORM_HOME": str(self.store.parent)}
        self.assertIsNone(environment.of_project(self.root, env=env))
        (self.root / "dev-platform.toml").write_text('schema_version = 1\n[platform]\nprofile = "py"\n')
        self.assertIsNone(environment.of_project(self.root, env=env))
        self.use("0.26.0")
        table, source = environment.of_project(self.root, env=env)
        self.assertEqual((table["version"], table["profile"], source), ("0.26.0", "py", "assigned"))


class BuildCommands(unittest.TestCase):
    """`bazel` and `deps` run in the project's environment, not in whichever release was started."""

    def setUp(self):
        self.root = tmpdir(self).resolve()
        self.home = tmpdir(self)
        patch = mock.patch.dict(os.environ, {"DEV_PLATFORM_HOME": str(self.home)})
        patch.start()
        self.addCleanup(patch.stop)
        for var in ("CI", "GITHUB_ACTIONS"):
            os.environ.pop(var, None)

    def call(self, manifest=None):
        with mock.patch.object(cli, "_resolve_and_delegate") as delegate:
            table = cli._in_environment(SimpleNamespace(manifest=manifest), self.root)
        return table, delegate

    def test_a_project_without_an_environment_is_built_with_the_running_release(self):
        table, delegate = self.call()
        self.assertEqual(table, {})
        delegate.assert_not_called()

    def test_an_assigned_project_is_delegated_to_its_release(self):
        key = environment.repository_key(self.root)
        environment.assign(self.home / "environments", key, platform(), "py", "test")
        table, delegate = self.call()
        self.assertEqual((table["version"], table["profile"]), ("0.26.0", "py"))
        pin = delegate.call_args.args[0].platform
        self.assertEqual((pin.version, pin.sha256, pin.self_hosted), ("0.26.0", "a" * 64, False))
        self.assertEqual(pin.verifier_pins, platform()["verifier_pins"])
        # naming the toolchains explicitly (the platform's own fixtures) takes no part in this
        table, delegate = self.call(manifest="toolchains/manifest.json")
        self.assertEqual(table, {})
        delegate.assert_not_called()

    def test_a_pinned_project_is_delegated_too_with_or_without_the_identity_keys(self):
        (self.root / "dev-platform.toml").write_text(PIN_TOML)
        _table, delegate = self.call()
        self.assertEqual(delegate.call_args.args[0].platform.version, "0.26.0")
        # a pin with the version and the tree digest only (before 0.17.0, and the platform's own
        # qualification consumers): those two select and verify the release, so it is delegated as well
        (self.root / "dev-platform.toml").write_text(
            'schema_version = 1\n[platform]\nversion = "0.16.0"\nsha256 = "'
            + "a" * 64
            + '"\nprofile = "py"\n'
        )
        _table, delegate = self.call()
        pin = delegate.call_args.args[0].platform
        self.assertEqual((pin.version, pin.sha256, pin.source_revision), ("0.16.0", "a" * 64, None))
        (self.root / "dev-platform.toml").write_text(
            'schema_version = 1\n[platform]\nversion = "0.16.0"\nsha256 = "short"\nprofile = "py"\n'
        )
        with self.assertRaises(ConfigError):
            self.call()

    def test_the_command_line_ends_in_the_assigned_release(self):
        """End to end: the release is not installed, so the command stops there instead of building with
        the toolchains of the release that was started."""
        store = tmpdir(self)
        key = environment.repository_key(self.root)
        environment.assign(self.home / "environments", key, platform("0.26.0"), "py", "test")
        r = run(self.root, store, "bazel", "lock", env_extra={"DEV_PLATFORM_HOME": str(self.home)})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("platform 0.26.0 is not installed", r.stderr)


class EndToEnd(unittest.TestCase):
    """A project whose dev-platform.toml names no release runs in the release assigned to it."""

    def setUp(self):
        self.store, self.vdir = make_store(self)
        self.home = tmpdir(self)
        self.proj = copy_fixture(self, "python-only")
        subprocess.run(["git", "init", "-q"], cwd=self.proj, check=True)
        run(self.proj, self.store, "init", "--platform-version", "0.1.0", "--profile", "py")
        self.toml = self.proj / "dev-platform.toml"
        self.pinned = self.toml.read_text()
        self.env = {"DEV_PLATFORM_HOME": str(self.home)}
        self.envs = self.home / "environments"
        self.key = environment.repository_key(self.proj)
        self.platform = platform("0.1.0", tree_digest(self.vdir))

    def strip(self):
        text = "\n".join(
            line for line in self.pinned.splitlines() if not line.startswith(("version =", "sha256 ="))
        )
        self.toml.write_text(text + "\n")

    def check(self):
        out = self.proj.parent / "result.json"
        r = run(
            self.proj, self.store, "check", "--changed", "app.py", "--result", str(out), env_extra=self.env
        )
        return r, (json.loads(out.read_text()) if r.returncode == 0 else None)

    def test_the_assigned_release_runs_and_the_result_says_so(self):
        self.strip()
        r, _ = self.check()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("no environment", r.stderr)
        environment.assign(self.envs, self.key, self.platform, None, "test")
        r, doc = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(doc["platform"]["running_version"], "0.1.0+store")
        self.assertEqual(
            (doc["platform"]["mode"], doc["platform"]["environment_source"]), ("pinned", "assigned")
        )
        self.assertEqual(doc["platform"]["environment"], environment.identity(self.platform, "py"))
        self.assertEqual(doc["platform"]["digest"], tree_digest(self.vdir))

    def test_an_assignment_of_other_bytes_than_the_installed_release_is_refused(self):
        self.strip()
        environment.assign(self.envs, self.key, platform("0.1.0", "0" * 64), None, "test")
        r, _ = self.check()
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("integrity failure", r.stderr)

    def test_a_pin_and_a_different_assignment_are_refused(self):
        environment.assign(self.envs, self.key, platform("0.26.0"), None, "test")
        r, _ = self.check()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("one source only", r.stderr)

    def test_a_broken_history_is_refused_with_no_fallback(self):
        self.strip()
        environment.assign(self.envs, self.key, self.platform, None, "test")
        f = environment._dir(self.envs, self.key) / environment.HISTORY
        f.write_bytes(f.read_bytes().replace(b'"test"', b'"edit"') + b"{}\n")
        r, _ = self.check()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("history.jsonl", r.stderr)

    def test_a_repository_without_any_platform_file_is_a_project_when_assigned(self):
        """No dev-platform.toml at all: the assignment names the release and the profile, the project has no
        checks of its own, and it is as protected from writes as a project with the file."""
        self.toml.unlink()
        r = run(self.proj, self.store, "doctor", env_extra=self.env)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("not found", r.stdout + r.stderr)
        environment.assign(self.envs, self.key, self.platform, "py", "test")
        out = self.proj.parent / "result.json"
        r = run(
            self.proj, self.store, "check", "--changed", "app.py", "--result", str(out), env_extra=self.env
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        doc = json.loads(out.read_text())
        self.assertEqual(doc["platform"]["running_version"], "0.1.0+store")
        self.assertEqual((doc["platform"]["environment_source"], doc["checks"]), ("assigned", []))
        self.assertEqual(doc["environment"]["profile"], "py")
        self.assertEqual(doc["project"]["name"], self.proj.name)
        inside = self.proj / "result.json"
        r = run(
            self.proj, self.store, "check", "--changed", "app.py", "--result", str(inside), env_extra=self.env
        )
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("repository isolation", r.stderr)
        self.assertFalse(inside.exists())
        self.assertFalse(self.toml.exists())

    def test_env_commands(self):
        self.strip()
        r = run(self.proj, self.store, "env", "show", env_extra=self.env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("environment  none", r.stdout)
        environment.assign(self.envs, self.key, platform("0.26.0"), None, "first")
        environment.assign(self.envs, self.key, self.platform, None, "second")
        r = run(self.proj, self.store, "env", "show", "--json", env_extra=self.env)
        rec = json.loads(r.stdout)
        self.assertEqual(
            (rec["source"], rec["profile"], rec["assignment"]["sequence"]), ("assigned", "py", 2)
        )
        r = run(self.proj, self.store, "env", "history", env_extra=self.env)
        self.assertIn("2 assignment(s)", r.stdout)
        r = run(self.proj, self.store, "env", "rollback", "--json", env_extra=self.env)
        self.assertEqual(json.loads(r.stdout)["platform"]["version"], "0.26.0", r.stderr)
        r = run(self.proj, self.store, "env", "use", env_extra=self.env)
        self.assertEqual(r.returncode, 2)
        self.assertIn("--version", r.stderr)
        # the repository is untouched by all of it
        status = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=self.proj,
            capture_output=True,
            text=True,
        ).stdout
        self.assertNotIn("environments", status)
        self.assertNotIn("history.jsonl", status)


if __name__ == "__main__":
    unittest.main()
