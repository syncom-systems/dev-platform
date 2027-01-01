"""npm packages under Bazel (ADR 0035): node-semver ranges, the platform's resolver over an invented registry,
and the lock's verification. Nothing here runs npm or reaches the network."""

import copy
import json
import unittest

from dev_platform import npmdeps as N
from dev_platform.errors import ConfigError
from dev_platform.npm_semver import Range, Version, is_range
from tests.helpers import tmpdir
from tests.npm_fake import FakeNpm

RANGES = (  # range, versions it takes, versions it refuses
    ("^1.2.3", ("1.2.3", "1.9.0"), ("1.2.2", "2.0.0", "1.3.0-rc.1")),
    ("^0.2.3", ("0.2.3", "0.2.9"), ("0.3.0", "0.2.2")),
    ("^0.0.3", ("0.0.3",), ("0.0.4",)),
    ("~1.2.3", ("1.2.3", "1.2.9"), ("1.3.0",)),
    ("~1.2", ("1.2.0", "1.2.9"), ("1.3.0",)),
    ("1.x", ("1.0.0", "1.9.9"), ("2.0.0", "0.9.0")),
    ("*", ("0.0.1", "9.0.0"), ("1.0.0-alpha",)),
    ("", ("1.0.0",), ("1.0.0-beta",)),
    (">=1.2.0 <2", ("1.2.0", "1.99.0"), ("2.0.0", "1.1.9")),
    ("1.2.3 - 2.3", ("1.2.3", "2.3.9"), ("2.4.0", "1.2.2")),
    ("^1.0.0 || ^3.0.0", ("1.5.0", "3.0.1"), ("2.0.0",)),
    ("^1.2.3-beta.2", ("1.2.3-beta.4", "1.2.3", "1.4.0"), ("1.2.3-beta.1", "1.2.4-beta.1")),
    ("=1.2.3", ("1.2.3", "1.2.3+build"), ("1.2.4",)),
    (">1.2", ("1.3.0",), ("1.2.9",)),
    ("<=2.x", ("2.9.9",), ("3.0.0",)),
)


class Semver(unittest.TestCase):
    def test_ranges_as_node_semver_reads_them(self):
        for text, yes, no in RANGES:
            r = Range.parse(text)
            for v in yes:
                self.assertTrue(r.matches(Version.parse(v)), f"{text!r} should take {v}")
            for v in no:
                self.assertFalse(r.matches(Version.parse(v)), f"{text!r} should refuse {v}")

    def test_order_with_prereleases(self):
        order = [
            "1.0.0-alpha",
            "1.0.0-alpha.1",
            "1.0.0-alpha.beta",
            "1.0.0-beta.2",
            "1.0.0-beta.11",
            "1.0.0-rc.1",
            "1.0.0",
        ]
        parsed = [Version.parse(v) for v in order]
        self.assertEqual(sorted(reversed(parsed)), parsed)
        self.assertEqual(Version.parse("1.0.0+a"), Version.parse("1.0.0+b"))

    def test_what_is_not_a_range(self):
        for text in ("latest", "next", "github:a/b", "file:../x", "https://x/y.tgz"):
            self.assertFalse(is_range(text), text)
        with self.assertRaises(ConfigError):
            Version.parse("1.2")


def directory(deps=None, dev=None, **more):
    data = {"name": "x", "dependencies": deps or {}, "devDependencies": dev or {}, **more}
    return N.parse_manifest(data, "web", "web/package.json")


def declarations(*dirs, built=()):
    return N.NpmDeclarations(tuple(dirs), tuple(built))


def ids(section, path="web"):
    return sorted(p["id"] for p in section["directories"][path]["packages"])


class Manifest(unittest.TestCase):
    def test_what_is_not_a_registry_package_is_refused(self):
        for spec in (
            "file:../x",
            "link:../x",
            "workspace:*",
            "git+https://x/y.git",
            "github:a/b",
            "https://x/y.tgz",
        ):
            with self.assertRaises(ConfigError, msg=spec):
                directory({"a": spec})
        for extra in (
            {"workspaces": ["p/*"]},
            {"bundleDependencies": ["a"]},
            {"overrides": {"a": {"b": "1"}}},
        ):
            with self.assertRaises(ConfigError, msg=str(extra)):
                directory({"a": "1"}, **extra)

    def test_aliases_tags_and_the_table(self):
        s = N.parse_spec("alias", "npm:real@^1.0.0", "w")
        self.assertEqual((s.package, s.text), ("real", "^1.0.0"))
        self.assertTrue(N.parse_spec("a", "latest", "w").tag)
        dirs, built, errs = N.parse_table({"directories": ["web", "sdk/ts"], "built": ["esbuild"]}, "npm")
        self.assertEqual((dirs, built, errs), (("sdk/ts", "web"), ("esbuild",), []))
        for bad in (
            {"directories": ["../x"]},
            {"directories": ["/abs"]},
            {"directories": "web"},
            {"nope": 1},
        ):
            self.assertTrue(N.parse_table(bad, "npm")[2], bad)

    def test_read_directory(self):
        d = tmpdir(self)
        (d / "web").mkdir()
        (d / "web" / "package.json").write_text(json.dumps({"name": "x", "dependencies": {"a": "^1"}}))
        self.assertEqual(N.read_directory(d, "web").roots, (("prod", "a", "^1"),))
        with self.assertRaises(ConfigError):
            N.read_directory(d, "missing")


class Resolve(unittest.TestCase):
    def registry(self):
        r = FakeNpm()
        r.add("a", "1.0.0", dependencies={"b": "^1.0.0"})
        r.add("a", "1.1.0", dependencies={"b": "^1.0.0"})
        r.add("a", "2.0.0-rc.1", latest=False)
        r.add("b", "1.0.0")
        r.add("b", "1.2.0")
        r.add("c", "3.0.0", dependencies={"b": "~1.0.0"})
        return r

    def test_newest_satisfying_and_reuse_of_a_held_version(self):
        r = self.registry()
        sec = N.lock(declarations(directory({"a": "^1.0.0"})), get=r.get)
        self.assertEqual(ids(sec), ["a@1.1.0", "b@1.2.0"])
        # a held version that satisfies is reused (one copy); one that does not gets a second version
        sec = N.lock(declarations(directory({"a": "^1.0.0", "b": "1.0.0"})), get=r.get)
        self.assertEqual(ids(sec), ["a@1.1.0", "b@1.0.0"])
        sec = N.lock(declarations(directory({"a": "^1.0.0", "b": "1.2.0", "c": "3.0.0"})), get=r.get)
        self.assertEqual(ids(sec), ["a@1.1.0", "b@1.0.0", "b@1.2.0", "c@3.0.0"])
        edges = {
            p["id"]: {e["name"]: e["id"] for e in p["dependencies"]}
            for p in sec["directories"]["web"]["packages"]
        }
        self.assertEqual((edges["a@1.1.0"]["b"], edges["c@3.0.0"]["b"]), ("b@1.2.0", "b@1.0.0"))

    def test_the_lock_keeps_versions_and_update_moves_them(self):
        r = self.registry()
        decl = declarations(directory({"a": "^1.0.0"}))
        first = N.lock(decl, get=r.get)
        r.add("a", "1.2.0", dependencies={"b": "^1.0.0"})
        r.add("b", "1.3.0")
        self.assertEqual(ids(N.lock(decl, previous=first, get=r.get)), ["a@1.1.0", "b@1.2.0"])
        self.assertEqual(ids(N.lock(decl, previous=first, unlock={"a"}, get=r.get)), ["a@1.2.0", "b@1.2.0"])
        self.assertEqual(ids(N.lock(decl, previous=first, unlock=set(), get=r.get)), ["a@1.2.0", "b@1.3.0"])

    def test_tags_overrides_and_no_match(self):
        r = self.registry()
        self.assertEqual(
            ids(N.lock(declarations(directory({"a": "latest"})), get=r.get)), ["a@1.1.0", "b@1.2.0"]
        )
        sec = N.lock(declarations(directory({"a": "^1.0.0"}, overrides={"b": "1.0.0"})), get=r.get)
        self.assertEqual(ids(sec), ["a@1.1.0", "b@1.0.0"])
        with self.assertRaises(ConfigError) as e:
            N.lock(declarations(directory({"a": "^5"})), get=r.get)
        self.assertIn("a", str(e.exception))
        with self.assertRaises(ConfigError):
            N.lock(declarations(directory({"nowhere": "^1"})), get=r.get)

    def test_peers_required_are_added_and_optional_only_linked_when_held(self):
        r = FakeNpm()
        meta = {"opt": {"optional": True}}
        r.add("plugin", "1.0.0", peerDependencies={"host": "^2", "opt": "*"}, peerDependenciesMeta=meta)
        r.add("host", "2.0.0")
        r.add("host", "2.1.0")
        r.add("opt", "1.0.0")
        sec = N.lock(declarations(directory({"plugin": "1.0.0"})), get=r.get)
        self.assertEqual(ids(sec), ["host@2.1.0", "plugin@1.0.0"])  # the optional peer is not pulled in
        sec = N.lock(declarations(directory({"plugin": "1.0.0", "opt": "1.0.0", "host": "2.0.0"})), get=r.get)
        plugin = next(p for p in sec["directories"]["web"]["packages"] if p["name"] == "plugin")
        self.assertEqual(
            {e["name"]: e["id"] for e in plugin["dependencies"]}, {"host": "host@2.0.0", "opt": "opt@1.0.0"}
        )

    def test_optional_dependencies_are_locked_for_every_platform(self):
        r = FakeNpm()
        r.add("tool", "1.0.0", optionalDependencies={"tool-linux": "1.0.0", "tool-darwin": "1.0.0"})
        r.add("tool-linux", "1.0.0", os=["linux"], cpu=["x64"])
        r.add("tool-darwin", "1.0.0", os=["darwin"], cpu=["arm64"])
        sec = N.lock(declarations(directory({"tool": "1.0.0"})), get=r.get)
        self.assertEqual(ids(sec), ["tool-darwin@1.0.0", "tool-linux@1.0.0", "tool@1.0.0"])
        linux = next(p for p in sec["directories"]["web"]["packages"] if p["name"] == "tool-linux")
        self.assertEqual((linux["os"], linux["cpu"]), (["linux"], ["x64"]))

    def test_install_scripts_run_only_when_named(self):
        r = FakeNpm()
        r.add("native", "1.0.0", hasInstallScript=True)
        d = directory({"native": "1.0.0"})
        self.assertEqual(N.lock(declarations(d), get=r.get)["directories"]["web"]["built"], [])
        self.assertEqual(
            N.lock(declarations(d, built=["native"]), get=r.get)["directories"]["web"]["built"], ["native"]
        )
        with self.assertRaises(ConfigError) as e:
            N.lock(declarations(d, built=["other"]), get=r.get)
        self.assertIn("no locked package of that name has install scripts", str(e.exception))

    def test_a_package_without_sha512_integrity_is_refused(self):
        r = FakeNpm()
        r.add("weak", "1.0.0")
        r.docs["weak"]["versions"]["1.0.0"]["dist"] = {
            "tarball": "https://registry.npmjs.org/weak/-/weak-1.0.0.tgz",
            "shasum": "0" * 40,
        }
        with self.assertRaises(ConfigError) as e:
            N.lock(declarations(directory({"weak": "1.0.0"})), get=r.get)
        self.assertIn("sha512", str(e.exception))

    def test_directories_are_independent_graphs(self):
        r = self.registry()
        other = N.parse_manifest({"name": "y", "dependencies": {"b": "1.0.0"}}, "tools", "tools/package.json")
        sec = N.lock(declarations(directory({"b": "^1"}), other), get=r.get)
        self.assertEqual((ids(sec, "web"), ids(sec, "tools")), (["b@1.2.0"], ["b@1.0.0"]))


class Verify(unittest.TestCase):
    def setUp(self):
        r = FakeNpm()
        r.add("a", "1.1.0", dependencies={"b": "^1.0.0"})
        r.add("b", "1.2.0")
        self.decl = declarations(directory({"a": "^1.0.0"}))
        self.section = N.lock(self.decl, get=r.get)

    def test_a_good_lock(self):
        self.assertEqual(N.verify(self.decl, self.section), [])
        self.assertEqual(N.versions(self.section), {"npm:a": {"1.1.0"}, "npm:b": {"1.2.0"}})

    def tampered(self, change):
        sec = copy.deepcopy(self.section)
        change(sec["directories"]["web"])
        return N.verify(self.decl, sec)

    def test_tampering_is_found(self):
        def integrity(s):
            s["packages"][0]["integrity"] = "sha1-abc"

        def tarball(s):
            s["packages"][0]["tarball"] = "https://evil.example/a-1.1.0.tgz"

        def edge(s):
            s["packages"][0]["dependencies"][0]["id"] = "b@9.9.9"

        def extra(s):
            s["packages"].append({**s["packages"][1], "id": "z@1.0.0", "name": "z", "version": "1.0.0"})

        def root(s):
            s["roots"][0]["req"] = "^2.0.0"

        def unsatisfied(s):
            s["packages"][0]["dependencies"][0]["req"] = "^2.0.0"

        for change in (integrity, tarball, edge, extra, root, unsatisfied):
            self.assertTrue(self.tampered(change), change.__name__)

    def test_a_changed_declaration_needs_a_new_lock(self):
        self.assertTrue(N.verify(declarations(directory({"a": "^1.0.0", "b": "^1"})), self.section))
        self.assertTrue(N.verify(self.decl, None))
        self.assertEqual(N.verify(declarations(), None), [])


if __name__ == "__main__":
    unittest.main()
