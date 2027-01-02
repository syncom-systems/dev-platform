# Moving MCP-RE onto the platform

[ADR 0035](adr/0035-complete-polyglot-platform.md). What MCP-RE changes, in which order, what stays as it is, and
what was shown to work. The migration happens in MCP-RE, by its owner, onto a published and qualified release
([ADR 0029](adr/0029-sole-development-environment-authority.md) decision 9): nothing here was pushed to MCP-RE.

**The demonstration.** MCP-RE's tree at its commit of 2027-01-01 was copied (`git archive`) outside both
repositories and converted as described below. It was then built and tested through `dev-platform bazel` on macOS
arm64, from this repository's sources, on profile `rust-python-node-verify-bazel-9.3`. Results are in
[What was shown](#what-was-shown). Linux x86_64 is covered by the platform's own fixture on both hosts
(`tools/polyglot_fixture.py`), not by this demonstration.

## What moves where

| MCP-RE today | On the platform | Kind of change |
|---|---|---|
| `rust.toolchain` (1.99.1 and a nightly), `register_toolchains` | none: the release's Rust, and Charon's nightly inside the Charon rule | delete |
| `python.single_version_override`, `python.toolchain` (3.14.7) | `[platforms] python = "3.14"` (the release's 3.14.9; `requires-python = ">=3.14.5,<3.15"` is unchanged) | declaration |
| 40 `crate.spec`, `crate.from_specs`, `bazel/crates.lock` | `[crates]` in `dependencies.toml`, `dependencies.lock` | `deps import` |
| `crate.annotation` for `pyo3-build-config`, `pyo3-ffi` | none: the platform gives PyO3 its interpreter configuration | delete |
| `rules_rust_pyo3`, `bazel/pyo3` (`nt_pyo3_extension`) | `dp_pyo3_module` | rule swap |
| `sdk/typescript`: `npm ci`, `package-lock.json`, `scripts` | `[npm] directories`, the `npm` section of `dependencies.lock`, Bazel targets | `deps import`, new targets |
| `bazel/napi` (`nt_napi_addon`) | `dp_napi_addon` | rule swap |
| `hermetic_cc_toolchain`, zig extension, `build:macos --extra_toolchains` | none: the release's zig for the Linux targets | delete |
| `platform_transition_filegroup` to `//platforms:linux_x86_64` | `dp_for_target(target = "x86_64-unknown-linux-gnu")` | rule swap |
| `rules_oci` 2.0.0, `oci.pull` by digest | `rules_oci` 2.3.5, the same `oci.pull` | version |
| `bazel/verus` (`verus_install`, `verus_verify`) | `dp_verus_verify`, `dp_verus_test` | rule swap |
| `bazel/charon` (`charon_install`, `aeneas_install`, `charon_llbc`, `aeneas_lean`) | `dp_charon_llbc`, `dp_aeneas_lean` | rule swap |
| Lake, `/opt/aeneas` in a container | `dp_lean_library` with `@dp_leanpkg_aeneas`, `@dp_leanpkg_mathlib` | new targets |
| `bazel/coverage` (`rust_llvm_coverage_tools`) | `dp_rust_coverage_tools` | rule swap |
| `build:lint`, `build:rustfmt` in `.bazelrc` | `dev-platform bazel lint` | command |
| `nt_rust_library`, `nt_rust_binary`, `nt_rust_test`, `//bazel:workspace_lints` | unchanged: macros over `rules_rust`, which a project owns | none |
| requirement files, `uv.lock` | `[python]`, the `python` section of `dependencies.lock` | `deps import` |
| cargo-deny, cargo-audit, npm audit, pip-audit steps | `dev-platform deps audit`; policy over `deps inventory --licenses` | gate input |
| Dependabot for cargo, npm, pip | `deps-update.yml` | workflow |

## Order

Each step leaves the repository building. No gate is removed before its replacement has run green in MCP-RE's CI
beside it.

1. **Take the environment.** `dev-platform env sync`, then `dev-platform setup` ([environments](environments.md)).
   MCP-RE is listed in the published assignment with its release and profile, so nothing is written in the
   repository and no file names a version. (To pin the release in the repository instead: `dev-platform install`.)
2. **Import the dependencies.** `dev-platform deps import --write --npm-directory sdk/typescript`. Read its
   attention list; for MCP-RE it names:
   - `cryptography` required as two different exact versions in two requirement files: keep one;
   - the `crate.annotation`s (not needed);
   - `@crates_mcp_re` (the repository is `@crates`);
   - `scripts` in `sdk/typescript/package.json`.

   Add `[platforms] python = "3.14"` and `node = "24"`. Result on the demonstration: 228 crates, 36 Python
   distributions, 217 npm packages; **no crate version differs** from `bazel/crates.lock`, and **the npm graph
   equals `package-lock.json`**. The 23 crates only the old lock held are for Windows, WASI and other platforms
   MCP-RE does not build for.
3. **Convert `MODULE.bazel`** to the form [below](#the-module-file), delete the project's rule and repository-rule
   files, and reduce `.bazelrc` to `build --enable_platform_specific_config`. Rewrite `@crates_mcp_re//` to
   `@crates//` (301 places in 17 files). Run `dev-platform bazel lock`.
4. **Swap the rules**, one package at a time ([below](#rule-by-rule)).
5. **Node.js and TypeScript.** Add `npm_link_all_packages()`, `dp_ts_project` and `dp_vitest_test` to
   `sdk/typescript/BUILD.bazel`; delete `scripts` from its `package.json`, `package-lock.json`, and the `npm ci`
   steps of CI.
6. **Verification.** Verus and the Charon and Aeneas extraction run on the host through the platform's rules; the
   extraction container and `verification/policy/toolchains.lock.toml`'s tool pins go. Port the Lean theorem
   ([below](#what-the-version-jump-changed)).
7. **Gates.** Point `supply_chain_gate.py` at `dev-platform deps audit --record` and `deps inventory --licenses`.
   Retire `crate_spec_gate.py` (its subject, `crate.spec`, no longer exists; `deps verify` checks that the lock
   is the declarations' lock) and MCP-RE's own no-cargo gate in favour of `dev-platform no-cargo`, once each has
   run beside its replacement.
8. **CI.** Replace the setup steps with the platform's `.github/actions/setup` ([environments](environments.md)) and the Bazel invocations with `dev-platform bazel`;
   call `consumer-pilot.yml` and `deps-update.yml`; delete Dependabot's cargo, npm and pip ecosystems (its
   GitHub Actions ecosystem stays). `dev-platform no-cargo` lists what is left: on the demonstration 53 lines (13
   in workflows, 20 in scripts and tools, 15 in documentation, 2 in Dockerfiles, `uv.lock`, and the demo tree).
9. **`demo/video/mcps-intro`** leaves the repository ([below](#the-second-npm-tree)).

## The module file

494 lines become 45.

```starlark
module(name = "mcp-re", version = "0.0.1")

bazel_dep(name = "rules_rust")
bazel_dep(name = "rules_python")
bazel_dep(name = "aspect_rules_js")
bazel_dep(name = "rules_oci")

# ordinary registry modules the platform does not supply, pinned by MODULE.bazel.lock
bazel_dep(name = "platforms", version = "1.1.0")
bazel_dep(name = "bazel_skylib", version = "1.9.2")
bazel_dep(name = "rules_pkg", version = "1.0.1")

crates = use_extension("@rules_rust//dev_platform:crates.bzl", "crates")
crates.from_lock(lock = "//:dependencies.lock")
use_repo(crates, "crates")

pypi = use_extension("@rules_python//dev_platform:pypi.bzl", "pypi")
pypi.from_lock(lock = "//:dependencies.lock")
use_repo(pypi, "pypi")

npm = use_extension("@aspect_rules_js//dev_platform:npm.bzl", "npm")
npm.from_lock(lock = "//:dependencies.lock")
use_repo(npm, "npm")

# the release's Lean packages; Verus, Charon and Aeneas need no declaration
verify = use_extension("@rules_rust//dev_platform:verify.bzl", "verify")
use_repo(verify, "dp_leanpkg_aeneas", "dp_leanpkg_mathlib")

oci = use_extension("@rules_oci//oci:extensions.bzl", "oci")
oci.pull(
    name = "distroless_cc_base",
    digest = "sha256:e1065a1d58800a7294f74e67c32ec4146d09d6cbe471c1fa7ed456b2d2bf06e0",
    image = "gcr.io/distroless/cc-debian12",
    platforms = ["linux/amd64"],
)
use_repo(oci, "distroless_cc_base", "distroless_cc_base_linux_amd64")
```

Deleted: `bazel/verus/`, `bazel/charon/`, `bazel/napi/`, `bazel/pyo3/`, `bazel/coverage/defs.bzl`,
`bazel/crates.lock`, the `toolchain(...)` in `platforms/BUILD.bazel`. Kept: `bazel/defs.bzl` and
`//bazel:workspace_lints`; `lint_config` works on rules_rust 0.74 as it did on 0.70.

## Rule by rule

```starlark
# sdk/python: the extension module inside its package, under the house lint policy
dp_pyo3_module(
    name = "_core",
    package = "mcp_re_sdk",                     # mcp_re_sdk/_core.so
    srcs = glob(["src/**/*.rs"]),
    crate_root = "src/lib.rs",
    lint_config = "//bazel:workspace_lints",
    deps = ["@crates//:pyo3", "//mcp-re-client-core:mcp_re_client_core", "//sdk/binding-core:mcp_re_binding_core"],
)

dp_py_wheel(
    name = "wheel",
    abi3 = "3.9",
    distribution = "mcp-re-sdk",
    manylinux = "2_28",                         # manylinux_2_28_<arch> on Linux, checked against the wheel's ELF files
    python_requires = ">=3.14.5,<3.15",
    version = "0.1.0",
    deps = [":sdk"],
)

# sdk/typescript: the addon where the package's loader looks for it
dp_napi_addon(
    name = "native",
    binary_name = "mcp-re-sdk-core",
    out_dir = "native",                         # native/mcp-re-sdk-core.<platform>.node
    srcs = glob(["src/**/*.rs"]),
    crate_root = "src/lib.rs",
    lint_config = "//bazel:workspace_lints",
    proc_macro_deps = ["@crates//:napi-derive"],
    deps = ["@crates//:napi", "//mcp-re-client-core:mcp_re_client_core", "//sdk/binding-core:mcp_re_binding_core"],
)

# verification
dp_verus_verify(name = "mcp_re_core_verus", crate = ":mcp_re_core", spec_features = ["verify"])
dp_verus_test(name = "mcp_re_core_verus_test", verification = ":mcp_re_core_verus", min_verified = 5)

dp_charon_llbc(name = "mcp_re_core_llbc", crate = ":mcp_re_core", start_from = ["mcp_re_core::time::format::civil_from_days"])
dp_aeneas_lean(name = "mcp_re_core_lean", llbc = ":mcp_re_core_llbc", outs = ["McpReCore.lean"])

# the proxy's image binary, for the image's platform, from either host
dp_for_target(name = "mcp_re_proxy_ext_linux_x86_64", srcs = [":mcp_re_proxy_ext_bin"], target = "x86_64-unknown-linux-gnu")
```

Not mechanical:

| | |
|---|---|
| PyO3 | `@crates//:pyo3` replaces the PyO3 toolchain and `current_py_cc_headers` dependencies, in the extension and in `native_binding_test` |
| The wheel | built from the `py_library` of the package (sources and the extension module), with one strip prefix. The Linux wheels are built with `--config=dp-linux-x86_64` and `--config=dp-linux-aarch64` (on either host), which is what makes the `manylinux_2_28` claim true; the release job builds the three wheels from one macOS or Linux runner |
| Linux aarch64 | the release pins no CPython for it: the wheel and the addon are built for it, Python tests run on the hosts |
| TypeScript tests | they ran under npm; under Bazel the shared fixtures need a `js_library` in `//sdk/fixtures` and `parity_vectors.json` in its `exports_files` |
| `scripts/build-native.mjs`, `write-binding.mjs` | replaced by `:native` and `:native_type_defs`; rendering `binding.js` from the type definitions is a `dp_npm_run` of `@napi-rs/cli`, or the committed files stay |
| `start_from` | an attribute of `dp_charon_llbc`, not a build flag: `tools/verification/regenerate-lean` stops passing it, and the symbols live in the BUILD file (or a `.bzl` constant the manifest check compares with) |
| The model | `outs = ["McpReCore.lean"]` is a file, as `dp_lean_library` reads it |
| Lint | clippy and Ruff run with the platform's policy (`dev-platform bazel lint`): on the demonstration 2 Rust targets (one `enum_variant_names` finding in `mcp-re-policy/src/error.rs`) and 3 Python targets need fixes. MCP-RE's `.clippy.toml` threshold is not read |
| Pins | `.python-version` and `verification/policy/toolchains.lock.toml` name versions the platform now owns; the gates that read them (`python_runtime_gate.py`) compare with `dev-platform.toml`'s release instead, or go |

## What was shown

On the converted tree, macOS arm64, through the launcher:

| | Result |
|---|---|
| `dev-platform bazel lock`, `deps verify` | verified; 228 crates, 36 Python distributions, 217 npm packages |
| `dev-platform authority` | 27 Bazel files read, 0 findings |
| `bazel test //...` | 79 of 80 tests pass. The one failure is `//mcp-re-proxy:pkcs11_keysource_e2e_test`, which refuses a PKCS#11 module under a world-writable directory: the copy was in the system's temporary directory |
| Python SDK | `dp_pyo3_module` on CPython 3.14.9; pytest: 230 passed, 1 skipped; wheel `mcp_re_sdk-0.1.0-cp39-abi3-macosx_11_0_arm64.whl` with `Requires-Python: >=3.14.5,<3.15` |
| TypeScript SDK | `tsc`, the addon, Vitest on Node.js 22, 24 and 26: 226 tests passed, 14 skipped (the skipped ones need the proxy binary and a Python with `mcp`, which the targets do not wire in yet) |
| Verus | 3 crates: 5, 29 and 30 functions verified; the probe crate's 2 expected errors are reported |
| Charon, Aeneas | the model is extracted on the host, no container; it differs from the committed one only in Lean's module header |
| Lean | the model checks against the release's Aeneas library; the theorem needs porting (below) |
| Cross | from macOS: the proxy for `aarch64-unknown-linux-gnu`; the proxy's image (`oci_image` on the digest-pinned distroless base) for `x86_64-unknown-linux-gnu`; the SDK wheel as `mcp_re_sdk-0.1.0-cp39-abi3-manylinux_2_28_x86_64.whl` and `..._aarch64.whl`, both passing the manylinux check; the Node.js addon as `native/mcp-re-sdk-core.linux-x64-gnu.node` and `linux-arm64-gnu.node` |
| `deps audit` | 1 finding: `zod 4.4.3` (transitive, `sdk/typescript`), GHSA-mrhx-c7xc-m3w5, fixed in 4.6.6. It is in MCP-RE's `package-lock.json` today |
| Coverage tools | `dp_rust_coverage_tools` builds |

Not shown: a Linux host run of MCP-RE itself; `bazel coverage`; the image push; MCP-RE's CI on the platform.

## What the version jump changed

| From | To | Found |
|---|---|---|
| Bazel 9.2.0 | 9.3.1 | nothing in MCP-RE's files |
| rules_rust 0.70.0 | 0.74.0 | nothing: `lint_config`, `rust_shared_library`, build scripts and the `nt_rust_*` macros work unchanged |
| rules_python 1.7.0 | 2.4.5 | load paths `@rules_python//python:py_library.bzl` and `py_test.bzl` are used as before; nothing else |
| rules_oci 2.0.0 | 2.3.5 | nothing |
| CPython 3.14.7 | 3.14.9 | nothing (230 tests) |
| `platforms` 1.0.0, `bazel_skylib` 1.8.2 | 1.1.0, 1.9.2 | the graph resolves the newer ones; declare them to avoid Bazel's warning |
| Lean 4.31, older Aeneas | Lean 4.37.1, Aeneas nightly-2026.12.25 | Aeneas writes models as modules of Lean's module system (`module_system` of `dp_lean_library`); `Result` has other constructor names, so `CivilFromDays.lean` fails at `Invalid alternative name 'ok'` and needs porting. Record the golden model again |
| Charon | nightly-2026.12.16 | the extraction of `civil_from_days` is unchanged apart from the header |

## The second npm tree

`demo/video/mcps-intro` is the Motion Canvas source of an introduction video: a Vite development server, an
ffmpeg plugin, voice-over generation against an external service, a vendored `fast-glob` (`file:vendor/fast-glob`)
and its own `package-lock.json`. No Bazel target, test or release artifact of MCP-RE depends on it; the only
references are `.bazelignore` and Dependabot.

It does not belong in the platform-managed build: it is interactive media tooling, not a build input, and it
needs what the platform refuses by design (a `file:` dependency, install scripts that download binaries).
Making it a managed directory would mean weakening those refusals for a tree that ships nothing.

**It moves to a repository of its own** (with its lock and its own Dependabot), and MCP-RE keeps the rendered
video's link. MCP-RE is then left with one dependency-management system. Until it has moved, `dev-platform
no-cargo` keeps reporting it, so it cannot be forgotten.

## When MCP-RE can migrate

When a release that contains ADR 0035's implementation is published and its qualification verdict is `qualified`
(including the `polyglot-linux` and `polyglot-macos` cells). From that release MCP-RE can do steps 1 to 5 in one
pull request and keep every existing gate running beside the new ones; steps 6 to 9 follow as each replacement
has run green. Nothing in MCP-RE needs a project-defined rule, toolchain or extension after step 4.
