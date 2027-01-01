# Rust extension modules and wheels

[ADR 0029](adr/0029-sole-development-environment-authority.md), decision 6. Both capabilities come from the
platform's verified trees under `dev-platform bazel`, with a profile that has both Rust and Python
(`rust-python-ty-bazel-9.3`). No Cargo, maturin or host Python is involved.

## PyO3 extension modules

```starlark
load("@rules_rust//dev_platform:pyo3.bzl", "dp_pyo3_module")
load("@rules_python//python:defs.bzl", "py_library")

dp_pyo3_module(
    name = "fastmath",                 # the module: `import fastmath`
    srcs = ["lib.rs"],
    deps = ["@crates//:pyo3"],         # dependencies.toml: pyo3 = { version = "0.30", features = ["abi3-py39"] }
)

py_library(name = "fm", data = [":fastmath"], imports = ["."])
```

A module inside a package takes `package`: `dp_pyo3_module(name = "_core", package = "my_sdk", ...)` builds
`my_sdk/_core.so`, the module `my_sdk._core`, beside the package's Python sources.

PyO3's build scripts read the platform's interpreter configuration (`PYO3_CONFIG_FILE`, written into the PyO3
crates' repositories from the profile's CPython). They never look for a Python on the host. The `abi3-py3*`
features of `pyo3` select the stable ABI as usual.

The module does not link libpython; the interpreter that loads it provides those symbols. On macOS it is linked
with `-undefined dynamic_lookup`. A `dp_py_test` that imports it runs on the platform's CPython.

## Wheels

```starlark
load("@rules_python//dev_platform:wheel.bzl", "dp_py_wheel")

dp_py_wheel(
    name = "wheel",
    distribution = "fastmath",
    version = "1.0.0",
    deps = [":fm"],
    abi3 = "3.9",                      # or None: this CPython only; native = False: py3-none-any
    manylinux = "2_28",                # on Linux: a checked manylinux tag (default: linux_<arch>)
    strip_path_prefixes = ["fm"],
)
```

| Wheel | Tags |
|---|---|
| `abi3` | `cp39-abi3-<platform>`, with `Requires-Python: >=3.9` |
| without `abi3` | `cp315-cp315-<platform>` |
| pure (`native = False`) | `py3-none-any` |

The platform is the build platform's: `macosx_11_0_arm64`, `linux_x86_64` or `linux_aarch64`.

**manylinux** ([ADR 0035](adr/0035-complete-polyglot-platform.md) decision 10). A manylinux tag claims which
glibc and which system libraries the extension needs, so it is made only on request and is then checked. With
`manylinux = "2_28"` a Linux wheel is tagged `manylinux_2_28_x86_64` or `manylinux_2_28_aarch64`, and building it
validates every ELF file in it: the architecture, no glibc symbol version newer than 2.28, and no library outside
the manylinux set. A wheel that fails is not produced.

| Build | Result |
|---|---|
| `--config=dp-linux-x86_64`, `--config=dp-linux-aarch64`, on either host | the claim holds: these targets link against glibc 2.28 |
| a Linux host, no configuration | refused if the host's newer glibc is needed, naming the symbol versions |
| macOS, no configuration | `macosx_11_0_arm64`; nothing to check |

2.28 is the only value: it is the glibc of the platform's Linux targets. For Linux aarch64 the release pins no
CPython: a wheel and its extension are built for it, a Python program or test is not.

Evidence for the first release: `cp39-abi3-macosx_11_0_arm64`, built for `fastmath`, imported into the platform's
CPython 3.15.1 and into a CPython 3.9.
