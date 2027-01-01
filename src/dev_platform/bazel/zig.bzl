"""The C toolchain of the platform's Linux targets (ADR 0035 decision 5): zig, from the release's verified
hermetic_cc_toolchain, which pins zig's archive for each host by sha256.

The toolchains are declared here and registered by the launcher. They are the libc-aware ones: each matches only
a platform that carries zig's libc constraint, which the platform's Linux platforms do (`--config=dp-linux-x86_64`,
`--config=dp-linux-aarch64`, `dp_for_target`). So what is built for a Linux target links against glibc 2.28 on
every host, and a wheel or addon built on Linux and on macOS runs on the same systems. A build for the host (no
`--config`) keeps the host's C toolchain, and so do the tools a cross build runs. A project declares no zig of
its own.
"""

load("@hermetic_cc_toolchain//toolchain:defs.bzl", zig_toolchains = "toolchains")

def _zig_impl(module_ctx):
    zig_toolchains()
    return module_ctx.extension_metadata(reproducible = True)

zig = module_extension(implementation = _zig_impl)
