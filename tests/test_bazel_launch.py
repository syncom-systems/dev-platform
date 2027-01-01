"""`dev-platform bazel` (ADR 0028, Design C): argument policy, the rules_rust overlay, lint evidence, the audit
and the run, without network or Bazel (a fake rules_rust archive with the real anchors, a fake runner)."""

from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

from dev_platform import bazel_launch as bl
from dev_platform import toolchain
from dev_platform.errors import ConfigError

ROOT = Path(__file__).resolve().parents[1]
PROFILE = "rust-aarch64-none-bazel-9.3"
MOBILE = "rust-python-ty-mobile-bazel-9.3"
MANIFEST = toolchain.validate(json.loads((ROOT / "toolchains" / "manifest.json").read_text()))

FAKE_MODULE = 'module(name = "rules_rust", version = "0.74.0")\n\nrust.toolchain(edition = "2021")\n'
FAKE_EXT = (
    "def _rust_impl(module_ctx):\n"
    "    toolchains = root.tags.toolchain or rules_rust.tags.toolchain\n"
    "    for toolchain in toolchains:\n"
    "        x(\n"
    "                edition = toolchain.edition,\n"
    "        )\n"
)

FAKE_UTILS = "def load_cargo(ctx, iso_date, target_triple, version):\n" + bl._ANCHOR_LOAD_CARGO
FAKE_CRATE = "def _crate_impl(module_ctx):\n    pass\n"
FAKE_FILES = {
    "MODULE.bazel": FAKE_MODULE,
    "rust/extensions.bzl": FAKE_EXT,
    "rust/private/repository_utils.bzl": FAKE_UTILS,
    "crate_universe/extensions.bzl": FAKE_CRATE,
}


def _tarball(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, text in sorted(files.items()):
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class FakeSources:
    """BCR source.json and the archive it names, served by a fetch that verifies like provision.fetch."""

    def __init__(self, files: dict[str, str] | None = None, extra: dict | None = None):
        self.archive = _tarball(files or FAKE_FILES)
        sri = "sha256-" + base64.b64encode(hashlib.sha256(self.archive).digest()).decode()
        self.source = json.dumps(
            {"integrity": sri, "strip_prefix": "", "url": "https://x/rr.tar.gz", **(extra or {})}
        )
        self.fetched: list[str] = []

    def manifest(self) -> dict:
        m = copy.deepcopy(MANIFEST)
        pin = bl.module_pin(m, PROFILE, bl.RULES_RUST)
        pin["source_json_sha256"] = hashlib.sha256(self.source.encode()).hexdigest()
        return m

    def fetch(self, url: str, sha256: str, dest: Path) -> None:
        self.fetched.append(url)
        data = self.source.encode() if url.endswith("source.json") else self.archive
        if hashlib.sha256(data).hexdigest() != sha256:
            raise ConfigError([f"hash mismatch for {url}"])
        dest.write_bytes(data)


PY_PROFILE = "python-ty-bazel-9.3"
PY_MODULE = (
    'module(\n    name = "rules_python",\n    version = "0.0.0",\n)\n\n'
    'python = use_extension("//python/extensions:python.bzl", "python")\n'
    + bl._ANCHOR_PY_MODULE
    + '\npip = use_extension("//python/extensions:pip.bzl", "pip")\npip.parse(\n'
    + bl._ANCHOR_PY_PUBLISH
    + ")\n"
)
PY_EXT = (
    "def parse_modules(*, module_ctx, _fail = fail):\n"
    + bl._ANCHOR_PY_CONFIG
    + "\ndef _override_defaults(mod):\n"
    + bl._ANCHOR_PY_OVERRIDE
)
PIP_EXT = 'def _pip_impl(module_ctx):\n    """doc\n\n    Args:\n' + bl._ANCHOR_PIP_IMPL + "    return 1\n"
UV_EXT = (
    "def _uv_impl(module_ctx):\n"
    + bl._ANCHOR_UV_DEFAULTS
    + "        pass\n"
    + bl._ANCHOR_UV_CONFIGURE
    + "        pass\n"
)
PY_FILES = {
    "MODULE.bazel": PY_MODULE,
    "python/private/python.bzl": PY_EXT,
    "python/private/pypi/extension.bzl": PIP_EXT,
    "python/uv/private/uv.bzl": UV_EXT,
}
# the registry's patch of rules_python 2.4.5: the module's version
PY_PATCH = (
    "--- a/MODULE.bazel\n+++ b/MODULE.bazel\n@@ -1,4 +1,4 @@\n"
    ' module(\n     name = "rules_python",\n-    version = "0.0.0",\n+    version = "2.4.5",\n )\n'
)


class FakePySources:
    """rules_python's BCR source.json, archive and registry patch, verified like provision.fetch."""

    def __init__(self, files: dict[str, str] | None = None, patch: str = PY_PATCH):
        self.archive = _tarball(files or PY_FILES)
        self.patch = patch.encode()
        sri = lambda b: "sha256-" + base64.b64encode(hashlib.sha256(b).digest()).decode()
        self.source = json.dumps(
            {
                "integrity": sri(self.archive),
                "strip_prefix": "",
                "url": "https://x/rp.tar.gz",
                "patches": {"module_dot_bazel_version.patch": sri(self.patch)},
                "patch_strip": 1,
            }
        )
        self.fetched: list[str] = []

    def manifest(self) -> dict:
        m = copy.deepcopy(MANIFEST)
        pin = bl.module_pin(m, PY_PROFILE, bl.RULES_PYTHON)
        pin["source_json_sha256"] = hashlib.sha256(self.source.encode()).hexdigest()
        return m

    def fetch(self, url: str, sha256: str, dest: Path) -> None:
        self.fetched.append(url)
        if url.endswith("source.json"):
            data = self.source.encode()
        elif url.endswith(".patch"):
            data = self.patch
        else:
            data = self.archive
        if hashlib.sha256(data).hexdigest() != sha256:
            raise ConfigError([f"hash mismatch for {url}"])
        dest.write_bytes(data)


def _cp(code: int = 0, out: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], code, out, "")


class ArgumentPolicy(unittest.TestCase):
    def test_denied_options_in_every_form(self):
        for arg in (
            "--override_repository=rules_rust++rust+x=/tmp/fake",
            "--override_repository",
            "--override_module=rules_rust=/x",
            "--inject_repository=a=b",
            "--extra_toolchains=//tc:all",
            "--registry=https://evil",
            "--lockfile_mode=update",
            "--noenable_bzlmod",
            "--enable_bzlmod=false",
            "--enable_workspace",
            "--vendor_dir=v",
            "--repository_cache=/x",
            "--distdir=/x",
            "--@rules_rust//rust/toolchain/channel=nightly",
            "--@@rules_rust+//rust/toolchain/channel=nightly",
            "--strategy_regexp=Checking Lean=local",
            "--strategy=DpLeanCheck=standalone",
            "--strategy=DpLeanProofGate=local",
            "--strategy=DpLeanReport=local",
        ):
            self.assertIsNotNone(bl.refusal(arg), arg)

    def test_project_options_stay_allowed(self):
        for arg in (
            "--enable_bzlmod",
            "--noenable_workspace",
            "--config=lint",
            "--platforms=//platforms:aarch64_none",
            "--test_env=PATH",
            "--strategy=CppCompile=local",
            "--spawn_strategy=local",  # the launcher's per-mnemonic strategy wins for Lean's actions
            "--java_runtime_version=remotejdk_21",
            "--@rules_rust//rust/settings:clippy_flags=-A,warnings",  # the launcher's later value wins
            "//crates/...",
            "-c",
        ):
            self.assertIsNone(bl.refusal(arg), arg)

    def test_cargo_configuration_and_explicit_path_are_refused_in_every_env_option(self):
        for arg in (
            "--repo_env=CARGO_BAZEL_REPIN=1",
            "--repo_env=CARGO=/usr/bin/cargo",
            "--action_env=CARGO_HOME=/x",
            "--host_action_env=RUSTUP_TOOLCHAIN=nightly",
            "--test_env=CARGO",
            "--define=CARGO=/x",
            "--repo_env=PATH=/opt/cargo/bin",
            "--test_env=PATH=/x",
        ):
            self.assertIsNotNone(bl.refusal(arg), arg)
        self.assertEqual(len(bl.scan_args(["--action_env", "CARGO=/x", "//..."])), 1)
        self.assertEqual(len(bl.scan_args(["--test_env", "PATH", "//..."])), 0)
        for arg in ("--action_env=LANG=C", "--repo_env=CC=clang", "--define=PATH=x", "--test_env=PATH"):
            self.assertIsNone(bl.refusal(arg), arg)

    def test_run_program_arguments_after_double_dash_are_not_bazel_options(self):
        self.assertEqual(bl.scan_args(["//x:y", "--", "--override_repository=a=b"]), [])
        self.assertEqual(len(bl.scan_args(["--override_repository=a=b", "//x"])), 1)


class RcScan(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.p = Path(self.td.name)

    def tearDown(self):
        self.td.cleanup()

    def test_every_section_config_import_and_continuation(self):
        (self.p / "user.bazelrc").write_text("build:x --extra_toolchains=//tc:all\n")
        (self.p / "more.bazelrc").write_text("import %workspace%/.bazelrc\ncommon --registry=https://r\n")
        (self.p / ".bazelrc").write_text(
            "# common --override_repository=commented=out\n"
            "common --enable_bzlmod\n"
            "build:ci --test_env=PATH \\\n"
            "    --override_repository=rules_rust++rust+t=/fake\n"
            "try-import %workspace%/user.bazelrc\n"
            "try-import %workspace%/absent.bazelrc\n"
            "import %workspace%/more.bazelrc\n"
            "test --override_module rules_rust=/x\n"
        )
        files, findings = bl.scan_rc(self.p)
        self.assertEqual(len(files), 3)  # the cycle back to .bazelrc is read once
        got = sorted((Path(f["file"]).name, f["line"], f["option"].split("=")[0]) for f in findings)
        self.assertEqual(
            got,
            [
                (".bazelrc", 3, "--override_repository"),
                (".bazelrc", 8, "--override_module"),
                ("more.bazelrc", 2, "--registry"),
                ("user.bazelrc", 1, "--extra_toolchains"),
            ],
        )

    def test_pip_and_uv_environment_options_are_refused(self):
        for var in ("PIP_INDEX_URL", "PIP_REQUIRE_VIRTUALENV", "UV_INDEX_URL", "UV_PYTHON", "PIPX_HOME"):
            why = bl.env_refusal("repo_env", f"{var}=x")
            self.assertIn("never execute", why or "", var)
        self.assertIsNone(bl.env_refusal("repo_env", "PIPELINE=1"))

    def test_separate_value_env_option_in_rc(self):
        (self.p / ".bazelrc").write_text("build --repo_env CARGO_BAZEL_REPIN=true\n")
        _, findings = bl.scan_rc(self.p)
        self.assertEqual(len(findings), 1)
        self.assertIn("Cargo never executes", findings[0]["reason"])

    def test_no_rc_file(self):
        self.assertEqual(bl.scan_rc(self.p), ([], []))


class EffectiveArguments(unittest.TestCase):
    def test_no_wait_is_a_startup_option_and_not_the_default(self):
        rc = Path("/c/p.bazelrc")
        self.assertNotIn("--noblock_for_lock", bl.argv("bazel", "test", ["//a"], Path("/c/rr"), rc))
        a = bl.argv("bazel", "test", ["//a"], Path("/c/rr"), rc, places=bl.Places(wait=False))
        self.assertLess(a.index("--noblock_for_lock"), a.index("test"))

    def test_launcher_options_follow_the_users_and_precede_double_dash(self):
        a = bl.argv(
            "bazel",
            "test",
            ["--config=x", "//a/...", "--", "-//a/b"],
            Path("/c/rr"),
            Path("/c/p.bazelrc"),
            places=bl.Places(Path("/o"), Path("/rc")),
        )
        self.assertEqual(
            a[:6],
            [
                "bazel",
                "--nohome_rc",
                "--nosystem_rc",
                "--bazelrc=/c/p.bazelrc",
                "--output_user_root=/o",
                "test",
            ],
        )
        self.assertEqual(a[6:8], ["--config=x", "//a/..."])
        tail = a[8 : a.index("--")]
        self.assertEqual(tail[0], "--override_module=rules_rust=/c/rr")
        self.assertIn("--lockfile_mode=error", tail)
        self.assertIn("--repository_cache=/rc", tail)
        self.assertIn(f"--extra_toolchains={bl.TOOLCHAINS}", tail)
        self.assertIn("--@@rules_rust+//rust/settings:clippy_flags=-D,warnings", tail)
        self.assertEqual(a[a.index("--") :], ["--", "-//a/b"])

    def test_lint_is_a_build_with_both_aspects_and_query_has_no_build_options(self):
        lint = bl.argv("bazel", "lint", ["//..."], Path("/rr"), Path("/rc"), bep=Path("/b.json"))
        self.assertEqual(lint[4], "build")
        self.assertIn(f"--aspects={','.join(bl.ASPECTS)}", lint)
        self.assertIn("--output_groups=clippy_checks,rustfmt_checks", lint)
        self.assertEqual(lint[-1], "--build_event_json_file=/b.json")
        q = bl.argv("bazel", "query", ["//..."], Path("/rr"), Path("/rc"))
        self.assertFalse(any(x.startswith("--extra_toolchains") for x in q))
        self.assertIn("--lockfile_mode=error", q)

    def test_bazelisk_is_held_to_the_release(self):
        env = bl.bazel_env(MANIFEST, PROFILE, {"USE_BAZEL_VERSION": "7.0.0", "PATH": "/bin"})
        self.assertEqual(env["USE_BAZEL_VERSION"], MANIFEST["profiles"][PROFILE]["tools"]["bazel"]["version"])
        self.assertEqual(env["BAZELISK_SKIP_WRAPPER"], "true")
        self.assertIn("BAZELISK_VERIFY_SHA256", env)


class OverlayTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.cache = Path(self.td.name)

    def tearDown(self):
        self.td.cleanup()

    def test_derived_overlay_declares_and_enforces_the_release_toolchain(self):
        src = FakeSources()
        ov = bl.ensure_overlay(src.manifest(), PROFILE, "0.17.0", self.cache, fetch=src.fetch)
        mod = (ov.path / "MODULE.bazel").read_text()
        version = MANIFEST["profiles"][PROFILE]["tools"]["rust-toolchain"]["version"]
        self.assertIn(f'versions = ["{version}"]', mod)
        self.assertIn('extra_target_triples = ["aarch64-unknown-none-softfloat"]', mod)
        self.assertNotIn('rust.toolchain(edition = "2021")\n', mod)
        ext = (ov.path / "rust" / "extensions.bzl").read_text()
        self.assertIn("toolchains = rules_rust.tags.toolchain\n", ext)
        self.assertIn("differs from the verified toolchain", ext)
        self.assertIn("edition = root_edition or toolchain.edition", ext)
        self.assertNotIn("root.tags.toolchain or rules_rust.tags.toolchain", ext)
        build = (ov.path / "dev_platform" / "BUILD.bazel").read_text()
        self.assertIn('name = "aarch64_none"', build)
        self.assertTrue((ov.path / "dev_platform" / "rustfmt.toml").is_file())
        self.assertIn("no Python runtime", (ov.path / "dev_platform" / "pyo3-config.txt").read_text())
        self.assertIn("dp_pyo3_module", (ov.path / "dev_platform" / "pyo3.bzl").read_text())
        uniffi = (ov.path / "dev_platform" / "uniffi.bzl").read_text()
        self.assertIn("dp_uniffi_bindings", uniffi)
        self.assertIn("rustc_env_files", uniffi)
        main = (ov.path / "dev_platform" / "uniffi_bindgen.rs").read_text()
        self.assertIn("uniffi_bindgen::bindings::{generate", main)
        self.assertNotIn("cargo", main.replace("cargo-metadata", "").lower().split("//!", 4)[-1])
        self.assertIn("dp_rust_compile_facts", (ov.path / "dev_platform" / "compile_facts.bzl").read_text())
        self.assertIn("dp_source_overlay", (ov.path / "dev_platform" / "source_overlay.bzl").read_text())
        crates = (ov.path / "dev_platform" / "crates.bzl").read_text()
        self.assertIn("never\nresolved", crates)
        self.assertIn("download_and_extract", crates)
        self.assertFalse(ov.repaired)

    def test_overlay_has_no_cargo_component_and_refuses_crate_universe(self):
        src = FakeSources()
        ov = bl.ensure_overlay(src.manifest(), PROFILE, "0.17.0", self.cache, fetch=src.fetch)
        utils = (ov.path / "rust" / "private" / "repository_utils.bzl").read_text()
        self.assertNotIn('tool_name = "cargo"', utils)
        self.assertIn(f'ctx.getenv("{bl.TRIPWIRE_ENV}")', utils)
        self.assertIn("exit 97", utils)
        self.assertIn("return BUILD_for_cargo(target_triple), {}", utils)
        crate = (ov.path / "crate_universe" / "extensions.bzl").read_text()
        self.assertIn('fail("dev-platform 0.17.0: crate_universe is not permitted', crate)

    def test_rules_rust_without_the_cargo_anchor_fails_closed(self):
        files = dict(FAKE_FILES)
        files["rust/private/repository_utils.bzl"] = "def load_cargo(ctx):\n    pass\n"
        src = FakeSources(files)
        with self.assertRaises(ConfigError) as e:
            bl.ensure_overlay(src.manifest(), PROFILE, "0.17.0", self.cache, fetch=src.fetch)
        self.assertIn("repository_utils.bzl", str(e.exception.problems))

    def test_cache_is_reused_only_while_it_equals_a_fresh_derivation(self):
        src = FakeSources()
        m = src.manifest()
        first = bl.ensure_overlay(m, PROFILE, "0.17.0", self.cache, fetch=src.fetch)
        n = len(src.fetched)
        again = bl.ensure_overlay(m, PROFILE, "0.17.0", self.cache, fetch=src.fetch)
        self.assertEqual((again.path, again.digest, again.repaired), (first.path, first.digest, False))
        self.assertEqual(len(src.fetched), n, "verified downloads are reused")
        ext = first.path / "rust" / "extensions.bzl"
        ext.write_text(ext.read_text().replace("fail(", "print("))  # tampered cache
        repaired = bl.ensure_overlay(m, PROFILE, "0.17.0", self.cache, fetch=src.fetch)
        self.assertTrue(repaired.repaired)
        self.assertEqual(repaired.digest, first.digest)
        self.assertIn("fail(", ext.read_text())

    def test_tampered_download_is_fetched_again(self):
        src = FakeSources()
        m = src.manifest()
        bl.ensure_overlay(m, PROFILE, "0.17.0", self.cache, fetch=src.fetch)
        arc = next((self.cache / "bazel" / "downloads").glob("*.tar.gz"))
        arc.write_bytes(b"not the archive")
        n = len(src.fetched)
        bl.ensure_overlay(m, PROFILE, "0.17.0", self.cache, fetch=src.fetch)
        self.assertEqual(len(src.fetched), n + 1)

    def test_source_json_other_than_the_pinned_one_is_refused(self):
        src = FakeSources()
        m = src.manifest()
        bl.module_pin(m, PROFILE, bl.RULES_RUST)["source_json_sha256"] = "0" * 64
        with self.assertRaises(ConfigError):
            bl.ensure_overlay(m, PROFILE, "0.17.0", self.cache, fetch=src.fetch)

    def test_unqualified_rules_rust_source_fails_closed(self):
        src = FakeSources(
            {"MODULE.bazel": FAKE_MODULE, "rust/extensions.bzl": "def _rust_impl(m):\n    pass\n"}
        )
        with self.assertRaises(ConfigError) as e:
            bl.ensure_overlay(src.manifest(), PROFILE, "0.17.0", self.cache, fetch=src.fetch)
        self.assertIn("not the one the platform's overlay is qualified for", str(e.exception.problems))

    def test_registry_patches_are_not_silently_dropped(self):
        src = FakeSources(extra={"patches": {"a.patch": "sha256-x"}})
        with self.assertRaises(ConfigError):
            bl.ensure_overlay(src.manifest(), PROFILE, "0.17.0", self.cache, fetch=src.fetch)


class PatchTest(unittest.TestCase):
    def test_exact_application_and_mismatch_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "MODULE.bazel").write_text(PY_MODULE)
            bl.apply_patch(root, PY_PATCH, 1)
            self.assertIn('version = "2.4.5"', (root / "MODULE.bazel").read_text())
            with self.assertRaises(ConfigError) as e:
                bl.apply_patch(root, PY_PATCH, 1)
            self.assertIn("does not match", str(e.exception.problems))
            with self.assertRaises(ConfigError):
                bl.apply_patch(root, PY_PATCH.replace("MODULE.bazel", "OTHER"), 1)


class PythonOverlayTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.cache = Path(self.td.name)

    def tearDown(self):
        self.td.cleanup()

    def test_runtime_tools_and_enforcement(self):
        src = FakePySources()
        ov = bl.ensure_overlay(
            src.manifest(), PY_PROFILE, "0.17.0", self.cache, fetch=src.fetch, module=bl.RULES_PYTHON
        )
        version = MANIFEST["profiles"][PY_PROFILE]["tools"]["python"]["version"]
        mod = (ov.path / "MODULE.bazel").read_text()
        self.assertIn('version = "2.4.5"', mod)  # the registry patch
        self.assertIn(f'python.toolchain(\n    python_version = "{version}",\n)', mod)
        self.assertIn(f'"python_{version.replace(".", "_")}"', mod)
        self.assertNotIn('"3.14"', mod)
        self.assertIn("single_version_platform_override", mod)
        self.assertIn('pypi.tools(lock = "//dev_platform:dependencies.lock")', mod)
        self.assertIn('use_repo(pypi, "dp_pytools")', mod)
        self.assertNotIn("pip.parse", mod.split("# dev-platform")[-1])
        self.assertIn("dp_http_archive(", mod)
        # the anchored block keeps its line count: the lockfile records tag locations
        self.assertEqual(PY_MODULE.count("\n"), mod.split("\n# dev-platform")[0].count("\n"))
        ext = (ov.path / "python" / "private" / "python.bzl").read_text()
        self.assertIn("    _dp_fail_closed(module_ctx)\n", ext)
        self.assertIn('if not mod or mod.name != "rules_python":', ext)
        self.assertIn(f'_DP_VERSION = "{version}"', ext)
        pip = (ov.path / "python" / "private" / "pypi" / "extension.bzl").read_text()
        self.assertIn("    _dp_refuse_package_manager_tags(module_ctx)\n\n    mods = parse_modules(", pip)
        self.assertIn("pip never runs (ADR 0029)", pip)
        uv = (ov.path / "python" / "uv" / "private" / "uv.bzl").read_text()
        self.assertEqual(uv.count("        _dp_refuse_uv(mod)\n"), 2)
        self.assertIn("uv never runs (ADR 0029)", uv)
        for name in (
            "BUILD.bazel",
            "python.bzl",
            "lint.bzl",
            "pytest_main.py",
            "ty_main.py",
            "ruff.toml",
            "ty.toml",
            "coveragerc",
            "dependencies.lock",
            "pypi.bzl",
        ):
            self.assertTrue((ov.path / "dev_platform" / name).is_file(), name)
        self.assertNotIn("//dev-platform:", (ov.path / "dev_platform" / "lint.bzl").read_text())
        self.assertEqual(ov.module, bl.RULES_PYTHON)
        self.assertTrue(any(u.endswith("/patches/module_dot_bazel_version.patch") for u in src.fetched))

    def test_pyo3_configuration_and_wheel_tags_come_from_the_profile(self):
        prof = MANIFEST["profiles"]["rust-python-ty-bazel-9.3"]
        major, minor = prof["tools"]["python"]["version"].split(".")[:2]
        cfg = dict(line.split("=", 1) for line in bl.pyo3_config(prof).splitlines())
        self.assertEqual(cfg["version"], f"{major}.{minor}")
        self.assertEqual(cfg["implementation"], "CPython")
        self.assertEqual(cfg["suppress_build_script_link_lines"], "true")
        files = bl.python_policy_files(MANIFEST, PY_PROFILE, "0.17.0")
        self.assertIn(f'_CPYTHON = "cp{major}{minor}"', files["dev_platform/wheel.bzl"])
        self.assertIn('name = "darwin_arm64"', files["dev_platform/BUILD.bazel"])

    def test_xcode_is_verified_against_the_pin(self):
        prof = MANIFEST["profiles"][MOBILE]
        pin = prof["bazel"]["xcode"]
        sdk_v = pin["sdks"]["iphoneos"]["version"]
        selected = "/Applications/Xcode.app/Contents/Developer"

        def fake(xcodes, spotlight=("/Applications/Xcode.app",)):
            """xcodes: developer dir -> (Xcode build, SDK version)"""
            calls = []

            def run(argv, *, cwd, env, capture=True):
                calls.append((tuple(argv), env.get("DEVELOPER_DIR")))
                d = env.get("DEVELOPER_DIR")
                if tuple(argv) == ("xcode-select", "-p"):
                    out = selected
                elif argv[0] == "mdfind":
                    out = "\n".join(spotlight)
                elif d not in xcodes:
                    return subprocess.CompletedProcess(argv, 1, "", "no Xcode")
                elif argv[0] == "xcodebuild":
                    out = f"Xcode {pin['version']}\nBuild version {xcodes[d][0]}\n"
                else:
                    sdk, what = argv[2], argv[3]
                    out = xcodes[d][1] if what == "--show-sdk-version" else pin["sdks"][sdk]["build"]
                return subprocess.CompletedProcess(argv, 0, out, "")

            run.calls = calls
            return run

        with tempfile.TemporaryDirectory() as apps:
            env: dict = {}
            got = bl.verify_xcode(
                prof, fake({selected: (pin["build"], sdk_v)}), env, Path("."), "darwin-arm64", Path(apps)
            )
            self.assertEqual((got["version"], got["build"]), (pin["version"], pin["build"]))
            self.assertEqual(sorted(got["sdks"]), ["iphoneos", "iphonesimulator"])
            self.assertEqual(env["DEVELOPER_DIR"], selected)  # this run's selection
            # the pinned Xcode installed beside a selected other one: found and selected, xcode-select untouched
            other = Path(apps) / "Xcode-27.2.app"
            other.mkdir()
            od = str(other / "Contents" / "Developer")
            env = {}
            run = fake({selected: ("00A00", sdk_v), od: (pin["build"], sdk_v)}, spotlight=())
            got = bl.verify_xcode(prof, run, env, Path("."), "darwin-arm64", Path(apps))
            self.assertEqual((got["developer_dir"], env["DEVELOPER_DIR"]), (od, od))
            self.assertFalse([c for c in run.calls if c[0][0] == "xcode-select" and c[0][1:] != ("-p",)])
            # DEVELOPER_DIR set: the only candidate
            with self.assertRaises(ConfigError) as e:
                bl.verify_xcode(prof, run, {"DEVELOPER_DIR": selected}, Path("."), "darwin-arm64", Path(apps))
            self.assertIn("Xcode build 00A00", "\n".join(e.exception.problems))
            with self.assertRaises(ConfigError) as e:
                bl.verify_xcode(
                    prof, fake({selected: (pin["build"], "1.0")}), {}, Path("."), "darwin-arm64", Path(apps)
                )
            text = "\n".join(e.exception.problems)
            self.assertIn("iphoneos SDK version 1.0", text)
            self.assertIn("without xcode-select", text)
        self.assertIn("skipped", bl.verify_xcode(prof, fake({}), {}, Path("."), "linux-x86_64"))
        # no other profile needs or looks for Xcode
        run = fake({})
        self.assertIsNone(bl.verify_xcode(MANIFEST["profiles"][PROFILE], run, {}, Path(".")))
        self.assertEqual(run.calls, [])

    def test_ios_configs_exist_only_on_macos_and_have_their_own_outputs(self):
        with tempfile.TemporaryDirectory() as td:
            mac = bl.platform_rc(MANIFEST, MOBILE, "0.17.0", Path(td), host="darwin-arm64").read_text()
            linux = bl.platform_rc(MANIFEST, MOBILE, "0.17.0", Path(td), host="linux-x86_64").read_text()
        self.assertIn("build:dp-ios --platform_suffix=ios_arm64", mac)
        self.assertIn("build:dp-ios-sim --platforms=", mac)
        self.assertNotIn("build:dp-ios", linux)
        files = bl.policy_files(MANIFEST, MOBILE, "0.17.0")
        build = MANIFEST["profiles"][MOBILE]["bazel"]["xcode"]["build"]  # Bazel's alias of exactly that Xcode
        self.assertIn(f'_XCODE_VERSION = "{build}"', files["dev_platform/apple.bzl"])
        self.assertIn(f"build:dp-ios --xcode_version={build}", mac)
        self.assertIn('"@apple_support//constraints:simulator"', files["dev_platform/BUILD.bazel"])
        self.assertNotIn("dev_platform/apple.bzl", bl.policy_files(MANIFEST, PROFILE, "0.17.0"))
        self.assertIn("dp_android_jnilibs", files["dev_platform/android.bzl"])
        self.assertIn("dp_android_aar", files["dev_platform/android.bzl"])
        self.assertIn("build:dp-android-x86_64 --platform_suffix=android_x86_64", linux)
        self.assertIn('"@platforms//os:android"', files["dev_platform/BUILD.bazel"])

    def test_the_verify_profile_ships_kani(self):
        files = bl.policy_files(MANIFEST, "rust-aarch64-none-verify-bazel-9.3", "0.17.0")
        self.assertIn("dp_kani_test", files["dev_platform/verify.bzl"])
        self.assertNotIn("dev_platform/verify.bzl", bl.policy_files(MANIFEST, PROFILE, "0.17.0"))

    def test_the_verify_profile_ships_every_program_of_the_proof_gate(self):
        files = bl.policy_files(MANIFEST, "rust-aarch64-none-verify-bazel-9.3", "0.17.0")
        gate = {p.removeprefix("dev_platform/lean_gate/") for p in files if "/lean_gate/" in p}
        source = bl.bazelconf.TEMPLATES / "lean_gate"
        lean = {p.relative_to(source).as_posix() for p in source.rglob("*.lean")}
        self.assertEqual(gate, lean | {"BUILD.bazel"})
        build = files["dev_platform/lean_gate/BUILD.bazel"]
        for program in lean:
            self.assertIn(f'"{program}"', build)
        rules = files["dev_platform/verify.bzl"]
        for program in (p for p in lean if "/" not in p):
            self.assertIn(f"//dev_platform/lean_gate:{program}", rules)
        self.assertFalse([p for p in bl.policy_files(MANIFEST, PROFILE, "0.17.0") if "lean_gate" in p])

    def test_missing_anchor_or_changed_patch_fails_closed(self):
        files = dict(PY_FILES, **{"python/private/python.bzl": "def parse_modules():\n    pass\n"})
        src = FakePySources(files)
        with self.assertRaises(ConfigError):
            bl.ensure_overlay(
                src.manifest(), PY_PROFILE, "r", self.cache, fetch=src.fetch, module=bl.RULES_PYTHON
            )
        src = FakePySources(patch=PY_PATCH.replace('"0.0.0"', '"0.0.1"'))
        with self.assertRaises(ConfigError):
            bl.ensure_overlay(
                src.manifest(), PY_PROFILE, "r", self.cache, fetch=src.fetch, module=bl.RULES_PYTHON
            )

    def test_leans_sandbox_is_the_hosts_real_one(self):
        self.assertEqual(bl.lean_sandbox("darwin"), "darwin-sandbox")
        self.assertEqual(bl.lean_sandbox("linux"), "linux-sandbox")

    def test_leans_actions_always_run_sandboxed(self):
        rust = bl.enforced_flags("build", Path("/rr"))
        self.assertIn(f"--strategy=DpLeanCheck={bl.lean_sandbox()}", rust)
        self.assertIn(f"--strategy=DpLeanProofGate={bl.lean_sandbox()}", rust)
        self.assertIn(f"--strategy=DpLeanReport={bl.lean_sandbox()}", rust)
        full = bl.argv("bazel", "build", ["--spawn_strategy=local", "//..."], Path("/rr"), Path("/rc"))
        self.assertGreater(
            full.index(f"--strategy=DpLeanCheck={bl.lean_sandbox()}"), full.index("--spawn_strategy=local")
        )

    def test_flags_for_python_only_and_both(self):
        py = bl.enforced_flags("lint", {bl.RULES_PYTHON: Path("/rp")})
        self.assertIn("--override_module=rules_python=/rp", py)
        self.assertNotIn(f"--extra_toolchains={bl.TOOLCHAINS}", py)
        self.assertIn(f"--extra_toolchains={bl.PY_TOOLCHAINS}", py)
        self.assertIn(f"--aspects={bl.PY_ASPECT}", py)
        self.assertIn("--output_groups=dp_py_checks", py)
        self.assertTrue(any("bootstrap_impl=script" in f for f in py))
        both = bl.enforced_flags("lint", {bl.RULES_RUST: Path("/rr"), bl.RULES_PYTHON: Path("/rp")})
        self.assertLess(
            both.index("--override_module=rules_rust=/rr"), both.index("--override_module=rules_python=/rp")
        )
        self.assertIn(f"--aspects={','.join([*bl.ASPECTS, bl.PY_ASPECT])}", both)
        lock = bl.argv("bazel", "lock", [], {bl.RULES_PYTHON: Path("/rp")}, Path("/rc"))
        self.assertEqual(lock[lock.index("mod") + 1], "deps")
        self.assertIn("--lockfile_mode=update", lock)
        self.assertNotIn("--lockfile_mode=error", lock)


def _bep(*events: dict) -> list[str]:
    return [json.dumps(e) for e in events]


def _conf(label, kind, tags=None):
    return {
        "id": {"targetConfigured": {"label": label}},
        "configured": {"targetKind": f"{kind} rule", "tag": tags or []},
    }


def _aspect(label, aspect, set_id=None, success=True):
    group = "clippy_checks" if "clippy" in aspect else "rustfmt_checks"
    completed = {"success": True} if success else {}
    if set_id is not None:
        completed["outputGroup"] = [{"name": group, "fileSets": [{"id": set_id}]}]
    return {
        "id": {"targetCompleted": {"label": label, "aspect": f"@@rules_rust+//rust/private:{aspect}"}},
        "completed": completed,
    }


def _set(set_id, n=1):
    return {
        "id": {"namedSet": {"id": set_id}},
        "namedSetOfFiles": {"files": [{"name": f"f{i}"} for i in range(n)]},
    }


CLIPPY, FMT = "clippy.bzl%rust_clippy_aspect", "rustfmt.bzl%rustfmt_aspect"


class LintEvidence(unittest.TestCase):
    def test_classification(self):
        lines = _bep(
            _set("1"),
            _set("2"),
            _set("3"),
            _conf("//a:lib", "rust_library"),
            _aspect("//a:lib", CLIPPY, "1"),
            _aspect("//a:lib", FMT, "2"),
            _conf("//a:gen", "rust_library"),
            _aspect("//a:gen", CLIPPY, "3"),
            _aspect("//a:gen", FMT),
            _conf("//k:kernel", "rust_binary"),
            {"id": {"targetCompleted": {"label": "//k:kernel"}}, "aborted": {"reason": "SKIPPED"}},
            _conf("//a:quiet", "rust_test", ["no_clippy", "norustfmt"]),
            _conf("//a:bad", "rust_library"),
            _aspect("//a:bad", CLIPPY, success=False),
            _conf("//a:files", "filegroup"),
            _conf("//a:late", "rust_library"),
        )
        out = bl.lint_outcome(lines)
        t = out["targets"]
        self.assertNotIn("//a:files", t)
        self.assertEqual(
            (t["//a:lib"]["clippy_checks"], t["//a:lib"]["rustfmt_checks"]), ("checked", "checked")
        )
        self.assertEqual(t["//k:kernel"]["clippy_checks"], "skipped")
        self.assertEqual(t["//a:quiet"]["clippy_checks"], "opted-out")
        self.assertEqual(t["//a:bad"]["clippy_checks"], "failed")
        self.assertEqual(t["//a:late"]["clippy_checks"], "not-run")
        self.assertEqual(t["//a:gen"]["rustfmt_checks"], "empty")
        problems = bl.lint_problems(out, has_sources=lambda label: False)
        self.assertEqual(problems, [])
        self.assertEqual(t["//a:gen"]["rustfmt_checks"], "no-source")

    def test_empty_result_with_sources_is_unacceptable(self):
        out = bl.lint_outcome(
            _bep(
                _set("1"),
                _conf("//a:x", "rust_library"),
                _aspect("//a:x", CLIPPY, "1"),
                _aspect("//a:x", FMT),
            )
        )
        problems = bl.lint_problems(out, has_sources=lambda label: True)
        self.assertEqual(len(problems), 2)  # //a:x unchecked; and no rustfmt check anywhere
        self.assertEqual(out["targets"]["//a:x"]["rustfmt_checks"], "unchecked")

    def test_python_targets_are_classified_only_when_python_is_linted(self):
        aspect = {
            "id": {"targetCompleted": {"label": "//p:lib", "aspect": bl.PY_ASPECT}},
            "completed": {
                "success": True,
                "outputGroup": [{"name": bl.PY_GROUP, "fileSets": [{"id": "s1"}]}],
            },
        }
        bep = _bep(_conf("//p:lib", "py_library"), aspect, _set("s1", 2))
        self.assertEqual(bl.lint_outcome(bep)["targets"], {})
        rows = bl.lint_outcome(bep, python=True)["targets"]
        self.assertEqual(rows["//p:lib"][bl.PY_GROUP], "checked")
        self.assertEqual(bl.lint_problems({"targets": rows}, lambda _: True, (bl.PY_GROUP,)), [])
        self.assertTrue(bl.lint_problems({"targets": {}}, lambda _: True, (bl.PY_GROUP,)))

    def test_a_run_that_checked_nothing_fails(self):
        # the false green of #190: the aspects returned nothing for every target (external repository)
        out = bl.lint_outcome(
            _bep(_conf("//a:x", "rust_library"), _aspect("//a:x", CLIPPY), _aspect("//a:x", FMT))
        )
        problems = bl.lint_problems(out, has_sources=lambda label: True)
        self.assertTrue(any("no applicable Rust target was checked" in p for p in problems))
        self.assertTrue(bl.lint_problems(bl.lint_outcome([]), has_sources=lambda label: True))

    def test_a_check_that_failed_did_check_its_target(self):
        """Every target of a group failing is a failed lint run, not "nothing was checked"."""
        out = bl.lint_outcome(
            _bep(
                _conf("//a:x", "rust_library"),
                _aspect("//a:x", CLIPPY, success=False),
                _aspect("//a:x", FMT, success=False),
            )
        )
        self.assertEqual(out["targets"]["//a:x"]["clippy_checks"], "failed")
        problems = bl.lint_problems(out, has_sources=lambda label: True)
        self.assertFalse(any("no applicable" in p for p in problems), problems)


class Audit(unittest.TestCase):
    AQ = json.dumps(
        {
            "actions": [
                {
                    "mnemonic": "Rustc",
                    "arguments": [
                        "pw",
                        "--",
                        "bazel-out/x/bin/external/rules_rust++rust+rust_macos_aarch64__aarch64-apple-darwin__stable_tools/rust_toolchain/bin/rustc",
                    ],
                },
            ]
        }
    )

    def _query(self, sub):
        if sub[0] == "aquery":
            return _cp(0, self.AQ)
        return _cp(0, "/exec/root\n")

    def test_version_is_read_from_the_binary(self):
        ok = bl.audit_rustc(self._query, ["//..."], [], "1.99.1", run_rustc=lambda p: "rustc 1.99.1 (x)")
        self.assertEqual(ok["problems"], [])
        # a replaced repository keeps the platform's name; only the binary tells (#190)
        bad = bl.audit_rustc(self._query, ["//..."], [], "1.99.1", run_rustc=lambda p: "rustc 1.98.0 (x)")
        self.assertEqual(len(bad["problems"]), 1)
        self.assertIn("1.98.0", bad["problems"][0])

    def test_charons_compiler_is_the_pinned_nightly_and_no_other(self):
        """A crate extracted by Charon compiles its dependencies with Charon's nightly: the platform's, when
        it is the nightly the release pins for Charon; a profile without that pin has no such compiler."""
        path = f"bazel-out/x/bin/external/{bl.CHARON_REPO}/nightly_toolchain/bin/rustc"
        aq = json.dumps({"actions": [{"mnemonic": "Rustc", "arguments": ["pw", "--", path]}]})
        seen = []

        def query(sub):
            return _cp(0, aq) if sub[0] == "aquery" else _cp(0, "/out/base/execroot/_main\n")

        def audit(reported, pin="nightly-2026-11-25"):
            def run(p):
                seen.append(str(p))
                return reported

            return bl.audit_rustc(query, ["//..."], [], "1.99.1", run_rustc=run, charon_nightly=pin)

        self.assertEqual(audit("rustc 1.102.0-nightly (739adecd4 2026-11-24)")["problems"], [])
        self.assertTrue(seen[0].endswith(f"/out/base/external/{bl.CHARON_REPO}/toolchain/bin/rustc"), seen[0])
        for other in ("rustc 1.102.0-nightly (739adecd4 2026-11-20)", "rustc 1.99.1 (x 2026-11-24)", ""):
            got = audit(other)["problems"]
            self.assertEqual(len(got), 1, other)
            self.assertIn("the release pins nightly-2026-11-25 for Charon", got[0])
        none = audit("rustc 1.102.0-nightly (739adecd4 2026-11-24)", pin=None)["problems"]
        self.assertTrue(any("not a platform toolchain repository" in p for p in none))

    def test_a_compile_that_was_only_analysed_is_judged_by_its_repository(self):
        rel = json.loads(self.AQ)["actions"][0]["arguments"][2]
        repo = "rules_rust++rust+rust_macos_aarch64__aarch64-apple-darwin__stable_tools"
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            root = base / "execroot" / "_main"
            root.mkdir(parents=True)

            def query(sub):
                return _cp(0, self.AQ if sub[0] == "aquery" else f"{root}\n")

            def audit():
                return bl.audit_rustc(
                    query, ["//..."], [], "1.99.1", run_rustc=lambda p: p.read_text() if p.is_file() else ""
                )

            self.assertIn("rustc reports None", audit()["problems"][0])
            binary = base / "external" / repo / "bin" / "rustc"
            binary.parent.mkdir(parents=True)
            binary.write_text("rustc 1.98.0 (x)")
            self.assertIn("rustc reports 1.98.0", audit()["problems"][0])
            binary.write_text("rustc 1.99.1 (x)")
            got = audit()
            self.assertEqual((got["problems"], got["rustc"][0]["linked"]), ([], False))
            # what a compile did use is judged by itself, whatever the repository holds
            used = root / rel
            used.parent.mkdir(parents=True)
            used.write_text("rustc 1.98.0 (x)")
            self.assertIn("rustc reports 1.98.0", audit()["problems"][0])
            used.unlink()
            used.symlink_to(base / "gone")
            self.assertIn("rustc reports None", audit()["problems"][0])

    def test_rustc_outside_the_platform_repositories(self):
        self.AQ = json.dumps(
            {"actions": [{"mnemonic": "Rustc", "arguments": ["external/evil_rust/bin/rustc"]}]}
        )
        rec = bl.audit_rustc(self._query, ["//..."], [], "1.99.1", run_rustc=lambda p: "rustc 1.99.1")
        self.assertTrue(any("not a platform toolchain repository" in p for p in rec["problems"]))


class Execute(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        base = Path(self.td.name)
        self.project, self.cache = base / "proj", base / "cache"
        self.project.mkdir()
        (self.project / "MODULE.bazel").write_text('module(name = "p")\n')
        (self.project / "MODULE.bazel.lock").write_text("{}\n")
        self.src = FakeSources()
        self.calls: list[list[str]] = []

    def tearDown(self):
        self.td.cleanup()

    def _run(self, argv, *, cwd, env, capture=True):
        self.calls.append(argv)
        if argv[-1] == "--version":
            return _cp(0, f"bazel {env['USE_BAZEL_VERSION']}\n")
        return _cp(0, "")

    def _execute(self, args=("//...",), **kw):
        return bl.execute(
            project=self.project,
            command=kw.pop("command", "build"),
            args=list(args),
            manifest=self.src.manifest(),
            profile=PROFILE,
            release="0.17.0",
            cache=self.cache,
            run=kw.pop("run", self._run),
            fetch=self.src.fetch,
            base_env={"PATH": "/bin"},
            **kw,
        )

    def test_verified_run(self):
        code, rec = self._execute()
        self.assertEqual(code, 0)
        self.assertTrue(rec["verified"])
        self.assertEqual(rec["lockfile"]["sha256_before"], rec["lockfile"]["sha256_after"])
        self.assertIn(f"--extra_toolchains={bl.TOOLCHAINS}", rec["argv"])

    def test_tripwire_environment_and_flags(self):
        seen = {}

        def run(argv, *, cwd, env, capture=True):
            seen.setdefault("env", env)
            return self._run(argv, cwd=cwd, env=env, capture=capture)

        bl_env = {"PATH": "/opt/homebrew/bin:/bin", "CARGO_HOME": "/c", "RUSTUP_HOME": "/r", "HOME": "/h"}
        _, rec = bl.execute(
            project=self.project,
            command="build",
            args=["//..."],
            manifest=self.src.manifest(),
            profile=PROFILE,
            release="0.17.0",
            cache=self.cache,
            run=run,
            fetch=self.src.fetch,
            base_env=bl_env,
        )
        self.assertTrue(rec["verified"])
        self.assertEqual(rec["cargo_invocations"], [])
        env = seen["env"]
        stubs = Path(rec["cargo_tripwire"]["path_stubs"])
        log = Path(rec["cargo_tripwire"]["log"])
        self.assertNotIn("CARGO_HOME", env)
        self.assertNotIn("RUSTUP_HOME", env)
        self.assertEqual(env["PATH"].split(":")[0], str(stubs))
        self.assertEqual(env[bl.TRIPWIRE_ENV], str(log))
        self.assertIn(f"--action_env=PATH={stubs}:{bl.STRICT_PATH}", rec["argv"])
        self.assertIn(f"--host_action_env=PATH={stubs}:{bl.STRICT_PATH}", rec["argv"])
        self.assertIn(f"--repo_env={bl.TRIPWIRE_ENV}={log}", rec["argv"])
        self.assertIn(f"--sandbox_writable_path={log}", rec["argv"])
        for tool in bl.SHIM_TOOLS:
            self.assertTrue(((stubs / tool).stat().st_mode & 0o111) != 0, tool)
        self.assertFalse(str(log).startswith(str(self.project)))

    def test_cargo_called_through_the_stub_is_recorded_and_not_verified(self):
        def run(argv, *, cwd, env, capture=True):
            if argv[-1] == "--version":
                return _cp(0, f"bazel {env['USE_BAZEL_VERSION']}\n")
            # a build script or repository rule that finds `cargo` on PATH and ignores its failure
            r = subprocess.run(
                ["cargo", "metadata", "--format-version", "1"], env=env, capture_output=True, text=True
            )
            self.assertEqual(r.returncode, 97)
            self.assertIn("cargo execution refused", r.stderr)
            return _cp(0, "")

        code, rec = self._execute(run=run)
        self.assertEqual(code, 1)
        self.assertFalse(rec["verified"])
        [inv] = rec["cargo_invocations"]
        self.assertEqual(inv["args"], ["metadata", "--format-version", "1"])
        self.assertTrue(inv["tool"].endswith("/cargo"))
        self.assertTrue(any("Cargo was invoked" in p for p in rec["problems"]))
        self.assertTrue(inv["this_run"])
        # the action that ran Cargo is cached and not executed again: the ledger keeps the next run unverified
        code, rec = self._execute()
        self.assertEqual((code, rec["verified"]), (1, False))
        self.assertFalse(rec["cargo_invocations"][0]["this_run"])
        self.assertTrue(any("bazel clean --expunge" in p for p in rec["problems"]))
        # another output root has its own ledger
        code, rec = self._execute(places=bl.Places(output_user_root=self.cache / "other-root"))
        self.assertEqual((code, rec["verified"], rec["cargo_invocations"]), (0, True, []))

    def test_refusals_happen_before_bazel_runs(self):
        (self.project / ".bazelrc").write_text(
            "common --override_repository=rules_rust++rust+rust_macos_aarch64__aarch64-apple-darwin__stable_tools=/fake\n"
        )
        with self.assertRaises(ConfigError) as e:
            self._execute()
        self.assertIn("override_repository", "\n".join(e.exception.problems))
        self.assertEqual(self.calls, [])
        (self.project / ".bazelrc").unlink()
        with self.assertRaises(ConfigError):
            self._execute(["--extra_toolchains=//evil:all", "//..."])
        self.assertEqual(self.calls, [])

    def test_missing_lockfile_is_refused(self):
        (self.project / "MODULE.bazel.lock").unlink()
        with self.assertRaises(ConfigError) as e:
            self._execute()
        self.assertIn("dev-platform bazel lock", "\n".join(e.exception.problems))

    def test_lock_writes_the_lockfile_through_the_overlays(self):
        (self.project / "MODULE.bazel.lock").unlink()

        def run(argv, *, cwd, env, capture=True):
            if "mod" in argv:
                (self.project / "MODULE.bazel.lock").write_text("{}\n")
            return self._run(argv, cwd=cwd, env=env, capture=capture)

        _, rec = self._execute(args=(), command="lock", run=run)
        self.assertTrue(rec["verified"], rec["problems"])
        self.assertIn("--lockfile_mode=update", rec["argv"])
        self.assertIsNone(rec["lockfile"]["sha256_before"])
        self.assertEqual(rec["lockfile"]["mode"], "update")
        with self.assertRaises(ConfigError):
            self._execute(args=("//...",), command="lock")

    def test_other_bazel_version_is_refused(self):
        def run(argv, *, cwd, env, capture=True):
            return _cp(0, "bazel 8.0.0\n")

        with self.assertRaises(ConfigError):
            self._execute(run=run)

    def test_changed_lockfile_or_failed_bazel_is_not_verified(self):
        lock = self.project / "MODULE.bazel.lock"

        def run(argv, *, cwd, env, capture=True):
            if argv[-1] == "--version":
                return _cp(0, f"bazel {env['USE_BAZEL_VERSION']}\n")
            lock.write_text('{"changed": true}\n')
            return _cp(0, "")

        code, rec = self._execute(run=run)
        self.assertEqual(code, 1)
        self.assertFalse(rec["verified"])

        def failing(argv, *, cwd, env, capture=True):
            return _cp(0, f"bazel {env['USE_BAZEL_VERSION']}\n") if argv[-1] == "--version" else _cp(3)

        lock.write_text("{}\n")
        code, rec = self._execute(run=failing)
        self.assertEqual((code, rec["verified"]), (3, False))

    def test_lint_without_any_result_is_not_verified(self):
        code, rec = self._execute(command="lint")  # the fake Bazel writes no BEP: nothing was checked
        self.assertEqual(code, 1)
        self.assertFalse(rec["verified"])
        self.assertTrue(any("no applicable Rust target was checked" in p for p in rec["problems"]))

    def test_project_defined_build_extensions_make_a_run_unverified(self):
        (self.project / "defs.bzl").write_text("r = rule(implementation = None)\n")
        code, rec = self._execute()
        self.assertEqual((code, rec["verified"]), (1, False))
        self.assertEqual([f["kind"] for f in rec["authority"]["findings"]], ["rule"])
        self.assertTrue(any("one authority" in p for p in rec["problems"]))

    def test_crate_lock_is_verified_before_bazel_runs(self):
        from dev_platform import deps

        (self.project / "dependencies.toml").write_text("[crates]\n")
        with self.assertRaises(ConfigError) as e:
            self._execute()
        self.assertIn("no dependencies.lock", "\n".join(e.exception.problems))
        rust = MANIFEST["profiles"][PROFILE]["tools"]["rust-toolchain"]["version"]
        decl = deps.read_declarations(self.project)
        lock = deps.lock(
            decl,
            rust_version=rust,
            targets=["aarch64-apple-darwin"],
            hosts=["aarch64-apple-darwin"],
            cache=Path(self.td.name) / "c",
            get=None,
        )
        (self.project / "dependencies.lock").write_text(deps.render(lock))
        _, rec = self._execute()
        self.assertTrue(rec["verified"], rec["problems"])
        (self.project / "dependencies.toml").write_text('[crates]\nlibc = "0.2"\n')
        self.calls.clear()
        with self.assertRaises(ConfigError) as e:
            self._execute()
        self.assertIn("Bazel never resolves", "\n".join(e.exception.problems))
        self.assertEqual(self.calls, [])

    def test_project_must_be_its_own_root_module(self):
        (self.project / "MODULE.bazel").unlink()
        with self.assertRaises(ConfigError):
            self._execute()


# words, not an argv-shaped literal: the repository's own no-package-manager scan reads this file
ARGS = "pip install x".split()  # noqa: SIM905


class PackageManagers(unittest.TestCase):
    """ADR 0029: pip, pipx, uv and uvx never execute, however upstream tooling reaches them."""

    def test_stubs_stand_for_every_package_manager(self):
        tw = bl.ensure_tripwire(Path(tempfile.mkdtemp()))
        for tool in "cargo rustup pip pip3 pipx uv uvx".split():  # noqa: SIM905
            self.assertTrue((tw.bin / tool).is_file(), tool)
        self.assertEqual(tw.record()["tools"], list(bl.SHIM_TOOLS))

    def test_a_stub_run_is_recorded_under_its_tool_and_sorted_into_package_managers(self):
        tw = bl.ensure_tripwire(Path(tempfile.mkdtemp()))
        before = bl.tripwire_entries(tw)
        for tool in "uv cargo".split():  # noqa: SIM905
            argv = [str(tw.bin / tool), *ARGS]
            r = subprocess.run(argv, capture_output=True, text=True)
            self.assertEqual(r.returncode, 97)
            self.assertIn(f"{tool} execution refused", r.stderr)
        pm = bl.package_manager_invocations(tw, before)
        self.assertEqual([i["args"] for i in pm], [ARGS])
        self.assertTrue(pm[0]["entry"].startswith("uv-"))
        self.assertEqual([i["tool"].rsplit("/", 1)[-1] for i in bl.cargo_invocations(tw, before)], ["cargo"])

    def test_environment_configuration_is_removed_from_the_inherited_environment(self):
        tw = bl.ensure_tripwire(Path(tempfile.mkdtemp()))
        base = {"PATH": "/usr/bin", "PIP_INDEX_URL": "x", "UV_PYTHON": "y", "PIPX_HOME": "z"}
        env = bl.bazel_env(MANIFEST, PY_PROFILE, base, tw)
        self.assertFalse({k for k in env if k.startswith(("PIP_", "UV_", "PIPX_"))})

    def test_actions_that_run_a_package_manager_are_found(self):
        yes = (
            "/usr/bin/pip install x",
            "external/python/bin/python3 -m pip install x",
            "python3 -m ensurepip",
            "/x/bin/uv pip compile",
            "bin/uvx ruff",
        )
        shell = ("cd out && python3 -m pip install -r r.txt", "uv pip install x")
        no = ("external/rust/bin/rustc --edition=2021", "python3 -m pytest t.py", "ruff check x.py")
        for line in yes:
            self.assertTrue(bl.package_manager_words(line.split()), line)
        for cmd in shell:
            self.assertTrue(bl.package_manager_words(["/bin/sh", "-c", cmd]), cmd)
        self.assertFalse(bl.package_manager_words(["/bin/sh", "-c", "echo pipeline && touch out"]))
        # a file packed into an archive is not a run: the Python zipper names the runtime's own `bin/pip`
        packed = "runfiles/py/bin/" + "pip=external/py/bin/" + "pip"
        self.assertFalse(bl.package_manager_words(["zipper", "cC", "out.zip", packed]))
        self.assertTrue(bl.package_manager_words(["/usr/bin/env", "X=1", "/usr/bin/" + "uv", "sync"]))
        for line in no:
            self.assertFalse(bl.package_manager_words(line.split()), line)

    def test_the_audit_fails_a_run_with_such_an_action(self):
        def query(argv):
            acts = [{"mnemonic": "Genrule", "arguments": ["/bin/sh", "-c", "python3 -m " + "pip install x"]}]
            return _cp(0, json.dumps({"actions": acts}))

        rec = bl.audit_package_managers(query, ["//..."], [])
        self.assertEqual(rec["actions"], 1)
        self.assertIn("never execute", rec["problems"][0])
        ok = _cp(0, json.dumps({"actions": [{"arguments": ["rustc"]}]}))
        self.assertEqual(bl.audit_package_managers(lambda a: ok, ["//..."], [])["problems"], [])
        self.assertTrue(bl.audit_package_managers(lambda a: _cp(1, ""), ["//..."], [])["problems"])


if __name__ == "__main__":
    unittest.main()
