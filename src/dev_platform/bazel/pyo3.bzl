"""Python extension modules in Rust with PyO3 (ADR 0029 decision 6), from the platform's verified rules_rust.

    load("@rules_rust//dev_platform:pyo3.bzl", "dp_pyo3_module")

    dp_pyo3_module(
        name = "fastmath",            # the Python module name (`import fastmath`)
        srcs = ["lib.rs"],
        deps = ["@crates//:pyo3"],     # pyo3 declared in dependencies.toml, e.g. features = ["abi3-py39"]
    )

builds `fastmath.so` (an extension module for the platform's CPython, or for every CPython from the abi3
version up) next to the BUILD file; put it in a py_library's `data` with that package on `imports`. With
`package = "mcp_re_sdk"` and `name = "_core"` the file is `mcp_re_sdk/_core.so`: the module `mcp_re_sdk._core`,
beside the package's Python sources. PyO3's build scripts read the platform's interpreter configuration
(PYO3_CONFIG_FILE); no host Python is consulted.
"""

load("@rules_rust//rust:defs.bzl", "rust_shared_library")

def _module_impl(ctx):
    out = ctx.actions.declare_file(ctx.attr.out)
    ctx.actions.symlink(output = out, target_file = ctx.file.lib)
    return [DefaultInfo(files = depset([out]), runfiles = ctx.runfiles(files = [out]))]

_module = rule(
    implementation = _module_impl,
    attrs = {
        "lib": attr.label(allow_single_file = True, mandatory = True),
        "out": attr.string(mandatory = True),
    },
)

def dp_pyo3_module(name, srcs, deps = [], crate_root = None, edition = "2021", package = None, **kwargs):
    """A CPython extension module `name` built from Rust with PyO3, in the Python package `package` if given
    (dotted: `a.b` puts the file in `a/b/`)."""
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
    out = (package.replace(".", "/") + "/" if package else "") + name + ".so"
    _module(name = name, lib = ":" + name + "_lib", out = out, visibility = kwargs.get("visibility"))
