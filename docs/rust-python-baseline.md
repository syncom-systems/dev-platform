# Bazel Rust and Python baseline

The platform owns the toolchains and their configuration; Bazel is the only build and test orchestrator
([ADR 0025](adr/0025-platform-owned-bazel-configuration.md), superseded by [ADR 0031](adr/0031-retire-materialization.md)). A project selects a pinned release and one of these
profiles and does not choose a compiler, runtime, formatter, linter, type checker or their policy.

| Profile | Languages |
|---|---|
| `rust-bazel-9.3` | Rust |
| `python-ty-bazel-9.3` | Python, type-checked with Ty |
| `rust-python-ty-bazel-9.3` | Rust and Python, type-checked with Ty |
| `rust-aarch64-none-bazel-9.3` | Rust, also cross-compiling for `aarch64-unknown-none-softfloat` (bare-metal AArch64) |
| `rust-python-ty-aarch64-none-bazel-9.3` | Rust and Python with Ty, also cross-compiling for `aarch64-unknown-none-softfloat` |
| `rust-python-node-verify-bazel-9.3` | Rust, Python with Ty, Node.js and TypeScript, the verification tools, Linux targets and images ([ADR 0035](adr/0035-complete-polyglot-platform.md), [compatibility](compatibility.md)) |

Ty is the platform's only Python type checker. It is a Bazel-managed, hash-locked tool of the Python profiles; it is
not installed on the host and needs no host installation. Releases up to 0.15.0 also published Python profiles with a
different type checker (`python-bazel-9.3`, `rust-python-bazel-9.3`); 0.16.0 removes them. A project pinned to one of
those releases is unaffected; to move to 0.16.0 or later it selects the `-ty-` profile of the same languages
(`python-bazel-9.3` to `python-ty-bazel-9.3`, `rust-python-bazel-9.3` to `rust-python-ty-bazel-9.3`), drops its own
type-checker configuration, and runs `dev-platform setup`.

| Component | Version | Where it runs |
|---|---|---|
| Bazel (via Bazelisk 1.30.0, binary digest enforced) | 9.3.1 | host launcher |
| rules_rust | 0.74.0 | Bazel module (source.json pinned) |
| Rust: rustc, rust-std, rustfmt, clippy, rustdoc, rust-src | 1.99.1 | Bazel toolchain, every component archive hash-pinned |
| rust-analyzer, rustc, rustfmt, clippy-driver, rust-src (no Cargo) | 1.99.1 | host, closure-verified (editors, agents) |
| rules_python | 2.4.5 | Bazel module (source.json pinned) |
| CPython (python-build-standalone 20261021) | 3.15.1 | Bazel toolchain and host, the same archive |
| Ruff | 0.17.2 | Bazel (pinned archive) and host, closure-verified |
| pytest, pytest-cov, coverage | 9.1.1, 7.1.0, 7.17.0 | Bazel, hash-locked requirements |
| Ty | 0.0.91 | Bazel, hash-locked requirements; `ty.toml` (all rules errors, Python 3.15) |

Supported hosts: macOS arm64 (`darwin-arm64`) and Linux x86-64 (`linux-x86_64`). A host without a pinned source is
refused by `setup` with the hosts that are supported.

## Adopting a profile

The platform writes nothing into the project (ADR 0027, ADR 0031). The release's toolchains, rules and lint policy
reach Bazel from outside the repository through the launcher (ADR 0028):

1. Pin the release and select the profile in `dev-platform.toml` (`[platform] profile = "rust-python-ty-bazel-9.3"`).
2. The project's `MODULE.bazel` declares `bazel_dep(name = "rules_rust", version = "0.74.0")` and/or
   `bazel_dep(name = "rules_python", version = "2.4.5")` at the versions the release carries; the launcher supplies
   those modules, verified, with `--override_module`.
3. Run Bazel as `dev-platform bazel [--profile P] <command> ...`; `dev-platform bazel lock` updates the project's own
   `MODULE.bazel.lock`. Plain `bazel` is not the supported entry point.

## Cross-compilation targets

A profile's `bazel.extra_target_triples` lists the additional Rust targets it supports; the only approved one is
`aarch64-unknown-none-softfloat`. Each has a pinned `rust-std-<triple>` tool (the official component archive, sha256 per
host, in the manifest) that the generated `rust.toolchain(extra_target_triples = [...], sha256s = {...})` declares for
Bazel; nothing is installed on the host. The release generates the platform
(`//dev-platform:aarch64_none`) and `--config=dp-aarch64-none` selects it:

    bazel build --config=dp-aarch64-none //nostd:kernel_core

`dp_rust_no_std_library` (in `dev-platform/rust.bzl`) declares `#![no_std]` code: no test harness, tag `dp-cross`.
`dev-platform init` adds the check `bazel.cross.dp-aarch64-none` (build and lint of every `dp-cross` target for the
target). Qualification builds a `no_std` crate with inline `wfe` assembly for the target and checks that rustc ran with
`--target=aarch64-unknown-none-softfloat` and that the rlib holds ELF64 objects for `EM_AARCH64`.

## The contract: the same commands locally and in CI

| What | Command |
|---|---|
| build, unit tests, doc tests, Python tests | `bazel test //...` |
| formatting, lint (Rust: rustfmt, clippy `-D warnings`; Python: ruff check and format, Ty) | `bazel build --config=dp-lint //...` |
| coverage (LCOV, combined) | `bazel coverage //...` |

Through the launcher the same commands run as `dev-platform bazel test //...`, `dev-platform bazel lint //...` and
`dev-platform bazel coverage //...`, always with `--lockfile_mode=error`.

Rules the platform provides: `dp_py_test` (`@rules_python//dev_platform:python.bzl`: pytest with the pinned plugins; under
`bazel coverage` it writes LCOV that Bazel merges) and `dp_rust_library` (`@rules_rust//dev_platform:rust.bzl`: the library, its
unit tests, rustdoc and doc tests, edition from the profile). Plain rules_rust and rules_python rules work too; the
lint aspects apply to every `rust_*` and `py_*` target.

Rules for tests that judge how crates are built: [Compile facts and source overlays](rust-compile-facts.md).

## What the launcher enforces

Every `dev-platform bazel` run is recorded (`dev-platform.bazel-run/v1`) and is `verified` only when all of the
following hold; otherwise it exits non-zero and says why:

- the resolved module graph is unchanged (`--lockfile_mode=error`) and the rules modules are the release's verified
  derivations, not the project's, the registry's or another override;
- the project's `.bazelrc` registers no toolchain, overrides no platform module and sets no Cargo, rustup or pip
  variable;
- no `cargo`, `rustup`, `pip`, `uv` or `uvx` was invoked, directly or through upstream tooling (the launcher's PATH
  stubs and the overlays' fail-closed recorders list each attempt in the run record);
- the project declares no `pip.parse`: Python distributions come from `dependencies.lock`
  ([dependencies](dependencies.md), ADR 0029).

## Upgrading

Pin the new release and update the two `bazel_dep` versions to those it carries (the launcher names any difference),
then `dev-platform bazel lock` and commit the lock. Pinning a release never changes the project by itself.

## Constraints and limitations

- rules_python 2.4.5 ships CPython 3.15.0rc3 for `3.15`. The profile declares the 3.15.1 runtime to Bazel with
  `python.single_version_platform_override` and the same hash-pinned archive the host uses. Bazel's `bazel coverage`
  for plain `py_test` targets reports empty data (the runtime has no coverage tool); use `dp_py_test`.
- rules_rust 0.74.0 does not know the Rust 1.99.1 hashes; the generated module supplies them. Its toolchain repository
  fetches the `llvm-tools` component (pinned). No Cargo binary is installed on the host and no first-party
  `Cargo.toml` is needed. Cargo never executes (ADR 0029). Under `dev-platform bazel`:
  - the toolchain's `cargo` is a platform stub instead of the downloaded component, and the same stub comes first on
    `PATH`; the stub records the attempt and exits 97;
  - crate_universe fails closed;
  - Cargo and rustup environment variables are removed, and options that set them are refused;
  - a run is verified only when its record's `cargo_invocations` is empty. The stubs record into a ledger kept per
    Bazel output root, so an attempt by an earlier run whose result is now cached still counts, until the output base
    and the ledger are removed.

  Builds with plain `bazel` keep upstream rules_rust's behaviour.
- Ty checks each first-party target on its own, with the target's dependencies on its search path; third-party
  packages need their type information to be importable from those dependencies.
- Python dependencies of the project itself are declared in `dependencies.toml` and locked in `dependencies.lock`
  (ADR 0029); the platform's hub (`dp_pytools`) only carries the test, coverage and type-checking tools, which come through the same
  lifecycle (`pytools/dependencies.toml` and `dependencies.lock`, delivered by the same lock-only `pypi` extension).
- Conformance proves the files, the hashes and the absence of conflicting settings. It does not prove Bazel's
  repository cache, the host C toolchain or the network at fetch time.
- Windows is not supported.

## Authoring a new baseline

`python3 tools/admit_baseline.py` prints the profiles for the candidate versions from the publishers' own checksums
(Rust channel manifest, python-build-standalone `SHA256SUMS`, ruff and Bazel checksum files, Bazel Central Registry) and
`--write` updates `toolchains/manifest.json`. Closure digests of executed tools are measured on each platform
(`toolchain measure`) and passed back with `--closures`. The platform's Python tools (`src/dev_platform/bazel/pytools/dependencies.toml` and `dependencies.lock`, written with
`dev-platform deps lock --write`) change only in a reviewed change: exact versions and every wheel's sha256, taken from
the package index's JSON API (PEP 691). No package manager resolves or
installs them (ADR 0029: Cargo, pip, uv and uvx never run), and a test proves that every locked wheel is hashed and that the roots equal the manifest's tool versions.
