"""UniFFI bindings (ADR 0029 decision 6) from the platform's verified rules_rust: Kotlin, Swift and Python
bindings generated from a compiled UniFFI library's metadata, without Cargo.

    load("@rules_rust//dev_platform:uniffi.bzl", "dp_uniffi_bindings", "dp_uniffi_library")

    dp_uniffi_library(name = "arith", srcs = ["lib.rs"], deps = ["@crates//:uniffi"])

    dp_uniffi_bindings(
        name = "arith_python",
        library = ":arith",
        language = "python",                   # kotlin, swift or python
        namespace = "arith",                   # the UniFFI namespace (the crate name by default)
        bindgen = ["@crates//:uniffi_bindgen"], # declared with default-features = false
    )

dependencies.toml declares `uniffi` with `default-features = false, features = ["macro-scaffolding"]` and
`uniffi_bindgen` with `default-features = false` (the default
`cargo-metadata` feature runs Cargo; `deps lock` refuses the `cargo_metadata` crate).
"""

load("@rules_rust//rust:defs.bzl", "rust_binary", "rust_shared_library")

_OUTPUTS = {
    "python": ["{ns}.py"],
    "swift": ["{ns}.swift", "{ns}FFI.h", "{ns}FFI.modulemap"],
    "kotlin": ["uniffi/{ns}/{ns}.kt"],
}

def _bindings_impl(ctx):
    outs = [ctx.actions.declare_file(ctx.label.name + "/" + p.format(ns = ctx.attr.namespace)) for p in _OUTPUTS[ctx.attr.language]]
    lib = ctx.file.library
    out_dir = outs[0].path[:-len(_OUTPUTS[ctx.attr.language][0].format(ns = ctx.attr.namespace)) - 1]
    args = [ctx.attr.language, lib.path, out_dir]
    inputs = [lib]
    if ctx.file.config:
        args.append(ctx.file.config.path)
        inputs.append(ctx.file.config)
    ctx.actions.run(
        executable = ctx.executable.bindgen,
        arguments = args,
        inputs = inputs,
        outputs = outs,
        mnemonic = "DpUniffiBindgen",
        progress_message = "UniFFI {} bindings for %{{label}}".format(ctx.attr.language),
    )
    return [DefaultInfo(files = depset(outs), runfiles = ctx.runfiles(files = outs))]

_bindings = rule(
    implementation = _bindings_impl,
    attrs = {
        "library": attr.label(allow_single_file = [".dylib", ".so", ".dll", ".a"], mandatory = True),
        "language": attr.string(values = ["kotlin", "python", "swift"], mandatory = True),
        "namespace": attr.string(mandatory = True),
        "config": attr.label(allow_single_file = [".toml"]),
        "bindgen": attr.label(executable = True, cfg = "exec", mandatory = True),
    },
)

def _manifest_impl(ctx):
    # uniffi's proc-macros read the crate's name from $CARGO_MANIFEST_DIR/Cargo.toml: a data file, never given to
    # Cargo, generated in the output tree so the project has none
    manifest = ctx.actions.declare_file(ctx.label.name + "/Cargo.toml")
    ctx.actions.write(manifest, '[package]\nname = "{}"\n\n[lib]\nname = "{}"\n'.format(ctx.attr.crate, ctx.attr.crate))
    env = ctx.actions.declare_file(ctx.label.name + ".env")
    ctx.actions.write(env, "CARGO_MANIFEST_DIR=${{pwd}}/{}\n".format(manifest.dirname))
    return [DefaultInfo(files = depset([manifest, env])), OutputGroupInfo(manifest = depset([manifest]), env = depset([env]))]

_manifest = rule(implementation = _manifest_impl, attrs = {"crate": attr.string(mandatory = True)})

def dp_uniffi_library(name, srcs, deps = [], crate_name = None, edition = "2021", **kwargs):
    """A UniFFI component: a rust_shared_library whose uniffi proc-macros can name their crate."""
    crate = crate_name or name.replace("-", "_")
    _manifest(name = name + "_uniffi_manifest", crate = crate, visibility = ["//visibility:private"])
    native.filegroup(name = name + "_uniffi_manifest_file", srcs = [":" + name + "_uniffi_manifest"], output_group = "manifest")
    native.filegroup(name = name + "_uniffi_env", srcs = [":" + name + "_uniffi_manifest"], output_group = "env")
    rust_shared_library(
        name = name,
        srcs = srcs,
        crate_name = crate,
        edition = edition,
        deps = deps,
        compile_data = [":" + name + "_uniffi_manifest_file"],
        rustc_env_files = [":" + name + "_uniffi_env"],
        **kwargs
    )

def dp_uniffi_bindings(name, library, language, namespace, bindgen, config = None, **kwargs):
    """`language` bindings for the UniFFI `library` (a rust_shared_library), in `<name>/`."""
    tool = name + "_uniffi_bindgen"
    if not native.existing_rule(tool):
        rust_binary(
            name = tool,
            srcs = [Label("//dev_platform:uniffi_bindgen.rs")],
            crate_root = Label("//dev_platform:uniffi_bindgen.rs"),
            edition = "2021",
            deps = bindgen,
            visibility = ["//visibility:private"],
        )
    _bindings(
        name = name,
        library = library,
        language = language,
        namespace = namespace,
        config = config,
        bindgen = ":" + tool,
        **kwargs
    )
