"""The release's verification toolchains (ADR 0029 decision 7), run only through these rules.

Kani: the release's Kani bundle with the Rust nightly its compiler links, both pinned by sha256 and fetched by
Bazel only when a Kani test runs. Kani runs standalone (never `cargo kani`): no Cargo, no rustup, no ~/.kani.

    load("@rules_rust//dev_platform:verify.bzl", "dp_kani_test")

    dp_kani_test(
        name = "order_proofs",
        srcs = ["lib.rs", "order.rs", "proofs.rs"],
        crate_root = "lib.rs",
        harnesses = ["envelope_order_total", "envelope_order_antisymmetric"],
    )

    dp_kani_test(
        name = "order_mutant_rejected",           # a negative control: Kani must find the violation
        srcs = [":mutated_order"],
        crate_root = "lib.rs",
        must_fail = True,
    )
"""

load("//rust:rust_common.bzl", "CrateInfo", "DepInfo")

_KANI = "@dp_kani//:kani"

# ----------------------------------------------------------------------------------------------- repositories

def _host_key(rctx):
    os, arch = rctx.os.name.lower(), rctx.os.arch
    if os.startswith("mac") and arch in ("aarch64", "arm64"):
        return "darwin-arm64"
    if os.startswith("linux") and arch in ("amd64", "x86_64"):
        return "linux-x86_64"
    fail("dev-platform: verification tools are pinned for darwin-arm64 and linux-x86_64, not {} {}".format(os, arch))

def _kani_impl(rctx):
    host = _host_key(rctx)
    bundle = json.decode(rctx.attr.bundle)[host]
    rctx.download_and_extract(url = bundle["url"], sha256 = bundle["sha256"], stripPrefix = bundle["strip_prefix"])
    for c in json.decode(rctx.attr.nightly)[host]:
        # each component's own directory, merged into the toolchain Kani's driver expects beside its bundle
        rctx.download_and_extract(
            url = c["url"],
            sha256 = c["sha256"],
            stripPrefix = "{}/{}".format(c["archive"][:-len(".tar.xz")], c["install"][0]),
            output = "toolchain",
        )
    rctx.file("REPO.bazel", "")
    rctx.file("BUILD.bazel", "\n".join([
        "# dev-platform (ADR 0029): Kani {} with Rust {} for {}".format(rctx.attr.version, rctx.attr.nightly_version, host),
        'package(default_visibility = ["//visibility:public"])',
        "",
        "filegroup(",
        '    name = "kani",',
        '    srcs = ["bin/kani-driver"],',
        '    data = glob(["**"], exclude = ["BUILD.bazel", "REPO.bazel", "**/* *"]),',
        ")",
        "",
    ]))

_kani = repository_rule(
    implementation = _kani_impl,
    attrs = {
        "version": attr.string(mandatory = True),
        "nightly_version": attr.string(mandatory = True),
        "bundle": attr.string(mandatory = True),  # JSON: host -> {url, sha256, strip_prefix}
        "nightly": attr.string(mandatory = True),  # JSON: host -> [rust-components component]
    },
)

def _tla_impl(rctx):
    host = _host_key(rctx)
    jdk = json.decode(rctx.attr.jdk)[host]
    rctx.download_and_extract(url = jdk["url"], sha256 = jdk["sha256"], stripPrefix = jdk["strip_prefix"], output = "jdk")
    tla = json.decode(rctx.attr.tla2tools)[host]
    rctx.download(url = tla["url"], sha256 = tla["sha256"], output = "tla2tools.jar")
    ap = json.decode(rctx.attr.apalache)[host]
    rctx.download_and_extract(url = ap["url"], sha256 = ap["sha256"], stripPrefix = ap["strip_prefix"], output = "apalache")
    rctx.file("REPO.bazel", "")
    rctx.file("BUILD.bazel", "\n".join([
        "# dev-platform (ADR 0029): TLA+ tools {}, Apalache {}, JDK {} for {}".format(
            rctx.attr.version,
            rctx.attr.apalache_version,
            rctx.attr.jdk_version,
            host,
        ),
        'package(default_visibility = ["//visibility:public"])',
        "",
        'filegroup(name = "java", srcs = ["jdk/bin/java"], data = glob(["jdk/**"], exclude = ["**/* *"]))',
        'filegroup(name = "tla2tools", srcs = ["tla2tools.jar"])',
        'filegroup(name = "apalache", srcs = ["apalache/lib/apalache.jar"], data = glob(["apalache/lib/**"]))',
        "",
    ]))

_tla = repository_rule(
    implementation = _tla_impl,
    attrs = {
        "version": attr.string(mandatory = True),
        "tla2tools": attr.string(mandatory = True),  # JSON: host -> {url, sha256}
        "apalache_version": attr.string(mandatory = True),
        "apalache": attr.string(mandatory = True),  # JSON: host -> {url, sha256, strip_prefix}
        "jdk_version": attr.string(mandatory = True),
        "jdk": attr.string(mandatory = True),  # JSON: host -> {url, sha256, strip_prefix}
    },
)

def _lean_impl(rctx):  # _LEAN_CORE is defined with the Lean packages below
    host = _host_key(rctx)
    src = json.decode(rctx.attr.sources)[host]
    rctx.download_and_extract(url = src["url"], sha256 = src["sha256"], stripPrefix = src["strip_prefix"], output = "lean")
    rctx.file("REPO.bazel", "")
    # Lean reads its core library from the real directory of its binary, never through an action's sandbox, so
    # what that directory holds is what an import can reach: only Init, Std and Lean and the runtime's shared
    # libraries stay. Lake's compiled library moves out to lake/, a declared dependency (:Lake) reached only
    # through LEAN_PATH and the sandbox; the lake tool and Lean's other tool libraries are removed.
    for p in rctx.path("lean/lib/lean").readdir():
        top = p.basename.split(".")[0]
        shared = top.startswith("lib") and not top.startswith("libLake") and (".dylib" in p.basename or ".so" in p.basename)
        if top == "Lake":
            rctx.rename(p, "lake/" + p.basename)
        elif top not in _LEAN_CORE and not shared:
            rctx.delete(p)
    rctx.delete("lean/bin/lake")
    # the checker needs the binary, its shared libraries and the compiled core library; the C toolchain, headers
    # and sources are not used (.ilean files are editor indexes, never read by `lean`)
    rctx.file("BUILD.bazel", "\n".join([
        "# dev-platform (ADR 0029): Lean {} for {}".format(rctx.attr.version, host),
        'package(default_visibility = ["//visibility:public"])',
        "",
        "filegroup(",
        '    name = "lean",',
        '    srcs = ["lean/bin/lean"] + glob(["lean/lib/lean/**"], exclude = ["lean/lib/lean/**/*.ilean"]),',
        ")",
        'exports_files(["lean/bin/lean"])',
        'load("@rules_rust//dev_platform:verify.bzl", "dp_lean_lake", "dp_lean_toolchain")',
        'dp_lean_toolchain(name = "toolchain", lean = "lean/bin/lean", files = ":lean", version = "{}")'.format(rctx.attr.version),
        "# Lake's library (never the lake tool): a module that imports it declares this target",
        'dp_lean_lake(name = "Lake", srcs = glob(["lake/**"], exclude = ["lake/**/*.ilean"]), version = "{}")'.format(rctx.attr.version),
        "",
    ]))

_lean = repository_rule(
    implementation = _lean_impl,
    attrs = {"version": attr.string(mandatory = True), "sources": attr.string(mandatory = True)},
)

def _verus_impl(rctx):
    host = _host_key(rctx)
    src = json.decode(rctx.attr.sources)[host]
    rctx.download_and_extract(url = src["url"], sha256 = src["sha256"], stripPrefix = src["strip_prefix"], output = "verus")
    rctx.file("REPO.bazel", "")
    # the release's build residue (.fingerprint, dep files) is not part of the prover
    rctx.file("BUILD.bazel", "\n".join([
        "# dev-platform (ADR 0029): Verus {} for {}; runs on the release's Rust {}".format(
            rctx.attr.version,
            host,
            rctx.attr.rustc,
        ),
        'package(default_visibility = ["//visibility:public"])',
        "",
        'filegroup(name = "verus", srcs = glob(["verus/**"], exclude = ["verus/.fingerprint/**", "verus/**/*.d", "**/* *"]))',
        'exports_files(["verus/verus", "verus/z3"])',
        "",
    ]))

_verus = repository_rule(
    implementation = _verus_impl,
    attrs = {
        "version": attr.string(mandatory = True),
        "rustc": attr.string(mandatory = True),
        "sources": attr.string(mandatory = True),
    },
)

def _charon_impl(rctx):
    host = _host_key(rctx)
    for name in ("charon", "aeneas"):
        src = json.decode(getattr(rctx.attr, name))[host]
        rctx.download_and_extract(url = src["url"], sha256 = src["sha256"], stripPrefix = src["strip_prefix"], output = name)
    for c in json.decode(rctx.attr.nightly)[host]:
        rctx.download_and_extract(
            url = c["url"],
            sha256 = c["sha256"],
            stripPrefix = "{}/{}".format(c["archive"][:-len(".tar.xz")], c["install"][0]),
            output = "toolchain",
        )
    # the nightly's LLVM is a shared library beside rustc; its rust-objcopy looks for it in the target's lib directory
    triple = _RUST_HOSTS[host][0]
    for f in rctx.path("toolchain/lib").readdir():
        if f.basename.startswith("libLLVM"):
            rctx.symlink(f, "toolchain/lib/rustlib/{}/lib/{}".format(triple, f.basename))
    rctx.file("REPO.bazel", "")
    rctx.file("BUILD.bazel", "\n".join([
        "# dev-platform (ADR 0029): Charon {} with Rust {}, Aeneas {}, for {}".format(
            rctx.attr.version,
            rctx.attr.rust_version,
            rctx.attr.aeneas_version,
            host,
        ),
        'package(default_visibility = ["//visibility:public"])',
        "",
        'filegroup(name = "charon", srcs = ["charon/charon"], data = ["charon/charon-driver"] + glob(["toolchain/**"], exclude = ["**/* *"]))',
        'filegroup(name = "aeneas", srcs = ["aeneas/aeneas"], data = glob(["aeneas/**"], exclude = ["**/* *"]))',
        "",
    ] + _nightly_toolchain(host)))
    # Cargo never executes (ADR 0029): the toolchain's cargo is the release's stub, recording into the launcher's log
    stub = rctx.attr.cargo_stub.replace("__DP_TRIPWIRE_LOG__", rctx.getenv("DEV_PLATFORM_CARGO_TRIPWIRE") or "")
    rctx.file("cargo_stub/cargo", stub, executable = True)

# host -> (Rust triple, shared-library extension, the standard library's link flags), as rules_rust's own toolchains
# triple, dylib extension, stdlib link flags, and whether rust-lld links directly: on Darwin rustc finds the SDK
# itself; on Linux ld.lld has no default search paths or C startup files, so linking goes through the C toolchain,
# as for the release's stable toolchain
_RUST_HOSTS = {
    "darwin-arm64": ("aarch64-apple-darwin", ".dylib", ["-lSystem", "-lresolv"], True),
    "linux-x86_64": ("x86_64-unknown-linux-gnu", ".so", ["-ldl", "-lpthread"], False),
}

def _nightly_toolchain(host):
    """Charon's nightly as a rules_rust toolchain (rustc and the host's standard library, linked with its rust-lld),
    so that a crate's dependencies can be built by the compiler whose metadata Charon's driver reads."""
    triple, dylib, linkflags, direct = _RUST_HOSTS[host]
    lib = "toolchain/lib/rustlib/{}".format(triple)
    return [
        'load("@rules_rust//rust:toolchain.bzl", "rust_stdlib_filegroup", "rust_toolchain")',
        'filegroup(name = "nightly_rustc", srcs = ["toolchain/bin/rustc"])',
        'filegroup(name = "nightly_rustdoc", srcs = ["toolchain/bin/rustdoc"])',
        "filegroup(name = \"nightly_rustc_lib\", srcs = glob({}, allow_empty = True))".format(repr([
            "toolchain/lib/*.dylib*",
            "toolchain/lib/*.so*",
            lib + "/codegen-backends/*",
            lib + "/lib/*.dylib*",
            lib + "/lib/*.so*",
            lib + "/lib/*.rmeta",
        ])),
        "filegroup(name = \"nightly_lld\", srcs = [\"{l}/bin/rust-lld\"], data = glob([\"{l}/bin/gcc-ld/*\"], allow_empty = True))".format(l = lib),
        "rust_stdlib_filegroup(name = \"nightly_std\", srcs = glob({}, exclude = [\"**/libLLVM*\"], allow_empty = True))".format(repr([
            lib + "/lib/*.rlib",
            lib + "/lib/*.rmeta",
            lib + "/lib/*.dylib*",
            lib + "/lib/*.so*",
            lib + "/lib/*.a",
            lib + "/lib/self-contained/**",
        ])),
        "rust_toolchain(",
        '    name = "nightly_toolchain",',
        '    rustc = ":nightly_rustc",',
        '    rust_doc = ":nightly_rustdoc",',
        '    rustc_lib = ":nightly_rustc_lib",',
        '    rust_std = ":nightly_std",',
    ] + ([
        '    linker = ":nightly_lld",',
        '    linker_type = "direct",',
    ] if direct else []) + [
        '    cargo = "cargo_stub/cargo",',
        '    binary_ext = "",',
        '    staticlib_ext = ".a",',
        '    dylib_ext = "{}",'.format(dylib),
        "    stdlib_linkflags = {},".format(repr(linkflags)),
        '    exec_triple = "{}",'.format(triple),
        '    target_triple = "{}",'.format(triple),
        '    channel = "nightly",',
        '    version = "nightly",',
        ")",
        "",
    ]

def _charon_toolchains_impl(rctx):
    # declarations only: resolving them for the stable channel never fetches Charon or its nightly
    lines = ['package(default_visibility = ["//visibility:public"])', ""]
    for host in sorted(_RUST_HOSTS):
        constraints = {
            "darwin-arm64": ["@platforms//os:macos", "@platforms//cpu:aarch64"],
            "linux-x86_64": ["@platforms//os:linux", "@platforms//cpu:x86_64"],
        }[host]
        lines += [
            "toolchain(",
            '    name = "charon_nightly__{}",'.format(host.replace("-", "_")),
            "    exec_compatible_with = {},".format(repr(constraints)),
            "    target_compatible_with = {},".format(repr(constraints)),
            '    target_settings = ["@rules_rust//rust/toolchain/channel:nightly"],',
            '    toolchain = "@{}//:nightly_toolchain",'.format(rctx.attr.charon),
            '    toolchain_type = "@rules_rust//rust:toolchain",',
            ")",
            "",
        ]
    rctx.file("BUILD.bazel", "\n".join(lines))
    rctx.file("REPO.bazel", "")

_charon_toolchains = repository_rule(implementation = _charon_toolchains_impl, attrs = {"charon": attr.string(mandatory = True)})

_charon = repository_rule(
    implementation = _charon_impl,
    attrs = {
        "version": attr.string(mandatory = True),
        "rust_version": attr.string(mandatory = True),
        "charon": attr.string(mandatory = True),
        "nightly": attr.string(mandatory = True),
        "aeneas_version": attr.string(mandatory = True),
        "aeneas": attr.string(mandatory = True),
        "cargo_stub": attr.string(mandatory = True),
    },
)

def _verify_impl(module_ctx):
    kani, tla, lean, verus, charon, lean_package = [], [], [], [], [], []
    for mod in module_ctx.modules:
        if (mod.tags.kani or mod.tags.tla or mod.tags.lean or mod.tags.lean_package or mod.tags.verus or mod.tags.charon) and mod.name != "rules_rust":
            fail("dev-platform: verification toolchains are the release's; module {} may not declare one".format(mod.name))
        kani += mod.tags.kani
        tla += mod.tags.tla
        lean += mod.tags.lean
        lean_package += mod.tags.lean_package
        verus += mod.tags.verus
        charon += mod.tags.charon
    for t in charon:
        _charon(
            name = "dp_charon",
            version = t.version,
            rust_version = t.rust_version,
            charon = t.charon,
            nightly = t.nightly,
            aeneas_version = t.aeneas_version,
            aeneas = t.aeneas,
            cargo_stub = t.cargo_stub,
        )
        _charon_toolchains(name = "dp_charon_toolchains", charon = "dp_charon")
    repos = {}
    for t in lean:
        if t.repo in repos:
            fail("dev-platform: two Lean toolchains named {}".format(t.repo))
        repos[t.repo] = t.version
        _lean(name = t.repo, version = t.version, sources = t.sources)
    for t in lean_package:
        if t.lean not in repos:
            fail("dev-platform: Lean package {} needs the Lean {}, which the release does not declare".format(t.name, t.lean))
        _lean_package(
            name = t.name,
            package = t.package,
            version = t.version,
            urls = t.urls,
            sha256 = t.sha256,
            strip_prefix = t.strip_prefix,
            libs = t.libs,
            deps = t.deps,
            options = t.options,
            lean = t.lean,
            lean_version = repos[t.lean],
        )
    for t in verus:
        _verus(name = "dp_verus", version = t.version, rustc = t.rustc, sources = t.sources)
    if len(kani) > 1 or len(tla) > 1 or len(verus) > 1 or len(charon) > 1:
        fail("dev-platform: one declaration of each verification toolchain (the release's)")
    for t in kani:
        _kani(name = "dp_kani", version = t.version, nightly_version = t.nightly_version, bundle = t.bundle, nightly = t.nightly)
    for t in tla:
        _tla(
            name = "dp_tla",
            version = t.version,
            tla2tools = t.tla2tools,
            apalache_version = t.apalache_version,
            apalache = t.apalache,
            jdk_version = t.jdk_version,
            jdk = t.jdk,
        )
    return module_ctx.extension_metadata(reproducible = True)

verify = module_extension(
    implementation = _verify_impl,
    tag_classes = {
        "kani": tag_class(attrs = {
            "version": attr.string(mandatory = True),
            "nightly_version": attr.string(mandatory = True),
            "bundle": attr.string(mandatory = True),
            "nightly": attr.string(mandatory = True),
        }),
        "lean": tag_class(attrs = {
            "version": attr.string(mandatory = True),
            "sources": attr.string(mandatory = True),
            "repo": attr.string(default = "dp_lean"),
        }),
        "lean_package": tag_class(attrs = {
            "name": attr.string(mandatory = True),
            "package": attr.string(mandatory = True),
            "version": attr.string(mandatory = True),
            # upstream, then the release's retained copy (docs/artifact-retention.md); one digest for both
            "urls": attr.string_list(mandatory = True),
            "sha256": attr.string(mandatory = True),
            "strip_prefix": attr.string(),
            "libs": attr.string_list(mandatory = True),
            "deps": attr.string(mandatory = True),
            "options": attr.string_list(),
            "lean": attr.string(mandatory = True),
        }),
        "charon": tag_class(attrs = {
            "version": attr.string(mandatory = True),
            "rust_version": attr.string(mandatory = True),
            "charon": attr.string(mandatory = True),
            "nightly": attr.string(mandatory = True),
            "aeneas_version": attr.string(mandatory = True),
            "aeneas": attr.string(mandatory = True),
            "cargo_stub": attr.string(mandatory = True),
        }),
        "verus": tag_class(attrs = {
            "version": attr.string(mandatory = True),
            "rustc": attr.string(mandatory = True),
            "sources": attr.string(mandatory = True),
        }),
        "tla": tag_class(attrs = {
            "version": attr.string(mandatory = True),
            "tla2tools": attr.string(mandatory = True),
            "apalache_version": attr.string(mandatory = True),
            "apalache": attr.string(mandatory = True),
            "jdk_version": attr.string(mandatory = True),
            "jdk": attr.string(mandatory = True),
        }),
    },
)

# ---------------------------------------------------------------------------------------------------- Kani

def _kani_test_impl(ctx):
    root = ctx.file.crate_root
    driver = ctx.attr._kani[DefaultInfo].files.to_list()[0]
    # the crate is copied into the test's scratch directory with its package-relative layout, so module paths
    # resolve as they do in the build; Kani's artifacts stay there
    pkg = ctx.label.package + "/" if ctx.label.package else ""
    copies = []
    for f in ctx.files.srcs:
        rel = f.short_path[len(pkg):] if f.short_path.startswith(pkg) else f.basename
        copies.append('mkdir -p "$W/$(dirname {rel})" && cp "$R/{src}" "$W/{rel}"'.format(rel = rel, src = f.short_path))
    root_rel = root.short_path[len(pkg):] if root.short_path.startswith(pkg) else root.basename
    args = ["--harness={}".format(h) for h in ctx.attr.harnesses] + (["--exact"] if ctx.attr.harnesses else [])
    args += ctx.attr.kani_flags
    lines = [
        "#!/bin/bash",
        "# dev-platform (ADR 0029): Kani, standalone; Cargo never runs",
        "set -uo pipefail",
        'R="${RUNFILES_DIR:-$0.runfiles}/_main"',
        'K="$(cd "$R/{}" && pwd)"'.format(_runfiles_dir(driver)),
        'W="${TEST_TMPDIR:-$(mktemp -d)}/crate"',
        'rm -rf "$W" && mkdir -p "$W"',
    ] + copies + [
        'cd "$W"',
        'export PATH="$K/bin:$K/toolchain/bin:/usr/bin:/bin"',
        'export RUSTFLAGS="--edition={}"'.format(ctx.attr.edition),
        'unset CARGO CARGO_HOME RUSTUP_HOME RUSTUP_TOOLCHAIN',
        '"$K/bin/kani-driver" {} {} > kani.log 2>&1'.format(root_rel, " ".join(args)),
        "code=$?",
        "cat kani.log",
        'ok=$(grep -c "^VERIFICATION:- SUCCESSFUL" kani.log)',
        'failed=$(grep -c "^VERIFICATION:- FAILED" kani.log)',
    ]
    if ctx.attr.must_fail:
        lines += [
            'if [ "$code" -ne 0 ] && [ "$failed" -ge 1 ]; then',
            '  echo "dev-platform kani: rejected as expected ($failed failing harness(es))"; exit 0',
            "fi",
            'echo "dev-platform kani: expected a failing harness, got exit $code with $ok verified"; exit 1',
        ]
    else:
        missing = " ".join(ctx.attr.harnesses)
        lines += [
            'if [ "$code" -ne 0 ] || [ "$failed" -ne 0 ] || [ "$ok" -eq 0 ]; then',
            '  echo "dev-platform kani: not verified (exit $code, $failed failed)"; exit 1',
            "fi",
            "for h in {}; do".format(missing),
            '  grep -qE "^Checking harness (.*::)?$h\\.\\.\\.$" kani.log || { echo "dev-platform kani: harness $h was not checked"; exit 1; }',
            "done",
            'echo "dev-platform kani: $ok harness(es) verified"',
        ]
    script = ctx.actions.declare_file(ctx.label.name + ".sh")
    ctx.actions.write(script, "\n".join(lines) + "\n", is_executable = True)
    runfiles = ctx.runfiles(files = ctx.files.srcs + [root]).merge(ctx.attr._kani[DefaultInfo].default_runfiles)
    return [DefaultInfo(executable = script, runfiles = runfiles)]

def _runfiles_dir(f):
    # ../dp_kani+/bin/kani-driver -> ../dp_kani+
    return f.short_path.rsplit("/bin/", 1)[0]

dp_kani_test = rule(
    implementation = _kani_test_impl,
    test = True,
    attrs = {
        "srcs": attr.label_list(allow_files = [".rs"], mandatory = True),
        "crate_root": attr.label(allow_single_file = [".rs"], mandatory = True),
        "harnesses": attr.string_list(doc = "harnesses that must be checked and verified (all, if empty)"),
        "must_fail": attr.bool(doc = "a negative control: Kani must report a failing harness"),
        "edition": attr.string(default = "2021", values = ["2015", "2018", "2021", "2024"]),
        "kani_flags": attr.string_list(),
        "_kani": attr.label(default = _KANI),
    },
)

# ---------------------------------------------------------------------------------------------------- TLA+

_JAVA = "@dp_tla//:java"
_TLA2TOOLS = "@dp_tla//:tla2tools"
_APALACHE = "@dp_tla//:apalache"

# TLC's exit codes for a property violation (assumption, deadlock, safety, liveness, Assert); any other non-zero code
# is an error (parse, semantic, configuration), never accepted as a negative control's success
_TLC_VIOLATIONS = "10 11 12 13 14"

def _repo_dir(f):
    # ../dp_tla+/jdk/bin/java -> ../dp_tla+
    return f.short_path.split("/")[0] + "/" + f.short_path.split("/")[1] if f.short_path.startswith("../") else ""

def _tla_prelude(ctx, files):
    java = ctx.attr._java[DefaultInfo].files.to_list()[0]
    pkg = ctx.label.package + "/" if ctx.label.package else ""
    lines = [
        "#!/bin/bash",
        "# dev-platform (ADR 0029): the release's TLA+ tools on the release's JDK",
        "set -uo pipefail",
        'R="${RUNFILES_DIR:-$0.runfiles}/_main"',
        'T="$(cd "$R/{}" && pwd)"'.format(_repo_dir(java)),
        'W="${TEST_TMPDIR:-$(mktemp -d)}/tla"',
        'rm -rf "$W" && mkdir -p "$W/tmp"',
    ]
    for f in files:
        rel = f.short_path[len(pkg):] if f.short_path.startswith(pkg) else f.basename
        lines.append('cp "$R/{}" "$W/{}"'.format(f.short_path, rel.split("/")[-1]))
    lines += [
        'cd "$W"',
        'JAVA=("$T/jdk/bin/java" -Djava.io.tmpdir="$W/tmp" -XX:+UseParallelGC)',
    ]
    return lines

def _tla_runfiles(ctx, files):
    rf = ctx.runfiles(files = files)
    for t in (ctx.attr._java, ctx.attr._tla2tools, ctx.attr._apalache):
        rf = rf.merge(ctx.runfiles(transitive_files = t[DefaultInfo].files)).merge(t[DefaultInfo].default_runfiles)
    return rf

_TLA_TOOLS = {
    "_java": attr.label(default = _JAVA),
    "_tla2tools": attr.label(default = _TLA2TOOLS),
    "_apalache": attr.label(default = _APALACHE),
}

def _tlc_test_impl(ctx):
    files = [ctx.file.spec, ctx.file.config] + ctx.files.deps
    module = ctx.file.spec.basename[:-len(".tla")]
    lines = _tla_prelude(ctx, files) + [
        '"${{JAVA[@]}}" -cp "$T/tla2tools.jar" tlc2.TLC -workers {} -metadir "$W/states" -config {} {} > tlc.log 2>&1'.format(
            ctx.attr.workers,
            ctx.file.config.basename,
            module,
        ),
        "code=$?",
        "cat tlc.log",
    ]
    if ctx.attr.must_fail:
        lines += [
            'for v in {}; do [ "$code" -eq "$v" ] && {{ echo "dev-platform tlc: violation found as expected (exit $code)"; exit 0; }}; done'.format(_TLC_VIOLATIONS),
            'echo "dev-platform tlc: expected a property violation (exit 10-14), got exit $code"; exit 1',
        ]
    else:
        lines += [
            'if [ "$code" -ne 0 ] || ! grep -q "^Model checking completed. No error has been found" tlc.log; then',
            '  echo "dev-platform tlc: not verified (exit $code)"; exit 1',
            "fi",
            'echo "dev-platform tlc: no error found"',
        ]
    script = ctx.actions.declare_file(ctx.label.name + ".sh")
    ctx.actions.write(script, "\n".join(lines) + "\n", is_executable = True)
    return [DefaultInfo(executable = script, runfiles = _tla_runfiles(ctx, files))]

dp_tlc_test = rule(
    implementation = _tlc_test_impl,
    test = True,
    doc = "TLC model-checks `spec` with `config`; `must_fail`: a negative control, a property must be violated.",
    attrs = dict({
        "spec": attr.label(allow_single_file = [".tla"], mandatory = True),
        "config": attr.label(allow_single_file = [".cfg"], mandatory = True),
        "deps": attr.label_list(allow_files = [".tla"], doc = "modules the spec extends or instantiates"),
        "workers": attr.int(default = 1),
        "must_fail": attr.bool(),
    }, **_TLA_TOOLS),
)

def _apalache_test_impl(ctx):
    files = [ctx.file.spec] + ctx.files.deps
    args = ["check", "--out-dir=$W/out", "--init=" + ctx.attr.init, "--next=" + ctx.attr.next]
    args += ["--length={}".format(ctx.attr.length)]
    if ctx.attr.inv:
        args.append("--inv=" + ",".join(ctx.attr.inv))
    if ctx.file.config:
        files.append(ctx.file.config)
        args.append("--config=" + ctx.file.config.basename)
    args.append(ctx.file.spec.basename)
    lines = _tla_prelude(ctx, files) + [
        '"${{JAVA[@]}}" -Xmx4096m -jar "$T/apalache/lib/apalache.jar" {} > apalache.log 2>&1'.format(" ".join(args)),
        "code=$?",
        "cat apalache.log",
    ]
    if ctx.attr.must_fail:
        lines += [
            'if [ "$code" -eq 12 ] && grep -q "Found 1 error\\|Found [0-9]* error" apalache.log; then',
            '  echo "dev-platform apalache: counterexample found as expected"; exit 0',
            "fi",
            'echo "dev-platform apalache: expected a counterexample (exit 12), got exit $code"; exit 1',
        ]
    else:
        lines += [
            'if [ "$code" -ne 0 ] || ! grep -q "The outcome is: NoError" apalache.log; then',
            '  echo "dev-platform apalache: not verified (exit $code)"; exit 1',
            "fi",
            'echo "dev-platform apalache: no error found"',
        ]
    script = ctx.actions.declare_file(ctx.label.name + ".sh")
    ctx.actions.write(script, "\n".join(lines) + "\n", is_executable = True)
    return [DefaultInfo(executable = script, runfiles = _tla_runfiles(ctx, files))]

dp_apalache_test = rule(
    implementation = _apalache_test_impl,
    test = True,
    doc = "Apalache bounded-checks `spec`; `must_fail`: a negative control, a counterexample must be found.",
    attrs = dict({
        "spec": attr.label(allow_single_file = [".tla"], mandatory = True),
        "deps": attr.label_list(allow_files = [".tla"]),
        "config": attr.label(allow_single_file = [".cfg"]),
        "init": attr.string(default = "Init"),
        "next": attr.string(default = "Next"),
        "inv": attr.string_list(),
        "length": attr.int(default = 10),
        "must_fail": attr.bool(),
    }, **_TLA_TOOLS),
)

def _tla_tool_impl(ctx):
    java = ctx.attr._java[DefaultInfo].files.to_list()[0]
    main = {
        "tlc": '-cp "$T/tla2tools.jar" tlc2.TLC',
        "sany": '-cp "$T/tla2tools.jar" tla2sany.SANY',
        "apalache": '-Xmx4096m -jar "$T/apalache/lib/apalache.jar"',
    }[ctx.attr.tool]
    lines = [
        "#!/bin/bash",
        "# dev-platform (ADR 0029): {} from the release's TLA+ tools on the release's JDK".format(ctx.attr.tool),
        "set -euo pipefail",
        'if [ -n "${RUNFILES_DIR:-}" ]; then R="$RUNFILES_DIR/_main"; else R="$0.runfiles/_main"; fi',
        'T="$(cd "$R/{}" && pwd)"'.format(_repo_dir(java)),
        'exec "$T/jdk/bin/java" -XX:+UseParallelGC {} "$@"'.format(main),
    ]
    script = ctx.actions.declare_file(ctx.label.name)
    ctx.actions.write(script, "\n".join(lines) + "\n", is_executable = True)
    return [DefaultInfo(executable = script, runfiles = _tla_runfiles(ctx, []))]

dp_tla_tool = rule(
    implementation = _tla_tool_impl,
    executable = True,
    doc = "`tlc`, `sany` or `apalache` as a runnable target, for tests that drive the tools themselves.",
    attrs = dict({"tool": attr.string(mandatory = True, values = ["tlc", "sany", "apalache"])}, **_TLA_TOOLS),
)

# ---------------------------------------------------------------------------------------------------- Lean

LeanInfo = provider(
    doc = "Compiled Lean modules of one library and its dependencies.",
    fields = {
        "oleans": "depset of every compiled module's files (.olean and, for the module system, its parts), and of a " +
                  "stamp for each consumer check they passed: whoever reads the modules waits for the checks",
        "exported": "depset of the files an importer may read: `oleans` without what sealed libraries withhold",
        "withheld": "depset of (module, olean, private: its files that only a granted importer may read), of sealed libraries",
        "consumer_checks": "depset of the LeanConsumerCheckInfo that every library depending on this one must pass",
        "rejected": "whether this is a negative control, which its consumer checks had to reject",
        "roots": "depset of LEAN_PATH roots (exec paths) holding them",
        "modules": "the module names this library defines",
        "lean_version": "the version of the Lean that compiled them",
        "project_modules": "depset of the modules, of this library and its dependencies, that are not a release package's",
    },
)

LeanConsumerCheckInfo = provider(
    doc = "A check that a library carries and that every library depending on it must pass.",
    fields = {
        "label": "the check's label",
        "module": "the Lean module that defines the command",
        "command": "the command: it takes the names of the modules to check and ends with the line `consumer: ok`",
        "oleans": "depset of the compiled files of that module and its imports",
        "roots": "depset of LEAN_PATH roots holding them",
        "lean_version": "the version of the Lean that compiled them",
    },
)

LeanToolchainInfo = provider(
    doc = "One of the release's pinned Lean toolchains.",
    fields = {"lean": "the lean binary", "files": "depset of its files", "version": "its version"},
)

# Canonical names start with the module whose extension made the repository. This file's own module is the release's
# overlay, so a project's extension of the same name does not match.
_RELEASE_REPOS = Label("//dev_platform:verify.bzl").workspace_name + "+verify+"

def _release_lean_repo(label, what):
    # the release's Lean repositories only ("<rules_rust>+verify+dp_lean[_M_m]"): a Lean a project declared would carry
    # a self-declared version past the same-Lean check
    repo = label.workspace_name
    if repo != _RELEASE_REPOS + "dp_lean" and not repo.startswith(_RELEASE_REPOS + "dp_lean_"):
        fail("dev-platform: {} {}; only the release's Lean repositories may (ADR 0029)".format(label, what))

def _lean_toolchain_impl(ctx):
    _release_lean_repo(ctx.label, "declares a Lean")
    return [LeanToolchainInfo(lean = ctx.file.lean, files = depset(ctx.files.files), version = ctx.attr.version)]

dp_lean_toolchain = rule(
    implementation = _lean_toolchain_impl,
    doc = "Declared by the release's Lean repositories (@dp_lean, @dp_lean_<major>_<minor>); not for projects.",
    attrs = {
        "lean": attr.label(allow_single_file = True, mandatory = True),
        "files": attr.label(mandatory = True),
        "version": attr.string(mandatory = True),
    },
)

# a module of the module system (`module` header) compiles to these parts, all of which an importer may read
def _module_parts(lean):
    parts = [".olean", ".olean.server", ".olean.private", ".ir"]

    # Lean 4.31 does not write it, 4.35 does: without it, code that a definition's compilation split off is not found
    return parts + ([".ir.sig"] if int(lean.version.split(".")[1]) >= 35 else [])

def _module_path(module):
    return module.replace(".", "/")

# Actions with their own environment do not get the launcher's tripwire PATH: they put a recording `cargo` and
# `rustup` first on PATH themselves, and fail if either ran (Lean can run processes while elaborating).
_TRAP_SET = """T_DP="$(mktemp -d)"; mkdir -p "$T_DP/trap"
for c in cargo rustup; do printf '#!/bin/sh\\necho "$0 $*" >> "%s/cargo-attempted"\\nexit 97\\n' "$T_DP" > "$T_DP/trap/$c"; chmod +x "$T_DP/trap/$c"; done
export PATH="$T_DP/trap:/usr/bin:/bin"; unset CARGO CARGO_HOME RUSTUP_HOME RUSTUP_TOOLCHAIN
trap 'rm -rf "$T_DP"' EXIT
"""
_TRAP_CHECK = """if [ -e "$T_DP/cargo-attempted" ]; then
    echo "dev-platform: Cargo execution was attempted and refused:" >&2; cat "$T_DP/cargo-attempted" >&2; exit 1
fi
"""

# Lean runs code while it elaborates (#eval, tactics, macros): its actions have no network, and the launcher runs
# them sandboxed (only declared inputs at their exec paths, which is all LEAN_PATH names)
_LEAN_EXEC = {"block-network": ""}

# options that would let a `sorry` through or skip the kernel's check
_LEAN_DENIED_OPTIONS = ("warningAsError", "debug.")

def _lean_options(label, options):
    for o in options:
        name = o.split("=", 1)[0].strip()
        for d in _LEAN_DENIED_OPTIONS:
            if name == d or (d.endswith(".") and name.startswith(d)):
                fail("{}: the Lean option {} is not allowed: it weakens the check (ADR 0029)".format(label, name))
    return options

def _same_lean(label, lean, deps):
    for d in deps:
        if d[LeanInfo].lean_version != lean.version:
            fail("{}: {} was compiled by Lean {}, this target uses Lean {}".format(
                label,
                d.label,
                d[LeanInfo].lean_version,
                lean.version,
            ))

# A resource set takes no parameter, so there is one size. It is more than half of what Bazel gives local actions on a
# 48 GB machine (two thirds of its memory). A machine with less than this still runs the action, but nothing beside it.
def _lean_heavy_resources(_os, _inputs):
    return {"cpu": 1, "memory": 20000}

def _lean_compile(ctx, lean, src, module, module_system, outs, inputs, lean_path, options, warnings_as_errors, data = [], heavy = False, exported_only = {}):
    """One module, checked by `lean` from a private copy laid out by module name: Lean resolves symlinks and
    insists the source lies under its root, which the sandbox's symlinked inputs do not. Only the declared
    imports' compiled files are inputs, so an undeclared import fails."""
    flags = ["-DwarningAsError=true"] if warnings_as_errors else []
    flags += ["-D" + o for o in options]  # checked by _lean_options
    # Lean 4.31 reads the parts it finds. 4.35 asks for every part it expects, unless a setup file says which to read
    setup = []
    if exported_only and int(lean.version.split(".")[1]) >= 35:
        setup = [ctx.actions.declare_file(outs[0].basename + ".setup.json", sibling = outs[0])]
        ctx.actions.write(setup[0], json.encode({
            "name": module,
            "isModule": module_system,
            "importArts": {m: [[olean.path]] for m, olean in exported_only.items()},
            "dynlibs": [],
            "plugins": [],
            "options": {},
        }))
        flags += ["--setup=" + setup[0].path]
    # a module that is (not) in the module system writes (only) the parts declared for it
    check = ('if [ -e "$O.server" ]; then echo "dev-platform: {} uses the module system; declare it" >&2; exit 1; fi; '
             .format(module)) if not module_system else ""
    # a part the rules do not know would be dropped by the sandbox, and missed only by whoever needs it
    known = [o.path for o in outs + setup]
    check += ('for f in "${{O%.olean}}".*; do case " {} " in *" $f "*) ;; *.src) ;; *) echo "dev-platform: Lean {} wrote $f for {}, ' +
              'which the rules do not pass on" >&2; exit 1;; esac; done; ').format(" ".join(known), lean.version, module)
    # files the module reads at elaboration (include_str), laid out as in its package: "<copy>=<path in package>"
    root = src.path[:-len(_module_path(module) + ".lean")]
    staged = ["{}={}".format(f.path, f.path[len(root):]) for f in data if f.path.startswith(root)]
    ctx.actions.run_shell(
        command = _TRAP_SET + 'set -eu; O="$3"; stage="$3.src"; rm -rf "$stage"; mkdir -p "$(dirname "$stage/$4")"; ' +
                  'cp "$2" "$stage/$4"; L="$1"; shift 4; ' +
                  'while [ "$1" != "--" ]; do d="$stage/${1#*=}"; mkdir -p "$(dirname "$d")"; cp "${1%%=*}" "$d"; shift; done; ' +
                  'shift; "$L" "$@"; rm -rf "$stage"; ' + check + "\n" + _TRAP_CHECK,
        arguments = [lean.lean.path, src.path, outs[0].path, _module_path(module) + ".lean"] + staged + ["--"] + flags +
                    ["--root=" + outs[0].path + ".src", "-o", outs[0].path, outs[0].path + ".src/" + _module_path(module) + ".lean"],
        inputs = depset([src] + data + setup, transitive = [inputs, lean.files]),
        tools = [lean.lean],
        outputs = outs,
        env = {"LEAN_PATH": ":".join(lean_path)},
        execution_requirements = _LEAN_EXEC,
        resource_set = _lean_heavy_resources if heavy else None,
        mnemonic = "DpLeanCheck",
        progress_message = "Checking Lean module {} (Lean {})".format(module, lean.version),
    )

def _module_outputs(ctx, lean, prefix, module, module_system):
    base = "{}/{}".format(prefix, _module_path(module))
    return [ctx.actions.declare_file(base + ext) for ext in (_module_parts(lean) if module_system else [".olean"])]

def _closure(module, graph, memo):
    # transitive imports within the library, iteratively (Starlark has no recursion)
    if module in memo:
        return memo[module]
    seen, stack = {}, list(graph[module])
    for _ in range(len(graph) * len(graph) + 1):
        if not stack:
            break
        m = stack.pop()
        if m in seen:
            continue
        seen[m] = True
        stack.extend(graph[m])
    memo[module] = seen.keys()
    return memo[module]

def _sealed_module(module, outs):
    return struct(module = module, olean = outs[0], private = tuple(outs[1:]))

def _withheld(ctx, graph, outs):
    """The sealed modules this library's modules import, itself included: module -> struct(olean, private). Checks what
    the library declares about them."""
    native, sealed = ctx.attr.module_system, ctx.attr.sealed
    for m in graph:
        if sealed and m not in native:
            fail("module {} is not in module_system: only the module system has private parts to seal".format(m))
    withheld = depset(transitive = [d[LeanInfo].withheld for d in ctx.attr.deps])
    if len(native) < len(graph) and withheld:
        fail("{} depends on the sealed module {} and has modules outside the module system, which Lean gives every part of an import: name the dependency in unsealed_deps".format(
            ctx.label,
            withheld.to_list()[0].module,
        ))
    if native and ctx.attr.unsealed_deps:
        fail("{} has modules in module_system and unsealed_deps: such a module names what it reads in import_all".format(ctx.label))
    parts = {w.module: w for w in withheld.to_list()}
    if sealed:
        parts.update({m: _sealed_module(m, outs[m]) for m in graph})
    for m, targets in ctx.attr.import_all.items():
        if m not in native:
            fail("import_all names {}, which is not a module of this library in module_system".format(m))
        for t in targets:
            if t not in parts:
                fail("import_all grants {} the module {}, which is not a sealed module of this library or its deps".format(m, t))
            if t in graph and t not in graph[m]:
                fail("import_all grants {} the module {}, which it does not import".format(m, t))
    return parts

# $1 lean, $2 program, $3 stamp, $4 the declarations a negative control must have rejected ("" for any other library).
# A control passes only if exactly those, and constants Lean derived from them (`<declaration>.*`), were rejected and
# nothing else was wrong. The stamp says the same whatever the check printed, so a new pass re-runs no importer.
_LEAN_CONSUMER_CHECK = """set -eu
rc=0; "$1" -DwarningAsError=true "$2" > "$3.out" 2>&1 || rc=$?
refuse() { echo "dev-platform: $1" >&2; cat "$3.out" >&2; exit 1; }
if [ "$rc" -ge 128 ]; then refuse "Lean was ended by signal $((rc - 128))" "" "$3"; fi
if [ -z "$4" ]; then
  if [ "$rc" -ne 0 ] || ! grep -qx "consumer: ok" "$3.out"; then refuse "the consumer check did not pass" "" "$3"; fi
else
  sed -n 's/^consumer: REJECTED \\([^ ]*\\).*/\\1/p' "$3.out" > "$3.rejected"
  exact=1; if [ "$rc" -eq 0 ] || grep -q "^consumer: FAIL" "$3.out"; then exact=0; fi
  for want in $4; do grep -qxF "$want" "$3.rejected" || exact=0; done
  while read -r got; do
    hit=0; for want in $4; do case "$got" in "$want"|"$want".*) hit=1;; esac; done
    [ "$hit" -eq 1 ] || exact=0
  done < "$3.rejected"
  if [ "$exact" -eq 0 ]; then refuse "the consumer check did not reject this negative control for exactly: $4" "" "$3"; fi
fi
rm -f "$3.out" "$3.rejected"; echo checked > "$3"
"""

def _consumer_checks(ctx, lean, deps, graph, files, root):
    """Runs every check this library carries or inherits over its modules. Returns the checks and their stamps."""
    checks = depset(
        [c[LeanConsumerCheckInfo] for c in ctx.attr.consumer_checks],
        transitive = [d[LeanInfo].consumer_checks for d in deps],
    )
    rejects = ctx.attr.consumer_check_rejects
    by_label = {} if ctx.attr.unsealed_deps or not graph else {str(c.label): c for c in checks.to_list()}
    if rejects and not (by_label and ctx.attr.testonly):
        fail("consumer_check_rejects is for a testonly negative control that a consumer check reaches")
    if ctx.attr.consumer_checks and not ctx.attr.sealed:
        fail("consumer_checks is for a sealed library: an importer of any other reads everything")
    stamps = []
    for label in sorted(by_label):
        check = by_label[label]
        if check.lean_version != lean.version:
            fail("{}: the consumer check {} was compiled by Lean {}, this library by Lean {}".format(
                ctx.label,
                label,
                check.lean_version,
                lean.version,
            ))
        base = "{}.consumer_checks/{}".format(ctx.label.name, len(stamps))
        program = ctx.actions.declare_file(base + ".lean")
        ctx.actions.write(program, "".join(["import {}\n".format(m) for m in [check.module] + sorted(graph)]) +
                                   "{} {}\n".format(check.command, " ".join(sorted(graph))))
        stamp = ctx.actions.declare_file(base + ".checked")
        ctx.actions.run_shell(
            command = _TRAP_SET + _LEAN_CONSUMER_CHECK + _TRAP_CHECK,
            arguments = [lean.lean.path, program.path, stamp.path, " ".join(rejects)],
            inputs = depset([program] + files, transitive = [lean.files, check.oleans] + [d[LeanInfo].oleans for d in deps]),
            tools = [lean.lean],
            outputs = [stamp],
            env = {"LEAN_PATH": ":".join(depset(
                [root],
                transitive = [check.roots] + [d[LeanInfo].roots for d in deps],
            ).to_list())},
            execution_requirements = _LEAN_EXEC,
            mnemonic = "DpLeanConsumerCheck",
            progress_message = "Checking what the modules of %{label} use (" + label + ")",
        )
        stamps.append(stamp)
    return checks, stamps

def _lean_library_impl(ctx):
    lean, graph = ctx.attr.lean[LeanToolchainInfo], ctx.attr.modules
    deps = ctx.attr.deps + ctx.attr.unsealed_deps
    _same_lean(ctx.label, lean, deps)
    for d in deps:
        if d[LeanInfo].rejected:
            fail("{} is a negative control of a consumer check: no library may depend on it".format(d.label))
    base = ctx.label.package + "/" if ctx.label.package else ""
    prefix = base + ctx.attr.src_root + "/" if ctx.attr.src_root else base
    srcs = {}
    for f in ctx.files.srcs:
        path = f.short_path.split("/", 2)[2] if f.short_path.startswith("../") else f.short_path  # ../<repository>/<path>
        if not path.startswith(prefix) or not path.endswith(".lean"):
            fail("source {} is not a .lean file under {}".format(f.short_path, prefix))
        srcs[path[len(prefix):-len(".lean")].replace("/", ".")] = f
    for m in graph:
        if m not in srcs:
            fail("module {} has no source file".format(m))
        for d in graph[m]:
            if d not in graph:
                fail("module {} imports {}, which is not a module of this library".format(m, d))
    for m in srcs:
        if m not in graph:
            fail("the source of module {} is not listed in modules".format(m))
    for m in ctx.attr.module_system:
        if m not in graph:
            fail("module_system names {}, which is not a module of this library".format(m))
    for m in ctx.attr.heavy_modules:
        if m not in graph:
            fail("heavy_modules names {}, which is not a module of this library".format(m))
    readable = depset(transitive = [d[LeanInfo].exported for d in ctx.attr.deps] +
                                   [d[LeanInfo].oleans for d in ctx.attr.unsealed_deps])
    dep_roots = depset(transitive = [d[LeanInfo].roots for d in deps])
    out_dir = "_lean/" + (ctx.attr.out_dir or ctx.label.name)
    outs = {m: _module_outputs(ctx, lean, out_dir, m, m in ctx.attr.module_system) for m in graph}
    exported = {m: outs[m][:1] if ctx.attr.sealed else outs[m] for m in graph}
    withheld = _withheld(ctx, graph, outs)
    root, memo = None, {}
    for m in graph:
        if root == None:
            root = outs[m][0].path[:-len(_module_path(m) + ".olean")].rstrip("/")
        within, granted = _closure(m, graph, memo), ctx.attr.import_all.get(m, [])
        imports = [f for d in within for f in exported[d]] + [f for t in granted for f in withheld[t].private]
        _lean_compile(
            ctx,
            lean,
            srcs[m],
            m,
            m in ctx.attr.module_system,
            outs[m],
            depset(imports, transitive = [readable]),
            depset([root], transitive = [dep_roots]).to_list(),
            _lean_options(ctx.label, ctx.attr.options),
            True,
            heavy = m in ctx.attr.heavy_modules,
            exported_only = {
                d: w.olean
                for d, w in withheld.items()
                if d not in granted and (d not in graph or d in within)
            },
        )
    files = [f for m in graph for f in outs[m]]
    checks, stamps = _consumer_checks(ctx, lean, deps, graph, files, root)
    files = files + stamps
    return [
        DefaultInfo(files = depset(files)),
        LeanInfo(
            oleans = depset(files, transitive = [d[LeanInfo].oleans for d in deps]),
            exported = depset(
                [f for m in graph for f in exported[m]] + stamps,
                transitive = [d[LeanInfo].exported for d in deps],
            ),
            withheld = depset(
                [_sealed_module(m, outs[m]) for m in graph] if ctx.attr.sealed else [],
                transitive = [d[LeanInfo].withheld for d in deps],
            ),
            consumer_checks = checks,
            rejected = bool(ctx.attr.consumer_check_rejects),
            roots = depset([root] if root else [], transitive = [dep_roots]),
            modules = graph.keys(),
            lean_version = lean.version,
            project_modules = depset(graph.keys(), transitive = [d[LeanInfo].project_modules for d in deps]),
        ),
    ]

_LEAN_ATTR = {
    "lean": attr.label(
        default = "@dp_lean//:toolchain",
        providers = [LeanToolchainInfo],
        cfg = "exec",
        doc = "the release's Lean to use: @dp_lean//:toolchain (the default) or another pinned one",
    ),
}

dp_lean_library = rule(
    implementation = _lean_library_impl,
    doc = """Checks Lean modules with the release's Lean, one action per module, warnings as errors (a `sorry` fails).
`modules` maps each module name to the modules of this library it imports; `module_system` names the modules
with a `module` header. Dependencies (other libraries, the release's Lean packages such as
`@dp_leanpkg_mathlib//:Mathlib`) must be compiled by the same Lean.""",
    attrs = dict({
        "srcs": attr.label_list(allow_files = [".lean"], mandatory = True),
        "src_root": attr.string(doc = "directory, relative to the package, that module names are relative to"),
        "modules": attr.string_list_dict(mandatory = True),
        "module_system": attr.string_list(),
        "heavy_modules": attr.string_list(
            doc = "modules whose check takes many gigabytes (large kernel computations): Bazel reserves 20 GB for each, " +
                  "so that on most machines no two run side by side",
        ),
        "sealed": attr.bool(
            doc = "importers, in this library and in others, read each module's exported view only: no proof, private " +
                  "declaration or unexposed body. Every module must be in module_system",
        ),
        "import_all": attr.string_list_dict(
            doc = "module -> the sealed modules it may `import all`, which gives it their private parts",
        ),
        "consumer_checks": attr.label_list(
            providers = [LeanConsumerCheckInfo],
            doc = "checks (dp_lean_consumer_check) that this sealed library, and every library that depends on it, directly " +
                  "or not, must pass. A library that reads it through unsealed_deps is not checked",
        ),
        "consumer_check_rejects": attr.string_list(
            doc = "a testonly negative control: the declarations its consumer checks must reject, exactly. No library may " +
                  "depend on it",
        ),
        "out_dir": attr.string(
            doc = "directory for the compiled files, by default the target's name. Lean looks for `A.B` and `A.C` in one " +
                  "place, so libraries of one package that share a top-level name `A` name the same directory",
        ),
        "options": attr.string_list(doc = "Lean options, `name=value`"),
        "deps": attr.label_list(providers = [LeanInfo]),
        "unsealed_deps": attr.label_list(
            providers = [LeanInfo],
            doc = "dependencies read in full although they, or libraries below them, are sealed: only for a library outside " +
                  "the module system, whose modules Lean always gives every part of an import",
        ),
    }, **_LEAN_ATTR),
)

def _lean_consumer_check_rule_impl(ctx):
    lean = ctx.attr.lean[LeanToolchainInfo]
    _same_lean(ctx.label, lean, ctx.attr.deps)
    oleans = depset(transitive = [d[LeanInfo].oleans for d in ctx.attr.deps])
    return [
        DefaultInfo(files = oleans),
        LeanConsumerCheckInfo(
            label = ctx.label,
            module = ctx.attr.module,
            command = ctx.attr.command,
            oleans = oleans,
            roots = depset(transitive = [d[LeanInfo].roots for d in ctx.attr.deps]),
            lean_version = lean.version,
        ),
    ]

dp_lean_consumer_check = rule(
    implementation = _lean_consumer_check_rule_impl,
    doc = """A check that a sealed library carries (`consumer_checks`) and that runs over every library depending on it.

`module` defines the Lean command `command`. The command gets the names of a library's modules, reads them in full, prints
`consumer: REJECTED <declaration> <why>` for each declaration it refuses and `consumer: FAIL <why>` for any other problem,
and then fails; if there is none, it prints `consumer: ok`.""",
    attrs = dict({
        "module": attr.string(mandatory = True),
        "command": attr.string(mandatory = True),
        "deps": attr.label_list(providers = [LeanInfo], mandatory = True),
    }, **_LEAN_ATTR),
)

def _lean_module_impl(ctx):
    lean = ctx.attr.lean[LeanToolchainInfo]
    _same_lean(ctx.label, lean, ctx.attr.deps)
    module = ctx.label.name
    outs = _module_outputs(ctx, lean, "lib", module, ctx.attr.module_system)
    root = outs[0].path[:-len(_module_path(module) + ".olean")].rstrip("/")
    dep_oleans = depset(transitive = [d[LeanInfo].oleans for d in ctx.attr.deps])
    dep_roots = depset(transitive = [d[LeanInfo].roots for d in ctx.attr.deps])
    _lean_compile(
        ctx,
        lean,
        ctx.file.src,
        module,
        ctx.attr.module_system,
        outs,
        dep_oleans,
        [root] + dep_roots.to_list(),
        _lean_options(ctx.label, ctx.attr.options),
        False,
        ctx.files.data,
    )
    return [
        DefaultInfo(files = depset(outs)),
        LeanInfo(
            oleans = depset(outs, transitive = [dep_oleans]),
            # in full: a package's tactics and macros run in the importer
            exported = depset(outs, transitive = [dep_oleans]),
            withheld = depset(),
            consumer_checks = depset(),
            rejected = False,
            roots = depset([root], transitive = [dep_roots]),
            modules = [module],
            lean_version = lean.version,
            project_modules = depset(
                [] if ctx.label.workspace_name.startswith(_RELEASE_REPOS + "dp_leanpkg_") else [module],
                transitive = [d[LeanInfo].project_modules for d in ctx.attr.deps],
            ),
        ),
    ]

dp_lean_module = rule(
    implementation = _lean_module_impl,
    doc = "One module of a release-pinned Lean package; generated by the package's repository, not written by hand.",
    attrs = dict({
        "src": attr.label(allow_single_file = [".lean"], mandatory = True),
        "data": attr.label_list(allow_files = True, doc = "files of the package the module reads (include_str)"),
        "module_system": attr.bool(),
        "options": attr.string_list(),
        "deps": attr.label_list(providers = [LeanInfo]),
    }, **_LEAN_ATTR),
)

def _lean_report_impl(ctx):
    lean = ctx.attr.lean[LeanToolchainInfo]
    _same_lean(ctx.label, lean, ctx.attr.deps)
    oleans = depset(transitive = [d[LeanInfo].oleans for d in ctx.attr.deps])
    roots = depset(transitive = [d[LeanInfo].roots for d in ctx.attr.deps])
    out = ctx.actions.declare_file(ctx.label.name + ".txt")
    ctx.actions.run_shell(
        command = _TRAP_SET + 'set -eu; stage="$3.src"; rm -rf "$stage"; mkdir -p "$stage"; cp "$2" "$stage/Check.lean"; ' +
                  'if "$1" -DwarningAsError=true --root="$stage" "$stage/Check.lean" > "$3"; then rm -rf "$stage"; ' +
                  'else cat "$3" >&2; exit 1; fi\n' + _TRAP_CHECK,
        arguments = [lean.lean.path, ctx.file.src.path, out.path],
        inputs = depset([ctx.file.src] + ctx.files.data, transitive = [lean.files, oleans]),
        tools = [lean.lean],
        outputs = [out],
        env = {"LEAN_PATH": ":".join(roots.to_list())},
        execution_requirements = _LEAN_EXEC,
        mnemonic = "DpLeanReport",
        progress_message = "Running Lean check %{label}",
    )
    return [DefaultInfo(files = depset([out]))]

dp_lean_report = rule(
    implementation = _lean_report_impl,
    doc = "Runs a Lean check program (e.g. an axiom audit) over compiled libraries; its output is the report.",
    attrs = dict({
        "src": attr.label(allow_single_file = [".lean"], mandatory = True),
        "deps": attr.label_list(providers = [LeanInfo], mandatory = True),
        "data": attr.label_list(
            allow_files = True,
            doc = "files the program reads, by their path from the root of the workspace",
        ),
    }, **_LEAN_ATTR),
)

# $1 lean, $2 the file, $3 the log, $4 the file's path below its root, then Lean's flags. Lean's verdict and output go to
# the log, which the test judges. Lean ended by a signal has given no verdict.
_LEAN_TEST_RUN = """set -eu
L="$1"; O="$3"; stage="$3.src"; rm -rf "$stage"; mkdir -p "$(dirname "$stage/$4")"; cp "$2" "$stage/$4"; file="$stage/$4"; shift 4
rc=0; "$L" -DwarningAsError=true "$@" --root="$stage" "$file" > "$O.out" 2>&1 || rc=$?
if [ "$rc" -ge 128 ]; then echo "dev-platform: Lean was ended by signal $((rc - 128))" >&2; cat "$O.out" >&2; exit 1; fi
{ echo "exit $rc"; cat "$O.out"; } > "$O"; rm -rf "$stage" "$O.out"
"""

_LEAN_TEST_JUDGE = """#!/bin/bash
set -uo pipefail
LOG="${{RUNFILES_DIR:-$0.runfiles}}/_main/{log}"
VERDICT="$(head -n 1 "$LOG")"
refuse() {{ echo "dev-platform: $1" >&2; tail -n +2 "$LOG" >&2; exit 1; }}
[[ "$VERDICT" =~ ^exit\\ [0-9]+$ ]] || refuse "no verdict of Lean"
if {rejects}; then
  [ "$VERDICT" != "exit 0" ] || refuse "Lean accepted the file; it must reject it"
else
  [ "$VERDICT" = "exit 0" ] || refuse "Lean rejected the file; it must accept it"
fi
TEXT={text}
[ -z "$TEXT" ] || tail -n +2 "$LOG" | grep -F -- "$TEXT" > /dev/null || refuse "Lean did not print: $TEXT"
echo "dev-platform: as expected ($VERDICT) $TEXT"
"""

def _lean_test_impl(ctx):
    lean, module = ctx.attr.lean[LeanToolchainInfo], ctx.attr.module
    _same_lean(ctx.label, lean, ctx.attr.deps)
    if ctx.attr.rejects and ctx.attr.prints:
        fail("{}: rejects and prints exclude each other".format(ctx.label))
    text = ctx.attr.rejects or ctx.attr.prints
    if "\n" in text:
        fail("{}: name one line of what Lean prints".format(ctx.label))
    infos = [d[LeanInfo] for d in ctx.attr.deps]
    sealed = depset(transitive = [i.withheld for i in infos]).to_list()
    code = {m.module: [f for f in m.private if f.basename.endswith(".ir.sig")] + [f for f in m.private if f.basename.endswith(".ir")] for m in sealed} if ctx.attr.evaluates else {}
    flags, setup = [], []
    if sealed and int(lean.version.split(".")[1]) >= 35:  # as in _lean_compile
        setup = [ctx.actions.declare_file(ctx.label.name + ".setup.json")]
        ctx.actions.write(setup[0], json.encode({
            "name": module,
            "isModule": ctx.attr.module_system,
            "importArts": {
                m.module: [[m.olean.path]] + ([[f.path for f in code[m.module]]] if code else [])
                for m in sealed
            },
            "dynlibs": [],
            "plugins": [],
            "options": {},
        }))
        flags = ["--setup=" + setup[0].path]
    log = ctx.actions.declare_file(ctx.label.name + ".log")
    ctx.actions.run_shell(
        command = _TRAP_SET + _LEAN_TEST_RUN + _TRAP_CHECK,
        arguments = [lean.lean.path, ctx.file.src.path, log.path, _module_path(module) + ".lean"] + flags,
        inputs = depset(
            [ctx.file.src] + setup + [f for files in code.values() for f in files],
            transitive = [lean.files] + [i.exported for i in infos],
        ),
        tools = [lean.lean],
        outputs = [log],
        env = {"LEAN_PATH": ":".join(depset(transitive = [i.roots for i in infos]).to_list())},
        execution_requirements = _LEAN_EXEC,
        mnemonic = "DpLeanTest",
        progress_message = "Running Lean on %{label}",
    )
    script = ctx.actions.declare_file(ctx.label.name + ".sh")
    ctx.actions.write(script, _LEAN_TEST_JUDGE.format(
        log = log.short_path,
        rejects = "true" if ctx.attr.rejects else "false",
        text = "'" + text.replace("'", "'\\''") + "'",
    ), is_executable = True)
    return [DefaultInfo(executable = script, runfiles = ctx.runfiles(files = [log]))]

dp_lean_test = rule(
    implementation = _lean_test_impl,
    test = True,
    doc = """Runs Lean on one file that depends on the libraries as an importer does, and tests its verdict: Lean must accept
the file, or with `rejects` refuse it and print that text. Of a sealed library the file reads the exported view only.""",
    attrs = dict({
        "src": attr.label(allow_single_file = [".lean"], mandatory = True),
        "module": attr.string(mandatory = True, doc = "the module name the file is checked as"),
        "module_system": attr.bool(doc = "the file is checked as a module of the module system, with or without a `module` header"),
        "evaluates": attr.bool(
            doc = "the file also gets the compiled code of the sealed modules, for `meta import` and `#eval`: no proof, private " +
                  "declaration or unexposed body",
        ),
        "rejects": attr.string(doc = "Lean must refuse the file and print this, within one line"),
        "prints": attr.string(doc = "Lean must accept the file and print this, within one line"),
        "deps": attr.label_list(providers = [LeanInfo]),
    }, **_LEAN_ATTR),
)

def _lean_lake_impl(ctx):
    _release_lean_repo(ctx.label, "declares Lake's library")
    return [
        DefaultInfo(files = depset(ctx.files.srcs)),
        LeanInfo(
            oleans = depset(ctx.files.srcs),
            exported = depset(ctx.files.srcs),
            withheld = depset(),
            consumer_checks = depset(),
            rejected = False,
            roots = depset([ctx.label.workspace_root + "/lake"]),
            modules = ["Lake"],
            lean_version = ctx.attr.version,
            project_modules = depset(),
        ),
    ]

dp_lean_lake = rule(
    implementation = _lean_lake_impl,
    doc = "Lake's compiled library from the release's Lean (@dp_lean[_M_m]//:Lake), for modules that import it.",
    attrs = {"srcs": attr.label_list(allow_files = True, mandatory = True), "version": attr.string(mandatory = True)},
    provides = [LeanInfo],
)

# --------------------------------------------------------------------------------------------- Lean proof gate

LeanProofGateInfo = provider(
    doc = "What the proof gate found in a suite.",
    fields = {
        "problems": "file: one problem per line (`category: text`), then how many",
        "statements": "file: a line per registered theorem",
        "definitions": "file: a line per definition and inductive type",
    },
)

_RELATION_KINDS = ["determinate", "total", "total_determinate"]

# Lean has no limit of its own, and one runaway elaboration can take a machine's memory. Above it Lean aborts, which
# is a fault of the run and never a verdict.
_LEAN_GATE_LIMITS = ["--memory=14336", "--threads=1"]

def _lean_gate_resources(_os, _inputs):
    return {"cpu": 1, "memory": 2000}

def _lean_library_path(lean):
    return lean.lean.path[:-len("/bin/lean")] + "/lib/lean"

def _lean_gate_read(ctx, lean, info, program, name, args, heavy = False):
    """Runs one reading program over the compiled suite. Its output and its exit status are files: a refusal is a
    verdict, made by the judge. A Lean ended by a signal says nothing about the suite and fails the action."""
    log = ctx.actions.declare_file("{}.gate/{}.log".format(ctx.label.name, name))
    status = ctx.actions.declare_file("{}.gate/{}.status".format(ctx.label.name, name))
    ctx.actions.run_shell(
        command = _TRAP_SET + 'set -eu; L="$1"; P="$2"; O="$3"; S="$4"; shift 4; stage="$O.src"; rm -rf "$stage"; ' +
                  'mkdir -p "$stage"; cp "$P" "$stage/Program.lean"; rc=0; ' +
                  '"$L" {} --run "$stage/Program.lean" "$@" > "$O" 2>&1 || rc=$?; rm -rf "$stage"; '.format(" ".join(_LEAN_GATE_LIMITS)) +
                  'if [ "$rc" -ge 128 ]; then cat "$O" >&2; echo "dev-platform: Lean was ended by signal $((rc - 128))" >&2; exit 1; fi; ' +
                  'echo "$rc" > "$S"\n' + _TRAP_CHECK,
        arguments = [lean.lean.path, program.path, log.path, status.path] + args,
        inputs = depset([program], transitive = [lean.files, info.oleans]),
        tools = [lean.lean],
        outputs = [log, status],
        env = {"LEAN_PATH": ":".join([_lean_library_path(lean)] + info.roots.to_list())},
        execution_requirements = _LEAN_EXEC,
        mnemonic = "DpLeanProofGate",
        resource_set = _lean_heavy_resources if heavy else _lean_gate_resources,
        progress_message = "Reading the compiled proofs of {} ({})".format(ctx.attr.library.label, name),
    )
    return [log, status]

# <report> then <module> <log> <status> for each: a module counts as replayed only if its run ended well and its last
# line says so, for that module
_LEAN_REPLAY_COLLECT = """set -eu
out="$1"; shift
: > "$out"
refused=0
while [ $# -gt 0 ]; do
  last="$(tail -n 1 "$2")"
  if [ "$(cat "$3")" = 0 ] && grep -qF '"k":"replayed"' <<< "$last" && grep -qF '"module":"'"$1"'"' <<< "$last"; then
    echo "replayed $1" >> "$out"
  else
    echo "dev-platform: the kernel replay refused $1:" >&2; cat "$2" >&2; refused=1
  fi
  shift 3
done
exit "$refused"
"""

def _lean_replay_impl(ctx):
    lean, info = ctx.attr.lean[LeanToolchainInfo], ctx.attr.library[LeanInfo]
    _same_lean(ctx.label, lean, [ctx.attr.library])
    modules = sorted(info.project_modules.to_list())
    for m in ctx.attr.heavy_modules:
        if m not in modules:
            fail("heavy_modules names {}, which is not a module of the library".format(m))
    runs = [_lean_gate_read(ctx, lean, info, ctx.file._replay, m, [m], heavy = m in ctx.attr.heavy_modules) for m in modules]
    out = ctx.actions.declare_file(ctx.label.name + ".txt")

    ctx.actions.run_shell(
        command = _LEAN_REPLAY_COLLECT,
        arguments = [out.path] + [a for m, files in zip(modules, runs) for a in [m, files[0].path, files[1].path]],
        inputs = [f for files in runs for f in files],
        outputs = [out],
        mnemonic = "DpLeanReplay",
        progress_message = "Collecting the kernel replay of {}".format(ctx.attr.library.label),
    )
    return [DefaultInfo(files = depset([out]))]

dp_lean_replay = rule(
    implementation = _lean_replay_impl,
    doc = """Has the kernel check every declaration of a library again, module by module, private parts and the project's
libraries it depends on included. The report has a line `replayed <module>` for each; a refused module fails the build.
The proof gate does this for the library it judges; this rule is for modules that no gate judges.""",
    attrs = dict({
        "library": attr.label(providers = [LeanInfo], mandatory = True),
        "heavy_modules": attr.string_list(doc = "as in dp_lean_library, for the replay"),
        "_replay": attr.label(default = "//dev_platform/lean_gate:kernel_replay.lean", allow_single_file = True),
    }, **_LEAN_ATTR),
)

def _lean_proof_gate_report_impl(ctx):
    lean, info = ctx.attr.lean[LeanToolchainInfo], ctx.attr.library[LeanInfo]
    _same_lean(ctx.label, lean, [ctx.attr.library])
    if info.rejected:
        fail("{} is a negative control of a consumer check, not a suite".format(ctx.attr.library.label))
    for relation, kind in ctx.attr.relations.items():
        if kind not in _RELATION_KINDS:
            fail("{}: relation {} is declared {}; a relation is one of {}".format(ctx.label, relation, kind, ", ".join(_RELATION_KINDS)))
    modules = sorted(info.project_modules.to_list())
    declared = ["{}:{}".format(kind, relation) for relation, kind in sorted(ctx.attr.relations.items())]
    declared += ["decision:" + d for d in ctx.attr.decisions]
    runs = [
        ("facts", _lean_gate_read(ctx, lean, info, ctx.file._facts, "facts", modules)),
        ("premises", _lean_gate_read(ctx, lean, info, ctx.file._premises, "premises", modules + ["theorem:" + t for t in ctx.attr.theorems])),
    ]
    if declared:
        runs.append(("obligations", _lean_gate_read(ctx, lean, info, ctx.file._obligations, "obligations", modules + declared)))
    runs += [("replay\t" + m, _lean_gate_read(ctx, lean, info, ctx.file._replay, "replay." + m, [m])) for m in modules]

    request = ctx.actions.declare_file(ctx.label.name + ".gate/request")
    ctx.actions.write(request, "".join(
        ["module\t{}\n".format(m) for m in modules] +
        ["theorem\t{}\n".format(t) for t in ctx.attr.theorems] +
        ["relation\t{}\t{}\n".format(kind, relation) for relation, kind in sorted(ctx.attr.relations.items())] +
        ["decision\t{}\n".format(d) for d in ctx.attr.decisions] +
        ["{}\t{}\t{}\n".format(what, files[0].path, files[1].path) for what, files in runs],
    ))
    problems, statements, definitions = [
        ctx.actions.declare_file("{}.{}".format(ctx.label.name, what))
        for what in ("problems", "statements", "definitions")
    ]

    # the judge runs on the release's default Lean, whichever Lean the suite uses, and sees nothing of the suite but
    # what the reading programs wrote
    judge_lean, judge = ctx.attr._judge_lean[LeanToolchainInfo], ctx.attr._judge[LeanInfo]
    ctx.actions.run_shell(
        command = _TRAP_SET + 'set -eu; stage="$4.src"; rm -rf "$stage"; mkdir -p "$stage"; cp "$2" "$stage/Judge.lean"; ' +
                  '"$1" {} --run "$stage/Judge.lean" "$3" "$4" "$5" "$6"; rm -rf "$stage"\n'.format(" ".join(_LEAN_GATE_LIMITS)) + _TRAP_CHECK,
        arguments = [judge_lean.lean.path, ctx.file._judge_main.path, request.path, problems.path, statements.path, definitions.path],
        inputs = depset(
            [ctx.file._judge_main, request] + [f for _, files in runs for f in files],
            transitive = [judge_lean.files, judge.oleans],
        ),
        tools = [judge_lean.lean],
        outputs = [problems, statements, definitions],
        env = {"LEAN_PATH": ":".join([_lean_library_path(judge_lean)] + judge.roots.to_list())},
        execution_requirements = _LEAN_EXEC,
        mnemonic = "DpLeanProofGate",
        resource_set = _lean_gate_resources,
        progress_message = "Judging the proofs of {}".format(ctx.attr.library.label),
    )
    return [
        DefaultInfo(files = depset([problems, statements, definitions])),
        LeanProofGateInfo(problems = problems, statements = statements, definitions = definitions),
    ]

_dp_lean_proof_gate_report = rule(
    implementation = _lean_proof_gate_report_impl,
    attrs = dict({
        "library": attr.label(providers = [LeanInfo], mandatory = True),
        "theorems": attr.string_list(mandatory = True),
        "relations": attr.string_dict(),
        "decisions": attr.string_list(),
        "_facts": attr.label(default = "//dev_platform/lean_gate:environment_facts.lean", allow_single_file = True),
        "_replay": attr.label(default = "//dev_platform/lean_gate:kernel_replay.lean", allow_single_file = True),
        "_premises": attr.label(default = "//dev_platform/lean_gate:premise_witnesses.lean", allow_single_file = True),
        "_obligations": attr.label(default = "//dev_platform/lean_gate:specification_obligations.lean", allow_single_file = True),
        "_judge": attr.label(default = "//dev_platform/lean_gate:judge", providers = [LeanInfo]),
        "_judge_main": attr.label(default = "//dev_platform/lean_gate:judge.lean", allow_single_file = True),
        "_judge_lean": attr.label(default = "@dp_lean//:toolchain", providers = [LeanToolchainInfo], cfg = "exec"),
    }, **_LEAN_ATTR),
)

# The verdict of the test: the judge's problems, and the two recorded files compared line by line. With `rejects` it
# is a negative control: exactly the named categories, each with its text.
_LEAN_GATE_TEST = """#!/bin/bash
set -uo pipefail
R="${RUNFILES_DIR:-$0.runfiles}/_main"
T="${TEST_TMPDIR:-$(mktemp -d)}"
if ! tail -n 1 "$R/@PROBLEMS@" | grep -qE '^judged: [0-9]+ problems$'; then
  echo "dev-platform proof gate: the suite was not judged to its end"; exit 1
fi
sed '$d' "$R/@PROBLEMS@" | grep -v '^does not establish: ' > "$T/found"
compare() { # category, recorded, measured
  if ! diff -u -L "recorded: $2" -L "the suite" "$R/$2" "$R/$3" > "$T/diff"; then
    sed "s/^/$1: /" "$T/diff" >> "$T/found"
  fi
}
compare statement "@STATEMENTS@" "@MEASURED_STATEMENTS@"
compare definition "@DEFINITIONS@" "@MEASURED_DEFINITIONS@"
cat "$T/found"
if [ ! -s "$R/@REJECTS@" ]; then
  if [ -s "$T/found" ]; then
    echo "dev-platform proof gate: refused"
    echo "If only a recorded file differs and the change of the claim is meant: dev-platform bazel run @RECORD@"
    exit 1
  fi
  echo "dev-platform proof gate: accepted @COUNT@ registered theorems. The verdict does not establish:"
  sed -n 's/^does not establish: /  - /p' "$R/@PROBLEMS@"
  exit 0
fi
cut -d: -f1 "$T/found" | sort -u > "$T/categories"
cut -f1 "$R/@REJECTS@" | sort -u > "$T/expected"
if ! diff -u -L "categories expected" -L "categories found" "$T/expected" "$T/categories"; then
  echo "dev-platform proof gate: not refused for the expected reasons"; exit 1
fi
while IFS="$(printf '\t')" read -r category text; do
  if ! grep "^$category: " "$T/found" | grep -qF -- "$text"; then
    echo "dev-platform proof gate: no $category problem says: $text"; exit 1
  fi
done < "$R/@REJECTS@"
echo "dev-platform proof gate: refused as expected"
"""

def _lean_proof_gate_test_impl(ctx):
    report = ctx.attr.report[LeanProofGateInfo]
    rejects = ctx.actions.declare_file(ctx.label.name + ".rejects")
    ctx.actions.write(rejects, "".join(["{}\t{}\n".format(c, t) for c, t in ctx.attr.rejects.items()]))
    script, text = ctx.actions.declare_file(ctx.label.name + ".sh"), _LEAN_GATE_TEST
    for key, value in {
        "PROBLEMS": report.problems.short_path,
        "MEASURED_STATEMENTS": report.statements.short_path,
        "MEASURED_DEFINITIONS": report.definitions.short_path,
        "STATEMENTS": ctx.file.statements.short_path,
        "DEFINITIONS": ctx.file.definitions.short_path,
        "REJECTS": rejects.short_path,
        "COUNT": str(ctx.attr.count),
        "RECORD": "//{}:{}_record".format(ctx.label.package, ctx.label.name),
    }.items():
        text = text.replace("@{}@".format(key), value)
    ctx.actions.write(script, text, is_executable = True)
    files = [report.problems, report.statements, report.definitions, ctx.file.statements, ctx.file.definitions, rejects]
    return [DefaultInfo(executable = script, runfiles = ctx.runfiles(files = files))]

_dp_lean_proof_gate_test = rule(
    implementation = _lean_proof_gate_test_impl,
    test = True,
    attrs = {
        "report": attr.label(providers = [LeanProofGateInfo], mandatory = True),
        "statements": attr.label(allow_single_file = True, mandatory = True),
        "definitions": attr.label(allow_single_file = True, mandatory = True),
        "rejects": attr.string_dict(),
        "count": attr.int(),
    },
)

def _lean_proof_gate_record_impl(ctx):
    report = ctx.attr.report[LeanProofGateInfo]
    script = ctx.actions.declare_file(ctx.label.name + ".sh")
    lines = [
        "#!/bin/bash",
        "set -euo pipefail",
        'R="${RUNFILES_DIR:-$0.runfiles}/_main"',
        'if ! tail -n 1 "$R/{0}" | grep -qx "judged: 0 problems"; then cat "$R/{0}" >&2; echo "dev-platform proof gate: nothing recorded: the suite has problems no record can answer" >&2; exit 1; fi'.format(report.problems.short_path),
    ]
    for recorded, measured in ((ctx.file.statements, report.statements), (ctx.file.definitions, report.definitions)):
        if not recorded.is_source or recorded.short_path.startswith("../"):
            fail("{}: {} is not a file of this project".format(ctx.label, recorded.short_path))
        lines.append('cat "$R/{}" > "${{BUILD_WORKSPACE_DIRECTORY:?run it with dev-platform bazel run}}/{}"'.format(measured.short_path, recorded.short_path))
        lines.append('echo "recorded {}"'.format(recorded.short_path))
    ctx.actions.write(script, "\n".join(lines) + "\n", is_executable = True)
    files = [report.problems, report.statements, report.definitions]
    return [DefaultInfo(executable = script, runfiles = ctx.runfiles(files = files))]

_dp_lean_proof_gate_record = rule(
    implementation = _lean_proof_gate_record_impl,
    executable = True,
    attrs = {
        "report": attr.label(providers = [LeanProofGateInfo], mandatory = True),
        "statements": attr.label(allow_single_file = True, mandatory = True),
        "definitions": attr.label(allow_single_file = True, mandatory = True),
    },
)

def dp_lean_proof_gate(
        name,
        library,
        theorems,
        statements,
        definitions,
        relations = {},
        decisions = [],
        rejects = {},
        lean = Label("@dp_lean//:toolchain"),
        **kwargs):
    """The proof gate of a Lean suite (docs/verification.md): a test, and `<name>_record`, which writes what it compares
    against.

    Args:
      name: the test.
      library: a dp_lean_library. It and every library of the project it depends on are the suite.
      theorems: the registered theorems, by full name. One with a hypothesis, or a variable of a type Lean finds no
        instance for, needs a theorem `<its name>.witness`; the refusal prints the statement to prove.
      statements: the recorded file of what each registered theorem states.
      definitions: the recorded file of every definition and inductive type.
      relations: relation (`inputs -> outcome -> Prop`) to its kind: `determinate` (at most one outcome per input),
        `total` (at least one) or `total_determinate` (exactly one).
      decisions: functions and predicates whose every outcome some input must reach.
      rejects: a negative control: the gate must refuse the suite for exactly these categories, each to a text one of
        its problems holds.
      lean: the release's Lean the library uses.
      **kwargs: common attributes of the test.
    """
    tags = kwargs.pop("tags", [])
    report = name + "_report"
    _dp_lean_proof_gate_report(
        name = report,
        library = library,
        theorems = theorems,
        relations = relations,
        decisions = decisions,
        lean = lean,
        testonly = True,
        tags = ["manual"],
    )
    _dp_lean_proof_gate_test(
        name = name,
        report = ":" + report,
        statements = statements,
        definitions = definitions,
        rejects = rejects,
        count = len({t: None for t in theorems}),
        tags = tags,
        **kwargs
    )
    if not rejects:
        _dp_lean_proof_gate_record(
            name = name + "_record",
            report = ":" + report,
            statements = statements,
            definitions = definitions,
            testonly = True,
            tags = ["manual"],
        )

# ------------------------------------------------------------------------------------------- Lean packages

# Lean's own library, the only one its core directory keeps: imports of these are the toolchain's, never a
# package's. Lake is not part of it: a module importing Lake depends on the Lean repository's :Lake target.
_LEAN_CORE = ["Init", "Std", "Lean"]

def _lean_header(text):
    """(module system?, imported modules) from a Lean file's header: `module`, `prelude`, then `[public] [meta]
    import [all] M` lines, with (nested) comments anywhere between them."""
    i, n, words = 0, len(text), []
    for _ in range(n + 1):
        if i >= n:
            break
        c = text[i]
        if c in " \t\r\n":
            i += 1
        elif text.startswith("/-", i):
            depth, i = 1, i + 2
            for _ in range(n):
                o, e = text.find("/-", i), text.find("-/", i)
                if e < 0:
                    i = n
                    break
                if o >= 0 and o < e:
                    depth, i = depth + 1, o + 2
                else:
                    depth, i = depth - 1, e + 2
                    if depth == 0:
                        break
        elif text.startswith("--", i):
            e = text.find("\n", i)
            i = n if e < 0 else e
        else:
            j = i
            for _ in range(n):
                if j >= n or text[j] in " \t\r\n":
                    break
                j += 1
            word = text[i:j]
            i = j
            if word in ("module", "prelude", "public", "meta", "all", "import") or (words and words[-1] in ("import", "all")):
                words.append(word)
            else:
                break
    imports, module_system = [], False
    for k, w in enumerate(words):
        if w == "module" and k == 0:
            module_system = True
        elif w not in ("prelude", "public", "meta", "all", "import") and k > 0 and words[k - 1] in ("import", "all"):
            imports.append(w)
    return module_system, imports

def _lean_package_impl(rctx):
    rctx.download_and_extract(
        url = rctx.attr.urls,
        sha256 = rctx.attr.sha256,
        stripPrefix = rctx.attr.strip_prefix,
        type = "tar.gz",  # a commit archive's URL has no suffix
        output = "src",
    )
    deps = json.decode(rctx.attr.deps)  # library root -> the release's repository providing it
    files, dirs = [], []
    for lib in rctx.attr.libs:
        if rctx.path("src/{}.lean".format(lib)).exists:
            files.append("{}.lean".format(lib))
        if rctx.path("src/" + lib).exists:
            dirs.append(lib)
    for _ in range(1000000):
        if not dirs:
            break
        d = dirs.pop()
        for p in rctx.path("src/" + d).readdir():
            rel = d + "/" + p.basename
            if p.is_dir:
                dirs.append(rel)
            elif p.basename.endswith(".lean"):
                files.append(rel)
    lines = [
        "# dev-platform (ADR 0029): Lean package {} {} for Lean {}, one target per module".format(
            rctx.attr.package,
            rctx.attr.version,
            rctx.attr.lean_version,
        ),
        'load("@rules_rust//dev_platform:verify.bzl", "dp_lean_module")',
        'package(default_visibility = ["//visibility:public"])',
        "",
        "# what a module may read at elaboration (include_str): the package's files other than its Lean sources",
        'filegroup(name = "package_data", srcs = glob(["src/**"], exclude = ["src/**/*.lean", "src/**/* *", "src/.*/**"]))',
        "",
    ]
    options = repr(rctx.attr.options)
    for f in sorted(files):
        module = f[:-len(".lean")].replace("/", ".")
        text = rctx.read("src/" + f)
        module_system, imports = _lean_header(text)
        labels = []
        for m in imports:
            top = m.split(".")[0]
            if top in rctx.attr.libs:
                labels.append(":" + m)
            elif top in deps:
                labels.append("@{}//:{}".format(deps[top], m))
            elif top == "Lake":
                labels.append("@{}//:Lake".format(rctx.attr.lean))
            elif top not in _LEAN_CORE:
                fail("dev-platform: {} {} imports {}, from no package the release pins for it".format(rctx.attr.package, module, m))
        lines.append("dp_lean_module(name = {}, src = {}, data = {}, module_system = {}, options = {}, lean = {}, deps = {})".format(
            repr(module),
            repr("src/" + f),
            '[":package_data"]' if "include_str" in text else "[]",
            module_system,
            options,
            repr("@{}//:toolchain".format(rctx.attr.lean)),
            repr(sorted({l: None for l in labels}.keys())),
        ))
    rctx.file("BUILD.bazel", "\n".join(lines) + "\n")
    rctx.file("REPO.bazel", "")

_lean_package = repository_rule(
    implementation = _lean_package_impl,
    attrs = {
        "package": attr.string(mandatory = True),
        "version": attr.string(mandatory = True),
        "urls": attr.string_list(mandatory = True),
        "sha256": attr.string(mandatory = True),
        "strip_prefix": attr.string(),
        "libs": attr.string_list(mandatory = True),
        "deps": attr.string(mandatory = True),
        "options": attr.string_list(),
        "lean": attr.string(mandatory = True),
        "lean_version": attr.string(mandatory = True),
    },
)

def _golden_test_impl(ctx):
    script = ctx.actions.declare_file(ctx.label.name + ".sh")
    ctx.actions.write(script, "\n".join([
        "#!/bin/bash",
        "set -uo pipefail",
        'R="${RUNFILES_DIR:-$0.runfiles}/_main"',
        'if diff -u "$R/{}" "$R/{}"; then echo "dev-platform: report matches its golden file"; exit 0; fi'.format(
            ctx.file.golden.short_path,
            ctx.file.report.short_path,
        ),
        'echo "dev-platform: the report differs from its golden file"; exit 1',
    ]) + "\n", is_executable = True)
    return [DefaultInfo(executable = script, runfiles = ctx.runfiles(files = [ctx.file.report, ctx.file.golden]))]

dp_golden_test = rule(
    implementation = _golden_test_impl,
    test = True,
    doc = "Passes when `report` (e.g. a dp_lean_report) equals `golden` byte for byte.",
    attrs = {
        "report": attr.label(allow_single_file = True, mandatory = True),
        "golden": attr.label(allow_single_file = True, mandatory = True),
    },
)

# ---------------------------------------------------------------------------------------------------- Verus

VerusInfo = provider(
    doc = "A crate compiled and exported by Verus, for a dependent's verification.",
    fields = {
        "crate_name": "the crate name dependents import",
        "rlib": "the Verus-compiled library",
        "vir": "the exported Verus metadata",
        "transitive": "depset of every upstream VerusInfo's rlib and vir",
    },
)

_RUST_TOOLCHAIN = str(Label("//rust:toolchain_type"))

# the crate as Bazel builds it, with its cfg flags recorded in CrateInfo (rules_rust's collect_cfgs)
def _collect_cfgs_impl(_settings, _attr):
    return {str(Label("//rust/settings:collect_cfgs")): True}

_collect_cfgs = transition(
    implementation = _collect_cfgs_impl,
    inputs = [],
    outputs = [str(Label("//rust/settings:collect_cfgs"))],
)

# the prover's exit status is recorded, not propagated: a failed proof is a result (dp_verus_test judges it),
# not a build error that hides the report
_VERUS_BODY = """set +e
export DYLD_LIBRARY_PATH="$PWD/$VERUS_DRIVER_DIR" LD_LIBRARY_PATH="$PWD/$VERUS_DRIVER_DIR"
"$@" >"$VERUS_REPORT" 2>"$VERUS_LOG"
echo $? >"$VERUS_STATUS"
[ -f "$VERUS_RLIB" ] || : >"$VERUS_RLIB"
[ -f "$VERUS_VIR" ] || : >"$VERUS_VIR"
"""
_VERUS_RUN = _TRAP_SET + _VERUS_BODY + _TRAP_CHECK + "exit 0\n"

def _search_path(f):
    return "-Ldependency=" + f.dirname

def _verus_verify_impl(ctx):
    install = ctx.files._verus
    by_path = {f.short_path.split("/verus/", 1)[-1]: f for f in install}
    if "verus" not in by_path or "z3" not in by_path:
        fail("dev-platform: the Verus release has no verus or z3 binary")
    toolchain = ctx.toolchains[_RUST_TOOLCHAIN]
    target = ctx.attr.crate[0]
    crate, dep_info = target[CrateInfo], target[DepInfo]
    built_for = getattr(toolchain.target_triple, "str", None)  # None: a custom target specification
    if built_for != toolchain.exec_triple.str:
        fail("dp_verus_verify: Verus checks for the host; {} is built for {} (build it for the host)".format(
            target.label,
            built_for,
        ))
    # the crate's build-time environment (env!), as rules_rust gives rustc; environment files are not read
    if crate.rustc_env_files:
        fail("dp_verus_verify: {} reads environment files (rustc_env_files); Verus is not given them".format(target.label))
    crate_env = _crate_env("dp_verus_verify", target.label, crate.rustc_env)
    aliases = {t.label: name for t, name in crate.aliases.items()}
    report = ctx.actions.declare_file(ctx.label.name + ".json")
    log = ctx.actions.declare_file(ctx.label.name + ".log")
    status = ctx.actions.declare_file(ctx.label.name + ".status")
    rlib = ctx.actions.declare_file("{}_verus/lib{}.rlib".format(ctx.label.name, crate.name))
    vir = ctx.actions.declare_file("{}_verus/{}.vir".format(ctx.label.name, crate.name))
    upstream = [d[VerusInfo] for d in ctx.attr.verus_deps]
    replaced = {u.crate_name: u for u in upstream}
    args = ctx.actions.args()
    args.add(by_path["verus"])
    args.add(crate.root)
    args.add("--crate-name=" + crate.name)
    args.add("--crate-type=lib")
    args.add("--edition=" + crate.edition)
    args.add("--sysroot=" + toolchain.sysroot)
    # the crate's own cfg flags (crate_features, rustc_flags' --cfg), as Bazel builds it (collect_cfgs)
    for cfg in sorted(crate.cfgs or []):
        args.add("--cfg", cfg)
    for feature in ctx.attr.spec_features:
        args.add("--cfg")
        args.add('feature="{}"'.format(feature))
    args.add("--compile")
    args.add("--output-json")
    args.add("--export", vir)
    args.add("-o", rlib)
    direct = []
    for dep in crate.deps.to_list() + crate.proc_macro_deps.to_list():
        if not dep.crate_info or dep.crate_info.name in replaced:
            continue
        name = aliases.get(dep.crate_info.owner, dep.crate_info.name)
        args.add("--extern={}={}".format(name, dep.crate_info.output.path))
        direct.append(dep.crate_info.output)
    for u in upstream:
        args.add("--extern={}={}".format(u.crate_name, u.rlib.path))
        args.add("--import", "{}={}".format(u.crate_name, u.vir.path))
        args.add("-Ldependency=" + u.rlib.dirname)
    # a dependency verified upstream is the prover's build of it, never rustc's (which cannot compile Verus code)
    others = [
        f
        for f in dep_info.transitive_crate_outputs.to_list()
        if not [n for n in replaced if f.basename.startswith("lib{}-".format(n)) or f.basename.startswith("lib{}.".format(n))]
    ]
    args.add_all(others, map_each = _search_path, uniquify = True)
    args.add_all(ctx.attr.verus_flags)
    drivers = sorted({f.dirname: None for f in toolchain.rustc_lib.to_list() if "librustc_driver" in f.basename})
    if len(drivers) != 1:
        fail("dev-platform: the Rust toolchain has {} librustc_driver directories; Verus needs one".format(len(drivers)))
    ctx.actions.run_shell(
        command = _VERUS_RUN,
        arguments = [args],
        inputs = depset(install + direct + others, transitive = [
            crate.srcs,
            toolchain.all_files,
            toolchain.rustc_lib,
        ] + [u.transitive for u in upstream]),
        outputs = [report, log, status, rlib, vir],
        env = dict(crate_env, **{
            "VERUS_DRIVER_DIR": drivers[0],
            "VERUS_LOG": log.path,
            "VERUS_REPORT": report.path,
            "VERUS_RLIB": rlib.path,
            "VERUS_STATUS": status.path,
            "VERUS_USE_RUSTUP": "0",
            "VERUS_VIR": vir.path,
            "VERUS_Z3_PATH": by_path["z3"].path,
        }),
        mnemonic = "DpVerus",
        progress_message = "Verifying %{label} with the release's Verus",
    )
    return [
        DefaultInfo(files = depset([report, log, status])),
        OutputGroupInfo(verus_report = depset([report]), verus_log = depset([log]), verus_status = depset([status])),
        VerusInfo(
            crate_name = crate.name,
            rlib = rlib,
            vir = vir,
            transitive = depset([rlib, vir], transitive = [u.transitive for u in upstream]),
        ),
    ]

dp_verus_verify = rule(
    implementation = _verus_verify_impl,
    doc = """Verifies one Rust library crate (the ordinary Bazel target) with the release's Verus, on the release's
Rust toolchain and without rustup. Outputs `<name>.json` (`--output-json`), `<name>.log` and `<name>.status` (the
exit status, recorded); `dp_verus_test` judges them. A verified dependency is named in `verus_deps`.""",
    attrs = {
        "crate": attr.label(mandatory = True, providers = [CrateInfo, DepInfo], cfg = _collect_cfgs),
        "spec_features": attr.string_list(doc = "the crate's specification features, on for this run only"),
        "verus_deps": attr.label_list(providers = [VerusInfo]),
        "verus_flags": attr.string_list(),
        "_verus": attr.label(default = "@dp_verus//:verus"),
    },
    toolchains = [_RUST_TOOLCHAIN],
)

def _verus_test_impl(ctx):
    v = ctx.attr.verification[OutputGroupInfo]
    report, log, status = [g.to_list()[0] for g in (v.verus_report, v.verus_log, v.verus_status)]
    lines = [
        "#!/bin/bash",
        "set -uo pipefail",
        'R="${RUNFILES_DIR:-$0.runfiles}/_main"',
        'code=$(cat "$R/{}"); cat "$R/{}" "$R/{}"'.format(status.short_path, log.short_path, report.short_path),
        # the report's summary: "verified": N, "errors": M
        'verified=$(grep -oE \'"verified": *[0-9]+\' "$R/{r}" | grep -oE "[0-9]+$" | head -1)'.format(r = report.short_path),
        'errors=$(grep -oE \'"errors": *[0-9]+\' "$R/{r}" | grep -oE "[0-9]+$" | head -1)'.format(r = report.short_path),
        'echo "dev-platform verus: exit $code, verified ${verified:-?}, errors ${errors:-?}"',
    ]
    if ctx.attr.must_fail:
        lines += [
            'if [ "$code" -ne 0 ] && [ "${errors:-0}" -gt 0 ]; then echo "dev-platform verus: rejected as expected"; exit 0; fi',
            'echo "dev-platform verus: expected a verification error"; exit 1',
        ]
    else:
        lines += [
            'if [ "$code" -eq 0 ] && [ "${errors:-1}" -eq 0 ] && [ "${verified:-0}" -ge ' + str(ctx.attr.min_verified) + " ]; then",
            '  echo "dev-platform verus: verified"; exit 0',
            "fi",
            'echo "dev-platform verus: NOT verified (need at least {} verified functions)"; exit 1'.format(ctx.attr.min_verified),
        ]
    script = ctx.actions.declare_file(ctx.label.name + ".sh")
    ctx.actions.write(script, "\n".join(lines) + "\n", is_executable = True)
    return [DefaultInfo(executable = script, runfiles = ctx.runfiles(files = [report, log, status]))]

dp_verus_test = rule(
    implementation = _verus_test_impl,
    test = True,
    doc = """Passes when `verification` (a dp_verus_verify) succeeded with no errors and at least `min_verified`
functions verified; `must_fail`: a negative control, Verus must report an error.""",
    attrs = {
        "verification": attr.label(mandatory = True, providers = [VerusInfo]),
        "min_verified": attr.int(default = 1),
        "must_fail": attr.bool(),
    },
)

# ------------------------------------------------------------------------------------------- Charon, Aeneas

# Charon runs on its pinned nightly from PATH (CHARON_TOOLCHAIN_IS_IN_PATH: no rustup) over rustc's distributed
# sysroot (--sysroot=default: without it Charon would run `cargo miri setup` to build one). A `cargo` that fails
# and leaves a mark is first on PATH: if anything ever tries Cargo, the action fails.
_CHARON_RUN = """set -u
N="$PWD/$CHARON_TOOLCHAIN"
T="$(mktemp -d)"
mkdir -p "$T/trap" "$T/home"
printf '#!/bin/sh\\necho "$0 $*" >> "%s/cargo-attempted"\\nexit 97\\n' "$T" > "$T/trap/cargo"
chmod +x "$T/trap/cargo"
env -i HOME="$T/home" TMPDIR="$T" CHARON_TOOLCHAIN_IS_IN_PATH=1 PATH="$T/trap:$N/bin:/usr/bin:/bin" \\
    DYLD_LIBRARY_PATH="$N/lib" LD_LIBRARY_PATH="$N/lib" "$@" > "$CHARON_LOG" 2>&1
code=$?
if [ -e "$T/cargo-attempted" ]; then
    echo "dev-platform charon: Cargo execution was attempted and refused:" >&2; cat "$T/cargo-attempted" >&2
    rm -rf "$T"; exit 1
fi
rm -rf "$T"
if [ "$code" -ne 0 ]; then cat "$CHARON_LOG" >&2; exit "$code"; fi
"""

# Charon's driver loads only crates built by its own nightly: the crate's dependencies are built on that nightly
# (rules_rust's `nightly` channel, whose only toolchain is Charon's), with the cfg flags recorded in CrateInfo.
_CHANNEL = str(Label("//rust/toolchain/channel:channel"))
_COLLECT_CFGS = str(Label("//rust/settings:collect_cfgs"))

def _charon_nightly_impl(_settings, _attr):
    return {_CHANNEL: "nightly", _COLLECT_CFGS: True}

_charon_nightly = transition(implementation = _charon_nightly_impl, inputs = [], outputs = [_CHANNEL, _COLLECT_CFGS])

# a crate's rustc_env is passed to Charon and Verus: none of it may replace the trap or the toolchain's paths.
# Cargo's build values, which rules_rust sets for every crate (CARGO_PKG_*, CARGO_CFG_*, ...), are data.
_ENV_DENIED = ("DYLD_", "LD_", "CARGO", "RUSTUP", "CHARON_", "RUSTC", "VERUS_")
_CARGO_DATA = ("CARGO_PKG_", "CARGO_CFG_", "CARGO_MANIFEST_", "CARGO_CRATE_NAME", "CARGO_BIN_NAME", "CARGO_PRIMARY_PACKAGE")

def _crate_env(rule, label, env):
    """The crate's rustc_env, refused where a key would replace the action's own environment."""
    for k in env:
        data = k.startswith(_CARGO_DATA)
        if k in ("PATH", "HOME", "TMPDIR") or (not data and k.startswith(_ENV_DENIED)):
            fail("{}: {} sets {} in rustc_env, which would replace the action's environment".format(rule, label, k))
    return env

def _charon_llbc_impl(ctx):
    charon = ctx.attr._charon[DefaultInfo]
    exe = charon.files.to_list()[0]
    target = ctx.attr.crate[0]
    crate, dep_info = target[CrateInfo], target[DepInfo]
    direct = crate.deps.to_list() + crate.proc_macro_deps.to_list()
    if [d for d in direct if d.build_info]:
        fail(("dp_charon_llbc: {} has a build script; its outputs are not passed to Charon (a dependency's build " +
              "script is fine)").format(target.label))
    if crate.rustc_env_files:
        fail("dp_charon_llbc: {} reads environment files (rustc_env_files); Charon is not given them".format(target.label))
    for flag in ctx.attr.charon_flags:
        if flag.startswith("--sysroot"):
            fail("dp_charon_llbc: the sysroot is the release's (--sysroot=default); it is not a flag to set")
    # named for the crate: Aeneas names the model after the LLBC file (arith.llbc -> Arith.lean)
    llbc = ctx.actions.declare_file("{}/{}.llbc".format(ctx.label.name, crate.name))
    log = ctx.actions.declare_file(ctx.label.name + ".charon.log")
    toolchain = exe.dirname.rsplit("/", 1)[0] + "/toolchain"
    args = ctx.actions.args()
    for k, v in sorted(_crate_env("dp_charon_llbc", target.label, crate.rustc_env).items()):
        args.add("{}={}".format(k, v))  # env(1) assignments before the command
    args.add(exe)
    args.add("rustc")
    args.add("--preset=" + ctx.attr.preset)
    args.add("--sysroot=default")
    for symbol in ctx.attr.start_from:
        args.add("--start-from", symbol)
    args.add_all(ctx.attr.charon_flags)
    args.add("--dest-file", llbc)
    args.add("--")
    args.add(crate.root)
    args.add("--crate-name=" + crate.name)
    args.add("--crate-type=lib")
    args.add("--edition=" + crate.edition)
    for cfg in sorted(crate.cfgs or []):
        args.add("--cfg", cfg)
    aliases = {t.label: name for t, name in crate.aliases.items()}
    externs = []
    for dep in direct:
        if not dep.crate_info:
            continue
        name = aliases.get(dep.crate_info.owner, dep.crate_info.name)
        args.add("--extern={}={}".format(name, dep.crate_info.output.path))
        externs.append(dep.crate_info.output)
    args.add_all(dep_info.transitive_crate_outputs, map_each = _search_path, uniquify = True)
    ctx.actions.run_shell(
        command = _CHARON_RUN,
        arguments = [args],
        inputs = depset(externs, transitive = [
            crate.srcs,
            crate.compile_data,
            dep_info.transitive_crate_outputs,
            charon.files,
            charon.default_runfiles.files,
        ]),
        outputs = [llbc, log],
        env = {"CHARON_TOOLCHAIN": toolchain, "CHARON_LOG": log.path},
        mnemonic = "DpCharon",
        progress_message = "Extracting %{label} with the release's Charon",
    )
    return [DefaultInfo(files = depset([llbc]))]

dp_charon_llbc = rule(
    implementation = _charon_llbc_impl,
    doc = """Charon's LLBC for one Rust library crate (the ordinary Bazel target), from the release's Charon on its
pinned nightly, with no rustup and no Cargo. Its dependencies (crates.io crates from dependencies.lock, proc macros,
other targets) are built on that nightly by rules_rust. `start_from` limits extraction to the named items.""",
    attrs = {
        "crate": attr.label(mandatory = True, providers = [CrateInfo], cfg = _charon_nightly),
        "start_from": attr.string_list(),
        "preset": attr.string(default = "aeneas"),
        "charon_flags": attr.string_list(),
        "_charon": attr.label(default = "@dp_charon//:charon"),
    },
)

def _aeneas_impl(ctx):
    aeneas = ctx.attr._aeneas[DefaultInfo]
    exe = aeneas.files.to_list()[0]
    for o in ctx.attr.outs:
        if "/" in o:
            fail("dp_aeneas_lean: outs are file names in the model's directory, not {}".format(o))
    if ctx.attr.outs:
        outs = [ctx.actions.declare_file("{}/{}".format(ctx.label.name, o)) for o in ctx.attr.outs]
        dest = outs[0].dirname
    else:
        outs = [ctx.actions.declare_directory(ctx.label.name)]
        dest = outs[0].path
    ctx.actions.run_shell(
        command = (_TRAP_SET + 'set -eu; mkdir -p "$3" "$T_DP/home"; L="$T_DP/log"; ' +
                   'env -i HOME="$T_DP/home" PATH="$PATH" "$1" -backend "$4" -dest "$3" "${@:5}" "$2" > "$L" 2>&1 ' +
                   '|| { cat "$L" >&2; exit 1; }\n' + _TRAP_CHECK),
        arguments = [exe.path, ctx.file.llbc.path, dest, ctx.attr.backend] + ctx.attr.aeneas_flags,
        inputs = depset([ctx.file.llbc], transitive = [aeneas.files, aeneas.default_runfiles.files]),
        outputs = outs,
        mnemonic = "DpAeneas",
        progress_message = "Translating %{label} with the release's Aeneas",
    )
    return [DefaultInfo(files = depset(outs))]

dp_aeneas_lean = rule(
    implementation = _aeneas_impl,
    doc = """The model the release's Aeneas writes for one dp_charon_llbc output: a directory, or the files named in
`outs` (e.g. ["Arith.lean"]) so each can be pinned with dp_golden_test.""",
    attrs = {
        "llbc": attr.label(mandatory = True, allow_single_file = [".llbc"]),
        "outs": attr.string_list(),
        "backend": attr.string(default = "lean", values = ["lean", "coq", "fstar", "hol4"]),
        "aeneas_flags": attr.string_list(),
        "_aeneas": attr.label(default = "@dp_charon//:aeneas"),
    },
)
