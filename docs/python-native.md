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
    strip_path_prefixes = ["fm"],
)
```

| Wheel | Tags |
|---|---|
| `abi3` | `cp39-abi3-<platform>`, with `Requires-Python: >=3.9` |
| without `abi3` | `cp315-cp315-<platform>` |
| pure (`native = False`) | `py3-none-any` |

The platform is the build platform's: `macosx_11_0_arm64` or `linux_x86_64`. A manylinux tag would claim which
system libraries the extension links, and this rule does not audit that, so it does not make the claim.

Evidence for the first release: `cp39-abi3-macosx_11_0_arm64`, built for `fastmath`, imported into the platform's
CPython 3.15.1 and into a CPython 3.9.
