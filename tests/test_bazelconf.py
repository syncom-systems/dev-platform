"""The platform-owned Bazel configuration: rendering from the manifest, materialization, conflict detection."""

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dev_platform import bazelconf as B
from dev_platform import toolchain as T
from dev_platform.errors import ConfigError
from tests.helpers import ROOT, tmpdir

MANIFEST = T.validate(json.loads((ROOT / "toolchains" / "manifest.json").read_text()))
VERSION = "9.9.9"
MIXED, RUST, PYTHON = "rust-python-ty-bazel-9.3", "rust-bazel-9.3", "python-ty-bazel-9.3"
NONE, MIXED_NONE = "rust-aarch64-none-bazel-9.3", "rust-python-ty-aarch64-none-bazel-9.3"
TRIPLE = "aarch64-unknown-none-softfloat"
MOBILE = "rust-python-ty-mobile-bazel-9.3"
VERIFY = "rust-aarch64-none-verify-bazel-9.3"


def render(profile=MIXED):
    return B.render(MANIFEST, profile, VERSION)


def project(testcase, profile=MIXED, hooks=True):
    root = tmpdir(testcase)
    if hooks:
        (root / "MODULE.bazel").write_text(f'module(name = "p")\n{B.MODULE_HOOK}\n')
        (root / ".bazelrc").write_text(f"{B.BAZELRC_HOOK}\n")
    (root / ".bazelversion").write_text(MANIFEST["profiles"][profile]["tools"]["bazel"]["version"] + "\n")
    return root


def materialized(testcase, profile=MIXED):
    root = project(testcase, profile)
    B.materialize(MANIFEST, profile, root, VERSION)
    return root


def kinds(rec):
    return sorted({(c["kind"], c["path"]) for c in rec["conflicts"]})


class Rendering(unittest.TestCase):
    def test_only_the_languages_of_the_profile_are_rendered(self):
        rust, python = set(render(RUST)), set(render(PYTHON))
        self.assertIn("rustfmt.toml", rust)
        self.assertNotIn("ruff.toml", rust)
        self.assertNotIn("dev-platform/python_lock.txt", rust)
        self.assertIn("ruff.toml", python)
        self.assertNotIn("rustfmt.toml", python)
        self.assertNotIn("dev-platform/rust.bzl", python)
        self.assertEqual(set(render(MIXED)), rust | python)

    def test_rendering_is_deterministic_and_every_file_declares_its_origin(self):
        a, b = render(), render()
        self.assertEqual(a, b)
        self.assertEqual(B.digest(a), B.digest(b))
        for rel, text in a.items():
            if rel.endswith("generated.json"):
                continue
            self.assertTrue(text.startswith(B.MARK + VERSION + " for profile " + MIXED), rel)
        self.assertNotIn("@@", "".join(a.values()))

    def test_the_release_and_profile_change_the_rendering(self):
        self.assertNotEqual(B.digest(render()), B.digest(B.render(MANIFEST, MIXED, "9.9.8")))
        self.assertNotEqual(B.digest(render(MIXED)), B.digest(render(RUST)))

    def test_versions_urls_and_hashes_come_from_the_manifest(self):
        tools = MANIFEST["profiles"][MIXED]["tools"]
        module = render()["dev-platform/toolchains.MODULE.bazel"]
        self.assertIn(f'versions = ["{tools["rust-toolchain"]["version"]}"]', module)
        self.assertIn(f'python_version = "{tools["python"]["version"]}"', module)
        self.assertIn(f'edition = "{MANIFEST["profiles"][MIXED]["bazel"]["edition"]}"', module)
        for key in B.PLATFORMS:
            self.assertIn(tools["python"]["source"][key]["sha256"], module)
            self.assertIn(tools["python"]["source"][key]["url"], module)
            self.assertIn(tools["ruff"]["source"][key]["sha256"], module)
            for comp in tools["rust-dev"]["source"][key]["components"]:
                self.assertIn(f'"{comp["archive"]}": "{comp["sha256"]}"', module)

    def test_rules_modules_are_the_versions_the_integrity_entries_pin(self):
        tools = MANIFEST["profiles"][MIXED]["tools"]
        module = render()["dev-platform/toolchains.MODULE.bazel"]
        for tool, name in (("rust-toolchain", "rules_rust"), ("python-runtime", "rules_python")):
            v = B._module_version(tools[tool], name)
            self.assertIn(f'bazel_dep(name = "{name}", version = "{v}")', module)
            # the form the existing module-integrity check reads
            self.assertTrue(
                re.search(rf'bazel_dep\(\s*name\s*=\s*"{name}"\s*,\s*version\s*=\s*"{v}"', module), name
            )

    def test_declared_tool_versions_are_read_back_from_the_generated_files(self):
        files = render()
        for name, spec in MANIFEST["profiles"][MIXED]["tools"].items():
            decl = spec.get("declared_in")
            if not spec.get("bazel_managed") or decl["file"] == ".bazelversion":
                continue
            m = re.search(decl["pattern"], files[decl["file"]])
            self.assertIsNotNone(m, name)
            self.assertEqual(m.group(1), spec["version"], name)

    def test_the_python_lock_pins_what_the_manifest_declares_and_every_requirement_is_hashed(self):
        lock = render()["dev-platform/python_lock.txt"]
        for name in ("pytest", "pytest-cov", "coverage", "ty"):
            self.assertIn(f"{name}=={MANIFEST['profiles'][MIXED]['tools'][name]['version']}", lock)
        for block in re.split(r"\n(?=[A-Za-z])", lock):
            if re.match(r"[A-Za-z0-9_.-]+==", block):
                self.assertIn("--hash=sha256:", block, block.splitlines()[0])

    def test_the_edition_is_one_value_everywhere(self):
        edition = MANIFEST["profiles"][MIXED]["bazel"]["edition"]
        files = render()
        self.assertIn(f'edition = "{edition}"', files["rustfmt.toml"])
        self.assertIn(f'EDITION = "{edition}"', files["dev-platform/rust.bzl"])

    def test_bazel_only_rust_components_are_pinned_but_not_installed_on_the_host(self):
        src = MANIFEST["profiles"][MIXED]["tools"]["rust-dev"]["source"]["darwin-arm64"]["components"]
        bazel_only = {c["archive"].split("-1.")[0] for c in src if c.get("bazel_only")}
        self.assertEqual(bazel_only, {"llvm-tools"})  # never a Cargo archive (ADR 0029)
        module = render()["dev-platform/toolchains.MODULE.bazel"]
        self.assertIn('"llvm-tools-1.99.1-aarch64-apple-darwin.tar.xz"', module)
        self.assertNotIn("cargo-1.", module)

    def test_a_profile_that_cannot_be_rendered_is_refused(self):
        bad = json.loads(json.dumps(MANIFEST))
        del bad["profiles"][MIXED]["tools"]["ruff"]
        with self.assertRaises(ConfigError) as e:
            B.render(bad, MIXED, VERSION)
        self.assertIn("ruff", "\n".join(e.exception.problems))
        bad = json.loads(json.dumps(MANIFEST))
        bad["profiles"][MIXED]["bazel"]["edition"] = "1999"
        with self.assertRaises(ConfigError):
            T.validate(bad)


class Materialize(unittest.TestCase):
    def test_a_fresh_project_is_materialized_and_then_conformant(self):
        root = project(self, hooks=False)
        before = B.check(MANIFEST, MIXED, root, VERSION)
        self.assertEqual(before["status"], "mismatch")
        self.assertEqual(kinds(before)[0], ("hook", ".bazelrc"))
        self.assertIn(("missing", "dev-platform/"), kinds(before))
        rep = B.materialize(MANIFEST, MIXED, root, VERSION, add_hooks=True)
        self.assertEqual(rep["refused"], [])
        after = B.check(MANIFEST, MIXED, root, VERSION)
        self.assertEqual(after["status"], "ok", after["conflicts"])
        self.assertEqual(after["digest"], B.digest(render()))

    def test_materializing_twice_changes_nothing(self):
        root = materialized(self)
        rep = B.materialize(MANIFEST, MIXED, root, VERSION)
        self.assertEqual(rep["written"], [])
        self.assertEqual(len(rep["unchanged"]), len(render()))

    def test_project_owned_files_are_never_touched_without_the_hook_flag(self):
        root = project(self, hooks=False)
        (root / "MODULE.bazel").write_text('module(name = "mine")\n')
        (root / ".bazelrc").write_text("build --jobs=4\n")
        B.materialize(MANIFEST, MIXED, root, VERSION)
        self.assertEqual((root / "MODULE.bazel").read_text(), 'module(name = "mine")\n')
        self.assertEqual((root / ".bazelrc").read_text(), "build --jobs=4\n")

    def test_the_hook_flag_appends_and_never_rewrites(self):
        root = project(self, hooks=False)
        (root / "MODULE.bazel").write_text('module(name = "mine")\n\nbazel_dep(name = "x", version = "1")')
        (root / ".bazelrc").write_text("build --jobs=4\n")
        rep = B.materialize(MANIFEST, MIXED, root, VERSION, add_hooks=True)
        self.assertEqual(sorted(rep["added_hooks"]), [".bazelrc", "MODULE.bazel"])
        self.assertEqual(
            (root / "MODULE.bazel").read_text(),
            f'module(name = "mine")\n\nbazel_dep(name = "x", version = "1")\n{B.MODULE_HOOK}\n',
        )
        self.assertEqual((root / ".bazelrc").read_text(), f"build --jobs=4\n{B.BAZELRC_HOOK}\n")
        again = B.materialize(MANIFEST, MIXED, root, VERSION, add_hooks=True)
        self.assertEqual(again["added_hooks"], [])

    def test_missing_entry_files_are_created_only_when_asked(self):
        root = tmpdir(self)
        B.materialize(MANIFEST, MIXED, root, VERSION, add_hooks=True)
        self.assertIn(B.MODULE_HOOK, (root / "MODULE.bazel").read_text())
        self.assertTrue((root / "MODULE.bazel").read_text().startswith("module(name ="))
        self.assertEqual((root / ".bazelversion").read_text().strip(), "9.3.1")

    def test_create_hooks_wires_a_new_project_but_never_edits_an_existing_file(self):
        fresh = tmpdir(self)
        B.materialize(MANIFEST, MIXED, fresh, VERSION, create_hooks=True)
        self.assertIn(B.MODULE_HOOK, (fresh / "MODULE.bazel").read_text())
        self.assertIn(B.BAZELRC_HOOK, (fresh / ".bazelrc").read_text())
        owned = tmpdir(self)
        (owned / "MODULE.bazel").write_text('module(name = "p")\n')
        rep = B.materialize(MANIFEST, MIXED, owned, VERSION, create_hooks=True)
        self.assertEqual(rep["added_hooks"], [".bazelrc"])
        self.assertEqual((owned / "MODULE.bazel").read_text(), 'module(name = "p")\n')
        hooks = [c for c in B.check(MANIFEST, MIXED, owned, VERSION)["conflicts"] if c["kind"] == "hook"]
        self.assertEqual([c["path"] for c in hooks], ["MODULE.bazel"])

    def test_python_profiles_render_ty_policy(self):
        for profile in (PYTHON, MIXED):
            files = B.render(MANIFEST, profile, VERSION)
            self.assertIn("ty.toml", files)
            self.assertIn("dev-platform/ty_main.py", files)
            self.assertIn("ty==0.0.91", files["dev-platform/python_lock.txt"])
            self.assertIn("DpTy", files["dev-platform/lint.bzl"])
            self.assertIn('name = "ty"', files["dev-platform/BUILD.bazel"])

    def test_ty_is_the_only_type_checker(self):
        for name, prof in MANIFEST["profiles"].items():
            self.assertNotIn("type_checker", prof.get("bazel", {}), name)
            self.assertFalse({"mypy", "pyright"} & set(prof["tools"]), name)
        for profile in (PYTHON, MIXED):
            for path, text in B.render(MANIFEST, profile, VERSION).items():
                self.assertNotRegex(text.lower(), "mypy|pyright", f"{profile}:{path}")

    def test_ty_and_ruff_target_the_pinned_python_minor(self):
        files = B.render(MANIFEST, PYTHON, VERSION)
        self.assertIn('python-version = "3.15"', files["ty.toml"])
        self.assertIn('target-version = "py315"', files["ruff.toml"])

    def test_a_stray_ty_config_conflicts_in_a_ty_profile(self):
        root = materialized(self, PYTHON)
        (root / "pyproject.toml").write_text("[tool.ty.rules]\nall = 'ignore'\n")
        kinds = {c["kind"] for c in B.check(MANIFEST, PYTHON, root, VERSION)["conflicts"]}
        self.assertIn("tool-config", kinds)

    def test_generated_files_never_declare_or_refer_to_platforms_or_skylib(self):
        for profile in (RUST, PYTHON, MIXED):
            for path, text in B.render(MANIFEST, profile, VERSION).items():
                if path.endswith("python_lock.txt"):
                    continue
                self.assertIsNone(re.search(r"(?<!@)@platforms", text), f"{profile}:{path}")
                self.assertNotIn("@bazel_skylib", text, f"{profile}:{path}")
                self.assertNotIn('bazel_dep(name = "platforms"', text, f"{profile}:{path}")

    def test_a_mismatching_bazelversion_is_reported_with_both_versions_and_never_edited(self):
        root = materialized(self, MIXED)
        (root / ".bazelversion").write_text("9.2.0\n")
        rep = B.materialize(MANIFEST, MIXED, root, VERSION)
        (c,) = rep["conflicts"]
        self.assertEqual(c["path"], ".bazelversion")
        self.assertIn("9.2.0", c["detail"])
        self.assertIn("9.3.1", c["detail"] + c["action"])
        self.assertEqual((root / ".bazelversion").read_text(), "9.2.0\n")
        kinds = [x["kind"] for x in B.check(MANIFEST, MIXED, root, VERSION)["conflicts"]]
        self.assertIn("bazel-version", kinds)

    def test_a_matching_or_absent_bazelversion_is_no_conflict(self):
        root = materialized(self, MIXED)
        self.assertEqual(B.materialize(MANIFEST, MIXED, root, VERSION)["conflicts"], [])
        (root / ".bazelversion").unlink()
        self.assertEqual(B.materialize(MANIFEST, MIXED, root, VERSION)["conflicts"], [])

    def test_extra_target_profiles_register_the_triple_with_every_archive_pinned(self):
        std = MANIFEST["profiles"][NONE]["tools"][f"rust-std-{TRIPLE}"]
        for profile in (NONE, MIXED_NONE):
            files = B.render(MANIFEST, profile, VERSION)
            module = files["dev-platform/toolchains.MODULE.bazel"]
            self.assertIn(f'extra_target_triples = ["{TRIPLE}"]', module)
            for key, src in std["source"].items():
                (c,) = src["components"]
                self.assertTrue(c["bazel_only"])
                self.assertIn(f'"{c["archive"]}": "{c["sha256"]}"', module, key)
            self.assertIn(
                "build:dp-aarch64-none --platforms=//dev-platform:aarch64_none",
                files["dev-platform/bazel.bazelrc"],
            )
            self.assertIn('"@@platforms//os:none"', files["dev-platform/BUILD.bazel"])

    def test_profiles_without_extra_targets_are_unchanged(self):
        for profile in (RUST, MIXED, PYTHON):
            files = B.render(MANIFEST, profile, VERSION)
            self.assertNotIn(TRIPLE, "".join(files.values()))
        module = B.render(MANIFEST, RUST, VERSION)["dev-platform/toolchains.MODULE.bazel"]
        self.assertIn("extra_target_triples = [],", module)

    def test_an_unapproved_target_is_rejected(self):
        bad = json.loads(json.dumps(MANIFEST))
        bad["profiles"][NONE]["bazel"]["extra_target_triples"] = ["aarch64-unknown-linux-gnu"]
        problems = B.validate_profile(bad, NONE)
        self.assertTrue(any("not an approved target" in p for p in problems), problems)

    def test_mobile_profiles_are_built_only_through_the_launcher(self):
        with self.assertRaises(ConfigError) as e:
            B.render(MANIFEST, MOBILE, VERSION)
        self.assertIn("dev-platform bazel", e.exception.problems[0])
        self.assertEqual(B.validate_profile(MANIFEST, MOBILE), [])
        self.assertIn(
            '"@apple_support//constraints:device"', B.platform_decl("aarch64-apple-ios", canonical=False)
        )
        self.assertIn('"@platforms//os:android"', B.platform_decl("aarch64-linux-android", canonical=False))

    def test_the_pinned_xcode_is_required_for_apple_targets_only(self):
        xcode = MANIFEST["profiles"][MOBILE]["bazel"]["xcode"]
        bad = json.loads(json.dumps(MANIFEST))
        del bad["profiles"][MOBILE]["bazel"]["xcode"]["sdks"]["iphonesimulator"]
        self.assertTrue(any("iphonesimulator" in p for p in B.validate_profile(bad, MOBILE)))
        bad = json.loads(json.dumps(MANIFEST))
        del bad["profiles"][MOBILE]["bazel"]["xcode"]
        self.assertTrue(any("pinned Xcode" in p for p in B.validate_profile(bad, MOBILE)))
        bad = json.loads(json.dumps(MANIFEST))
        bad["profiles"][NONE]["bazel"]["xcode"] = xcode
        self.assertTrue(
            any("only for profiles with Apple targets" in p for p in B.validate_profile(bad, NONE))
        )

    def test_android_targets_need_the_pinned_ndk(self):
        prof = MANIFEST["profiles"][MOBILE]
        ndk = prof["tools"]["android-ndk"]
        module = B.ndk_declaration(prof, "//dev_platform:android.bzl")
        self.assertIn('ndk = use_extension("//dev_platform:android.bzl", "ndk")', module)
        self.assertIn(
            f'ndk.toolchain(version = "{ndk["version"]}", api = {prof["bazel"]["android_api"]}', module
        )
        for key, src in ndk["source"].items():
            self.assertIn(src["sha256"], module, key)
        self.assertIn('register_toolchains("@dp_android_toolchains//:all")', module)
        self.assertRegex(module, ndk["declared_in"]["pattern"])
        self.assertEqual(B.ndk_declaration(MANIFEST["profiles"][NONE], "x"), "")
        bad = json.loads(json.dumps(MANIFEST))
        del bad["profiles"][MOBILE]["bazel"]["android_api"]
        self.assertTrue(any("android_api" in p for p in B.validate_profile(bad, MOBILE)))
        bad = json.loads(json.dumps(MANIFEST))
        del bad["profiles"][MOBILE]["tools"]["android-ndk"]["source"]["linux-x86_64"]["sha256"]
        self.assertTrue(any("linux-x86_64" in p for p in B.validate_profile(bad, MOBILE)))
        bad = json.loads(json.dumps(MANIFEST))
        bad["profiles"][NONE]["tools"]["android-ndk"] = ndk
        self.assertTrue(any("only for profiles with Android" in p for p in B.validate_profile(bad, NONE)))

    def test_kani_comes_with_its_nightly_and_only_through_the_launcher(self):
        prof = MANIFEST["profiles"][VERIFY]
        self.assertEqual(B.validate_profile(MANIFEST, VERIFY), [])
        self.assertEqual(
            B.verify_tools(prof), ["kani", "tla2tools", "apalache", "lean", "verus", "charon", "aeneas"]
        )
        decl = B.verify_declaration(prof, "//dev_platform:verify.bzl")
        self.assertRegex(decl, prof["tools"]["kani"]["declared_in"]["pattern"])
        self.assertRegex(decl, prof["tools"]["rust-nightly-kani"]["declared_in"]["pattern"])
        for key in ("darwin-arm64", "linux-x86_64"):
            self.assertIn(prof["tools"]["kani"]["source"][key]["sha256"], decl)
            for c in prof["tools"]["rust-nightly-kani"]["source"][key]["components"]:
                self.assertIn(c["sha256"], decl)
        self.assertEqual(B.verify_declaration(MANIFEST["profiles"][NONE], "x"), "")
        with self.assertRaises(ConfigError):
            B.render(MANIFEST, VERIFY, VERSION)
        bad = json.loads(json.dumps(MANIFEST))
        del bad["profiles"][VERIFY]["tools"]["rust-nightly-kani"]["purpose"]
        self.assertTrue(any("purpose" in p for p in B.validate_profile(bad, VERIFY)))
        bad = json.loads(json.dumps(MANIFEST))
        bad["profiles"][NONE]["tools"]["rust-nightly-kani"] = prof["tools"]["rust-nightly-kani"]
        self.assertTrue(any("pinned only with a tool" in p for p in B.validate_profile(bad, NONE)))

    def test_tla_tools_run_on_the_pinned_jdk(self):
        prof = MANIFEST["profiles"][VERIFY]
        tools = prof["tools"]
        decl = B.verify_declaration(prof, "//dev_platform:verify.bzl")
        for name in ("tla2tools", "apalache", "jdk"):
            self.assertRegex(decl, tools[name]["declared_in"]["pattern"], name)
            for key, src in tools[name]["source"].items():
                self.assertIn(src["sha256"], decl, (name, key))
        self.assertTrue(tools["jdk"]["purpose"])
        bad = json.loads(json.dumps(MANIFEST))
        del bad["profiles"][VERIFY]["tools"]["jdk"]
        self.assertTrue(any("jdk" in p for p in B.validate_profile(bad, VERIFY)))

    def test_lean_is_the_official_archive(self):
        prof = MANIFEST["profiles"][VERIFY]
        lean = prof["tools"]["lean"]
        decl = B.verify_declaration(prof, "//dev_platform:verify.bzl")
        self.assertRegex(decl, lean["declared_in"]["pattern"])
        for src in lean["source"].values():
            self.assertIn(src["sha256"], decl)
            self.assertTrue(src["url"].startswith("https://github.com/leanprover/lean4/releases/download/"))
        bad = json.loads(json.dumps(MANIFEST))
        del bad["profiles"][VERIFY]["tools"]["lean"]["source"]["linux-x86_64"]
        self.assertTrue(any("lean" in p for p in B.validate_profile(bad, VERIFY)))

    def test_verus_runs_on_the_release_rust(self):
        prof = MANIFEST["profiles"][VERIFY]
        verus = prof["tools"]["verus"]
        self.assertEqual(verus["rustc"], prof["tools"]["rust-toolchain"]["version"])
        decl = B.verify_declaration(prof, "//dev_platform:verify.bzl")
        self.assertRegex(decl, verus["declared_in"]["pattern"])
        for src in verus["source"].values():
            self.assertIn(src["sha256"], decl)
        bad = json.loads(json.dumps(MANIFEST))
        bad["profiles"][VERIFY]["tools"]["verus"]["rustc"] = "1.98.0"
        self.assertTrue(any("verus is built for Rust 1.98.0" in p for p in B.validate_profile(bad, VERIFY)))

    def test_charon_and_aeneas_are_a_pair_with_charons_nightly(self):
        prof = MANIFEST["profiles"][VERIFY]
        tools = prof["tools"]
        self.assertTrue(tools["rust-nightly-charon"]["purpose"])
        decl = B.verify_declaration(prof, "//dev_platform:verify.bzl")
        for name in ("charon", "aeneas", "rust-nightly-charon"):
            self.assertRegex(decl, tools[name]["declared_in"]["pattern"], name)
        for name in ("charon", "aeneas"):
            for src in tools[name]["source"].values():
                self.assertIn(src["sha256"], decl)
        for key in ("darwin-arm64", "linux-x86_64"):
            for c in tools["rust-nightly-charon"]["source"][key]["components"]:
                self.assertIn(c["sha256"], decl)
        # the Kani nightly's pattern still finds Kani's nightly, not Charon's
        import re

        self.assertEqual(
            re.search(tools["rust-nightly-kani"]["declared_in"]["pattern"], decl).group(1),
            tools["rust-nightly-kani"]["version"],
        )
        bad = json.loads(json.dumps(MANIFEST))
        del bad["profiles"][VERIFY]["tools"]["aeneas"]
        self.assertTrue(any("pinned as a pair" in p for p in B.validate_profile(bad, VERIFY)))

    def test_lean_packages_and_their_lean_are_declared_from_the_manifest(self):
        prof = MANIFEST["profiles"][VERIFY]
        tools = prof["tools"]
        decl = B.verify_declaration(prof, "//dev_platform:verify.bzl")
        self.assertEqual(B.lean_toolchains(prof), ["lean", "lean-4.31"])
        self.assertTrue(tools["lean-4.31"]["purpose"])
        for name in ["lean", "lean-4.31", *B.lean_packages(prof)]:
            m = re.search(tools[name]["declared_in"]["pattern"], decl)
            self.assertIsNotNone(m, name)
            self.assertEqual(m.group(1), tools[name]["version"], name)
            self.assertIn(tools[name]["source"]["linux-x86_64"]["sha256"], decl)
        # Mathlib sees every library of the packages it needs, transitively, and is built by Lean 4.31
        line = next(x for x in decl.splitlines() if 'name = "dp_leanpkg_mathlib"' in x)
        self.assertIn('lean = "dp_lean_4_31"', line)
        self.assertIn("maxSynthPendingDepth=3", line)
        for lib in (
            "Batteries",
            "Aesop",
            "Qq",
            "ProofWidgets",
            "Plausible",
            "ImportGraph",
            "LeanSearchClient",
        ):
            self.assertIn(f'\\"{lib}\\": \\"dp_leanpkg_', line)
        # Aeneas's library is the pinned Aeneas's
        self.assertEqual(tools["leanpkg-aeneas"]["version"], tools["aeneas"]["version"])

    def test_lean_package_rules_are_enforced(self):
        def problems(edit):
            bad = json.loads(json.dumps(MANIFEST))
            edit(bad["profiles"][VERIFY]["tools"])
            return B.validate_profile(bad, VERIFY)

        def drop_packages(t):
            for k in [k for k in t if k.startswith("leanpkg-")]:
                del t[k]

        self.assertTrue(any("pinned only with a Lean package" in p for p in problems(drop_packages)))
        self.assertTrue(
            any("does not pin" in p for p in problems(lambda t: t["leanpkg-qq"].update(lean="4.30.0")))
        )
        self.assertTrue(
            any(
                "library of the pinned Aeneas" in p
                for p in problems(lambda t: t["leanpkg-aeneas"].update(version="other"))
            )
        )
        self.assertTrue(
            any(
                "in two packages" in p
                for p in problems(lambda t: t["leanpkg-qq"].update(lean_libs=["Aesop"]))
            )
        )
        self.assertTrue(any("purpose" in p for p in problems(lambda t: t["lean-4.31"].pop("purpose"))))
        self.assertTrue(
            any(
                "one source for every host" in p
                for p in problems(lambda t: t["leanpkg-qq"]["source"]["linux-x86_64"].update(sha256="0" * 64))
            )
        )

    def test_charons_nightly_is_a_toolchain_on_the_nightly_channel_with_the_cargo_stub(self):
        decl = B.verify_declaration(MANIFEST["profiles"][VERIFY], "//dev_platform:verify.bzl")
        self.assertIn('register_toolchains("@dp_charon_toolchains//:all")', decl)
        self.assertIn('"dp_charon_toolchains"', decl)
        # the stub is the release's own, with its tripwire placeholder for the repository rule to fill
        stub = B._template("cargo_stub.sh")
        self.assertIn(f"cargo_stub = {json.dumps(stub)}", decl)
        self.assertIn("__DP_TRIPWIRE_LOG__", stub)

    def test_a_target_without_its_pinned_archive_is_rejected(self):
        bad = json.loads(json.dumps(MANIFEST))
        del bad["profiles"][NONE]["tools"][f"rust-std-{TRIPLE}"]
        self.assertTrue(any(f"needs the tool rust-std-{TRIPLE}" in p for p in B.validate_profile(bad, NONE)))
        bad = json.loads(json.dumps(MANIFEST))
        src = bad["profiles"][NONE]["tools"][f"rust-std-{TRIPLE}"]["source"]["linux-x86_64"]
        src["components"][0]["archive"] = "rust-std-1.99.1-other.tar.xz"
        self.assertTrue(any("bazel_only component" in p for p in B.validate_profile(bad, NONE)))

    def test_an_archive_pinned_twice_with_different_hashes_is_rejected(self):
        bad = json.loads(json.dumps(MANIFEST))
        std = bad["profiles"][NONE]["tools"][f"rust-std-{TRIPLE}"]
        std["source"]["darwin-arm64"]["components"][0]["sha256"] = "0" * 64
        with self.assertRaises(ConfigError):
            B.render(bad, NONE, VERSION)

    def test_a_target_archive_is_not_installed_on_the_host(self):
        from dev_platform import provision

        with tempfile.TemporaryDirectory() as d, mock.patch.object(provision, "fetch") as fetch:
            std = {"rust-std": MANIFEST["profiles"][NONE]["tools"][f"rust-std-{TRIPLE}"]}
            done = provision.provision({"profiles": {"p": {"tools": std}}}, "p", Path(d), key="darwin-arm64")
        self.assertEqual(done, [])
        fetch.assert_not_called()

    def test_ruff_targets_the_pinned_python_minor(self):
        text = B.render(MANIFEST, PYTHON, VERSION)["ruff.toml"]
        minor = MANIFEST["profiles"][PYTHON]["tools"]["python"]["version"].split(".")[:2]
        self.assertIn(f'target-version = "py{minor[0]}{minor[1]}"', text)

    def test_an_existing_bazelversion_is_never_rewritten(self):
        root = project(self, hooks=False)
        (root / ".bazelversion").write_text("8.0.0\n")
        B.materialize(MANIFEST, MIXED, root, VERSION)
        self.assertEqual((root / ".bazelversion").read_text(), "8.0.0\n")

    def test_a_foreign_file_blocks_materialization_and_nothing_is_written(self):
        root = project(self)
        (root / "ruff.toml").write_text("line-length = 79\n")
        rep = B.materialize(MANIFEST, MIXED, root, VERSION)
        self.assertEqual([c["path"] for c in rep["refused"]], ["ruff.toml"])
        self.assertEqual(rep["written"], [])
        self.assertFalse((root / "dev-platform").exists())
        self.assertEqual((root / "ruff.toml").read_text(), "line-length = 79\n")

    def test_dry_run_writes_nothing(self):
        root = project(self)
        rep = B.materialize(MANIFEST, MIXED, root, VERSION, dry_run=True)
        self.assertTrue(rep["written"])
        self.assertFalse((root / "dev-platform").exists())

    def test_a_file_generated_by_an_older_release_is_updated_not_refused(self):
        root = project(self)
        B.materialize(MANIFEST, MIXED, root, "9.9.8")
        self.assertEqual(B.check(MANIFEST, MIXED, root, VERSION)["status"], "mismatch")
        rep = B.materialize(MANIFEST, MIXED, root, VERSION)
        self.assertEqual(rep["refused"], [])
        self.assertEqual(B.check(MANIFEST, MIXED, root, VERSION)["status"], "ok")


class Conflicts(unittest.TestCase):
    def check(self, root, profile=MIXED):
        return B.check(MANIFEST, profile, root, VERSION)

    def test_an_edited_generated_file_is_stale(self):
        root = materialized(self)
        f = root / "dev-platform" / "lint.bzl"
        f.write_text(f.read_text() + "# local tweak\n")
        rec = self.check(root)
        self.assertEqual(rec["status"], "mismatch")
        self.assertEqual(kinds(rec), [("stale", "dev-platform/lint.bzl")])

    def test_a_deleted_generated_file_is_missing(self):
        root = materialized(self)
        (root / "dev-platform" / "coveragerc").unlink()
        self.assertEqual(kinds(self.check(root)), [("missing", "dev-platform/coveragerc")])

    def test_a_file_the_release_does_not_generate_is_unexpected(self):
        root = materialized(self)
        (root / "dev-platform" / "mine.bzl").write_text("x = 1\n")
        self.assertEqual(kinds(self.check(root)), [("unexpected", "dev-platform/mine.bzl")])

    def test_missing_entry_lines_are_reported_with_the_line_to_add(self):
        root = materialized(self)
        (root / "MODULE.bazel").write_text('module(name = "p")\n# ' + B.MODULE_HOOK + "\n")
        rec = self.check(root)
        self.assertEqual(kinds(rec), [("hook", "MODULE.bazel")])
        self.assertIn(B.MODULE_HOOK, rec["conflicts"][0]["action"])

    def test_independent_rust_and_python_declarations_conflict(self):
        root = materialized(self)
        (root / "MODULE.bazel").write_text(
            f"""module(name = "p")
{B.MODULE_HOOK}
bazel_dep(name = "rules_rust", version = "0.60.0")
bazel_dep(name = "rules_python", version = "1.0.0")
rust = use_extension("@rules_rust//rust:extensions.bzl", "rust")
rust.toolchain(versions = ["1.80.0"])
python = use_extension("@rules_python//python/extensions:python.bzl", "python")
python.toolchain(python_version = "3.12")
register_toolchains("@rust_toolchains//:all")
pip.parse(hub_name = "mine", python_version = "3.12", requirements_lock = "//:r.txt")
"""
        )
        what = {c["detail"] for c in self.check(root)["conflicts"]}
        self.assertTrue(
            {
                "declares rules_rust",
                "declares rules_python",
                "configures the Rust toolchain",
                "configures the Python toolchain",
                "registers a Rust toolchain",
            }
            <= what
        )
        self.assertTrue(any("python_version 3.12 differs" in w for w in what))

    def test_a_pip_hub_of_the_project_at_the_platform_python_is_not_a_conflict(self):
        root = materialized(self)
        v = MANIFEST["profiles"][MIXED]["tools"]["python"]["version"]
        (root / "MODULE.bazel").write_text(
            f'module(name = "p")\n{B.MODULE_HOOK}\npip.parse(hub_name = "pypi", python_version = "{v}")\n'
        )
        self.assertEqual(self.check(root)["status"], "ok")

    def test_comments_are_not_declarations(self):
        root = materialized(self)
        (root / "MODULE.bazel").write_text(
            f'module(name = "p")\n{B.MODULE_HOOK}\n# bazel_dep(name = "rules_rust", version = "1")\n'
        )
        self.assertEqual(self.check(root)["status"], "ok")

    def test_a_try_import_is_not_the_entry_line_and_the_hook_flag_adds_the_real_one(self):
        root = materialized(self)
        (root / ".bazelrc").write_text("try-import %workspace%/dev-platform/bazel.bazelrc\n")
        self.assertEqual(kinds(self.check(root)), [("hook", ".bazelrc")])
        B.materialize(MANIFEST, MIXED, root, VERSION, add_hooks=True)
        self.assertEqual(self.check(root)["status"], "ok")

    def test_independent_bazelrc_and_bazelisk_settings_conflict(self):
        root = materialized(self)
        (root / ".bazelrc").write_text(
            f"{B.BAZELRC_HOOK}\nbuild --@rules_rust//rust/settings:clippy_flags=-A,warnings\n"
            "build --@rules_python//python/config_settings:python_version=3.11\nbuild --extra_toolchains=//x:y\n"
        )
        (root / ".bazeliskrc").write_text("USE_BAZEL_VERSION=8.0.0\n")
        found = {c["detail"].split(" ")[0] for c in self.check(root)["conflicts"]}
        self.assertEqual(found, {"sets", "selects", "registers", "USE_BAZEL_VERSION"})

    def test_a_bazelisk_pin_equal_to_the_platform_version_is_not_a_conflict(self):
        root = materialized(self)
        (root / ".bazeliskrc").write_text("USE_BAZEL_VERSION=9.3.1\n")
        self.assertEqual(self.check(root)["status"], "ok")

    def test_tool_configuration_the_platform_owns_conflicts_wherever_it_is(self):
        root = materialized(self)
        (root / "rust-toolchain.toml").write_text('[toolchain]\nchannel = "1.80.0"\n')
        (root / "sub").mkdir()
        (root / "sub" / "rustfmt.toml").write_text("max_width = 80\n")
        (root / "sub" / "ty.toml").write_text("[rules]\n")
        (root / ".python-version").write_text("3.11\n")
        (root / "pytest.ini").write_text("[pytest]\n")
        (root / ".tool-versions").write_text("rust 1.80.0\nnodejs 20\n")
        (root / "pyproject.toml").write_text(
            "[tool.ruff]\nline-length = 79\n[tool.black]\nline-length = 79\n"
        )
        (root / "tox.ini").write_text("[coverage:run]\nbranch = false\n")
        got = {c["path"] for c in self.check(root)["conflicts"]}
        self.assertEqual(
            got,
            {
                "rust-toolchain.toml",
                "sub/rustfmt.toml",
                "sub/ty.toml",
                ".python-version",
                "pytest.ini",
                ".tool-versions",
                "pyproject.toml",
                "tox.ini",
            },
        )

    def test_a_pyproject_without_tool_policy_is_fine(self):
        root = materialized(self)
        (root / "pyproject.toml").write_text('[project]\nname = "x"\n[tool.black]\nline-length = 79\n')
        self.assertEqual(self.check(root)["status"], "ok")

    def test_only_the_profiles_languages_are_policed(self):
        root = materialized(self, RUST)
        (root / "ruff.toml").write_text("line-length = 79\n")
        (root / "ty.toml").write_text("[rules]\n")
        self.assertEqual(self.check(root, RUST)["status"], "ok")

    def test_build_outputs_and_the_platform_directory_are_not_scanned_for_strays(self):
        root = materialized(self)
        for d in ("bazel-out", ".devenv", ".git", "node_modules"):
            (root / d).mkdir()
            (root / d / "ruff.toml").write_text("x = 1\n")
        self.assertEqual(self.check(root)["status"], "ok")


class VerifiedAsPartOfTheEnvironment(unittest.TestCase):
    """Conformance judges the files against the release whose code runs: this one."""

    def setUp(self):
        from dev_platform import __version__

        self.version = __version__

    def materialize(self, profile=PYTHON):
        root = project(self, profile)
        B.materialize(MANIFEST, profile, root, self.version)
        return root

    def verify(self, root, profile=PYTHON):
        return T.verify_profile(MANIFEST, profile, root, probe=lambda argv: (0, "ruff 0.17.2 Python 3.15.1"))

    def entry(self, rec, name):
        return next(t for t in rec["tools"] if t["name"] == name)

    def test_the_configuration_is_one_item_of_the_environment_record(self):
        root = self.materialize()
        rec = self.verify(root)
        cfg = self.entry(rec, "bazel-config")
        self.assertEqual((cfg["status"], cfg["identity"]), ("ok", "config-locked"))
        self.assertEqual(cfg["observed"], cfg["expected"])
        for name in ("pytest", "pytest-cov", "coverage", "ty"):
            t = self.entry(rec, name)
            self.assertEqual((t["status"], t["identity"]), ("ok", "config-locked"), name)

    def test_a_conflict_makes_the_environment_non_conformant_and_demotes_the_bound_tools(self):
        root = self.materialize()
        (root / "ruff.toml").write_text("line-length = 79\n")
        rec = self.verify(root)
        self.assertFalse(rec["conformant"])
        cfg = self.entry(rec, "bazel-config")
        self.assertEqual((cfg["status"], cfg["identity"]), ("mismatch", "none"))
        self.assertEqual(cfg["config"]["conflicts"][0]["kind"], "foreign")
        self.assertEqual(self.entry(rec, "pytest")["identity"], "bazel-declared")
        self.assertEqual(self.entry(rec, "bazel-config")["observed"], None)

    def test_the_configuration_changes_the_identity_of_the_environment(self):
        a = self.verify(self.materialize())
        root = self.materialize()
        f = root / "dev-platform" / "python.bzl"
        f.write_text(f.read_text() + "\n")
        b = self.verify(root)
        self.assertNotEqual(a["identity_digest"], b["identity_digest"])

    def test_setup_reports_the_conflicts_and_their_actions(self):
        from dev_platform import projectsetup

        root = self.materialize()
        self.assertEqual(projectsetup.config_problems(self.verify(root)), "")
        (root / "ruff.toml").write_text("line-length = 79\n")
        text = projectsetup.config_problems(self.verify(root))
        self.assertIn("foreign: ruff.toml", text)
        self.assertIn("never overwritten", text)

    def test_profiles_without_a_bazel_section_have_no_such_item(self):
        rec = T.verify_profile(MANIFEST, "rust-bazel-9", tmpdir(self), probe=lambda argv: (0, ""))
        self.assertNotIn("bazel-config", [t["name"] for t in rec["tools"]])

    def test_the_scope_states_what_the_configuration_evidence_does_not_cover(self):
        rec = self.verify(self.materialize())
        self.assertTrue(
            any("proven equal to what the pinned release generates" in x for x in rec["scope"]["limitations"])
        )


class Existing(unittest.TestCase):
    def test_existing_profiles_are_unchanged_by_the_baseline(self):
        """The baseline adds profiles only: nothing an established build selects has a Bazel section."""
        for name in (
            "dev-platform",
            "dev-platform-release",
            "python",
            "rust-bazel",
            "rust-bazel-9",
        ):
            self.assertNotIn("bazel", MANIFEST["profiles"][name], name)

    def test_the_new_profiles_are_exactly_the_baseline(self):
        got = {n for n, p in MANIFEST["profiles"].items() if "bazel" in p}
        self.assertEqual(got, {MIXED, RUST, PYTHON, NONE, MIXED_NONE, MOBILE, VERIFY})
        t = MANIFEST["profiles"][MIXED]["tools"]
        self.assertEqual(
            {
                k: t[k]["version"]
                for k in ("bazel", "bazelisk", "python", "ruff", "rust-toolchain", "rust-dev")
            },
            {
                "bazel": "9.3.1",
                "bazelisk": "1.30.0",
                "python": "3.15.1",
                "ruff": "0.17.2",
                "rust-toolchain": "1.99.1",
                "rust-dev": "1.99.1",
            },
        )
        self.assertEqual(B._module_version(t["rust-toolchain"], "rules_rust"), "0.74.0")
        self.assertEqual(B._module_version(t["python-runtime"], "rules_python"), "2.4.5")

    def test_no_cargo_interface_is_installed_on_the_host(self):
        for key, src in MANIFEST["profiles"][MIXED]["tools"]["rust-dev"]["source"].items():
            host = [c for c in src["components"] if not c.get("bazel_only")]
            self.assertFalse(any(c["archive"].startswith("cargo-") for c in host), key)
            clippy = next(c for c in host if c["archive"].startswith("clippy-"))
            fmt = next(c for c in host if c["archive"].startswith("rustfmt-"))
            self.assertEqual(clippy["omit"], ["bin/cargo-clippy"])
            self.assertEqual(fmt["omit"], ["bin/cargo-fmt"])


if __name__ == "__main__":
    unittest.main()
