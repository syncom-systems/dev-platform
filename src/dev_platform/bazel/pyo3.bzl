"""Python extension modules in Rust with PyO3 (ADR 0029 decision 6), from the platform's verified rules_rust.

    load("@rules_rust//dev_platform:pyo3.bzl", "dp_pyo3_module")

    dp_pyo3_module(
        name = "fastmath",            # the Python module name (`import fastmath`)
        srcs = ["lib.rs"],
        deps = ["@crates//:pyo3"],     # pyo3 declared in dependencies.toml, e.g. features = ["abi3-py39"]
    )

builds `fastmath.so` (an extension module for the platform's CPython, or for every CPython from the abi3
version up) next to the BUILD file; put it in a py_library's `data` with that package on `imports`. PyO3's build
scripts read the platform's interpreter configuration (PYO3_CONFIG_FILE); no host Python is consulted.
"""

load("@rules_rust//rust:defs.bzl", "rust_shared_library")

def _module_impl(ctx):
    out = ctx.actions.declare_file(ctx.attr.module + ".so")
    ctx.actions.symlink(output = out, target_file = ctx.file.lib)
    return [DefaultInfo(files = depset([out]), runfiles = ctx.runfiles(files = [out]))]

_module = rule(
    implementation = _module_impl,
    attrs = {
        "lib": attr.label(allow_single_file = True, mandatory = True),
        "module": attr.string(mandatory = True),
    },
)

def dp_pyo3_module(name, srcs, deps = [], crate_root = None, edition = "2021", **kwargs):
    """A CPython extension module `name` built from Rust with PyO3."""
    rust_shared_library(
        name = name + "_lib",
        srcs = srcs,
        crate_root = crate_root,
        crate_name = name,
        edition = edition,
        deps = deps,
        rustc_flags = select({
            # an extension module resolves the interpreter's symbols when it is loaded
            Label("@platforms//os:macos"): ["-Clink-arg=-undefined", "-Clink-arg=dynamic_lookup"],
            "//conditions:default": [],
        }),
        **kwargs
    )
    _module(name = name, lib = ":" + name + "_lib", module = name, visibility = kwargs.get("visibility"))
