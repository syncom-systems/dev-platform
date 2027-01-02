# SPDX-License-Identifier: Apache-2.0
"""Node.js addons in Rust with napi-rs (ADR 0035), from the platform's verified rules_rust.

    load("@rules_rust//dev_platform:napi.bzl", "dp_napi_addon")

    dp_napi_addon(
        name = "native",
        binary_name = "my-sdk-core",           # `napi.binaryName` of package.json
        srcs = glob(["src/**/*.rs"]),
        crate_root = "src/lib.rs",
        deps = ["@crates//:napi"],              # napi and napi-derive declared in dependencies.toml
        proc_macro_deps = ["@crates//:napi-derive"],
    )

builds, without `@napi-rs/cli`, npm or Cargo:

  * `:native`: the addon, named `my-sdk-core.<platform>.node` the way a napi-rs loader looks it up
    (`darwin-arm64`, `linux-x64-gnu`, `linux-arm64-gnu`: the targets the platform builds for), linked as
    napi-build's `setup()` would have it;
  * `:native_type_defs`: the directory of intermediate type definitions napi-derive writes while it expands
    `#[napi]` items, from which a project renders its `binding.d.ts`.

napi-derive writes those definitions as a side effect of macro expansion, into `$NAPI_TYPE_DEF_TMP_FOLDER`.
A compile action's side effect is not an output Bazel tracks, so `:native_type_defs` is a metadata-only
compilation of the same crate with that folder set to a declared output directory.

Derived from MCP-RE's `bazel/napi/defs.bzl` (Apache-2.0, Copyright 2026 Mats Sundvall and contributors; see
NOTICE.md).
"""

load("@rules_rust//rust:defs.bzl", "rust_shared_library")
load("@rules_rust//rust:rust_common.bzl", "CrateInfo", "DepInfo")

# What napi-build's `setup()` tells the linker: on macOS the N-API symbols resolve against the host process
# when the addon is loaded; on glibc the addon is never unloaded (a thread-local destructor in an unloaded
# library would run at thread exit).
NAPI_LINK_FLAGS = select({
    Label("@platforms//os:macos"): ["-Clink-arg=-undefined", "-Clink-arg=dynamic_lookup"],
    Label("@platforms//os:linux"): ["-Clink-arg=-Wl,-z,nodelete"],
})

# the platform part of an addon's file name, as napi-rs loaders compute it
_PLATFORM = select({
    Label("//dev_platform:napi_darwin_arm64"): "darwin-arm64",
    Label("//dev_platform:napi_linux_x86_64"): "linux-x64-gnu",
    Label("//dev_platform:napi_linux_aarch64"): "linux-arm64-gnu",
})

def _search_path(file):
    return "-Ldependency=" + file.dirname

def _type_defs_impl(ctx):
    toolchain = ctx.toolchains["@rules_rust//rust:toolchain_type"]
    out = ctx.actions.declare_directory(ctx.label.name)
    rmeta = ctx.actions.declare_file(ctx.label.name + ".rmeta")
    deps = ctx.attr.deps + ctx.attr.proc_macro_deps

    args = ctx.actions.args()
    args.add(ctx.file.crate_root)
    args.add("--crate-name=" + ctx.attr.crate_name)
    args.add("--crate-type=rlib")
    args.add("--edition=" + ctx.attr.edition)
    args.add("--emit=metadata=" + rmeta.path)
    args.add("--target=" + toolchain.target_flag_value)
    args.add("--sysroot=" + toolchain.sysroot)
    args.add("--cap-lints=allow")
    direct = []
    for dep in deps:
        crate = dep[CrateInfo]
        args.add("--extern={}={}".format(crate.name, crate.output.path))
        direct.append(crate.output)
    transitive = [dep[DepInfo].transitive_crate_outputs for dep in deps]
    args.add_all(depset(transitive = transitive), map_each = _search_path, uniquify = True)

    ctx.actions.run(
        executable = toolchain.rustc,
        arguments = [args],
        inputs = depset(ctx.files.srcs + direct, transitive = transitive + [toolchain.all_files]),
        outputs = [out, rmeta],
        env = {
            "CARGO_PKG_NAME": ctx.attr.crate_name,
            "NAPI_TYPE_DEF_TMP_FOLDER": out.path,
        },
        mnemonic = "NapiTypeDefs",
        progress_message = "Collecting napi type definitions of %{label}",
    )
    return [DefaultInfo(files = depset([out]))]

_type_defs = rule(
    implementation = _type_defs_impl,
    attrs = {
        "crate_name": attr.string(mandatory = True),
        "crate_root": attr.label(allow_single_file = [".rs"], mandatory = True),
        "deps": attr.label_list(providers = [CrateInfo]),
        "edition": attr.string(mandatory = True),
        "proc_macro_deps": attr.label_list(cfg = "exec", providers = [CrateInfo]),
        "srcs": attr.label_list(allow_files = [".rs"]),
    },
    toolchains = ["@rules_rust//rust:toolchain_type"],
)

def _addon_impl(ctx):
    name = "{}.{}.node".format(ctx.attr.binary_name, ctx.attr.platform)
    out = ctx.actions.declare_file(ctx.attr.out_dir + "/" + name if ctx.attr.out_dir else name)

    # A file of its own, not a symlink to the library: Node.js chooses the loader by the extension of the
    # real path, and a resolver that follows links (Vitest's workers) would read the library as JavaScript.
    ctx.actions.run_shell(
        inputs = [ctx.file.lib],
        outputs = [out],
        arguments = [ctx.file.lib.path, out.path],
        command = 'cp "$1" "$2"',
        mnemonic = "DpNapiAddon",
        progress_message = "Placing the Node.js addon %{output}",
    )
    return [DefaultInfo(files = depset([out]), runfiles = ctx.runfiles(files = [out]))]

_addon = rule(
    implementation = _addon_impl,
    attrs = {
        "binary_name": attr.string(mandatory = True),
        "lib": attr.label(allow_single_file = True, mandatory = True),
        "out_dir": attr.string(),
        "platform": attr.string(mandatory = True),
    },
)

def dp_napi_addon(
        name,
        binary_name,
        srcs,
        crate_root,
        deps = [],
        proc_macro_deps = [],
        edition = "2021",
        out_dir = None,
        visibility = None,
        **kwargs):
    """A Node.js addon `<binary_name>.<platform>.node` and its napi type definitions, from one crate.

    Args:
        name: the addon; `<name>_type_defs` is the directory of napi-derive's type definitions.
        binary_name: the addon's name in the loader (`napi.binaryName` of package.json).
        srcs: the crate's sources.
        crate_root: the crate root.
        deps: the crate's dependencies (with `@crates//:napi`).
        proc_macro_deps: its procedural macros (with `@crates//:napi-derive`).
        edition: the crate's edition.
        out_dir: the directory, below the package, the addon is written to (where the package's loader
            looks for it, such as `native`); default: the package itself.
        visibility: of the addon and the type definitions.
        **kwargs: passed to rules_rust's `rust_shared_library`.
    """
    crate_name = binary_name.replace("-", "_")
    rust_shared_library(
        name = name + "_lib",
        srcs = srcs,
        crate_name = crate_name,
        crate_root = crate_root,
        deps = deps,
        proc_macro_deps = proc_macro_deps,
        edition = edition,
        rustc_flags = kwargs.pop("rustc_flags", []) + NAPI_LINK_FLAGS,
        visibility = ["//visibility:private"],
        **kwargs
    )
    _addon(
        name = name,
        binary_name = binary_name,
        lib = ":" + name + "_lib",
        out_dir = out_dir,
        platform = _PLATFORM,
        visibility = visibility,
    )
    _type_defs(
        name = name + "_type_defs",
        crate_name = crate_name,
        crate_root = crate_root,
        srcs = srcs,
        deps = deps,
        proc_macro_deps = proc_macro_deps,
        edition = edition,
        visibility = visibility,
    )
