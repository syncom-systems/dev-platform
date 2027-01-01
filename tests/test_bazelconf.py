"""What a release declares for Bazel (`profile.bazel`): validation of the manifest's declarations and the
toolchain declarations the launcher puts into its overlays (ADR 0028). Nothing is generated into a project."""

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dev_platform import bazel_launch as BL
from dev_platform import bazelconf as B
from dev_platform import toolchain as T
from dev_platform.errors import ConfigError
from tests.helpers import ROOT, tmpdir

MANIFEST = T.validate(json.loads((ROOT / "toolchains" / "manifest.json").read_text()))
MIXED, RUST, PYTHON = "rust-python-ty-bazel-9.3", "rust-bazel-9.3", "python-ty-bazel-9.3"
NONE, MIXED_NONE = "rust-aarch64-none-bazel-9.3", "rust-python-ty-aarch64-none-bazel-9.3"
TRIPLE = "aarch64-unknown-none-softfloat"
MOBILE = "rust-python-ty-mobile-bazel-9.3"
VERIFY = "rust-aarch64-none-verify-bazel-9.3"
COMBINED = "rust-python-node-verify-bazel-9.3"


def rust_module(profile):
    """The Rust declarations of the rules_rust overlay's MODULE.bazel for `profile`."""
    prof = MANIFEST["profiles"][profile]
    if "rust-toolchain" not in prof["tools"]:
        return ""
    return (
        BL.toolchain_tag(MANIFEST, profile)
        + B.ndk_declaration(prof, "//dev_platform:android.bzl")
        + B.verify_declaration(prof, "//dev_platform:verify.bzl")
    )


def python_module(profile):
    """The Python declarations the rules_python overlay's MODULE.bazel gets for `profile`."""
    tools = MANIFEST["profiles"][profile]["tools"]
    if "python" not in tools:
        return ""
    return B._python_overrides(tools["python"]) + B._ruff_archives(tools["ruff"])


class Declarations(unittest.TestCase):
    def test_versions_urls_and_hashes_come_from_the_manifest(self):
        tools = MANIFEST["profiles"][MIXED]["tools"]
        module = rust_module(MIXED) + python_module(MIXED)
        self.assertIn(f'versions = ["{tools["rust-toolchain"]["version"]}"]', module)
        self.assertIn(f'edition = "{MANIFEST["profiles"][MIXED]["bazel"]["edition"]}"', module)
        for key in B.PLATFORMS:
            self.assertIn(tools["python"]["source"][key]["sha256"], module)
            self.assertIn(tools["python"]["source"][key]["url"], module)
            self.assertIn(tools["ruff"]["source"][key]["sha256"], module)
            for comp in tools["rust-dev"]["source"][key]["components"]:
                self.assertIn(f'"{comp["archive"]}": "{comp["sha256"]}"', module)

    def test_rules_modules_are_the_versions_the_integrity_entries_pin(self):
        tools = MANIFEST["profiles"][MIXED]["tools"]
        for tool, name in (("rust-toolchain", "rules_rust"), ("python-runtime", "rules_python")):
            pin = BL.module_pin(MANIFEST, MIXED, name)
            self.assertEqual(pin["version"], B._module_version(tools[tool], name))

    def test_launcher_delivered_tools_are_declared_in_no_project_file(self):
        for name, prof in MANIFEST["profiles"].items():
            if "bazel" not in prof:
                continue
            for tool, spec in prof["tools"].items():
                self.assertNotIn("declared_in", spec, f"{name}.{tool}")
                self.assertNotIn("bound_to", spec, f"{name}.{tool}")

    def test_bazel_only_rust_components_are_pinned_but_not_installed_on_the_host(self):
        src = MANIFEST["profiles"][MIXED]["tools"]["rust-dev"]["source"]["darwin-arm64"]["components"]
        bazel_only = {c["archive"].split("-1.")[0] for c in src if c.get("bazel_only")}
        self.assertEqual(bazel_only, {"llvm-tools"})  # never a Cargo archive (ADR 0029)
        module = rust_module(MIXED)
        self.assertIn('"llvm-tools-1.99.1-aarch64-apple-darwin.tar.xz"', module)
        self.assertNotIn("cargo-1.", module)

    def test_a_profile_that_cannot_be_declared_is_refused(self):
        bad = json.loads(json.dumps(MANIFEST))
        del bad["profiles"][MIXED]["tools"]["ruff"]
        self.assertIn("ruff", "\n".join(B.validate_profile(bad, MIXED)))
        bad = json.loads(json.dumps(MANIFEST))
        bad["profiles"][MIXED]["bazel"]["edition"] = "1999"
        with self.assertRaises(ConfigError):
            T.validate(bad)

    def test_a_retired_project_declaration_is_refused_in_a_launcher_profile(self):
        for key, value in (("bound_to", "bazel-config"), ("declared_in", {"file": "x", "pattern": "(x)"})):
            bad = json.loads(json.dumps(MANIFEST))
            bad["profiles"][MIXED]["tools"]["pytest"][key] = value
            with self.assertRaises(ConfigError, msg=key):
                T.validate(bad)

    def test_the_platforms_python_tools_are_locked_by_the_dependency_lifecycle(self):
        import tomllib

        tools = B.TEMPLATES / "pytools"
        declared = tomllib.loads((tools / "dependencies.toml").read_text())["python"]
        lock = json.loads((tools / "dependencies.lock").read_text())["python"]
        have = {r["name"]: r["id"].split(" ")[1] for r in lock["roots"]}
        self.assertEqual(set(have), set(declared))
        for name, version in have.items():
            self.assertEqual(declared[name], f"=={version}", name)
            if name in MANIFEST["profiles"][MIXED]["tools"]:
                self.assertEqual(MANIFEST["profiles"][MIXED]["tools"][name]["version"], version, name)
        for dist in lock["distributions"]:  # wheels only, every one hash-pinned
            for wheel in dist["wheels"].values():
                self.assertRegex(wheel["sha256"], r"^[0-9a-f]{64}$")
                self.assertTrue(wheel["filename"].endswith(".whl"))
        self.assertFalse(list(B.TEMPLATES.glob("python_lock*")))  # no pip requirements file

    def test_only_the_languages_of_the_profile_are_declared(self):
        self.assertEqual(B.languages(MANIFEST["profiles"][RUST]), {"rust"})
        self.assertEqual(B.languages(MANIFEST["profiles"][PYTHON]), {"python"})
        self.assertEqual(B.languages(MANIFEST["profiles"][MIXED]), {"rust", "python"})

    def test_extra_target_profiles_register_the_triple_with_every_archive_pinned(self):
        std = MANIFEST["profiles"][NONE]["tools"][f"rust-std-{TRIPLE}"]
        for profile in (NONE, MIXED_NONE):
            module = rust_module(profile)
            self.assertIn(f'extra_target_triples = ["{TRIPLE}"]', module)
            for key, src in std["source"].items():
                (c,) = src["components"]
                self.assertTrue(c["bazel_only"])
                self.assertIn(f'"{c["archive"]}": "{c["sha256"]}"', module, key)
        self.assertIn('"@@platforms//os:none"', B.platform_decl(TRIPLE, canonical=True))

    def test_profiles_without_extra_targets_are_unchanged(self):
        for profile in (RUST, MIXED):
            self.assertNotIn(TRIPLE, rust_module(profile))
            self.assertIn("extra_target_triples = [],", rust_module(profile))

    def test_ty_is_the_only_type_checker(self):
        for name, prof in MANIFEST["profiles"].items():
            self.assertNotIn("type_checker", prof.get("bazel", {}), name)
            self.assertFalse({"mypy", "pyright"} & set(prof["tools"]), name)
        for path, text in BL.python_policy_files(MANIFEST, PYTHON, "9.9.9").items():
            self.assertNotRegex(text.lower(), "mypy|pyright", path)

    def test_ty_and_ruff_target_the_pinned_python_minor(self):
        files = BL.python_policy_files(MANIFEST, PYTHON, "9.9.9")
        minor = MANIFEST["profiles"][PYTHON]["tools"]["python"]["version"].split(".")[:2]
        self.assertIn(f'python-version = "{minor[0]}.{minor[1]}"', files["dev_platform/ty.toml"])
        self.assertIn(f'target-version = "py{minor[0]}{minor[1]}"', files["dev_platform/ruff.toml"])

    def test_the_declarations_never_declare_or_refer_to_platforms_or_skylib(self):
        for profile in (RUST, PYTHON, MIXED):
            text = rust_module(profile) + python_module(profile)
            self.assertIsNone(re.search(r"(?<!@)@platforms", text), profile)
            self.assertNotIn("@bazel_skylib", text, profile)
            self.assertNotIn('bazel_dep(name = "platforms"', text, profile)

    def test_mobile_profiles_validate(self):
        self.assertEqual(B.validate_profile(MANIFEST, MOBILE), [])
        self.assertIn(
            '"@apple_support//constraints:device"', B.platform_decl("aarch64-apple-ios", canonical=False)
        )
        self.assertIn('"@platforms//os:android"', B.platform_decl("aarch64-linux-android", canonical=False))

    def test_an_archive_pinned_twice_with_different_hashes_is_rejected(self):
        bad = json.loads(json.dumps(MANIFEST))
        tools = bad["profiles"][NONE]["tools"]
        std = tools[f"rust-std-{TRIPLE}"]
        # the same archive name under another tool, with another hash
        clash = json.loads(json.dumps(std))
        clash["source"]["darwin-arm64"]["components"][0]["sha256"] = "0" * 64
        with self.assertRaises(ConfigError):
            B.rust_sha256s(tools["rust-dev"], std, clash)

    def test_the_launcher_environment_record_has_no_configuration_item(self):
        for profile in (MIXED, RUST):
            rec = T.verify_profile(MANIFEST, profile, tmpdir(self), probe=lambda argv: (0, ""))
            self.assertNotIn("bazel-config", [t["name"] for t in rec["tools"]])
        self.assertEqual(T.bazel_delivery(MANIFEST, MIXED), "launcher")
        self.assertEqual(T.bazel_delivery(MANIFEST, "rust-bazel-9"), "project")


class Validation(unittest.TestCase):
    def test_an_unapproved_target_is_rejected(self):
        bad = json.loads(json.dumps(MANIFEST))
        bad["profiles"][NONE]["bazel"]["extra_target_triples"] = ["riscv64gc-unknown-linux-gnu"]
        problems = B.validate_profile(bad, NONE)
        self.assertTrue(any("not an approved target" in p for p in problems), problems)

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

    def test_a_target_without_its_pinned_archive_is_rejected(self):
        bad = json.loads(json.dumps(MANIFEST))
        del bad["profiles"][NONE]["tools"][f"rust-std-{TRIPLE}"]
        self.assertTrue(
            any(f"needs the Bazel-managed tool rust-std-{TRIPLE}" in p for p in B.validate_profile(bad, NONE))
        )
        bad = json.loads(json.dumps(MANIFEST))
        src = bad["profiles"][NONE]["tools"][f"rust-std-{TRIPLE}"]["source"]["linux-x86_64"]
        src["components"][0]["archive"] = "rust-std-1.99.1-other.tar.xz"
        self.assertTrue(any("bazel_only component" in p for p in B.validate_profile(bad, NONE)))

    def test_a_target_archive_is_not_installed_on_the_host(self):
        from dev_platform import provision

        with tempfile.TemporaryDirectory() as d, mock.patch.object(provision, "fetch") as fetch:
            std = {"rust-std": MANIFEST["profiles"][NONE]["tools"][f"rust-std-{TRIPLE}"]}
            done = provision.provision({"profiles": {"p": {"tools": std}}}, "p", Path(d), key="darwin-arm64")
        self.assertEqual(done, [])
        fetch.assert_not_called()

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
        self.assertIn(f'version = "{ndk["version"]}"', module)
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
        self.assertIn(f'verify.kani(version = "{prof["tools"]["kani"]["version"]}"', decl)
        self.assertIn(f'nightly_version = "{prof["tools"]["rust-nightly-kani"]["version"]}"', decl)
        for key in ("darwin-arm64", "linux-x86_64"):
            self.assertIn(prof["tools"]["kani"]["source"][key]["sha256"], decl)
            for c in prof["tools"]["rust-nightly-kani"]["source"][key]["components"]:
                self.assertIn(c["sha256"], decl)
        self.assertEqual(B.verify_declaration(MANIFEST["profiles"][NONE], "x"), "")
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
            self.assertIn(f'"{tools[name]["version"]}"', decl, name)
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
        self.assertIn(f'verify.lean(version = "{lean["version"]}"', decl)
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
        self.assertIn(f'verify.verus(version = "{verus["version"]}"', decl)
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
        self.assertIn(f'verify.charon(version = "{tools["charon"]["version"]}"', decl)
        self.assertIn(f'rust_version = "{tools["rust-nightly-charon"]["version"]}"', decl)
        self.assertIn(f'aeneas_version = "{tools["aeneas"]["version"]}"', decl)
        for name in ("charon", "aeneas"):
            for src in tools[name]["source"].values():
                self.assertIn(src["sha256"], decl)
        for key in ("darwin-arm64", "linux-x86_64"):
            for c in tools["rust-nightly-charon"]["source"][key]["components"]:
                self.assertIn(c["sha256"], decl)
        # the Kani nightly is declared by Kani, Charon's by Charon
        self.assertIn(f'nightly_version = "{tools["rust-nightly-kani"]["version"]}"', decl)
        bad = json.loads(json.dumps(MANIFEST))
        del bad["profiles"][VERIFY]["tools"]["aeneas"]
        self.assertTrue(any("pinned as a pair" in p for p in B.validate_profile(bad, VERIFY)))

    def test_lean_packages_and_their_lean_are_declared_from_the_manifest(self):
        prof = MANIFEST["profiles"][VERIFY]
        tools = prof["tools"]
        decl = B.verify_declaration(prof, "//dev_platform:verify.bzl")
        self.assertEqual(decl.count("verify.lean("), 1)
        for name in ["lean", *B.lean_packages(prof)]:
            self.assertIn(f'version = "{tools[name]["version"]}"', decl, name)
            self.assertIn(tools[name]["source"]["linux-x86_64"]["sha256"], decl)
        # Mathlib sees every library of the packages it needs, transitively
        line = next(x for x in decl.splitlines() if 'name = "dp_leanpkg_mathlib"' in x)
        self.assertIn("maxSynthPendingDepth=3", line)
        for lib in (
            "Batteries",
            "Aesop",
            "Qq",
            "ProofWidgets",
            "Plausible",
            "ImportGraph",
            "ImportGraphLake",
            "LeanSearchClient",
        ):
            self.assertIn(f'\\"{lib}\\": \\"dp_leanpkg_', line)
        # Aeneas's library was admitted with the pinned Aeneas
        self.assertEqual(tools["leanpkg-aeneas"]["aeneas"], tools["aeneas"]["version"])

    def test_lean_package_rules_are_enforced(self):
        def problems(edit):
            bad = json.loads(json.dumps(MANIFEST))
            edit(bad["profiles"][VERIFY]["tools"])
            return B.validate_profile(bad, VERIFY)

        self.assertTrue(
            any("is a second Lean" in p for p in problems(lambda t: t.update({"lean-4.31": dict(t["lean"])})))
        )
        self.assertTrue(
            any("the profile pins" in p for p in problems(lambda t: t["leanpkg-qq"].update(lean="4.30.0")))
        )
        self.assertTrue(
            any(
                "admitted with the pinned Aeneas" in p
                for p in problems(lambda t: t["leanpkg-aeneas"].update(aeneas="other"))
            )
        )
        # a library of another commit than the Aeneas build says how the two differ
        self.assertTrue(
            any(
                "needs aeneas_difference" in p
                for p in problems(
                    lambda t: t["leanpkg-aeneas"].update(version="other", aeneas_difference=None)
                )
            )
        )
        self.assertTrue(
            any(
                "in two packages" in p
                for p in problems(lambda t: t["leanpkg-qq"].update(lean_libs=["Aesop"]))
            )
        )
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
        self.assertEqual(got, {MIXED, RUST, PYTHON, NONE, MIXED_NONE, MOBILE, VERIFY, COMBINED})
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
