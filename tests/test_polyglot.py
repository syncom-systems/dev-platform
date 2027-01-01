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

    def test_linux_targets_link_with_zig_on_every_host_and_only_there(self):
        """The Linux platforms carry zig's libc constraint and the libc-aware toolchains are registered: a
        build for the target needs glibc 2.28 whichever host built it; a host build keeps the host's."""
        for host in ("darwin-arm64", "linux-x86_64"):
            rc = BL.platform_rc(MANIFEST, COMBINED, "9.9.9", tmpdir(self), host=host).read_text()
            for zig, config, plat in (
                ("linux_amd64_gnu.2.28", "dp-linux-x86_64", "linux_x86_64"),
                ("linux_arm64_gnu.2.28", "dp-linux-aarch64", "linux_aarch64"),
            ):
                self.assertIn(f"build --extra_toolchains={BL.ZIG_REPO}//libc_aware/toolchain:{zig}\n", rc)
                self.assertIn(f"build:{config} --platforms={BL.RULES_RUST_REPO}//dev_platform:{plat}\n", rc)
            self.assertNotIn(f"{BL.ZIG_REPO}//toolchain:", rc)  # never the toolchains that match any Linux
            # no CPython is pinned for Linux aarch64: nothing is compiled to bytecode for it
            self.assertIn(f"build:dp-linux-aarch64 --{BL.PY_PRECOMPILE}=force_disabled\n", rc)
            self.assertNotIn("build:dp-linux-x86_64 --@@rules_python", rc)
        cross = BL.policy_files(MANIFEST, COMBINED, "9.9.9")["dev_platform/cross.bzl"]
        self.assertIn('_NO_PYTHON = ["aarch64-unknown-linux-gnu"]', cross)
        self.assertIn(f'_PRECOMPILE = "{BL.PY_PRECOMPILE}"', cross)
        build = BL.policy_files(MANIFEST, COMBINED, "9.9.9")["dev_platform/BUILD.bazel"]
        self.assertEqual(build.count('"@zig_sdk//libc:gnu.2.28"'), 2)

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


class ManylinuxClaim(unittest.TestCase):
    """The wheel check the Python overlay ships (wheel.bzl, `manylinux`). The fixture's wheels, built for
    both Linux targets, are its positive cases under real Bazel."""

    def setUp(self):
        import importlib.util

        path = ROOT / "src" / "dev_platform" / "bazel" / "py_overlay" / "manylinux_check.py"
        spec = importlib.util.spec_from_file_location("manylinux_check", path)
        self.mc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mc)

    def wheel(self, tag, files):
        import zipfile

        w = tmpdir(self) / f"x-1.0-cp39-abi3-{tag}.whl"
        with zipfile.ZipFile(w, "w") as z:
            for name, data in files.items():
                z.writestr(name, data)
        return str(w)

    def elf(self, machine, needed=(), versions=()):
        """A minimal little-endian ELF64 shared object: one LOAD segment, a dynamic section with DT_NEEDED
        entries and one version-needs record for libc."""
        import struct

        strings = b"\0"
        offsets = {}
        for text in ("libc.so.6", *needed, *versions):
            offsets[text] = len(strings)
            strings += text.encode() + b"\0"
        base = 64 + 56 * 2
        strtab = base
        verneed = strtab + len(strings)
        vn = b""
        if versions:
            vn = struct.pack("<HHIII", 1, len(versions), offsets["libc.so.6"], 16, 0)
            for i, v in enumerate(versions):
                vn += struct.pack("<IHHII", 0, 0, 2 + i, offsets[v], 16 if i + 1 < len(versions) else 0)
        dyn_off = verneed + len(vn)
        dyn = b"".join(struct.pack("<qQ", 1, offsets[n]) for n in needed)
        dyn += struct.pack("<qQ", 5, strtab)
        if versions:
            dyn += struct.pack("<qQ", 0x6FFFFFFE, verneed) + struct.pack("<qQ", 0x6FFFFFFF, 1)
        dyn += struct.pack("<qQ", 0, 0)
        size = dyn_off + len(dyn)
        head = b"\x7fELF" + bytes([2, 1, 1]) + bytes(9)
        head += struct.pack("<HHIQQQIHHHHHH", 3, machine, 1, 0, 64, 0, 0, 64, 56, 2, 0, 0, 0)
        load = struct.pack("<IIQQQQQQ", 1, 5, 0, 0, 0, size, size, 0x1000)
        dynamic = struct.pack("<IIQQQQQQ", 2, 6, dyn_off, dyn_off, dyn_off, len(dyn), len(dyn), 8)
        return head + load + dynamic + strings + vn + dyn

    def test_a_claim_that_holds(self):
        so = self.elf(183, needed=("libc.so.6", "libgcc_s.so.1"), versions=("GLIBC_2.17", "GLIBC_2.28"))
        self.assertEqual(self.mc.elf_facts(so)[:2], (183, ["libc.so.6", "libgcc_s.so.1"]))
        self.assertEqual(self.mc.check(self.wheel("manylinux_2_28_aarch64", {"x/_core.abi3.so": so})), [])

    def test_a_newer_glibc_another_machine_or_library_is_refused(self):
        new = self.elf(62, needed=("libc.so.6",), versions=("GLIBC_2.17", "GLIBC_2.34"))
        got = self.mc.check(self.wheel("manylinux_2_28_x86_64", {"x/_core.abi3.so": new}))
        self.assertEqual(got, ["x/_core.abi3.so: needs GLIBC_2.34 of libc.so.6, newer than glibc 2.28"])
        arm = self.elf(183, needed=("libc.so.6",))
        got = self.mc.check(self.wheel("manylinux_2_28_x86_64", {"x/_core.abi3.so": arm}))
        self.assertEqual(got, ["x/_core.abi3.so: ELF machine 183, not x86_64"])
        ssl = self.elf(62, needed=("libc.so.6", "libssl.so.3"))
        got = self.mc.check(self.wheel("manylinux_2_28_x86_64", {"x/_core.abi3.so": ssl}))
        self.assertEqual(got, ["x/_core.abi3.so: loads libssl.so.3, which a manylinux system need not have"])

    def test_no_claim_nothing_to_check_and_a_claim_without_an_extension(self):
        new = self.elf(62, needed=("libc.so.6",), versions=("GLIBC_2.39",))
        self.assertEqual(self.mc.check(self.wheel("linux_x86_64", {"x/_core.abi3.so": new})), [])
        self.assertEqual(self.mc.check(self.wheel("macosx_11_0_arm64", {"x/__init__.py": ""})), [])
        self.assertTrue(self.mc.check(self.wheel("manylinux_2_28_x86_64", {"x/__init__.py": ""})))
        self.assertTrue(
            self.mc.check(self.wheel("manylinux_2_28_x86_64", {"x/bad.so": b"\x7fELF" + bytes(8)}))
        )

    def test_the_stamp_is_written_only_when_the_claim_holds(self):
        d = tmpdir(self)
        good = self.wheel("manylinux_2_28_x86_64", {"x/_core.so": self.elf(62, needed=("libc.so.6",))})
        self.assertEqual(self.mc.main(["", good, str(d / "ok")]), 0)
        self.assertTrue((d / "ok").is_file())
        bad = self.wheel("manylinux_2_28_x86_64", {"x/_core.so": self.elf(183)})
        self.assertEqual(self.mc.main(["", bad, str(d / "no")]), 1)
        self.assertFalse((d / "no").exists())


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
        found = nocargo.scan(files, lambda f: (FIXTURE / f).read_text(errors="replace"), npm=True)
        # the one finding is the fixture's negative control: a genrule that runs npm
        self.assertEqual(
            [(f["path"], f["text"]) for f in found], [("web/BUILD.bazel", "npm install left-pad > $@")]
        )

    def test_npm_commands_are_findings_only_where_the_platform_owns_npm(self):
        read = lambda _f: "npm ci\n"
        self.assertTrue(nocargo.scan(["ci.sh"], read, npm=True))
        self.assertEqual(nocargo.scan(["ci.sh"], read), [])
        self.assertEqual(nocargo.scan(["ci.sh"], lambda _f: "npm publish --provenance\n", npm=True), [])


if __name__ == "__main__":
    unittest.main()
