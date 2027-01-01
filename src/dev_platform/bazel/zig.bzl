"""The C toolchain of the platform's Linux targets (ADR 0035 decision 5): zig, from the release's verified
hermetic_cc_toolchain, which pins zig's archive for each host by sha256.

The toolchains are declared here and registered by the launcher, for a Linux target the host cannot link natively
only: `--config=dp-linux-x86_64` on macOS, `--config=dp-linux-aarch64` on macOS and on Linux x86_64. A native build
keeps the host's C toolchain, and so do the tools a cross build runs on the host. A project declares no zig of its
own.
"""

load("@hermetic_cc_toolchain//toolchain:defs.bzl", zig_toolchains = "toolchains")

def _zig_impl(module_ctx):
    zig_toolchains()
    return module_ctx.extension_metadata(reproducible = True)

zig = module_extension(implementation = _zig_impl)
