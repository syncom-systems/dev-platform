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

def _verify_impl(module_ctx):
    kani, tla = [], []
    for mod in module_ctx.modules:
        if (mod.tags.kani or mod.tags.tla) and mod.name != "rules_rust":
            fail("dev-platform: verification toolchains are the release's; module {} may not declare one".format(mod.name))
        kani += mod.tags.kani
        tla += mod.tags.tla
    if len(kani) > 1 or len(tla) > 1:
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

# TLC's exit codes for a property violation (assumption, deadlock, safety, liveness); any other non-zero code is an
# error (parse, semantic, configuration), never accepted as a negative control's success
_TLC_VIOLATIONS = "10 11 12 13"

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
            'echo "dev-platform tlc: expected a property violation (exit 10-13), got exit $code"; exit 1',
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
