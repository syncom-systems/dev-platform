"""The LLVM coverage tools of the platform's Rust toolchain, as a target (ADR 0035).

    load("@rules_rust//dev_platform:coverage.bzl", "dp_rust_coverage_tools")

    dp_rust_coverage_tools(name = "llvm_coverage_tools")

`bazel coverage` reports lines and functions (LCOV has no region records). A project that also reads region
coverage from the raw profiles needs the `llvm-profdata` and `llvm-cov` the toolchain instrumented them for:
this target's files are those two, with the libraries they load in its runfiles.
"""

def _tools_impl(ctx):
    toolchain = ctx.toolchains["@rules_rust//rust:toolchain_type"]
    if not toolchain.llvm_cov or not toolchain.llvm_profdata:
        fail("the platform's Rust toolchain ships no llvm-cov and llvm-profdata for this platform")
    return [DefaultInfo(
        files = depset([toolchain.llvm_cov, toolchain.llvm_profdata]),
        runfiles = ctx.runfiles(files = toolchain.llvm_lib),
    )]

dp_rust_coverage_tools = rule(
    implementation = _tools_impl,
    toolchains = ["@rules_rust//rust:toolchain_type"],
    doc = "The current Rust toolchain's llvm-cov and llvm-profdata.",
)
