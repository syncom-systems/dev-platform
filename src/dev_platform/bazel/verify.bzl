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

def _verify_impl(module_ctx):
    kani = []
    for mod in module_ctx.modules:
        if (mod.tags.kani) and mod.name != "rules_rust":
            fail("dev-platform: verification toolchains are the release's; module {} may not declare one".format(mod.name))
        kani += mod.tags.kani
    if len(kani) > 1:
        fail("dev-platform: one verify.kani (the release's)")
    for t in kani:
        _kani(name = "dp_kani", version = t.version, nightly_version = t.nightly_version, bundle = t.bundle, nightly = t.nightly)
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
