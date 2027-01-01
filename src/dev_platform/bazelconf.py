"""What a release declares for Bazel, from the toolchain manifest (`profile.bazel`).

A project selects a pinned release and a toolchain profile; it does not choose compiler, runtime, formatter,
linter or type-checker versions or their policy. This module validates a profile's Bazel declaration and
renders the pieces the launcher (`bazel_launch.py`, ADR 0028, Design C) puts into its verified overlays: the
Rust and Python toolchain declarations with their pinned hashes, the extra target platforms, and the
verification, Android NDK and Apple declarations. Every number (versions, urls, hashes) comes from the
manifest; the policy files are static files of this release (`bazel/`). Nothing is written into a project, and
nothing here executes a tool.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from dev_platform import retention
from dev_platform.errors import ConfigError

TEMPLATES = Path(__file__).resolve().parent / "bazel"
EDITIONS = ("2015", "2018", "2021", "2024")
# manifest platform key -> Rust/rules_python triple, Bazel constraints
PLATFORMS = {
    "darwin-arm64": {"triple": "aarch64-apple-darwin", "os": "macos", "cpu": "aarch64"},
    "linux-x86_64": {"triple": "x86_64-unknown-linux-gnu", "os": "linux", "cpu": "x86_64"},
}
# Approved extra Rust target triples -> the --config that selects them and the constraints of its platform
# it builds for (those rules_rust matches its toolchain for the triple on). Further triples are added here,
# each with a rust-std tool in the manifest.
# A target with an `sdk` is built with the profile's pinned Xcode (`bazel.xcode`), verified before Bazel runs,
# and only on the hosts listed.
TARGETS = {
    "aarch64-unknown-none-softfloat": {
        "config": "dp-aarch64-none",
        "platform": "aarch64_none",
        "cpu": "aarch64",
        "os": "none",
    },
    "aarch64-apple-ios": {
        "config": "dp-ios",
        "platform": "ios_arm64",
        "cpu": "aarch64",
        "os": "ios",
        "constraints": ["apple_support//constraints:device"],
        "sdk": "iphoneos",
        "hosts": ["darwin-arm64"],
    },
    "aarch64-apple-ios-sim": {
        "config": "dp-ios-sim",
        "platform": "ios_sim_arm64",
        "cpu": "aarch64",
        "os": "ios",
        "constraints": ["apple_support//constraints:simulator"],
        "sdk": "iphonesimulator",
        "hosts": ["darwin-arm64"],
    },
    "aarch64-linux-android": {
        "config": "dp-android-arm64",
        "platform": "android_arm64",
        "cpu": "aarch64",
        "os": "android",
        "ndk": True,
    },
    "x86_64-linux-android": {
        "config": "dp-android-x86_64",
        "platform": "android_x86_64",
        "cpu": "x86_64",
        "os": "android",
        "ndk": True,
    },
    # Linux (glibc 2.28) from either host (ADR 0035 decision 5). `zig` names the C toolchain of
    # hermetic_cc_toolchain that links for the target, on every host: the platform carries zig's libc
    # constraint, so what is built for the target needs glibc 2.28 and no more, whichever host built it. A
    # plain build on a Linux host is for the host, with the host's C toolchain and glibc.
    "x86_64-unknown-linux-gnu": {
        "config": "dp-linux-x86_64",
        "platform": "linux_x86_64",
        "cpu": "x86_64",
        "os": "linux",
        "zig": "linux_amd64_gnu.2.28",
        "constraints": ["zig_sdk//libc:gnu.2.28"],
    },
    "aarch64-unknown-linux-gnu": {
        "config": "dp-linux-aarch64",
        "platform": "linux_aarch64",
        "cpu": "aarch64",
        "os": "linux",
        "zig": "linux_arm64_gnu.2.28",
        "constraints": ["zig_sdk//libc:gnu.2.28"],
        # no release pins a CPython for it (CPython is pinned for the hosts): extension modules and wheels
        # are built for it, Python programs are not, and no Python source is compiled to bytecode for it
        "no_python": True,
    },
}
NDK_TOOL = "android-ndk"
# The C toolchain of the Linux targets: zig, through the release's hermetic_cc_toolchain (which pins zig)
ZIG_TOOL = "zig-cc"
ZIG_MODULE = "hermetic_cc_toolchain"
# Node.js (ADR 0035 decision 4): the ruleset tool pins aspect_rules_js and rules_nodejs; `node-<major>` pins
# the runtimes, and `bazel.node` names the default line
NODE_RULES_TOOL = "rules-js"
NODE_MODULES = ("aspect_rules_js", "rules_nodejs")
NODE_PREFIX = "node-"
PYTHON_PREFIX = "python-"
# Images (ADR 0035 decision 6)
OCI_TOOL = "rules-oci"
OCI_MODULE = "rules_oci"
# Verification toolchains (ADR 0029 decision 7): tool -> the pinned companions it needs (a nightly, a
# runtime), each pinned only with a tool that needs it and with its purpose stated
VERIFY_TOOLS = {
    "kani": ("rust-nightly-kani",),
    "tla2tools": ("jdk",),
    "apalache": ("jdk",),
    "lean": (),
    "verus": (),
    "charon": ("rust-nightly-charon",),
    "aeneas": (),
}
XCODE_KEYS = {"version", "build", "sdks"}
# Lean packages (Mathlib and what it needs, Aeneas's library), each built module by module by Bazel with the
# profile's one Lean
LEAN_PACKAGE_PREFIX = "leanpkg-"
LEAN_OTHER = re.compile(r"lean-\d")


def lean_packages(profile: dict) -> list[str]:
    return sorted(t for t in profile["tools"] if t.startswith(LEAN_PACKAGE_PREFIX))


def lean_repo(tool: str) -> str:
    return "dp_" + tool.replace("-", "_").replace(".", "_")


def _lean_problems(w: str, tools: dict) -> list[str]:
    errs: list[str] = []
    pkgs = sorted(t for t in tools if t.startswith(LEAN_PACKAGE_PREFIX))
    errs.extend(
        f"{w}: {t} is a second Lean; a profile pins one, `lean`" for t in sorted(tools) if LEAN_OTHER.match(t)
    )
    lean = (tools.get("lean") or {}).get("version")
    libs: dict[str, str] = {}
    for p in pkgs:
        spec = tools[p]
        errs.extend(_bazel_sources(w, p, spec))
        if len({json.dumps(v, sort_keys=True) for v in (spec.get("source") or {}).values()}) > 1:
            errs.append(f"{w}: Lean package {p} must have one source for every host")
        if not lean or spec.get("lean") != lean:
            errs.append(f"{w}: Lean package {p} needs Lean {spec.get('lean')}, the profile pins {lean}")
        if not spec.get("lean_libs") or not spec.get("lean_package"):
            errs.append(f"{w}: Lean package {p} needs lean_package and lean_libs")
        for lib in spec.get("lean_libs") or []:
            if libs.setdefault(lib, p) != p:
                errs.append(f"{w}: Lean library {lib} is in two packages ({libs[lib]}, {p})")
        for d in spec.get("lean_deps") or []:
            if d not in pkgs:
                errs.append(f"{w}: Lean package {p} needs {d}, which the profile does not pin")
    if "leanpkg-aeneas" in tools:
        library = tools["leanpkg-aeneas"]
        if "aeneas" not in tools:
            errs.append(
                f"{w}: leanpkg-aeneas is the library of Aeneas's models; it is pinned only with aeneas"
            )
        elif library.get("aeneas") != (aeneas := tools["aeneas"].get("version")):
            errs.append(f"{w}: leanpkg-aeneas must be the library admitted with the pinned Aeneas {aeneas}")
        elif library.get("version") != aeneas and not library.get("aeneas_difference"):
            errs.append(
                f"{w}: leanpkg-aeneas is of another commit than Aeneas {aeneas}: it needs aeneas_difference"
            )
    return errs


def _bazel_sources(w: str, name: str, spec: dict) -> list[str]:
    errs = [] if spec.get("bazel_managed") else [f"{w}: tool {name} must be Bazel-managed"]
    for key in PLATFORMS:
        src = (spec.get("source") or {}).get(key) or {}
        if not (src.get("url") and src.get("sha256")):
            errs.append(f"{w}: tool {name} needs url and sha256 for {key}")
    return errs


def _lean_closure(tools: dict, pkg: str) -> list[str]:
    seen, stack = [], list(tools[pkg].get("lean_deps") or [])
    while stack:
        d = stack.pop()
        if d not in seen:
            seen.append(d)
            stack.extend(tools[d].get("lean_deps") or [])
    return sorted(seen)


def platform_decl(triple: str, canonical: bool) -> str:
    """The `platform` a target's config selects: canonical labels in the project's generated package (the
    platforms module is in every graph that has rules_rust; mobile targets are never generated there),
    apparent ones in the overlay."""
    t = TARGETS[triple]
    at = "@@" if canonical else "@"
    cons = [f"{at}platforms//cpu:{t['cpu']}", f"{at}platforms//os:{t['os']}"]
    for c in t.get("constraints", []):
        repo, path = c.split("//", 1)
        cons.append(f"{at}{repo}{'+' if canonical else ''}//{path}")
    return f'\nplatform(\n    name = "{t["platform"]}",\n    constraint_values = {json.dumps(cons)},\n)\n'


def apple_targets(profile: dict) -> list[str]:
    return [t for t in extra_targets(profile) if TARGETS.get(t, {}).get("sdk")]


def android_targets(profile: dict) -> list[str]:
    return [t for t in extra_targets(profile) if TARGETS.get(t, {}).get("ndk")]


def zig_targets(profile: dict) -> list[str]:
    return [t for t in extra_targets(profile) if TARGETS.get(t, {}).get("zig")]


def zig_declaration(profile: dict, extension: str) -> str:
    """The zig C toolchains of the profile's Linux targets as MODULE.bazel statements (rules_rust's overlay).
    They are declared here and registered by the launcher; they match the platform's Linux platforms only."""
    if not zig_targets(profile):
        return ""
    version = _module_version(profile["tools"][ZIG_TOOL], ZIG_MODULE)
    return (
        f'\nbazel_dep(name = "{ZIG_MODULE}", version = "{version}")\n'
        f'zig = use_extension("{extension}", "zig")\n'
        'use_repo(zig, "zig_sdk")\n'
    )


def python_runtimes(profile: dict) -> dict[str, dict]:
    """minor line ("3.15") -> the CPython tool pinned for it: the profile's default, then `python-<line>`
    tools (ADR 0035 decision 3)."""
    tools = profile["tools"]
    out: dict[str, dict] = {}
    if "python" in tools:
        out[".".join(tools["python"]["version"].split(".")[:2])] = tools["python"]
    for name in sorted(tools):
        if name.startswith(PYTHON_PREFIX) and name[len(PYTHON_PREFIX) :][:1].isdigit():
            out.setdefault(name[len(PYTHON_PREFIX) :], tools[name])
    return out


def select_python(profile: dict, want: str | None) -> dict | None:
    """The CPython tool a project builds on: the profile's default, or the pinned line `want` names."""
    have = python_runtimes(profile)
    if want is None:
        return next(iter(have.values()), None)
    if want not in have:
        raise ConfigError(
            [f"platforms.python = {want!r}: this profile pins CPython {sorted(have) or 'no version'} only"]
        )
    return have[want]


def node_runtimes(profile: dict) -> dict[str, dict]:
    """major line ("22") -> the Node.js tool pinned for it, the profile's default line first."""
    tools = profile["tools"]
    lines = {n[len(NODE_PREFIX) :]: tools[n] for n in sorted(tools) if n.startswith(NODE_PREFIX)}
    default = (profile.get("bazel") or {}).get("node")
    return {k: lines[k] for k in sorted(lines, key=lambda k: (k != default, int(k)))}


def select_node(profile: dict, want: str | None) -> str | None:
    have = node_runtimes(profile)
    if want is None:
        return next(iter(have), None)
    if want not in have:
        raise ConfigError(
            [
                f"platforms.node = {want!r}: this profile pins Node.js "
                f"{sorted(have, key=int) or 'no line'} only"
            ]
        )
    return want


def own_outputs(triple: str) -> bool:
    """Mobile and Linux targets get their own output tree (`--platform_suffix`): Bazel 9 does not put it in
    output paths, so builds for two of them would replace each other's outputs."""
    t = TARGETS[triple]
    return bool(t.get("sdk") or t.get("ndk") or t.get("zig"))


def verify_tools(profile: dict) -> list[str]:
    return [t for t in VERIFY_TOOLS if t in profile["tools"]]


def verify_declaration(profile: dict, extension: str) -> str:
    """The release's verification toolchains as MODULE.bazel statements (rules_rust's overlay)."""
    tools = profile["tools"]
    if not verify_tools(profile):
        return ""
    out = f'\nverify = use_extension("{extension}", "verify")\n'
    if "kani" in tools:
        kani, night = tools["kani"], tools[VERIFY_TOOLS["kani"][0]]
        nightly = {k: v["components"] for k, v in sorted(night["source"].items())}
        out += (
            f'verify.kani(version = "{kani["version"]}", nightly_version = "{night["version"]}", '
            f"bundle = {json.dumps(json.dumps(kani['source'], sort_keys=True))}, "
            f"nightly = {json.dumps(json.dumps(nightly, sort_keys=True))})\n"
            'use_repo(verify, "dp_kani")\n'
        )
    if "tla2tools" in tools:

        def enc(spec: dict) -> str:
            return json.dumps(json.dumps(spec["source"], sort_keys=True))

        out += (
            f'verify.tla(version = "{tools["tla2tools"]["version"]}", tla2tools = {enc(tools["tla2tools"])}, '
            f'apalache_version = "{tools["apalache"]["version"]}", apalache = {enc(tools["apalache"])}, '
            f'jdk_version = "{tools["jdk"]["version"]}", jdk = {enc(tools["jdk"])})\n'
            'use_repo(verify, "dp_tla")\n'
        )
    if "charon" in tools:
        ch, night = tools["charon"], tools[VERIFY_TOOLS["charon"][0]]
        nightly = {k: v["components"] for k, v in sorted(night["source"].items())}
        out += (
            f'verify.charon(version = "{ch["version"]}", rust_version = "{night["version"]}", '
            f"charon = {json.dumps(json.dumps(ch['source'], sort_keys=True))}, "
            f"nightly = {json.dumps(json.dumps(nightly, sort_keys=True))}, "
            f'aeneas_version = "{tools["aeneas"]["version"]}", '
            f"aeneas = {json.dumps(json.dumps(tools['aeneas']['source'], sort_keys=True))}, "
            f"cargo_stub = {json.dumps(_template('cargo_stub.sh'))})\n"
            'use_repo(verify, "dp_charon", "dp_charon_toolchains")\n'
            # Charon's nightly as a Rust toolchain on the `nightly` channel: dp_charon_llbc builds a crate's
            # dependencies on it, which is the only compiler whose crates Charon's driver can load
            'register_toolchains("@dp_charon_toolchains//:all")\n'
        )
    if "verus" in tools:
        verus = tools["verus"]
        out += (
            f'verify.verus(version = "{verus["version"]}", rustc = "{verus["rustc"]}", '
            f"sources = {json.dumps(json.dumps(verus['source'], sort_keys=True))})\n"
            'use_repo(verify, "dp_verus")\n'
        )
    if "lean" in tools:
        lean = tools["lean"]
        out += (
            f'verify.lean(version = "{lean["version"]}", '
            f"sources = {json.dumps(json.dumps(lean['source'], sort_keys=True))})\n"
            'use_repo(verify, "dp_lean")\n'
        )
    for p in lean_packages(profile):
        spec = tools[p]
        src = next(iter(spec["source"].values()))
        deps = {lib: lean_repo(d) for d in _lean_closure(tools, p) for lib in tools[d]["lean_libs"]}
        out += (
            f'verify.lean_package(name = "{lean_repo(p)}", package = "{spec["lean_package"]}", '
            f'version = "{spec["version"]}", urls = {json.dumps(retention.urls(src))}, '
            f'sha256 = "{src["sha256"]}", '
            f'strip_prefix = "{src.get("strip_prefix", "")}", libs = {json.dumps(spec["lean_libs"])}, '
            f"deps = {json.dumps(json.dumps(deps, sort_keys=True))}, "
            f"options = {json.dumps(spec.get('lean_options') or [])})\n"
            f'use_repo(verify, "{lean_repo(p)}")\n'
        )
    return out


def ndk_declaration(profile: dict, extension: str) -> str:
    """The release's Android NDK as MODULE.bazel statements: toolchains for the profile's Android targets."""
    if not android_targets(profile):
        return ""
    ndk = profile["tools"][NDK_TOOL]
    sources = {k: {"url": v["url"], "sha256": v["sha256"]} for k, v in sorted(ndk["source"].items())}
    strip = json.dumps(next(iter(ndk["source"].values()))["strip_prefix"])
    encoded = json.dumps(json.dumps(sources, sort_keys=True))
    return (
        f'\nndk = use_extension("{extension}", "ndk")\n'
        f'ndk.toolchain(version = "{ndk["version"]}", api = {profile["bazel"]["android_api"]}, '
        f"strip_prefix = {strip}, sources = {encoded})\n"
        'use_repo(ndk, "dp_android_toolchains")\n'
        'register_toolchains("@dp_android_toolchains//:all")\n'
    )


RUST_POLICY = ("rustfmt.toml", "clippy.toml")
PYTHON_POLICY = ("ruff.toml", "ty.toml")


def languages(profile: dict) -> set[str]:
    tools = profile.get("tools", {})
    return (
        ({"rust"} if "rust-toolchain" in tools else set())
        | ({"python"} if "python-runtime" in tools else set())
        | ({"node"} if NODE_RULES_TOOL in tools else set())
    )


def _module_version(tool: dict, name: str) -> str:
    for ent in tool.get("integrity", []):
        if ent.get("kind") == "bazel_module" and ent.get("name") == name:
            return ent["version"]
    raise ConfigError([f"{name}: the tool's integrity must pin the {name} module"])


def validate_profile(manifest: dict, pname: str) -> list[str]:
    """Problems that stop a profile's `bazel` section from being rendered (empty when it can be)."""
    prof = manifest["profiles"][pname]
    cfg, tools, errs = prof.get("bazel"), prof["tools"], []
    w = f"profile {pname}.bazel"
    if not isinstance(cfg, dict):
        return [f"{w}: object required"]
    langs = languages(prof)
    if not langs:
        errs.append(f"{w}: needs a rust-toolchain and/or python-runtime Bazel-managed tool")
    for need in ("bazel", "bazelisk"):
        if need not in tools:
            errs.append(f"{w}: tool {need} required")
    if "rust" in langs:
        if cfg.get("edition") not in EDITIONS:
            errs.append(f"{w}.edition: one of {list(EDITIONS)}")
        errs += _need_sources(w, tools, "rust-dev", "rust-components")
        try:
            _module_version(tools["rust-toolchain"], "rules_rust")
        except ConfigError as e:
            errs += e.problems
        if tools.get("rust-dev", {}).get("version") != tools["rust-toolchain"]["version"]:
            errs.append(f"{w}: rust-dev and rust-toolchain must be the same version")
        errs += _target_problems(w, cfg, tools)
    if "python" in langs:
        errs += _need_sources(w, tools, "python") + _need_sources(w, tools, "ruff")
        try:
            _module_version(tools["python-runtime"], "rules_python")
        except ConfigError as e:
            errs += e.problems
        if tools.get("python", {}).get("version") != tools["python-runtime"]["version"]:
            errs.append(f"{w}: python and python-runtime must be the same version")
        for t in ("pytest", "pytest-cov", "coverage", "ty"):
            if t not in tools or not tools[t].get("bazel_managed"):
                errs.append(f"{w}: tool {t} must be Bazel-managed")
        for line, spec in python_runtimes(prof).items():
            if ".".join(str(spec.get("version", "")).split(".")[:2]) != line:
                errs.append(f"{w}: tool {PYTHON_PREFIX}{line} must be a CPython {line} release")
            if spec is not tools["python"]:
                errs += _bazel_sources(w, f"{PYTHON_PREFIX}{line}", spec)
    elif any(n.startswith(PYTHON_PREFIX) and n[len(PYTHON_PREFIX) :][:1].isdigit() for n in tools):
        errs.append(f"{w}: further CPython versions are only for profiles with a Python runtime")
    errs += _node_problems(w, cfg, tools)
    if OCI_TOOL in tools:
        try:
            _module_version(tools[OCI_TOOL], OCI_MODULE)
        except ConfigError as e:
            errs += e.problems
    return errs


def _node_problems(w: str, cfg: dict, tools: dict) -> list[str]:
    lines = {n[len(NODE_PREFIX) :]: tools[n] for n in tools if n.startswith(NODE_PREFIX)}
    if not lines and NODE_RULES_TOOL not in tools and "node" not in cfg:
        return []
    errs = []
    for module in NODE_MODULES:
        try:
            _module_version(tools.get(NODE_RULES_TOOL) or {}, module)
        except ConfigError:
            errs.append(f"{w}: Node.js needs the tool {NODE_RULES_TOOL}, pinning the {module} module")
    if not lines:
        errs.append(f"{w}: Node.js needs at least one {NODE_PREFIX}<major> runtime")
    if cfg.get("node") not in lines:
        errs.append(f"{w}.node: the default Node.js line, one of {sorted(lines)}, is required")
    for line, spec in sorted(lines.items()):
        if not line.isdigit() or str(spec.get("version", "")).split(".")[0] != line:
            errs.append(f"{w}: tool {NODE_PREFIX}{line} must be a Node.js {line} release")
        errs += _bazel_sources(w, f"{NODE_PREFIX}{line}", spec)
    return errs


def extra_targets(profile: dict) -> list[str]:
    return list((profile.get("bazel") or {}).get("extra_target_triples", []))


def _target_problems(w: str, cfg: dict, tools: dict) -> list[str]:
    triples = cfg.get("extra_target_triples", [])
    if not isinstance(triples, list) or not all(isinstance(t, str) for t in triples):
        return [f"{w}.extra_target_triples: a list of target triples is required"]
    errs = []
    version = tools["rust-toolchain"]["version"]
    for t in triples:
        if t not in TARGETS:
            errs.append(f"{w}.extra_target_triples: {t} is not an approved target (have {sorted(TARGETS)})")
            continue
        archive = f"rust-std-{version}-{t}.tar.xz"
        tool = tools.get(f"rust-std-{t}")
        if not tool or tool.get("version") != version or not tool.get("bazel_managed"):
            errs.append(f"{w}: target {t} needs the Bazel-managed tool rust-std-{t} at {version}")
            continue
        for key in PLATFORMS:
            comps = ((tool.get("source") or {}).get(key) or {}).get("components", [])
            if not any(c.get("archive") == archive and c.get("bazel_only") for c in comps):
                errs.append(f"{w}: tool rust-std-{t} needs the bazel_only component {archive} for {key}")
    if len(set(triples)) != len(triples):
        errs.append(f"{w}.extra_target_triples: duplicates")
    sdks = sorted({TARGETS[t]["sdk"] for t in triples if TARGETS.get(t, {}).get("sdk")})
    xcode = cfg.get("xcode")
    if sdks:
        if not isinstance(xcode, dict) or set(xcode) != XCODE_KEYS:
            errs.append(f"{w}.xcode: the pinned Xcode {sorted(XCODE_KEYS)} is required for {sdks}")
        else:
            if not all(isinstance(xcode.get(k), str) and xcode[k] for k in ("version", "build")):
                errs.append(f"{w}.xcode: version and build are required")
            for sdk in sdks:
                pin = (xcode.get("sdks") or {}).get(sdk)
                if not (isinstance(pin, dict) and set(pin) == {"version", "build"}):
                    errs.append(f"{w}.xcode.sdks.{sdk}: version and build are required")
    elif xcode is not None:
        errs.append(f"{w}.xcode: only for profiles with Apple targets")
    if any(TARGETS.get(t, {}).get("ndk") for t in triples):
        ndk = tools.get(NDK_TOOL)
        api = cfg.get("android_api")
        if not isinstance(api, int) or isinstance(api, bool) or api < 21:
            errs.append(f"{w}.android_api: the minimum Android API level (21 or later) is required")
        if not ndk or not ndk.get("bazel_managed"):
            errs.append(f"{w}: Android targets need the Bazel-managed tool {NDK_TOOL}")
        else:
            prefixes = set()
            for key in PLATFORMS:
                src = (ndk.get("source") or {}).get(key) or {}
                if not (src.get("url") and src.get("sha256") and src.get("strip_prefix")):
                    errs.append(f"{w}: tool {NDK_TOOL} needs url, sha256 and strip_prefix for {key}")
                prefixes.add(src.get("strip_prefix"))
            if len(prefixes) > 1:
                errs.append(f"{w}: tool {NDK_TOOL} must have one strip_prefix for every host")
    elif "android_api" in cfg or NDK_TOOL in tools:
        errs.append(f"{w}: the Android NDK and android_api are only for profiles with Android targets")
    if any(TARGETS.get(t, {}).get("zig") for t in triples):
        try:
            _module_version(tools.get(ZIG_TOOL) or {}, ZIG_MODULE)
        except ConfigError:
            errs.append(f"{w}: Linux targets need the tool {ZIG_TOOL}, pinning the {ZIG_MODULE} module")
    elif ZIG_TOOL in tools:
        errs.append(f"{w}: {ZIG_TOOL} is only for profiles with Linux targets")
    errs.extend(_lean_problems(w, tools))
    errs.extend(f"{w}.tools.{e}" for e in retention.problems(tools))
    if ("charon" in tools) != ("aeneas" in tools):
        errs.append(f"{w}: charon and aeneas are pinned as a pair (Aeneas reads the LLBC of its Charon)")
    if "verus" in tools:
        # rust_verify links the librustc_driver of the Rust it was built with: that must be the release's Rust
        rust = (tools.get("rust-toolchain") or {}).get("version")
        if tools["verus"].get("rustc") != rust:
            errs.append(
                f"{w}: verus is built for Rust {tools['verus'].get('rustc')}, the profile pins Rust {rust}"
            )
    companions = {c for t, cs in VERIFY_TOOLS.items() if t in tools for c in cs}
    for c in sorted({c for cs in VERIFY_TOOLS.values() for c in cs} - companions):
        if c in tools:
            errs.append(f"{w}: {c} is pinned only with a tool that needs it")
    for name in [t for t in VERIFY_TOOLS if t in tools] + sorted(companions):
        spec = tools.get(name)
        if not spec or not spec.get("bazel_managed"):
            errs.append(f"{w}: tool {name} is required, Bazel-managed")
            continue
        if name in companions and not spec.get("purpose"):
            errs.append(f"{w}: tool {name} needs its purpose stated")
        for key in PLATFORMS:
            src = (spec.get("source") or {}).get(key) or {}
            if src.get("type") == "rust-components":
                comps = src.get("components", [])
                if not comps or not all(c.get("bazel_only") and c.get("install") for c in comps):
                    errs.append(f"{w}: {name} needs bazel_only components with their directory for {key}")
            elif not (src.get("url") and src.get("sha256")):
                errs.append(f"{w}: tool {name} needs url and sha256 for {key}")
    return errs


def _need_sources(w: str, tools: dict, name: str, kind: str | None = None) -> list[str]:
    spec = tools.get(name)
    if not spec:
        return [f"{w}: tool {name} required"]
    errs = []
    for key in PLATFORMS:
        src = (spec.get("source") or {}).get(key)
        if not src:
            errs.append(f"{w}: tool {name} needs a source for {key}")
        elif kind and src.get("type") != kind:
            errs.append(f"{w}: tool {name} source for {key} must be of type {kind}")
    return errs


def _template(name: str) -> str:
    return (TEMPLATES / name).read_text()


def _sub(text: str, **values: str) -> str:
    for k, v in values.items():
        text = text.replace(f"@@{k}@@", v)
    left = re.findall(r"@@[A-Z_0-9]+@@", text)
    if left:
        raise ConfigError([f"template placeholder(s) left unfilled: {sorted(set(left))}"])
    return text


def _starlark_dict(entries: dict[str, str], indent: int = 8) -> str:
    pad = " " * indent
    return "\n".join(f'{pad}"{k}": "{entries[k]}",' for k in sorted(entries))


def rust_sha256s(rust_dev: dict, *target_stds: dict) -> dict[str, str]:
    """Archive name -> sha256 for every component archive the Rust toolchain declaration may fetch: the host
    toolchain's and those of the extra targets' rust-std tools."""
    out: dict[str, str] = {}
    for tool in (rust_dev, *target_stds):
        for key in sorted(tool["source"]):
            if key not in PLATFORMS:
                continue
            for c in tool["source"][key]["components"]:
                if out.setdefault(c["archive"], c["sha256"]) != c["sha256"]:
                    raise ConfigError([f"archive {c['archive']} is pinned to two different hashes"])
    return out


def _python_overrides(python: dict) -> str:
    blocks = []
    for key in sorted(PLATFORMS):
        src = python["source"][key]
        blocks.append(
            "python.single_version_platform_override(\n"
            f'    platform = "{PLATFORMS[key]["triple"]}",\n'
            f'    python_version = "{python["version"]}",\n'
            f'    sha256 = "{src["sha256"]}",\n'
            f'    strip_prefix = "{src.get("strip", "python")}",\n'
            f'    urls = ["{src["url"]}"],\n'
            ")"
        )
    return "\n".join(blocks)


def _ruff_archives(ruff: dict) -> str:
    blocks = []
    for key in sorted(PLATFORMS):
        src = ruff["source"][key]
        blocks.append(
            "http_archive(\n"
            f'    name = "dp_ruff_{key.replace("-", "_")}",\n'
            '    build_file_content = """exports_files(["ruff"], visibility = ["//visibility:public"])""",\n'
            f'    sha256 = "{src["sha256"]}",\n'
            f'    strip_prefix = "{src.get("strip", "")}",\n'
            f'    urls = ["{src["url"]}"],\n'
            ")"
        )
    return "\n".join(blocks)


def _ruff_binaries() -> str:
    """One executable per supported host, and an alias that selects the host's. The conditions come from
    @bazel_tools, so the project's MODULE.bazel needs no `platforms` or `bazel_skylib` dependency of ours."""
    return "\n".join(
        f'dp_executable(name = "ruff_{k}", src = "@dp_ruff_{k}//:ruff")\n'
        for k in (key.replace("-", "_") for key in sorted(PLATFORMS))
    )


def _ruff_select() -> str:
    return "\n".join(
        f'        "@bazel_tools//src/conditions:{key.replace("-", "_")}": ":ruff_{key.replace("-", "_")}",'
        for key in sorted(PLATFORMS)
    )
