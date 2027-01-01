"""The combined profile (ADR 0035): what it pins, what a project may select in it, and what the launcher
derives for Node.js, images and zig. No Bazel runs here; `fixtures-real/polyglot` is the real-Bazel proof."""

import json
import unittest

from dev_platform import authority, deps, nocargo, toolchain
from dev_platform import bazel_launch as BL
from dev_platform import bazelconf as B
from dev_platform.errors import ConfigError
from tests.helpers import ROOT, tmpdir

MANIFEST = toolchain.validate(json.loads((ROOT / "toolchains" / "manifest.json").read_text()))
COMBINED = "rust-python-node-verify-bazel-9.3"
PROF = MANIFEST["profiles"][COMBINED]
FIXTURE = ROOT / "fixtures-real" / "polyglot"


class Profile(unittest.TestCase):
    def test_every_ecosystem_and_every_verifier_in_one_profile(self):
        tools = set(PROF["tools"])
        for need in ("bazel", "rust-toolchain", "python", "python-3.14", "node-20", "node-22", "node-24", "node-26",
                     "kani", "lean", "verus", "charon", "aeneas", "tla2tools", "apalache"):  # fmt: skip
            self.assertIn(need, tools)
        self.assertEqual(
            sorted(B.zig_targets(PROF)), ["aarch64-unknown-linux-gnu", "x86_64-unknown-linux-gnu"]
        )
        self.assertEqual(
            sorted(BL.profile_modules(MANIFEST, COMBINED)),
            sorted(["rules_rust", "rules_python", "hermetic_cc_toolchain", "aspect_rules_js", "rules_nodejs", "rules_oci"]),
        )  # fmt: skip

    def test_python_314_is_selectable_without_the_project_changing_its_requirement(self):
        """mcp-re's SDK requires >=3.14.5,<3.15: the profile pins a 3.14 that satisfies it."""
        have = B.python_runtimes(PROF)
        self.assertEqual(list(have), ["3.15", "3.14"])  # the default first
        v = tuple(int(x) for x in B.select_python(PROF, "3.14")["version"].split("."))
        self.assertTrue((3, 14, 5) <= v < (3, 15))
        self.assertEqual(B.select_python(PROF, None), PROF["tools"]["python"])
        with self.assertRaises(ConfigError) as e:
            B.select_python(PROF, "3.12")
        self.assertIn("this profile pins CPython", str(e.exception))
        # the platform's own Python tools are locked for each line
        for tool in have.values():
            self.assertEqual(
                json.loads(BL.pytools_lock(tool["version"]))["python"]["python_version"], tool["version"]
            )

    def test_node_lines(self):
        self.assertEqual(sorted(B.node_runtimes(PROF), key=int), ["20", "22", "24", "26"])
        self.assertEqual(B.select_node(PROF, None), "24")
        self.assertEqual(B.select_node(PROF, "22"), "22")
        with self.assertRaises(ConfigError):
            B.select_node(PROF, "18")
        table = BL.node_table(PROF)
        for line in ("20", "22", "24", "26"):
            self.assertIn(f'"{line}": ("{PROF["tools"][f"node-{line}"]["version"]}"', table)

    def test_existing_profiles_have_no_node_and_no_zig(self):
        for name, prof in MANIFEST["profiles"].items():
            if name != COMBINED:
                self.assertEqual((B.node_runtimes(prof), B.zig_targets(prof)), ({}, []), name)


class Derivation(unittest.TestCase):
    def test_rules_js_gets_the_platforms_package_and_node_repositories(self):
        src = tmpdir(self)
        (src / "MODULE.bazel").write_text('module(name = "aspect_rules_js", version = "3.6.1")\n')
        BL.derive_js(src, MANIFEST, COMBINED, "9.9.9", {"node": "22"})
        mod = (src / "MODULE.bazel").read_text()
        for repo in (
            "dp_node_toolchains",
            "dp_node20_toolchains",
            "dp_node26_darwin_arm64",
            "dp_node_linux_amd64",
        ):
            self.assertIn(f'"{repo}"', mod)
        files = {p.relative_to(src).as_posix() for p in (src / "dev_platform").iterdir()}
        self.assertEqual(files, {f"dev_platform/{n}" for n in ("BUILD.bazel", "defs.bzl", "npm.bzl", "toolchains.bzl", "run_bin.cjs")})  # fmt: skip
        self.assertIn('SELECTED = "22"', (src / "dev_platform" / "toolchains.bzl").read_text())
        with self.assertRaises(ConfigError):  # a rules_js that already has the package is not the pinned one
            BL.derive_js(src, MANIFEST, COMBINED, "9.9.9")
        with self.assertRaises(ConfigError):
            BL.derive_js(tmpdir(self), MANIFEST, "rust-bazel-9.3", "9.9.9")

    def test_rules_oci_refuses_tags_and_project_tools(self):
        src = tmpdir(self)
        (src / "oci").mkdir()
        ext = src / "oci" / "extensions.bzl"
        ext.write_text(
            "def _impl(ctx):\n"
            + BL._ANCHOR_OCI_PULL
            + "        pass\n"
            + BL._ANCHOR_OCI_TOOLS
            + "            pass\n"
        )
        BL.derive_oci(src, MANIFEST, COMBINED, "9.9.9")
        text = ext.read_text()
        self.assertIn('if not pull.digest.startswith("sha256:") or pull.tag or not pull.reproducible:', text)
        self.assertIn('if mod.name != "rules_oci":', text)
        ext.write_text("def _impl(ctx):\n    pass\n")  # another rules_oci: fail closed
        with self.assertRaises(ConfigError):
            BL.derive_oci(src, MANIFEST, COMBINED, "9.9.9")

    def test_zig_wrapper_drops_only_the_named_linker_option(self):
        src = tmpdir(self)
        (src / "toolchain").mkdir()
        w = src / "toolchain" / "zig-wrapper.zig"
        w.write_text("    while (i < argv.len) {\n" + BL._ANCHOR_ZIG_ARGS + "        }\n    }\n")
        BL.derive_zig(src, MANIFEST, COMBINED, "9.9.9")
        self.assertEqual(w.read_text().count("continue;"), len(BL.ZIG_DROPPED_LINK_ARGS))
        self.assertIn('"-Wl,--fix-cortex-a53-843419"', w.read_text())
        w.write_text("nothing\n")
        with self.assertRaises(ConfigError):
            BL.derive_zig(src, MANIFEST, COMBINED, "9.9.9")

    def test_links_in_a_pinned_tree_become_files_or_go(self):
        root = tmpdir(self)
        (root / "a").mkdir()
        (root / "a" / "real.txt").write_text("x")
        (root / "copy.txt").symlink_to(root / "a" / "real.txt")
        (root / "dir").symlink_to(root / "a", target_is_directory=True)
        (root / "dangling").symlink_to(root / "nowhere")
        (root / "outside").symlink_to(ROOT / "README.md")
        BL._resolve_links(root)
        self.assertEqual(sorted(p.name for p in root.iterdir()), ["a", "copy.txt"])
        self.assertFalse((root / "copy.txt").is_symlink())
        self.assertEqual((root / "copy.txt").read_text(), "x")

    def test_only_modules_in_the_projects_graph_are_overridden(self):
        d = tmpdir(self)
        (d / "MODULE.bazel").write_text(
            'bazel_dep(name = "rules_rust", version = "0.74.0")\ninclude("//:more.MODULE.bazel")\n'
        )
        (d / "more.MODULE.bazel").write_text("")
        self.assertEqual(sorted(BL.supplied_modules(MANIFEST, COMBINED, d)), ["hermetic_cc_toolchain", "rules_python", "rules_rust"])  # fmt: skip
        (d / "more.MODULE.bazel").write_text('bazel_dep(name = "aspect_rules_js", version = "3.6.1")\nbazel_dep(name = "rules_oci", version = "2.3.5")\n')  # fmt: skip
        self.assertEqual(len(BL.supplied_modules(MANIFEST, COMBINED, d)), 6)
        self.assertNotIn("hermetic_cc_toolchain", BL.supplied_modules(MANIFEST, "rust-bazel-9.3", d))


class Fixture(unittest.TestCase):
    """The committed polyglot project is what the real-Bazel job builds: its lock, authority and package
    manager scans hold without Bazel."""

    def test_lock_is_the_declarations_lock(self):
        decl = deps.read_declarations(FIXTURE)
        self.assertEqual(
            (decl.python_version, decl.node_version, decl.npm_directories), ("3.14", "22", ("web",))
        )
        lock = json.loads((FIXTURE / "dependencies.lock").read_text())
        self.assertEqual(deps.verify(decl, lock), [])
        self.assertTrue(lock["npm"]["directories"]["web"]["packages"])

    def test_authority_and_package_managers(self):
        self.assertEqual(authority.check(FIXTURE)["findings"], [])
        self.assertTrue(nocargo.npm_owned(FIXTURE))
        files = nocargo.project_files(FIXTURE)
        self.assertEqual(
            nocargo.scan(files, lambda f: (FIXTURE / f).read_text(errors="replace"), npm=True), []
        )

    def test_npm_commands_are_findings_only_where_the_platform_owns_npm(self):
        read = lambda _f: "npm ci\n"
        self.assertTrue(nocargo.scan(["ci.sh"], read, npm=True))
        self.assertEqual(nocargo.scan(["ci.sh"], read), [])
        self.assertEqual(nocargo.scan(["ci.sh"], lambda _f: "npm publish --provenance\n", npm=True), [])


if __name__ == "__main__":
    unittest.main()
