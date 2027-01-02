"""Verified Bazel execution for a project that stays its own root module (ADR 0028, Design C; experimental).

The project keeps its `MODULE.bazel`, `.bazelrc` and committed `MODULE.bazel.lock`; nothing is written into
it. The platform supplies, from outside the repository:

1. **its verified rules_rust and rules_python** (`--override_module=<module>=<overlay>`, ADR 0028 and, for
   Python, ADR 0029); for rules_rust: the release's pinned rules_rust
   source (BCR `source.json` by the manifest's hash, the archive by the integrity that file names),
   re-derived on every run into the cache with the platform's changes: the Rust toolchain declared in
   rules_rust's own `MODULE.bazel` (the release's version, sha256s and extra targets), a root
   `rust.toolchain` that differs from it fails closed, and the policy package `@@rules_rust+//dev_platform`
   (rustfmt.toml, clippy.toml, the cross-compilation platforms);
2. **the effective arguments**: project `.bazelrc` files (with their imports) and the command line are
   scanned and refused when they name an option that could replace a platform-owned module, repository or
   toolchain; the launcher's own options come last (`--extra_toolchains` puts the platform's toolchains
   first, the lint policy settings win over any earlier value), `--lockfile_mode=error` verifies the
   committed lock without writing it, user and system rc files are not read, and Bazelisk is held to the
   release's Bazel version and binary digest with the project's `tools/bazel` wrapper skipped;
3. **no Cargo** (ADR 0029): the overlay's toolchain has no cargo component but a stub that records the attempt
   and fails (rules_rust hands it to build scripts as CARGO and to rules as $(CARGO)), crate_universe fails
   closed, the same stub comes first on PATH for Bazel, its repository rules and every action, Cargo and
   rustup environment variables are removed, and options that set them are refused; the run record lists
   every recorded attempt (`cargo_invocations`), and a run with any is not verified;
4. **evidence**: `lint` proves from the Build Event Protocol that clippy and rustfmt produced a result for
   every applicable Rust target (or names why not), `--audit` checks the version of every rustc the actions
   name, and `--record` writes the run record. Only a run whose record says `verified: true` is verified Dev
   Platform execution; plain `bazel` in the same repository is the project's own and never is.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from dev_platform import bazelconf, closure, provision
from dev_platform import digest as _digest
from dev_platform.errors import EXIT_OK, EXIT_UNSATISFIED, ConfigError

SCHEMA = "dev-platform.bazel-run/v1"
BCR = "https://bcr.bazel.build"
RULES_RUST = "rules_rust"
RULES_RUST_REPO = "@@rules_rust+"
TOOLCHAINS = "@@rules_rust++rust+rust_toolchains//:all"
RULES_PYTHON = "rules_python"
RULES_PYTHON_REPO = "@@rules_python+"
PY_TOOLCHAINS = "@@rules_python++python+pythons_hub//:all"
# rules_python compiles every py_library source to bytecode with the target's runtime; a target without one
# (Linux aarch64) has this off, in its configuration and in dp_for_target
PY_PRECOMPILE = f"{RULES_PYTHON_REPO}//python/config_settings:precompile"
ZIG_MODULE = bazelconf.ZIG_MODULE
ZIG_REPO = "@@rules_rust++zig+zig_sdk"
RULES_JS = "aspect_rules_js"
RULES_NODEJS = "rules_nodejs"
# the Node.js line the project selected, registered by the overlay's own `node` extension (ADR 0035)
NODE_TOOLCHAINS = "@@aspect_rules_js++node+dp_node_toolchains//:all"
NODE_OS = {"darwin-arm64": "darwin_arm64", "linux-x86_64": "linux_amd64"}
RULES_OCI = bazelconf.OCI_MODULE
# Every module the platform supplies as a verified tree (ADR 0028, 0029, 0035), in the order they are passed.
# rules_rust and rules_python carry the platform's changes; the others are the pinned source as published,
# except where a derivation below says otherwise.
PLATFORM_MODULES = (RULES_RUST, RULES_PYTHON, ZIG_MODULE, RULES_JS, RULES_NODEJS, RULES_OCI)
TOOLCHAIN_REPO_PREFIX = "rules_rust++rust+"
# Charon's driver is compiled against one Rust nightly, which the release pins (`rust-nightly-charon`) and the
# verification extension fetches by hash: dp_charon_llbc compiles a crate's dependencies with it
CHARON_REPO = "rules_rust++verify+dp_charon"
CHARON_NIGHTLY_TOOL = "rust-nightly-charon"
POLICY_PKG = "dev_platform"
LOCKFILE = "MODULE.bazel.lock"
ASPECTS = (
    f"{RULES_RUST_REPO}//rust:defs.bzl%rustfmt_aspect",
    f"{RULES_RUST_REPO}//rust:defs.bzl%rust_clippy_aspect",
)
LINT_GROUPS = ("clippy_checks", "rustfmt_checks")
PY_GROUP = "dp_py_checks"
PY_ASPECT = f"{RULES_PYTHON_REPO}//dev_platform:lint.bzl%dp_py_lint_aspect"
PY_KINDS = {"py_binary", "py_library", "py_test"}
LINTED_KINDS = {
    "rust_binary",
    "rust_library",
    "rust_proc_macro",
    "rust_shared_library",
    "rust_static_library",
    "rust_test",
}
# rules_rust 0.74.0 rust/private/clippy.bzl and rustfmt.bzl: targets with these tags are skipped by design
OPT_OUT = {
    "clippy_checks": {"no_clippy", "no_lint", "nolint", "noclippy"},
    "rustfmt_checks": {"no_format", "no_rustfmt", "norustfmt"},
    PY_GROUP: set(),
}
BUILD_COMMANDS = ("build", "test", "coverage", "run", "cquery", "aquery", "info")
LOADING_COMMANDS = ("query",)
# `lock` writes MODULE.bazel.lock as the platform's modules resolve it (`bazel mod deps`, update mode): an
# overridden module's extension usages differ from the registry module's, so a lock Bazel writes without the
# platform's overlays does not verify under them (ADR 0029: the platform owns lock generation).
LOCK_COMMAND = "lock"
COMMANDS = (*BUILD_COMMANDS, *LOADING_COMMANDS, "lint", LOCK_COMMAND)

DENIED = {
    "override_repository": "replaces an external repository, including the platform's toolchain repositories",
    "override_module": "replaces a Bazel module, including the platform's rules_rust",
    "inject_repository": "adds repositories to a module extension's scope",
    "extra_toolchains": "registers toolchains ahead of the platform's",
    "registry": "changes where Bazel modules are resolved from",
    "lockfile_mode": "the launcher verifies the committed MODULE.bazel.lock (error mode), never updates it",
    "vendor_dir": "vendored repositories replace the fetched, verified ones",
    "repository_cache": "the repository cache is chosen by the launcher's environment, not the project",
    "distdir": "distdir archives replace downloads",
    "strategy_regexp": "selects execution strategies over the platform's (Lean's checks run sandboxed)",
}
# Lean finds imports through LEAN_PATH (whole output directories): only the sandbox limits a module to its
# declared imports, so the platform's Lean actions always run sandboxed (verify.bzl)
SANDBOXED_MNEMONICS = ("DpLeanCheck", "DpLeanProofGate", "DpLeanReport")
# The host's real sandbox, never the `sandboxed` fallback: processwrapper-sandbox (taken when Linux has no
# unprivileged user namespaces) lays out declared inputs but leaves the network open. Where it is unavailable,
# Bazel refuses the action instead of running it with less isolation.
HOST_SANDBOX = {"darwin": "darwin-sandbox", "linux": "linux-sandbox"}


def lean_sandbox(system: str | None = None) -> str:
    system = system or sys.platform
    return HOST_SANDBOX["darwin" if system == "darwin" else "linux"]


# boolean options refused only with one value: name -> (refused value, reason)
DENIED_VALUE = {
    "enable_bzlmod": (False, "the platform's toolchains are delivered through Bzlmod"),
    "enable_workspace": (True, "WORKSPACE repositories bypass the module graph the lockfile verifies"),
}
# options that set an environment variable for repository rules, actions, tests or make variables
ENV_OPTIONS = ("repo_env", "action_env", "host_action_env", "test_env", "define")
_CARGO_ENV_PREFIXES = ("CARGO", "RUSTUP")
_PM_ENV_PREFIXES = ("PIP_", "PIPX_", "UV_")
_ENV_DENIED_PREFIXES = (*_CARGO_ENV_PREFIXES, *_PM_ENV_PREFIXES)  # ADR 0029: no Cargo, pip or uv
_TRUE, _FALSE = {"", "1", "true", "yes"}, {"0", "false", "no"}
_TOOLCHAIN_SETTING = re.compile(r"^@@?rules_rust\+?//rust/toolchain")
_SRI = re.compile(r"^sha256-([A-Za-z0-9+/=]+)$")

_ANCHOR_TAG = 'rust.toolchain(edition = "2021")\n'
# rules_rust 0.74.0 rust/private/repository_utils.bzl: the one place the cargo component is fetched (the
# toolchain's `cargo`, hence CARGO for build scripts and $(CARGO), and crate_universe's host cargo)
_ANCHOR_LOAD_CARGO = """    sha256 = load_arbitrary_tool(
        ctx,
        iso_date = iso_date,
        target_triple = target_triple,
        tool_name = "cargo",
        tool_subdirectories = ["cargo"],
        version = version,
    )

    return BUILD_for_cargo(target_triple), sha256
"""
# rules_rust 0.74.0 crate_universe/extensions.bzl: crate_universe resolves and renders with Cargo
_ANCHOR_CRATE_IMPL = "def _crate_impl(module_ctx):\n"
# rules_python 2.4.5 (after its registry patch): its own default runtime, which the overlay replaces
_ANCHOR_PY_MODULE = """python.defaults(
    python_version = "3.14",
)
python.toolchain(
    python_version = "3.14",
)
use_repo(
    python,
    "python_3_14",
    "pythons_hub",
    python = "python_versions",
)
"""
_ANCHOR_PY_PUBLISH = '    hub_name = "rules_python_publish_deps",\n    python_version = "3.14",\n'
# python/private/python.bzl: toolchain configuration and overrides are read from the root module only
_ANCHOR_PY_CONFIG = (
    "    config = _get_toolchain_config(mctx = module_ctx, modules = module_ctx.modules, _fail = _fail)\n"
)
_ANCHOR_PY_OVERRIDE = "    if not mod or not mod.is_root:\n        return\n"
# python/private/pypi/extension.bzl: the start of `pip` (the extension that runs pip to install wheels)
_ANCHOR_PIP_IMPL = '        module_ctx: module contents\n    """\n\n    mods = parse_modules(\n'
# python/uv/private/uv.bzl: the `uv` extension (uv binaries for `lock`) reads two loops of module tags
_ANCHOR_UV_DEFAULTS = (
    '    for mod in module_ctx.modules:\n        if not (mod.is_root or mod.name == "rules_python"):\n'
    "            continue\n\n        for tag in mod.tags.default:\n"
)
_ANCHOR_UV_CONFIGURE = (
    '    for mod in module_ctx.modules:\n        if not (mod.is_root or mod.name == "rules_python"):\n'
    "            continue\n\n"
    "        # last_version is the last version used in the MODULE.bazel or the default\n"
)
TRIPWIRE_ENV = "DEV_PLATFORM_CARGO_TRIPWIRE"
STUB_LOG = "__DP_TRIPWIRE_LOG__"
CARGO_TOOLS = ("cargo", "cargo-clippy", "cargo-fmt", "rustup")
# ADR 0029: pip, uv and uvx never execute either; they are stubbed the same way and recorded separately
# written as words, not an argv-shaped literal: the repository's own no-package-manager scan reads source
# ADR 0035: nor do npm, npx, pnpm, pnpx, yarn and corepack
PM_TOOLS = tuple("pip pip3 pipx uv uvx npm npx pnpm pnpx yarn corepack".split())  # noqa: SIM905
SHIM_TOOLS = (*CARGO_TOOLS, *PM_TOOLS)
# the action PATH: the stub directory, then Bazel's own --incompatible_strict_action_env default
STRICT_PATH = "/bin:/usr/bin:/usr/local/bin"
_ANCHOR_TOOLCHAINS = "    toolchains = root.tags.toolchain or rules_rust.tags.toolchain\n"
_ANCHOR_EDITION = "                edition = toolchain.edition,\n"

Run = Callable[..., subprocess.CompletedProcess]


def _run(argv: list[str], *, cwd: Path, env: dict, capture: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=cwd, env=env, capture_output=capture, text=True, check=False)


# ------------------------------------------------------------------------------------------- argument policy


def option_name(arg: str) -> str | None:
    """`--name=value`, `--name` or `--noname` -> `name` / `noname`; label flags keep their label."""
    if not arg.startswith("--") or len(arg) == 2:
        return None
    return arg[2:].split("=", 1)[0]


def env_refusal(option: str, value: str) -> str | None:
    """Why an environment-setting option's value is not allowed: Cargo or rustup configuration (ADR 0029:
    Cargo never executes, and CARGO_BAZEL_* drives crate_universe), or an explicit PATH, which the launcher
    sets so that its Cargo stub comes first."""
    var = value.split("=", 1)[0]
    if var.startswith(_CARGO_ENV_PREFIXES):
        return (
            f"--{option}={var}: Cargo and rustup configuration is not permitted "
            "(ADR 0029: Cargo never executes)"
        )
    if var.startswith(_PM_ENV_PREFIXES):
        return (
            f"--{option}={var}: pip, pipx and uv configuration is not permitted "
            "(ADR 0029: they never execute)"
        )
    if var == "PATH" and "=" in value and option != "define":
        return f"--{option}=PATH=...: the launcher sets PATH so that the Cargo stub comes first (ADR 0029)"
    return None


def refusals(tokens: list[str]) -> list[tuple[str, str]]:
    """(argument, reason) for every refused option among `tokens`, reading the separate-value form
    (`--action_env CARGO=x`) of the environment-setting options as well."""
    out = []
    for i, tok in enumerate(tokens):
        name = option_name(tok)
        if name in ENV_OPTIONS and "=" not in tok:
            value = tokens[i + 1] if i + 1 < len(tokens) else ""
            if why := env_refusal(name, value):
                out.append((f"{tok} {value}", why))
            continue
        if why := refusal(tok):
            out.append((tok, why))
    return out


def refusal(arg: str) -> str | None:
    """Why an option is not allowed in a verified run (None: allowed)."""
    name = option_name(arg)
    if name is None:
        return None
    if name in ENV_OPTIONS and "=" in arg:
        return env_refusal(name, arg.split("=", 1)[1])
    negated = name.startswith("no") and (name[2:] in DENIED or name[2:] in DENIED_VALUE)
    base = name[2:] if negated else name
    if base in DENIED:
        return DENIED[base]
    if base in DENIED_VALUE:
        value = arg.split("=", 1)[1].lower() if "=" in arg else ""
        on = False if negated else (True if value in _TRUE else (False if value in _FALSE else None))
        refused, why = DENIED_VALUE[base]
        return why if on is None or on == refused else None
    if base == "strategy" and "=" in arg and arg.split("=", 1)[1].startswith(SANDBOXED_MNEMONICS):
        return "the platform's Lean actions run sandboxed; their strategy is not a project's choice"
    if _TOOLCHAIN_SETTING.match(name):
        return "a rules_rust toolchain setting changes which toolchain matches"
    return None


def _logical_lines(text: str) -> Iterable[tuple[int, str]]:
    """Lines of an rc file with backslash continuations joined, numbered by their first physical line."""
    buf, start = "", 0
    for n, line in enumerate(text.splitlines(), 1):
        if not buf:
            start = n
        if line.endswith("\\"):
            buf += line[:-1] + " "
            continue
        yield start, buf + line
        buf = ""
    if buf:
        yield start, buf


def scan_rc(project: Path) -> tuple[list[str], list[dict]]:
    """(rc files read, findings) for the project's `.bazelrc` and every file it imports. Every section and
    config counts: a denied option under `build:anything` is refused like one under `common`."""
    project = Path(project)
    files: list[str] = []
    findings: list[dict] = []
    seen: set[Path] = set()

    def visit(path: Path) -> None:
        real = path.resolve()
        if real in seen or not real.is_file():
            return
        seen.add(real)
        files.append(str(real))
        for n, line in _logical_lines(real.read_text(errors="replace")):
            try:
                toks = shlex.split(line, comments=True)
            except ValueError:
                findings.append(
                    {"file": str(real), "line": n, "option": line.strip(), "reason": "unparseable"}
                )
                continue
            if not toks:
                continue
            if toks[0] in ("import", "try-import"):
                if len(toks) > 1:
                    target = Path(toks[1].replace("%workspace%", str(project)))
                    visit(target if target.is_absolute() else project / target)
                continue
            for tok, why in refusals(toks[1:]):
                findings.append({"file": str(real), "line": n, "option": tok, "reason": why})

    visit(project / ".bazelrc")
    return files, findings


def scan_args(args: list[str]) -> list[dict]:
    """Refusals among the user's options (before `--`; after it come target patterns, or for `run` the
    program's own arguments)."""
    pre, _ = split_args(args)
    return [{"argument": a, "reason": why} for a, why in refusals(pre)]


def split_args(args: list[str]) -> tuple[list[str], list[str] | None]:
    if "--" in args:
        i = args.index("--")
        return args[:i], args[i + 1 :]
    return list(args), None


def patterns(args: list[str]) -> list[str]:
    """Positive target patterns among the arguments (negative `-//x` patterns are left out: a superset)."""
    pre, post = split_args(args)
    return [a for a in [*pre, *(post or [])] if not a.startswith("-")]


# ---------------------------------------------------------------------------------------- rules_rust overlay


def module_pin(manifest: dict, profile: str, module: str) -> dict | None:
    """The release's pin of a platform module (`bazel_module` integrity entry of any tool), or None."""
    for tool in manifest["profiles"][profile]["tools"].values():
        for ent in tool.get("integrity", []) if isinstance(tool, dict) else []:
            if ent.get("kind") == "bazel_module" and ent.get("name") == module:
                return ent
    return None


def profile_modules(manifest: dict, profile: str) -> list[str]:
    """The platform modules the profile supplies, in a fixed order."""
    return [m for m in PLATFORM_MODULES if module_pin(manifest, profile, m)]


def toolchain_tag(manifest: dict, profile: str) -> str:
    """The Rust toolchain declaration in the overlay's MODULE.bazel (the values of ADR 0025's rendering)."""
    prof = manifest["profiles"][profile]
    tools = prof["tools"]
    version = tools["rust-toolchain"]["version"]
    targets = bazelconf.extra_targets(prof)
    sha = bazelconf.rust_sha256s(tools["rust-dev"], *(tools[f"rust-std-{t}"] for t in targets))
    return (
        "rust.toolchain(\n"
        f'    edition = "{prof["bazel"].get("edition", "2021")}",\n'
        f"    extra_target_triples = {json.dumps(targets)},\n"
        f'    rustfmt_version = "{version}",\n'
        "    sha256s = {\n"
        f"{bazelconf._starlark_dict(sha)}\n"
        "    },\n"
        f'    versions = ["{version}"],\n'
        ")\n"
    )


def policy_files(manifest: dict, profile: str, release: str, selection: dict | None = None) -> dict[str, str]:
    """`dev_platform/` inside the overlay: formatter and lint policy and the cross-compilation platforms."""
    prof = manifest["profiles"][profile]
    version = prof["tools"]["rust-toolchain"]["version"]
    edition = prof["bazel"].get("edition", "")
    head = f"# dev-platform {release} for profile {profile} (ADR 0028): the verified rules_rust overlay\n"
    out = {
        f"{POLICY_PKG}/{name}": bazelconf._sub(
            bazelconf._template(name), RUST_VERSION=version, EDITION=edition
        )
        for name in bazelconf.RUST_POLICY
    }
    build = head + 'package(default_visibility = ["//visibility:public"])\n\n'
    exported = sorted([*bazelconf.RUST_POLICY, "pyo3-config.txt", "uniffi_bindgen.rs"])
    build += f"exports_files({json.dumps(exported)})\n"
    for triple in bazelconf.extra_targets(prof):
        build += bazelconf.platform_decl(triple, canonical=False)
    if bazelconf.zig_targets(prof):
        # a host that cannot run a Linux test can still build it (for an image, a release archive): Bazel
        # otherwise requires an execution platform that matches the test's target platform
        build += (
            "\ntoolchain(\n"
            '    name = "linux_test_on_any_exec",\n'
            '    target_compatible_with = ["@platforms//os:linux"],\n'
            '    toolchain = "@bazel_tools//tools/test:empty_toolchain",\n'
            '    toolchain_type = "@bazel_tools//tools/test:default_test_toolchain_type",\n'
            ")\n"
        )
        out[f"{POLICY_PKG}/zig.bzl"] = bazelconf._template("zig.bzl")
    crossable = {t: bazelconf.TARGETS[t]["platform"] for t in bazelconf.zig_targets(prof)}
    if crossable:
        out[f"{POLICY_PKG}/cross.bzl"] = bazelconf._sub(
            bazelconf._template("cross.bzl.tmpl"),
            PLATFORMS=json.dumps(crossable, indent=4, sort_keys=True),
            NO_PYTHON=json.dumps(
                sorted(
                    t
                    for t in crossable
                    if bazelconf.TARGETS[t].get("no_python") and "python" in prof["tools"]
                )
            ),
            PY_PRECOMPILE=PY_PRECOMPILE,
        )
    if bazelconf.node_runtimes(prof):
        # Node.js addons in Rust: the platforms a napi-rs loader names
        for name, os_, cpu in (
            ("darwin_arm64", "macos", "aarch64"),
            ("linux_x86_64", "linux", "x86_64"),
            ("linux_aarch64", "linux", "aarch64"),
        ):
            build += (
                f'\nconfig_setting(\n    name = "napi_{name}",\n'
                f'    constraint_values = ["@platforms//os:{os_}", "@platforms//cpu:{cpu}"],\n)\n'
            )
        out[f"{POLICY_PKG}/napi.bzl"] = bazelconf._template("napi.bzl")
    out[f"{POLICY_PKG}/BUILD.bazel"] = build
    out[f"{POLICY_PKG}/crates.bzl"] = bazelconf._template("crates.bzl")
    out[f"{POLICY_PKG}/pyo3.bzl"] = bazelconf._template("pyo3.bzl")
    out[f"{POLICY_PKG}/coverage.bzl"] = bazelconf._template("coverage.bzl")
    out[f"{POLICY_PKG}/uniffi.bzl"] = bazelconf._template("uniffi.bzl")
    out[f"{POLICY_PKG}/compile_facts.bzl"] = bazelconf._template("compile_facts.bzl")
    out[f"{POLICY_PKG}/source_overlay.bzl"] = bazelconf._template("source_overlay.bzl")
    out[f"{POLICY_PKG}/uniffi_bindgen.rs"] = bazelconf._template("uniffi_bindgen.rs")
    out[f"{POLICY_PKG}/pyo3-config.txt"] = pyo3_config(prof, (selection or {}).get("python"))
    if bazelconf.android_targets(prof):
        out[f"{POLICY_PKG}/android.bzl"] = bazelconf._template("android.bzl")
    if bazelconf.verify_tools(prof):
        out[f"{POLICY_PKG}/verify.bzl"] = bazelconf._template("verify.bzl")
        gate = bazelconf.TEMPLATES / "lean_gate"
        for f in sorted(gate.rglob("*.lean")):
            out[f"{POLICY_PKG}/lean_gate/{f.relative_to(gate).as_posix()}"] = f.read_text(encoding="utf-8")
        out[f"{POLICY_PKG}/lean_gate/BUILD.bazel"] = head + (gate / "BUILD.bazel.tmpl").read_text()
    if bazelconf.apple_targets(prof):
        out[f"{POLICY_PKG}/apple.bzl"] = bazelconf._template("apple.bzl").replace(
            "@@XCODE_VERSION@@", prof["bazel"]["xcode"]["build"]
        )
    return out


def pyo3_config(prof: dict, python: dict | None = None) -> str:
    """PyO3's interpreter configuration (PYO3_CONFIG_FILE) for the CPython the project builds on (the
    profile's, or the pinned line it selected), so that PyO3's build scripts never look for an interpreter on
    the host (ADR 0029). The `abi3-py3*` features still apply."""
    py = (python or prof["tools"].get("python") or {}).get("version")
    if not py:
        return "dev-platform: this profile has no Python runtime, so PyO3 cannot be built\n"
    major, minor = py.split(".")[:2]
    return (
        "implementation=CPython\n"
        f"version={major}.{minor}\n"
        "shared=true\n"
        "pointer_width=64\n"
        "build_flags=\n"
        # extension modules: the interpreter that loads the module provides libpython's symbols
        "suppress_build_script_link_lines=true\n"
    )


def _edit_once(text: str, anchor: str, replacement: str, where: str) -> str:
    n = text.count(anchor)
    if n != 1:
        raise ConfigError(
            [
                f"rules_rust {where}: expected exactly one {anchor.strip()!r}, found {n}; this rules_rust "
                "source is not the one the platform's overlay is qualified for"
            ]
        )
    return text.replace(anchor, replacement)


def stub_script(log: str) -> str:
    """The Cargo stub (ADR 0029) recording into `log` ('' for none)."""
    return bazelconf._template("cargo_stub.sh").replace(STUB_LOG, log)


def cargo_stub_starlark(release: str) -> str:
    """The body of rules_rust's `load_cargo` in the overlay: instead of the cargo component, the stub,
    recording into the directory the launcher names in DEV_PLATFORM_CARGO_TRIPWIRE when the repository is
    made."""
    script = bazelconf._template("cargo_stub.sh")
    if '"""' in script:
        raise ConfigError(["cargo_stub.sh must not contain a triple quote"])
    return (
        f"    # dev-platform {release} (ADR 0029): no cargo component; the stub records the attempt\n"
        f'    stub = r"""{script}"""\n'
        f'    log = ctx.getenv("{TRIPWIRE_ENV}") or ""\n'
        "    ctx.file(\n"
        '        "bin/cargo" + system_to_binary_ext(target_triple.system),\n'
        f'        stub.replace("{STUB_LOG}", log),\n'
        "        executable = True,\n"
        "    )\n"
        "    return BUILD_for_cargo(target_triple), {}\n"
    )


def derive(src: Path, manifest: dict, profile: str, release: str, selection: dict | None = None) -> None:
    """Apply the platform's changes to an extracted rules_rust tree, in place."""
    mod = src / "MODULE.bazel"
    mod.write_text(
        _edit_once(
            mod.read_text(),
            _ANCHOR_TAG,
            f"# dev-platform {release} ({profile}): the verified Rust toolchain (ADR 0028)\n"
            + toolchain_tag(manifest, profile)
            + bazelconf.ndk_declaration(manifest["profiles"][profile], "//dev_platform:android.bzl")
            + bazelconf.verify_declaration(manifest["profiles"][profile], "//dev_platform:verify.bzl")
            + bazelconf.zig_declaration(manifest["profiles"][profile], "//dev_platform:zig.bzl"),
            "MODULE.bazel",
        )
    )
    ext = src / "rust" / "extensions.bzl"
    frag = bazelconf._sub(bazelconf._template("rules_rust_enforce.bzl.frag"), RELEASE=release)
    text = _edit_once(ext.read_text(), _ANCHOR_TOOLCHAINS, frag, "rust/extensions.bzl")
    text = _edit_once(
        text,
        _ANCHOR_EDITION,
        "                edition = root_edition or toolchain.edition,\n",
        "rust/extensions.bzl",
    )
    ext.write_text(text)
    utils = src / "rust" / "private" / "repository_utils.bzl"
    utils.write_text(
        _edit_once(
            utils.read_text(),
            _ANCHOR_LOAD_CARGO,
            cargo_stub_starlark(release),
            "rust/private/repository_utils.bzl",
        )
    )
    crate = src / "crate_universe" / "extensions.bzl"
    crate.write_text(
        _edit_once(
            crate.read_text(),
            _ANCHOR_CRATE_IMPL,
            _ANCHOR_CRATE_IMPL
            + f'    fail("dev-platform {release}: crate_universe is not permitted: it resolves and renders '
            + 'dependencies with Cargo (ADR 0029)")\n',
            "crate_universe/extensions.bzl",
        )
    )
    for rel, body in policy_files(manifest, profile, release, selection).items():
        p = src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)


def python_policy_files(
    manifest: dict, profile: str, release: str, selection: dict | None = None
) -> dict[str, str]:
    """`dev_platform/` inside the rules_python overlay: test and lint rules, their tools and policy."""
    head = f"# dev-platform {release} for profile {profile} (ADR 0029): the verified rules_python overlay\n"
    tpl = bazelconf.TEMPLATES / "py_overlay"
    out = {
        f"{POLICY_PKG}/BUILD.bazel": head
        + bazelconf._sub(
            (tpl / "BUILD.bazel.tmpl").read_text(),
            RUFF_BINARIES=bazelconf._ruff_binaries(),
            RUFF_SELECT=bazelconf._ruff_select(),
        ),
        f"{POLICY_PKG}/python.bzl": (tpl / "python.bzl").read_text(),
        f"{POLICY_PKG}/lint.bzl": (tpl / "lint.bzl").read_text(),
        f"{POLICY_PKG}/pypi.bzl": (tpl / "pypi.bzl").read_text(),
        f"{POLICY_PKG}/wheel.bzl": bazelconf._sub(
            (tpl / "wheel.bzl").read_text(),
            PYTHON_TAG="cp"
            + "".join(
                ((selection or {}).get("python") or manifest["profiles"][profile]["tools"]["python"])[
                    "version"
                ].split(".")[:2]
            ),
        ),
        f"{POLICY_PKG}/pytest_main.py": (tpl / "pytest_main.py").read_text(),
        f"{POLICY_PKG}/manylinux_check.py": (tpl / "manylinux_check.py").read_text(),
        f"{POLICY_PKG}/ty_main.py": bazelconf._template("ty_main.py.tmpl"),
    }
    for name in (*bazelconf.PYTHON_POLICY, "coveragerc"):
        out[f"{POLICY_PKG}/{name}"] = bazelconf._template(name)
    # the platform's tools are locked by the dependency lifecycle like a project's (ADR 0029, ADR 0031)
    out[f"{POLICY_PKG}/dependencies.lock"] = pytools_lock(
        ((selection or {}).get("python") or manifest["profiles"][profile]["tools"]["python"])["version"]
    )
    return out


def pytools_lock(python_version: str) -> str:
    """The lock of the platform's Python tools for the CPython a project builds on: native wheels differ by
    CPython line, so each pinned line has its own lock (`pytools/<line>/`); the default's is `pytools/`."""
    line = ".".join(python_version.split(".")[:2])
    tools = bazelconf.TEMPLATES / "pytools"
    for f in (tools / line / "dependencies.lock", tools / "dependencies.lock"):
        if f.is_file() and json.loads(f.read_text())["python"]["python_version"] == python_version:
            return f.read_text()
    raise ConfigError([f"this release has no lock of its Python tools for CPython {python_version}"])


def derive_python(
    src: Path, manifest: dict, profile: str, release: str, selection: dict | None = None
) -> None:
    """Apply the platform's changes to an extracted (and registry-patched) rules_python tree, in place: its
    own module declares the release's CPython (version, archives, hashes) as the default runtime, carries the
    pinned test and lint tools, reads overrides from itself instead of the root module, and fails closed on
    any other module's runtime configuration."""
    tools = manifest["profiles"][profile]["tools"]
    runtime = (selection or {}).get("python") or tools["python"]  # the CPython the project builds on
    version = runtime["version"]
    name = "python_" + version.replace(".", "_")
    mod = src / "MODULE.bazel"
    # Line for line: the lockfile records non-reproducible extensions' tags (rules_python's `uv`) with their
    # line numbers, so the module keeps its shape and everything the platform adds is appended at the end.
    text = _edit_once(
        mod.read_text(),
        _ANCHOR_PY_MODULE,
        _ANCHOR_PY_MODULE.replace('"3.14"', f'"{version}"').replace('"python_3_14"', f'"{name}"'),
        "MODULE.bazel",
    )
    text = _edit_once(
        text,
        _ANCHOR_PY_PUBLISH,
        f'    hub_name = "rules_python_publish_deps",\n    python_version = "{version}",\n',
        "MODULE.bazel",
    )
    text += (
        f"\n# dev-platform {release} ({profile}): the verified Python runtime's archives (ADR 0029)\n"
        + bazelconf._python_overrides(runtime)
        + f"\n\n# dev-platform {release} ({profile}): the platform's test, coverage and type tools\n"
        'pypi = use_extension("//dev_platform:pypi.bzl", "pypi")\n'
        'pypi.tools(lock = "//dev_platform:dependencies.lock")\n'
        'use_repo(pypi, "dp_pytools")\n\n'
        'dp_http_archive = use_repo_rule("@bazel_tools//tools/build_defs/repo:http.bzl", "http_archive")\n\n'
        + bazelconf._ruff_archives(tools["ruff"]).replace("http_archive(", "dp_http_archive(")
        + "\n"
    )
    mod.write_text(text)
    ext = src / "python" / "private" / "python.bzl"
    text = _edit_once(
        ext.read_text(),
        _ANCHOR_PY_CONFIG,
        "    _dp_fail_closed(module_ctx)\n"
        "    config = _get_toolchain_config(\n"
        "        mctx = module_ctx,\n"
        '        modules = [m for m in module_ctx.modules if m.name == "rules_python"],\n'
        "        _fail = _fail,\n"
        "    )\n",
        "python/private/python.bzl",
    )
    text = _edit_once(
        text,
        _ANCHOR_PY_OVERRIDE,
        '    if not mod or mod.name != "rules_python":\n        return\n',
        "python/private/python.bzl",
    )
    text += bazelconf._sub(
        bazelconf._template("rules_python_enforce.bzl.frag"), RELEASE=release, PYTHON_VERSION=version
    )
    ext.write_text(text)
    # ADR 0029, ADR 0031: no module but rules_python's own configures pip or uv; a project's pip.parse and
    # uv.configure fail the resolution, so neither runs through upstream tooling
    pip_ext = src / "python" / "private" / "pypi" / "extension.bzl"
    text = _edit_once(
        pip_ext.read_text(),
        _ANCHOR_PIP_IMPL,
        _ANCHOR_PIP_IMPL.replace(
            "    mods = ", "    _dp_refuse_package_manager_tags(module_ctx)\n\n    mods = "
        ),
        "python/private/pypi/extension.bzl",
    )
    pip_ext.write_text(
        text + bazelconf._sub(bazelconf._template("rules_python_pip_refuse.bzl.frag"), RELEASE=release)
    )
    uv_ext = src / "python" / "uv" / "private" / "uv.bzl"
    text = uv_ext.read_text()
    for anchor in (_ANCHOR_UV_DEFAULTS, _ANCHOR_UV_CONFIGURE):
        text = _edit_once(
            text,
            anchor,
            anchor.replace("        if not (", "        _dp_refuse_uv(mod)\n        if not (", 1),
            "python/uv/private/uv.bzl",
        )
    uv_ext.write_text(
        text + bazelconf._sub(bazelconf._template("rules_python_uv_refuse.bzl.frag"), RELEASE=release)
    )
    for rel, body in python_policy_files(manifest, profile, release, selection).items():
        p = src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)


def apply_patch(root: Path, patch: str, strip: int) -> None:
    """Apply a unified diff exactly (BCR registry patches): every hunk's context must match where it says;
    otherwise the source is not the one the registry patched and nothing is guessed."""
    lines = patch.splitlines(keepends=True)
    i = 0
    while i < len(lines):
        if not lines[i].startswith("--- ") or i + 1 >= len(lines) or not lines[i + 1].startswith("+++ "):
            i += 1
            continue
        name = lines[i + 1][4:].strip().split("\t")[0]
        rel = "/".join(name.split("/")[strip:])
        target = root / rel
        if not target.is_file():
            raise ConfigError([f"registry patch: {rel} does not exist in the source"])
        old = target.read_text().splitlines(keepends=True)
        i += 2
        out: list[str] = []
        pos = 0
        while i < len(lines) and lines[i].startswith("@@"):
            m = re.match(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", lines[i])
            if not m:
                raise ConfigError([f"registry patch: unreadable hunk header {lines[i].strip()!r}"])
            start = int(m.group(1)) - (1 if int(m.group(2) or 1) > 0 else 0)
            out += old[pos:start]
            pos = start
            i += 1
            while i < len(lines) and lines[i][:1] in (" ", "-", "+", "\\"):
                tag, body = lines[i][:1], lines[i][1:]
                if tag == "\\":
                    i += 1
                    continue
                if tag in (" ", "-"):
                    if pos >= len(old) or old[pos] != body:
                        raise ConfigError([f"registry patch: {rel} does not match at line {pos + 1}"])
                    pos += 1
                if tag in (" ", "+"):
                    out.append(body)
                i += 1
        out += old[pos:]
        target.write_text("".join(out))


def node_table(prof: dict) -> str:
    """The Starlark table of the profile's Node.js lines for rules_nodejs: each version's archives by hash."""
    lines = []
    for line, tool in sorted(bazelconf.node_runtimes(prof).items(), key=lambda kv: int(kv[0])):
        v = tool["version"]
        lines.append(f'    "{line}": ("{v}", {{')
        for key, src in sorted(tool["source"].items()):
            archive = src["url"].rsplit("/", 1)[1]
            lines.append(
                f'        "{v}-{NODE_OS[key]}": ("{archive}", "{src["strip_prefix"]}", "{src["sha256"]}"),'
            )
        lines.append("    }),")
    return "{\n" + "\n".join(lines) + "\n}"


def js_policy_files(
    manifest: dict, profile: str, release: str, selection: dict | None = None
) -> dict[str, str]:
    """`dev_platform/` inside the rules_js overlay: the pinned Node.js runtimes, the lock-only npm extension
    and the platform's Node.js and TypeScript rules."""
    prof = manifest["profiles"][profile]
    head = f"# dev-platform {release} for profile {profile} (ADR 0035): the verified rules_js overlay\n"
    tpl = bazelconf.TEMPLATES / "js_overlay"
    lines = sorted(bazelconf.node_runtimes(prof), key=int)
    selected = (selection or {}).get("node") or bazelconf.select_node(prof, None)
    aliases = "".join(
        f'alias(\n    name = "node{line}",\n    actual = select({{\n'
        + "".join(
            f'        ":{key.replace("-", "_")}": "@dp_node{line}_{NODE_OS[key]}//:toolchain",\n'
            for key in sorted(NODE_OS)
        )
        + "    }),\n)\n\n"
        for line in lines
    )
    return {
        f"{POLICY_PKG}/BUILD.bazel": head
        + bazelconf._sub((tpl / "BUILD.bazel.tmpl").read_text(), NODE_ALIASES=aliases.rstrip("\n")),
        f"{POLICY_PKG}/toolchains.bzl": bazelconf._sub(
            (tpl / "toolchains.bzl.tmpl").read_text(), NODES=node_table(prof), NODE_SELECTED=selected
        ),
        f"{POLICY_PKG}/npm.bzl": (tpl / "npm.bzl").read_text(),
        f"{POLICY_PKG}/defs.bzl": (tpl / "defs.bzl").read_text(),
        f"{POLICY_PKG}/run_bin.cjs": (tpl / "run_bin.cjs").read_text(),
    }


def derive_js(src: Path, manifest: dict, profile: str, release: str, selection: dict | None = None) -> None:
    """rules_js as published, and the platform's package in it: its module declares the release's Node.js
    runtimes (each line's archives by sha256) through the platform's own extension."""
    prof = manifest["profiles"][profile]
    lines = sorted(bazelconf.node_runtimes(prof), key=int)
    if not lines:
        raise ConfigError([f"profile {profile!r} pins no Node.js runtime"])
    repos = [
        f"{name}_{suffix}"
        for name in ["dp_node", *(f"dp_node{n}" for n in lines)]
        for suffix in ("toolchains", *sorted(NODE_OS.values()))
    ]
    mod = src / "MODULE.bazel"
    mod.write_text(
        mod.read_text()
        + f"\n# dev-platform {release} ({profile}): the verified Node.js runtimes (ADR 0035)\n"
        'dp_node = use_extension("//dev_platform:toolchains.bzl", "node")\n'
        "use_repo(\n    dp_node,\n" + "".join(f'    "{r}",\n' for r in sorted(repos)) + ")\n"
    )
    for rel, text in js_policy_files(manifest, profile, release, selection).items():
        f = src / rel
        if f.exists():
            raise ConfigError([f"rules_js already has {rel}: the platform's package would replace it"])
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)


# rules_oci 2.3.5 oci/extensions.bzl: where each module's image pulls and tool declarations are read
_ANCHOR_OCI_PULL = (
    "        for pull in mod.tags.pull:\n"
    "            if not pull.reproducible or not pull.digest:\n"
    "                reproducible = False\n"
)
_ANCHOR_OCI_TOOLS = "        for toolchains in mod.tags.toolchains:\n"


def derive_oci(src: Path, manifest: dict, profile: str, release: str, selection: dict | None = None) -> None:
    """rules_oci as published, failing closed on what would make an image depend on more than its sources:
    a base image is named by digest (a tag can be moved), and the image tools are the ones rules_oci pins."""
    ext = src / "oci" / "extensions.bzl"
    text = _edit_once(
        ext.read_text(),
        _ANCHOR_OCI_PULL,
        "        for pull in mod.tags.pull:\n"
        f"            # dev-platform {release} (ADR 0035): a base image is named by digest\n"
        '            if not pull.digest.startswith("sha256:") or pull.tag or not pull.reproducible:\n'
        '                fail("dev-platform (ADR 0035): oci.pull(name = \\"{}\\") must name its image by "'
        '.format(pull.name) + "digest (digest = \\"sha256:...\\"), without a tag")\n'
        "            if not pull.reproducible or not pull.digest:\n"
        "                reproducible = False\n",
        "oci/extensions.bzl",
    )
    text = _edit_once(
        text,
        _ANCHOR_OCI_TOOLS,
        _ANCHOR_OCI_TOOLS
        + f"            # dev-platform {release} (ADR 0035): the image tools are the ones rules_oci pins\n"
        '            if mod.name != "rules_oci":\n'
        '                fail("dev-platform (ADR 0035): oci.toolchains is the platform\'s: module {} may "'
        '.format(mod.name) + "not declare it")\n',
        "oci/extensions.bzl",
    )
    ext.write_text(text)


def derive_verbatim(
    src: Path, manifest: dict, profile: str, release: str, selection: dict | None = None
) -> None:
    """A module the platform supplies as published: the pinned source with its registry patches, unchanged."""


def _resolve_links(root: Path) -> None:
    """A verified tree holds files only (its digest reads bytes, not links). A link to a file inside the tree
    becomes a copy of that file; any other link (to a directory, out of the tree, dangling) is removed, as
    the examples and test workspaces of a ruleset's archive have them."""
    real_root = root.resolve()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in [*dirnames, *filenames]:
            path = Path(dirpath) / name
            if not path.is_symlink():
                continue
            target = path.resolve()
            inside = real_root in target.parents
            path.unlink()
            if inside and target.is_file():
                shutil.copyfile(target, path)
        dirnames[:] = [
            d for d in dirnames if not (Path(dirpath) / d).is_symlink() and (Path(dirpath) / d).is_dir()
        ]


# hermetic_cc_toolchain 4.3.0 toolchain/zig-wrapper.zig: the loop that hands the caller's arguments to zig
_ANCHOR_ZIG_ARGS = '        if (mem.eql(u8, arg, "-u")) {\n'
# rustc's aarch64-unknown-linux-gnu target specification always passes this option to the linker. lld knows
# it; zig 0.15's linker front end refuses it ("unsupported linker arg"), so no Rust binary would link.
ZIG_DROPPED_LINK_ARGS = ("-Wl,--fix-cortex-a53-843419",)


def derive_zig(src: Path, manifest: dict, profile: str, release: str, selection: dict | None = None) -> None:
    """hermetic_cc_toolchain as published, with one change to its wrapper: the linker options zig's front end
    refuses although rustc always passes them are dropped (ZIG_DROPPED_LINK_ARGS). The erratum workaround
    that option asks for (Cortex-A53 843419) is therefore not applied to aarch64 Linux binaries."""
    wrapper = src / "toolchain" / "zig-wrapper.zig"
    drop = "".join(
        f"        // dev-platform {release}: rustc always passes this; zig's linker front end refuses it\n"
        f'        if (mem.eql(u8, arg, "{arg}")) continue;\n'
        for arg in ZIG_DROPPED_LINK_ARGS
    )
    text = wrapper.read_text()
    if text.count(_ANCHOR_ZIG_ARGS) != 1:
        raise ConfigError(
            [
                "hermetic_cc_toolchain toolchain/zig-wrapper.zig is not the source the platform is qualified "
                "for"
            ]
        )
    wrapper.write_text(text.replace(_ANCHOR_ZIG_ARGS, drop + _ANCHOR_ZIG_ARGS))


DERIVE = {
    RULES_RUST: derive,
    RULES_PYTHON: derive_python,
    ZIG_MODULE: derive_zig,
    RULES_JS: derive_js,
    RULES_NODEJS: derive_verbatim,
    RULES_OCI: derive_oci,
}


@dataclass(frozen=True)
class Overlay:
    path: Path
    digest: str
    version: str
    archive_sha256: str
    source_json_sha256: str
    repaired: bool
    module: str = RULES_RUST

    def record(self) -> dict:
        return {
            "module": self.module,
            "path": str(self.path),
            "tree_digest": self.digest,
            "version": self.version,
            self.module: self.version,
            "archive_sha256": self.archive_sha256,
            "source_json_sha256": self.source_json_sha256,
            "repaired": self.repaired,
        }


def _sri_hex(integrity: str) -> str:
    m = _SRI.match(integrity or "")
    try:
        raw = base64.b64decode(m.group(1), validate=True) if m else b""
    except ValueError:
        raw = b""
    if len(raw) != 32:
        raise ConfigError([f"source.json: unsupported integrity {integrity!r} (sha256 SRI required)"])
    return raw.hex()


def ensure_overlay(
    manifest: dict,
    profile: str,
    release: str,
    cache: Path,
    *,
    fetch: Callable[[str, str, Path], None] = provision.fetch,
    module: str = RULES_RUST,
    selection: dict | None = None,
) -> Overlay:
    """The verified tree of a platform module under `cache`, re-derived from the pinned sources on every
    call: the BCR `source.json` by the manifest's hash, the archive by the integrity it names, its registry
    patches by theirs (applied exactly), then the platform's changes. The cache is not trusted, so a cached
    tree is used only when it equals a fresh derivation, and replaced otherwise."""
    pin = module_pin(manifest, profile, module)
    if pin is None:
        raise ConfigError([f"profile {profile!r} pins no {module} module"])
    version, sj_sha = pin["version"], pin["source_json_sha256"]
    base = Path(cache) / "bazel"
    dl = base / "downloads"
    dl.mkdir(parents=True, exist_ok=True)
    sj = dl / f"{module}-{version}.source.json"
    if not (sj.is_file() and _digest.file_sha256(sj) == sj_sha):
        fetch(f"{BCR}/modules/{module}/{version}/source.json", sj_sha, sj)
    source = json.loads(sj.read_text())
    # docs_url names documentation the registry publishes beside the source; it is not part of the module
    extra = sorted(set(source) - {"integrity", "strip_prefix", "url", "patches", "patch_strip", "docs_url"})
    if extra:
        raise ConfigError([f"{module} {version} source.json uses {extra}: not supported by the overlay"])
    arc_sha = _sri_hex(source.get("integrity", ""))
    arc = dl / f"{module}-{version}-{arc_sha[:16]}.tar.gz"
    if not (arc.is_file() and _digest.file_sha256(arc) == arc_sha):
        fetch(source["url"], arc_sha, arc)
    patches = []
    for name, integrity in sorted((source.get("patches") or {}).items()):
        psha = _sri_hex(integrity)
        pf = dl / f"{module}-{version}-{name}"
        if not (pf.is_file() and _digest.file_sha256(pf) == psha):
            fetch(f"{BCR}/modules/{module}/{version}/patches/{name}", psha, pf)
        patches.append(pf)
    with tempfile.TemporaryDirectory(prefix=f"{module}-", dir=base) as td:
        fresh = Path(td) / "tree"
        fresh.mkdir()
        provision.extract(arc, fresh, source.get("strip_prefix", ""))
        _resolve_links(fresh)
        for pf in patches:
            apply_patch(fresh, pf.read_text(), int(source.get("patch_strip", 0)))
        DERIVE[module](fresh, manifest, profile, release, selection)
        want = _digest.tree_digest(fresh)
        final = base / f"{module}-{version}-{want[:16]}"
        repaired = False
        if final.exists():
            try:
                if _digest.tree_digest(final) == want:
                    return Overlay(final, want, version, arc_sha, sj_sha, False, module)
            except (ValueError, OSError):
                pass
            shutil.rmtree(final)
            repaired = True
        fresh.rename(final)
    return Overlay(final, want, version, arc_sha, sj_sha, repaired, module)


def platform_rc(manifest: dict, profile: str, release: str, cache: Path, host: str | None = None) -> Path:
    """The platform's rc file (read after the project's): configuration names the platform defines. A target
    the host cannot build for (iOS off macOS) has no configuration, so selecting it fails."""
    prof = manifest["profiles"][profile]
    host = host or closure.platform_key()
    text = f"# dev-platform {release} for profile {profile} (ADR 0028)\ncoverage --combined_report=lcov\n"
    for triple in bazelconf.extra_targets(prof):
        t = bazelconf.TARGETS[triple]
        if host not in t.get("hosts", [host]):
            text += f"# {triple}: not built on {host}\n"
            continue
        text += f"build:{t['config']} --platforms={RULES_RUST_REPO}//{POLICY_PKG}:{t['platform']}\n"
        if t.get("sdk"):
            # the build, not the marketing version: Bazel's Xcode locator aliases each installed Xcode by its
            # build, so it resolves exactly the Xcode the launcher verified (two 27.2 builds stay distinct)
            text += f"build:{t['config']} --xcode_version={prof['bazel']['xcode']['build']}\n"
        if bazelconf.own_outputs(triple):
            text += f"build:{t['config']} --platform_suffix={t['platform']}\n"
        if t.get("zig"):
            # zig links for the platform's Linux platforms, whether the whole build is for one (--config) or
            # one target of it (dp_for_target), on every host: the libc-aware toolchain matches only a
            # platform with zig's libc constraint, so a host build and the tools a cross build runs keep the
            # host's C toolchain
            text += f"build --extra_toolchains={ZIG_REPO}//libc_aware/toolchain:{t['zig']}\n"
        if t.get("no_python") and "python" in prof["tools"]:
            text += f"build:{t['config']} --{PY_PRECOMPILE}=force_disabled\n"
            text += f"build --extra_toolchains={RULES_RUST_REPO}//{POLICY_PKG}:linux_test_on_any_exec\n"
    path = Path(cache) / "bazel" / f"platform-{hashlib.sha256(text.encode()).hexdigest()[:16]}.bazelrc"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file() or path.read_text() != text:
        path.write_text(text)
    return path


@dataclass(frozen=True)
class Places:
    """Where Bazel keeps its state, chosen by the launcher's caller (never by the project): None is Bazel's
    default. The repository cache also holds repository contents Bazel reuses without re-verifying them.
    `wait` is False when Bazel should fail (its exit code 9) while another command uses that state."""

    output_user_root: Path | None = None
    repository_cache: Path | None = None
    wait: bool = True


DEFAULT_PLACES = Places()


@dataclass(frozen=True)
class Tripwire:
    """Where the Cargo stubs record (`log`) and the stub directory put first on PATH (`bin`), under the
    launcher's cache, outside the project (ADR 0029). There is one per Bazel output base (output root and
    project): the log is a ledger for everything built there, because an action that ran Cargo is cached
    and is not executed (or recorded) again."""

    log: Path
    bin: Path
    output_root: str

    def record(self) -> dict:
        return {
            "log": str(self.log),
            "path_stubs": str(self.bin),
            "tools": list(SHIM_TOOLS),
            "output_user_root": self.output_root,
        }


def ensure_tripwire(cache: Path, places: Places = DEFAULT_PLACES, project: Path | None = None) -> Tripwire:
    """The ledger of one output base: Bazel keeps one per output root and workspace."""
    root = str(places.output_user_root.resolve()) if places.output_user_root else "(bazel default)"
    key = hashlib.sha256(f"{root}\0{Path(project).resolve() if project else ''}".encode()).hexdigest()[:16]
    base = Path(cache) / "bazel" / "cargo-tripwire" / key
    tw = Tripwire(base / "log", base / "bin", root)
    tw.log.mkdir(parents=True, exist_ok=True)
    tw.bin.mkdir(parents=True, exist_ok=True)
    script = stub_script(str(tw.log))
    for tool in SHIM_TOOLS:
        f = tw.bin / tool
        if not f.is_file() or f.read_text() != script:
            f.write_text(script)
        f.chmod(0o755)
    return tw


def tripwire_entries(tw: Tripwire) -> set[str]:
    return {f.name for f in tw.log.iterdir() if f.is_file() and not f.name.endswith(".tmp")}


def _ledger(tw: Tripwire, before: set[str]) -> list[dict]:
    """Every attempt in the ledger, each marked `this_run` when it was recorded during this run (not in
    `before`). Earlier attempts count too: their actions' results stay in Bazel's caches."""
    out = []
    for name in sorted(tripwire_entries(tw)):
        row: dict = {"entry": name, "this_run": name not in before, "tool": None, "cwd": None, "args": []}
        for line in (tw.log / name).read_text(errors="replace").splitlines():
            key, _, value = line.partition("\t")
            if key == "arg":
                row["args"].append(value)
            elif key in ("tool", "cwd"):
                row[key] = value
        out.append(row)
    return out


def _is_pm(row: dict) -> bool:
    return os.path.basename(row["tool"] or "") in PM_TOOLS


def cargo_invocations(tw: Tripwire, before: set[str]) -> list[dict]:
    return [r for r in _ledger(tw, before) if not _is_pm(r)]


def package_manager_invocations(tw: Tripwire, before: set[str]) -> list[dict]:
    """The attempts to run pip, pipx, uv or uvx (ADR 0029)."""
    return [r for r in _ledger(tw, before) if _is_pm(r)]


# Executables and Python modules that are package managers; an action naming one is a package-manager run
_PM_ARGV = re.compile(
    r"(?:^|/)(?:(?:pip|pip3|pipx|uv|uvx)(?:\d+(?:\.\d+)*)?(?:\.exe)?|(?:npm|npx|pnpm|pnpx|yarn|corepack)(?:\.cmd)?)$"
)
_PM_MODULES = tuple("pip pipx ensurepip uv".split())  # noqa: SIM905


_SHELLS = ("sh", "bash", "dash", "zsh")
_SHELL_PM = re.compile(
    r"(?:^|[\s;&|(])(?:python[\d.]*\s+-m\s+)?(?:pip3?|pipx|uvx?)\s+"
    r"(?:install|sync|lock|compile|run|tool|pip|venv|add)\b"
    r"|(?:^|[\s;&|(])(?:npm|pnpm|yarn)\s+(?:ci|install|i|add|update|exec|run|rebuild|dlx)\b"
    r"|(?:^|[\s;&|(])(?:npx|pnpx)\s+\S"
    r"|(?:^|[\s;&|(])corepack\s+(?:enable|prepare|use|install)\b"
)


def package_manager_words(argv: list[str]) -> list[str]:
    """The words of one action's command line that run a package manager: the executable itself (also behind
    `env`), `-m pip|pipx|ensurepip|uv`, or a shell command (`sh -c '...'`) that names one. A path that merely
    contains such a name (a file packed into an archive, an argument) is not a run."""
    hits: list[str] = []
    if not argv:
        return hits
    start = 0
    if os.path.basename(argv[0]) == "env":
        start = next(
            (i for i, a in enumerate(argv[1:], 1) if "=" not in a and not a.startswith("-")), len(argv)
        )
    if start < len(argv) and _PM_ARGV.search(argv[start]):
        hits.append(argv[start])
    for i, a in enumerate(argv):
        if a == "-m" and i + 1 < len(argv) and argv[i + 1].split(".")[0] in _PM_MODULES:
            hits.append(f"-m {argv[i + 1]}")
    if os.path.basename(argv[0]) in _SHELLS and "-c" in argv:
        command = " ".join(argv[argv.index("-c") + 1 :])
        if _SHELL_PM.search(command):
            hits.append(command[:120])
    return hits


def audit_package_managers(
    query: Callable[[list[str]], subprocess.CompletedProcess], targets: list[str], option_args: list[str]
) -> dict:
    """No action of `targets` runs pip, pipx, uv or uvx, however upstream tooling reaches it (a rule that
    shells out, a `python -m pip`, a wrapper script): every action's command line is read, not the PATH."""
    rec: dict = {"actions": 0, "package_manager": [], "problems": []}
    aq = query(["aquery", f"deps(set({' '.join(targets)}))", *option_args, "--output=jsonproto"])
    if aq.returncode != 0:
        rec["problems"].append(f"package-manager audit: aquery failed for {targets} (exit {aq.returncode})")
        return rec
    try:
        actions = json.loads(aq.stdout or "{}").get("actions", [])
    except ValueError:
        rec["problems"].append("package-manager audit: aquery output is not JSON")
        return rec
    rec["actions"] = len(actions)
    for act in actions:
        hits = package_manager_words(act.get("arguments", []))
        if hits:
            row = {"mnemonic": act.get("mnemonic"), "words": hits[:3]}
            rec["package_manager"].append(row)
            rec["problems"].append(
                f"{act.get('mnemonic')}: an action runs a package manager ({hits[0]}); "
                "pip, uv, uvx, npm, npx, pnpm and yarn never execute (ADR 0029, ADR 0035)"
            )
    return rec


# --------------------------------------------------------------------------------------- effective arguments


def python_policy_flags() -> list[str]:
    # the test and binary launcher execs the pinned runtime; the default stub runs `/usr/bin/env python3`
    return [f"--{RULES_PYTHON_REPO}//python/config_settings:bootstrap_impl=script"]


def policy_flags() -> list[str]:
    return [
        f"--{RULES_RUST_REPO}//rust/settings:rustfmt.toml={RULES_RUST_REPO}//{POLICY_PKG}:rustfmt.toml",
        f"--{RULES_RUST_REPO}//rust/settings:clippy.toml={RULES_RUST_REPO}//{POLICY_PKG}:clippy.toml",
        f"--{RULES_RUST_REPO}//rust/settings:clippy_flags=-D,warnings",
    ]


def startup_flags(rc: Path, places: Places = DEFAULT_PLACES) -> list[str]:
    out = ["--nohome_rc", "--nosystem_rc", f"--bazelrc={rc}"]
    if places.output_user_root:
        out.append(f"--output_user_root={places.output_user_root}")
    if not places.wait:
        out.append("--noblock_for_lock")
    return out


def _overlays(overlay: Path | dict[str, Path]) -> dict[str, Path]:
    return dict(overlay) if isinstance(overlay, dict) else {RULES_RUST: overlay}


def enforced_flags(
    command: str,
    overlay: Path | dict[str, Path],
    *,
    bep: Path | None = None,
    places: Places = DEFAULT_PLACES,
    tripwire: Tripwire | None = None,
) -> list[str]:
    """The launcher's options, placed after the user's so that each wins over any earlier value.
    `overlay` is the rules_rust tree, or {module: tree} for every platform module the profile supplies."""
    trees = _overlays(overlay)
    rust, python = RULES_RUST in trees, RULES_PYTHON in trees
    tail = [f"--override_module={m}={trees[m]}" for m in PLATFORM_MODULES if m in trees]
    tail.append("--lockfile_mode=update" if command == LOCK_COMMAND else "--lockfile_mode=error")
    if places.repository_cache:
        tail.append(f"--repository_cache={places.repository_cache}")
    if tripwire is not None:
        tail.append(f"--repo_env={TRIPWIRE_ENV}={tripwire.log}")
    if command in BUILD_COMMANDS or command == "lint":
        if rust:
            tail += [f"--extra_toolchains={TOOLCHAINS}", *policy_flags()]
            tail += [f"--strategy={m}={lean_sandbox()}" for m in SANDBOXED_MNEMONICS]
        if python:
            tail += [f"--extra_toolchains={PY_TOOLCHAINS}", *python_policy_flags()]
        if RULES_JS in trees:
            tail.append(f"--extra_toolchains={NODE_TOOLCHAINS}")
        if tripwire is not None:
            path = f"PATH={tripwire.bin}:{STRICT_PATH}"
            tail += [
                f"--action_env={path}",
                f"--host_action_env={path}",
                f"--sandbox_writable_path={tripwire.log}",
            ]
    if command == "lint":
        aspects = [*(ASPECTS if rust else ()), *((PY_ASPECT,) if python else ())]
        groups = [*(LINT_GROUPS if rust else ()), *((PY_GROUP,) if python else ())]
        tail += [f"--aspects={','.join(aspects)}", f"--output_groups={','.join(sorted(groups))}"]
    if bep is not None:
        tail.append(f"--build_event_json_file={bep}")
    return tail


def argv(
    bazel: str,
    command: str,
    args: list[str],
    overlay: Path | dict[str, Path],
    rc: Path,
    *,
    bep: Path | None = None,
    places: Places = DEFAULT_PLACES,
    tripwire: Tripwire | None = None,
) -> list[str]:
    pre, post = split_args(args)
    if command == LOCK_COMMAND:
        verb, pre, post = "mod", ["deps", *pre], post
    else:
        verb = "build" if command == "lint" else command
    tail = enforced_flags(command, overlay, bep=bep, places=places, tripwire=tripwire)
    out = [bazel, *startup_flags(rc, places), verb, *pre, *tail]
    return out + (["--", *post] if post is not None else [])


def installed_xcodes(run: Run, env: dict, cwd: Path, apps: Path = Path("/Applications")) -> list[str]:
    """Developer directories of the installed Xcodes, as Bazel's own Xcode locator finds them (Spotlight), and
    any `Xcode*.app` in /Applications. Reads only."""
    found: list[str] = []
    r = run(["mdfind", "kMDItemCFBundleIdentifier == 'com.apple.dt.Xcode'"], cwd=cwd, env=env)
    apps_found = (r.stdout or "").split("\n") if r.returncode == 0 else []
    for app in [*apps_found, *(str(p) for p in sorted(apps.glob("Xcode*.app")))]:
        d = str(Path(app.strip()) / "Contents" / "Developer") if app.strip() else ""
        if d and d not in found:
            found.append(d)
    return found


def verify_xcode(
    prof: dict, run: Run, env: dict, cwd: Path, host: str | None = None, apps: Path = Path("/Applications")
) -> dict | None:
    """Select the release's Xcode and verify it and its SDKs against the profile's pin (ADR 0029 decision 7:
    Xcode is a managed host prerequisite). With DEVELOPER_DIR set, that Xcode is the only candidate; otherwise
    the installed Xcodes are measured, the one `xcode-select` names first, and the first matching the pin is
    selected for this run only: `env` gets its DEVELOPER_DIR. No machine setting is read for writing or
    changed. None when the profile has no Apple targets: no other profile needs or looks for Xcode."""
    triples = bazelconf.apple_targets(prof)
    if not triples:
        return None
    host = host or closure.platform_key()
    if host != "darwin-arm64":
        return {"skipped": f"Apple targets are built only on darwin-arm64, not {host}"}
    pin = prof["bazel"]["xcode"]
    sdks = sorted({bazelconf.TARGETS[t]["sdk"] for t in triples})

    def out(argv: list[str], developer_dir: str) -> str | None:
        r = run(argv, cwd=cwd, env={**env, "DEVELOPER_DIR": developer_dir})
        return (r.stdout or "").strip() if r.returncode == 0 else None

    def measure(developer_dir: str) -> tuple[dict, list[str]]:
        text = out(["xcodebuild", "-version"], developer_dir)
        m = re.search(r"^Xcode (\S+)\s*$.*^Build version (\S+)\s*$", text or "", re.M | re.S)
        got = {"developer_dir": developer_dir, "version": m and m[1], "build": m and m[2], "sdks": {}}
        if not m:
            return got, [f"{developer_dir}: `xcodebuild -version` failed: not a usable Xcode"]
        problems = [f"{developer_dir}: Xcode {k} {got[k]}, the release pins {pin[k]}"
                    for k in ("version", "build") if got[k] != pin[k]]  # fmt: skip
        if problems:
            return got, problems
        for sdk in sdks:
            have = {
                "version": out(["xcrun", "--sdk", sdk, "--show-sdk-version"], developer_dir),
                "build": out(["xcrun", "--sdk", sdk, "--show-sdk-build-version"], developer_dir),
            }
            got["sdks"][sdk] = have
            for k in ("version", "build"):
                if have[k] != pin["sdks"][sdk][k]:
                    problems.append(
                        f"{developer_dir}: {sdk} SDK {k} {have[k]}, the release pins {pin['sdks'][sdk][k]}"
                    )
        return got, problems

    if env.get("DEVELOPER_DIR"):
        candidates, how = [env["DEVELOPER_DIR"]], "DEVELOPER_DIR"
    else:
        r = run(["xcode-select", "-p"], cwd=cwd, env=env)
        selected = (r.stdout or "").strip() if r.returncode == 0 else ""
        candidates = [d for d in [selected, *installed_xcodes(run, env, cwd, apps)] if d]
        candidates = list(dict.fromkeys(candidates))
        how = "installed Xcodes"
    problems: list[str] = []
    for d in candidates:
        got, why = measure(d)
        if not why:
            env["DEVELOPER_DIR"] = d  # this run's selection; nothing outside it changes
            return {**got, "selected_from": how}
        problems += why
    want = f"Xcode {pin['version']} ({pin['build']}) with its SDKs"
    if how == "DEVELOPER_DIR":
        raise ConfigError(
            [
                f"refused: DEVELOPER_DIR is not the release's {want} (ADR 0029)",
                *problems,
                "unset DEVELOPER_DIR to let dev-platform find the installed pinned Xcode, or point it there",
            ]
        )
    raise ConfigError(
        [
            f"refused: no installed Xcode is the release's {want} (ADR 0029)",
            *(problems or ["no Xcode is installed"]),
            f"install Xcode {pin['version']} ({pin['build']}): installing it is machine provisioning, not "
            "done by dev-platform; dev-platform finds it and selects it for its runs, without xcode-select",
        ]
    )


def bazel_env(
    manifest: dict, profile: str, base: dict | None = None, tripwire: Tripwire | None = None
) -> dict[str, str]:
    """Bazelisk runs the release's Bazel version and verifies its binary digest; the project's
    `tools/bazel` wrapper (which could rewrite the arguments) is skipped. These override `.bazelversion`
    and `.bazeliskrc`. With a tripwire (ADR 0029), Cargo and rustup configuration is removed and the Cargo
    stubs come first on PATH, for Bazel, its repository rules and every action that inherits PATH."""
    from dev_platform.toolchain import runtime_env

    env = dict(os.environ if base is None else base)
    if tripwire is not None:
        env = {k: v for k, v in env.items() if not k.startswith(_ENV_DENIED_PREFIXES)}
        rest = [d for d in env.get("PATH", "").split(os.pathsep) if d and d != str(tripwire.bin)]
        env["PATH"] = os.pathsep.join([str(tripwire.bin), *rest])
        env[TRIPWIRE_ENV] = str(tripwire.log)
    env.update(runtime_env(manifest, profile))
    env["USE_BAZEL_VERSION"] = manifest["profiles"][profile]["tools"]["bazel"]["version"]
    env["BAZELISK_SKIP_WRAPPER"] = "true"
    return env


# --------------------------------------------------------------------------------------------- lint evidence


def lint_outcome(bep_lines: Iterable[str], python: bool = False) -> dict:
    """Per applicable target and lint group (Rust targets: clippy and rustfmt; with `python`, py_* targets:
    the platform's ruff and ty checks): `checked` (a result file), `skipped` (not built in this
    configuration), `opted-out` (a rules_rust skip tag), `failed`, `not-run`, or `empty` (completed with no
    result: allowed for rustfmt and the Python checks only for a target without a hand-written source, which
    the caller checks)."""
    sets: dict[str, dict] = {}
    kinds: dict[str, str] = {}
    tags: dict[str, set[str]] = defaultdict(set)
    skipped: set[str] = set()
    groups: dict[tuple[str, str], list[str]] = defaultdict(list)
    done: dict[tuple[str, str], bool] = {}
    for line in bep_lines:
        if not line.strip():
            continue
        e = json.loads(line)
        i = e.get("id", {})
        if "namedSet" in i:
            sets[i["namedSet"]["id"]] = e.get("namedSetOfFiles", {})
        elif "targetConfigured" in i and "aspect" not in i["targetConfigured"]:
            label = i["targetConfigured"]["label"]
            conf = e.get("configured", {})
            kinds[label] = (conf.get("targetKind") or "").removesuffix(" rule")
            tags[label] |= set(conf.get("tag") or [])
        elif "targetCompleted" in i:
            label, aspect = i["targetCompleted"]["label"], i["targetCompleted"].get("aspect", "")
            if not aspect:
                if e.get("aborted", {}).get("reason") == "SKIPPED":
                    skipped.add(label)
                tags[label] |= set(e.get("completed", {}).get("tag") or [])
                continue
            group = (
                "clippy_checks"
                if aspect.endswith("%rust_clippy_aspect")
                else (
                    "rustfmt_checks"
                    if aspect.endswith("%rustfmt_aspect")
                    else (PY_GROUP if aspect.endswith("%dp_py_lint_aspect") else None)
                )
            )
            if group is None:
                continue
            done[(label, group)] = bool(e.get("completed", {}).get("success"))
            for g in e.get("completed", {}).get("outputGroup", []):
                if g.get("name") == group:
                    groups[(label, group)] += [f["id"] for f in g.get("fileSets", [])]

    def count(ids: list[str], seen: set[str]) -> int:
        n = 0
        for x in ids:
            if x in seen:
                continue
            seen.add(x)
            s = sets.get(x, {})
            n += len(s.get("files", [])) + count([y["id"] for y in s.get("fileSets", [])], seen)
        return n

    targets: dict[str, dict] = {}
    for label, kind in sorted(kinds.items()):
        if kind in LINTED_KINDS:
            row_groups: tuple[str, ...] = LINT_GROUPS
        elif kind in PY_KINDS and python:
            row_groups = (PY_GROUP,)
        else:
            continue
        row = {"kind": kind}
        for group in row_groups:
            if label in skipped:
                row[group] = "skipped"
            elif tags[label] & OPT_OUT[group]:
                row[group] = "opted-out"
            elif count(groups.get((label, group), []), set()):
                row[group] = "checked"
            elif (label, group) not in done:
                row[group] = "not-run"  # the build stopped before this check (without --keep_going)
            elif done[(label, group)] is False:
                row[group] = "failed"
            else:
                row[group] = "empty"
        targets[label] = row
    return {"targets": targets}


def _row_groups(row: dict) -> list[str]:
    return [g for g in (*LINT_GROUPS, PY_GROUP) if g in row]


def lint_problems(
    outcome: dict, has_sources: Callable[[str], bool], expected: tuple[str, ...] = LINT_GROUPS
) -> list[str]:
    """What makes a lint run unacceptable: an expected check that checked no target at all, or a target
    neither checked nor accounted for (skipped, opted out, failed, or for rustfmt and the Python checks,
    without a hand-written source)."""
    problems = []
    rows = outcome["targets"]
    for group in expected:
        # a check that ran and found something did check its target: the failure is the build's, not this
        if not any(r.get(group) in ("checked", "failed") for r in rows.values()):
            what = "Python" if group == PY_GROUP else "Rust"
            problems.append(
                f"{group}: no applicable {what} target was checked (a lint run that checks nothing fails)"
            )
    for label, r in rows.items():
        for group in _row_groups(r):
            if r[group] != "empty":
                continue
            if group in ("rustfmt_checks", PY_GROUP) and not has_sources(label):
                r[group] = "no-source"
            else:
                r[group] = "unchecked"
                problems.append(f"{label}: {group} completed without a result and without a recorded reason")
    return problems


def lint_summary(outcome: dict) -> dict:
    out = {}
    for group in (*LINT_GROUPS, PY_GROUP):
        c: dict[str, int] = defaultdict(int)
        for r in outcome["targets"].values():
            if group in r:
                c[r[group]] += 1
        if c:
            out[group] = dict(sorted(c.items()))
    return out


# -------------------------------------------------------------------------------------------- compiler audit


def audit_rustc(
    query: Callable[[list[str]], subprocess.CompletedProcess],
    targets: list[str],
    option_args: list[str],
    want: str,
    *,
    run_rustc: Callable[[Path], str] | None = None,
    charon_nightly: str | None = None,
) -> dict:
    """Every rustc the Rustc actions of `targets` name must come from the platform's toolchain repositories
    and report the release's version. The version is read from the binary, not inferred from the repository
    name: a replaced repository keeps its name (#190, the repository-override finding).

    Bazel links a toolchain's rustc into a configuration's output tree when the first compile there runs. A
    compile that was only analysed (`dp_rust_compile_facts` reads such compiles) names a link that does not
    exist: the version is then read from the binary it would point to, in the same toolchain repository.

    One other compiler is the platform's: the nightly of the verification extension's Charon repository, which
    must report the nightly the release pins for Charon (`charon_nightly`)."""
    from dev_platform import bazel_rust

    def default_rustc(p: Path) -> str:
        if not p.is_file():
            return ""
        return subprocess.run([str(p), "--version"], capture_output=True, text=True, check=False).stdout

    run_rustc = run_rustc or default_rustc
    rec: dict = {"want": want, "rustc": [], "problems": []}
    expr = f'mnemonic("Rustc", deps(set({" ".join(targets)})))'
    aq = query(["aquery", expr, *option_args, "--output=jsonproto"])
    paths = bazel_rust.rustc_paths(aq.stdout) if aq.returncode == 0 else set()
    if not paths:
        rec["problems"].append(f"no Rustc action found for {targets} (aquery exit {aq.returncode})")
        return rec
    info = query(["info", *option_args, "execution_root"])
    root = Path(info.stdout.strip()) if info.returncode == 0 and info.stdout.strip() else None
    if root is None:
        rec["problems"].append("cannot determine the execution root")
        return rec
    for rel in sorted(paths):
        m = re.search(r"(?:^|/)external/([^/]+)/", rel)
        repo = m.group(1) if m else None
        linked = os.path.lexists(root / rel)
        # root is <output base>/execroot/<workspace>, a repository <output base>/external/<name>
        sub = "toolchain/bin" if repo == CHARON_REPO else "bin"
        binary = root / rel if linked or not repo else root.parent.parent / "external" / repo / sub / "rustc"
        out = run_rustc(Path(os.path.realpath(binary)))
        vm = re.match(r"rustc (\S+)", out.strip())
        row = {"path": rel, "repository": repo, "version": vm.group(1) if vm else None, "linked": linked}
        rec["rustc"].append(row)
        if repo == CHARON_REPO and charon_nightly:
            # the verifier's own compiler: the nightly the release pins for Charon, and no other
            row["nightly"] = charon_nightly
            if not _is_nightly(out, charon_nightly):
                rec["problems"].append(
                    f"{rel}: rustc reports {out.strip() or None!r}, "
                    f"the release pins {charon_nightly} for Charon"
                )
            continue
        if not repo or not repo.startswith(TOOLCHAIN_REPO_PREFIX):
            rec["problems"].append(f"{rel}: not a platform toolchain repository")
        if row["version"] != want:
            rec["problems"].append(f"{rel}: rustc reports {row['version']}, the release pins {want}")
    return rec


def _is_nightly(version_output: str, pin: str) -> bool:
    """Is `rustc --version` output that of the nightly `pin` ("nightly-YYYY-MM-DD")? A nightly is built from
    the previous day's last commit, and reports that commit's date."""
    import datetime

    m = re.match(r"rustc \S+-nightly \(\w+ (\d{4}-\d{2}-\d{2})\)", version_output.strip())
    p = re.fullmatch(r"nightly-(\d{4}-\d{2}-\d{2})", pin)
    if not m or not p:
        return False
    day = datetime.date.fromisoformat(p.group(1))
    return datetime.date.fromisoformat(m.group(1)) in (day, day - datetime.timedelta(days=1))


# --------------------------------------------------------------------------------------------------- the run


def project_selection(prof: dict, project: Path) -> dict:
    """The runtime versions the project builds on (ADR 0035 decision 3): `[platforms]` of its
    dependencies.toml names one of the profile's pinned CPython and Node.js lines; without it, the
    profile's default. {"python": the CPython tool or None, "node": the Node.js line or None}."""
    from dev_platform import deps

    decl = deps.read_declarations(project) if (Path(project) / deps.DECLARATIONS).is_file() else None
    return {
        "python": bazelconf.select_python(prof, decl.python_version if decl else None),
        "node": bazelconf.select_node(prof, decl.node_version if decl else None),
    }


_BAZEL_DEP = re.compile(r"""^\s*bazel_dep\(\s*name\s*=\s*["']([A-Za-z0-9_.-]+)["']""", re.M)
_INCLUDE = re.compile(r"""^\s*include\(\s*["']//([^"':]*):([^"']+)["']""", re.M)


def module_files(project: Path) -> list[Path]:
    """The project's MODULE.bazel and the files it includes."""
    out: list[Path] = []
    todo = [Path(project) / "MODULE.bazel"]
    while todo:
        f = todo.pop()
        if f in out or not f.is_file():
            continue
        out.append(f)
        text = f.read_text(errors="replace")
        todo += [Path(project) / pkg / name for pkg, name in _INCLUDE.findall(text)]
    return out


def declared_modules(project: Path) -> set[str]:
    """The modules the project's MODULE.bazel (and the files it includes) depends on directly."""
    return {m for f in module_files(project) for m in _BAZEL_DEP.findall(f.read_text(errors="replace"))}


def supplied_modules(manifest: dict, profile: str, project: Path) -> list[str]:
    """The verified trees this run passes to Bazel: Bazel refuses an override of a module that is not in the
    graph, so the Node.js and image modules are passed when the project depends on them, and zig's when the
    profile's rules_rust tree declares it (a profile with Linux targets)."""
    declared = declared_modules(project)
    prof = manifest["profiles"][profile]
    out = []
    for m in profile_modules(manifest, profile):
        if m == ZIG_MODULE and not bazelconf.zig_targets(prof):
            continue
        if m in (RULES_JS, RULES_NODEJS) and RULES_JS not in declared:
            continue
        if m == RULES_OCI and RULES_OCI not in declared:
            continue
        out.append(m)
    return out


def project_profile(project: Path) -> str | None:
    f = Path(project) / "dev-platform.toml"
    if not f.is_file():
        return None
    return (tomllib.loads(f.read_text()).get("platform") or {}).get("profile")


def execute(
    *,
    project: Path,
    command: str,
    args: list[str],
    manifest: dict,
    profile: str,
    release: str,
    cache: Path,
    bazel: str = "bazel",
    audit: bool = False,
    places: Places = DEFAULT_PLACES,
    run: Run = _run,
    fetch: Callable[[str, str, Path], None] = provision.fetch,
    base_env: dict | None = None,
) -> tuple[int, dict]:
    """(exit code, run record). Refusals raise ConfigError before Bazel runs."""
    project = Path(project).resolve()
    if command not in COMMANDS:
        raise ConfigError(
            [f"`dev-platform bazel {command}` is not supported (supported: {', '.join(COMMANDS)})"]
        )
    if profile not in manifest["profiles"] or "bazel" not in manifest["profiles"][profile]:
        raise ConfigError([f"profile {profile!r} has no Bazel configuration in this release's manifest"])
    if not (project / "MODULE.bazel").is_file():
        raise ConfigError([f"{project} has no MODULE.bazel: the project must be its own Bazel root module"])
    rc_files, rc_findings = scan_rc(project)
    arg_findings = scan_args(args)
    if rc_findings or arg_findings:
        lines = [f"{f['file']}:{f['line']}: {f['option']}: {f['reason']}" for f in rc_findings]
        lines += [f"argument {f['argument']}: {f['reason']}" for f in arg_findings]
        raise ConfigError(["refused: these options are not permitted in a verified run", *lines])
    lock = project / LOCKFILE
    if command == LOCK_COMMAND and args:
        raise ConfigError([f"`dev-platform bazel {LOCK_COMMAND}` takes no Bazel arguments"])
    if command != LOCK_COMMAND and not lock.is_file():
        raise ConfigError(
            [
                f"{project} has no committed {LOCKFILE}: the launcher verifies it read-only "
                f"(--lockfile_mode=error); create or update it with `dev-platform bazel {LOCK_COMMAND}` "
                "and commit it"
            ]
        )
    from dev_platform import authority, deps

    if (project / deps.DECLARATIONS).is_file() or (project / deps.LOCK).is_file():
        rust_version = (manifest["profiles"][profile]["tools"].get("rust-toolchain") or {}).get("version")
        lock_data = deps.read_lock(project)
        if lock_data is None:
            raise ConfigError(
                [f"{project} has {deps.DECLARATIONS}, no {deps.LOCK}: run `dev-platform deps lock --write`"]
            )
        declared = deps.read_declarations(project)
        py_tool = bazelconf.select_python(manifest["profiles"][profile], declared.python_version)
        stale = deps.verify(
            declared, lock_data, rust_version=rust_version, python=(py_tool or {}).get("version")
        )
        if stale:
            raise ConfigError(
                [f"refused: {deps.LOCK} does not verify (ADR 0029: Bazel never resolves)", *stale]
            )
    auth = authority.check(project)
    lock_before = _digest.file_sha256(lock) if lock.is_file() else None
    if not profile_modules(manifest, profile):
        raise ConfigError([f"profile {profile!r} supplies neither rules_rust nor rules_python"])
    modules = supplied_modules(manifest, profile, project)
    selection = project_selection(manifest["profiles"][profile], project)
    overlays = {
        m: ensure_overlay(manifest, profile, release, cache, fetch=fetch, module=m, selection=selection)
        for m in modules
    }
    trees = {m: o.path for m, o in overlays.items()}
    rust, python = RULES_RUST in overlays, RULES_PYTHON in overlays
    rc = platform_rc(manifest, profile, release, cache)
    tripwire = ensure_tripwire(cache, places, project)
    env = bazel_env(manifest, profile, base_env, tripwire)
    xcode = verify_xcode(manifest["profiles"][profile], run, env, project)
    want_bazel = manifest["profiles"][profile]["tools"]["bazel"]["version"]
    ver = run([bazel, "--version"], cwd=project, env=env)
    got_bazel = (ver.stdout or "").strip().removeprefix("bazel ").strip()
    if ver.returncode != 0 or got_bazel != want_bazel:
        raise ConfigError(
            [f"{bazel} runs Bazel {got_bazel or '?'} (exit {ver.returncode}); the release pins {want_bazel}"]
        )
    problems: list[str] = []
    record: dict = {
        "schema": SCHEMA,
        "release": release,
        "profile": profile,
        "selection": {
            "python": (selection["python"] or {}).get("version"),
            "node": selection["node"],
        },
        "project": str(project),
        "command": command,
        "args": list(args),
        "bazel": {
            "executable": bazel,
            "version": got_bazel,
            "env": {k: env[k] for k in sorted(env) if k.startswith(("USE_BAZEL", "BAZELISK"))},
        },
        "overlay": overlays[modules[0]].record(),
        "overlays": {m: o.record() for m, o in overlays.items()},
        "rc": {"project_files": rc_files, "platform_file": str(rc)},
        "lockfile": {
            "path": str(lock),
            "sha256_before": lock_before,
            "mode": "update" if command == LOCK_COMMAND else "error",
        },
        "cargo_tripwire": tripwire.record(),
        "authority": {"schema": auth["schema"], "findings": auth["findings"]},
    }
    if xcode is not None:
        record["xcode"] = xcode
    tripwire_before = tripwire_entries(tripwire)
    with tempfile.TemporaryDirectory(prefix="dp-bazel-", dir=Path(cache) / "bazel") as td:
        bep = Path(td) / "bep.json" if command == "lint" else None
        full = argv(bazel, command, args, trees, rc, bep=bep, places=places, tripwire=tripwire)
        record["argv"] = full
        code = run(full, cwd=project, env=env, capture=False).returncode
        record["exit"] = code
        option_args = [a for a in split_args(args)[0] if a.startswith("-")]

        def query(sub: list[str]) -> subprocess.CompletedProcess:
            verb, rest = sub[0], sub[1:]
            return run(
                [
                    bazel,
                    *startup_flags(rc, places),
                    verb,
                    *rest,
                    *enforced_flags(verb, trees, places=places, tripwire=tripwire),
                ],
                cwd=project,
                env=env,
            )

        if command == "lint":
            outcome = lint_outcome(
                bep.read_text().splitlines() if bep and bep.is_file() else [], python=python
            )

            def has_sources(label: str) -> bool:
                q = query(
                    [
                        "query",
                        f'kind("source file", labels(srcs, {label}) + labels(srcs, labels(crate, {label})))',
                    ]
                )
                return q.returncode != 0 or bool(q.stdout.strip())

            expected = (*(LINT_GROUPS if rust else ()), *((PY_GROUP,) if python else ()))
            problems += lint_problems(outcome, has_sources, expected)
            record["lint"] = {"summary": lint_summary(outcome), "targets": outcome["targets"]}
        if audit:
            if command in ("build", "test", "coverage", "run", "lint"):
                targets = patterns(args) or ["//..."]
                if rust:
                    aud = audit_rustc(
                        query,
                        targets,
                        option_args,
                        manifest["profiles"][profile]["tools"]["rust-toolchain"]["version"],
                        charon_nightly=(
                            manifest["profiles"][profile]["tools"].get(CHARON_NIGHTLY_TOOL) or {}
                        ).get("version"),
                    )
                    record["audit"] = aud
                    problems += aud["problems"]
                pm = audit_package_managers(query, targets, option_args)
                record["audit_package_managers"] = pm
                problems += pm["problems"]
            else:
                problems.append(f"--audit applies to build, test, coverage, run and lint, not {command}")
    lock_after = _digest.file_sha256(lock) if lock.is_file() else None
    record["lockfile"]["sha256_after"] = lock_after
    if command == LOCK_COMMAND:
        if lock_after is None:
            problems.append(f"{LOCKFILE} was not written")
    elif lock_after != lock_before:
        problems.append(f"{LOCKFILE} changed during the run")
    for f in auth["findings"]:
        problems.append(f"{f['path']}:{f['line']}: {f['kind']}: {f['reason']} (ADR 0029: one authority)")
    record["package_manager_invocations"] = package_manager_invocations(tripwire, tripwire_before)
    for inv in record["package_manager_invocations"]:
        when = "in this run" if inv["this_run"] else "by an earlier run with this output root"
        problems.append(
            f"{os.path.basename(inv['tool'] or 'a package manager')} was invoked {when} "
            f"({' '.join(inv['args'])}); package managers (pip, uv, npm, pnpm, yarn) never execute "
            "(ADR 0029, ADR 0035)"
        )
    record["cargo_invocations"] = cargo_invocations(tripwire, tripwire_before)
    for inv in record["cargo_invocations"]:
        when = "in this run" if inv["this_run"] else "by an earlier run with this output root"
        problems.append(
            f"Cargo was invoked {when} ({inv['tool']} {' '.join(inv['args'])}); "
            "Cargo never executes (ADR 0029)"
        )
    if any(
        not inv["this_run"] for inv in (*record["cargo_invocations"], *record["package_manager_invocations"])
    ):
        problems.append(
            "results of actions that ran Cargo or a package manager stay in Bazel's caches: remove the "
            f"output base (bazel clean --expunge) and the ledger {tripwire.log} before a run can be "
            "verified again"
        )
    record["problems"] = problems
    record["verified"] = code == 0 and not problems
    return (code if code != 0 else (EXIT_UNSATISFIED if problems else EXIT_OK)), record
