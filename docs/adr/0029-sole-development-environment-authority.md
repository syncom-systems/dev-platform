# 0029 Dev Platform as the sole development environment authority

Status: Ratified (binding owner ruling, 2026-12-07, on the MCP-RE / Parkera rätt build investigation); the
implementation is in progress, tracked in the plan below, and each part is Proposed until its PR merges. §3
(*Independent qualification*), §8 and step 14 are amended by [ADR 0030](0030-automated-release-qualification.md):
qualification runs automatically in this repository's CI against the published release; the criteria are unchanged.

## Context
NGA builds under Design C (ADR 0028): the project stays the Bazel root module and the `dev-platform bazel` launcher
supplies the verified rules_rust, Rust toolchain and lint policy from outside the repository. Two further projects
are to move onto the same baseline, and they show what the platform does not cover yet:

| | NGA | MCP-RE | Parkera rätt |
|---|---|---|---|
| Build | Bazel 9.3.1 under Design C | Bazel 9.2.0, its own rules_rust 0.70.0 and `rust.toolchain` (stable and a nightly) | Cargo, maturin, cargo-ndk, xcodebuild; no Bazel |
| Rust crates | none | `crate.from_specs` (crate_universe) | `Cargo.lock` |
| Python | none | its own rules_python 1.7.0, CPython 3.14.7 | uv, Python 3.13 |
| Bindings | none | rules_rust_pyo3 (its own macro), a Node addon | PyO3 0.30 through maturin, UniFFI 0.33 |
| Targets | host, `aarch64-unknown-none-softfloat` | host, Linux cross builds (zig C toolchain) | host, iOS device and simulator (XCFramework), Android `arm64-v8a` (NDK 27.3) |
| Verification tools | Kani, TLA+ | Charon (nightly), Kani | none |
| Cargo control | none needed | a static text scan in CI | none |

Cargo runs in places that are not obvious: crate_universe runs it inside a Bazel repository rule to resolve and to
render the dependency graph; rules_rust hands the toolchain's `cargo` to every build script as `CARGO` and to rules as
a make variable; maturin, cargo-ndk, `napi build` and UniFFI's library-mode bindgen (`cargo metadata`) run it
themselves. MCP-RE's gate reads committed text and cannot see any of these.

## Decision
1. **One authority.** Dev Platform is the sole development environment authority for every project. It owns one
   common toolchain baseline and the capabilities built on it. A project owns its application source, its dependency
   declarations, its application targets and its tests. It does not own toolchains, build-system extensions,
   dependency-resolution mechanisms, provisioning mechanisms or a competing development configuration, and there are
   no project-local exceptions. In Bazel terms a project may write `BUILD` targets and macros that compose platform
   and native rules; it may not define `rule()`, `aspect()`, `repository_rule()`, `module_extension()`,
   `toolchain()` registrations or `--extra_toolchains`, nor depend on a module that the platform supplies or
   replaces. This narrows ADR 0028 decision 1, which let the root module keep its own rules, extensions and toolchain
   registrations: those become violations that the platform reports and the verified run refuses (5).
2. **Repository isolation and Design C stand.** `dev-platform.toml` remains the only platform file in a project
   (ADR 0027). Every capability below is delivered the Design C way: a verified module tree derived from release
   pins outside the repository, passed with `--override_module` and enforced by the launcher, which appends its flags
   last and refuses the options that would replace them.
3. **Cargo never executes.** This holds for builds, tests, dependency resolution, lock generation, toolchain
   provisioning and every helper, directly or indirectly, and is enforced at three independent layers:
   - *Structural prevention.* No release contains a working Cargo. Where a rule needs a `cargo` file (rules_rust's
     `rust_toolchain.cargo`, `CARGO` for build scripts, the `$(CARGO)` make variable), the derived rules_rust tree
     provides a platform stub instead of the downloaded component. The stub records the attempt outside the
     repository and exits non-zero. Host provisioning installs no Cargo (ADR 0025). The launcher runs Bazel with
     `CARGO*` and `RUSTUP*` removed from the environment and with rustup proxy directories removed from `PATH`. It
     refuses `--repo_env`, `--action_env`, `--host_action_env`, `--test_env` and `--define` values that name `CARGO*`
     or `RUSTUP*`, and `CARGO_BAZEL_*`. crate_universe is never loaded: the platform's dependency extension (4)
     replaces it, and a project `crate.*` tag fails closed.
   - *Detection.* The run record (`dev-platform.bazel-run/v1`) carries `cargo_invocations`. The stubs record into a
     ledger kept per Bazel output root, because an action that ran Cargo and ignored its failure is cached and never
     executed again. A run is verified only while that ledger is empty. Clearing it takes removing the output base
     and the ledger. A static `dev-platform` check, ported from MCP-RE's
     `no_cargo_execution_gate.py` (Apache-2.0, attributed) and extended to `.bzl`, `BUILD`, `MODULE.bazel`, rc files,
     shell, Python, `build.rs` and CI workflows, reports Cargo invocations and the tools known to run Cargo: maturin,
     cargo-ndk, `napi build`, cargo-* subcommands, and UniFFI bindgen without an explicit configuration.
   - *Independent qualification.* Negative tests run in `dev-platform-qualification-fixture`, not in this repository.
     Each must be refused or stopped by the stub: a crate_universe extension, a build script that executes `$CARGO`,
     a repository rule that executes `cargo`, `--repo_env=CARGO=...`, and a `cargo` first on `PATH`. The stub's
     record and the run record must both name the attempt.
4. **The platform owns the dependency lifecycle.** This resolves the open package-management question of #190.
   - The project declares direct dependencies once, in `dependencies.toml`: crates with version requirements,
     features and the target platforms they apply to, and Python distributions with version specifiers.
   - `dev-platform deps lock` resolves the full transitive graph without Cargo, from the crates.io sparse index and
     the Python package index. It writes `dependencies.lock`: exact versions, the source and sha256 of every archive,
     and the enabled features and dependencies per target platform. `deps update [names]` re-resolves within the
     declared requirements; `deps verify` proves that the lock satisfies the declarations and is complete. All three
     run outside Bazel and are Dev Platform commands. Both files are project-owned and committed; the platform writes
     them only on the owner's command, as `update --write` does for `dev-platform.toml`.
   - In Bazel a platform module extension, shipped in the derived tree, reads only the lock. It fetches every archive
     by sha256 and generates its `BUILD` file (rules_rust `rust_library` and `cargo_build_script`, rules_python
     wheels). It never resolves. A lock that does not match the declarations fails the build. crate_universe and a
     project `pip.parse` are not used.
   - Native C dependencies built by build scripts (the `cc` crate) use the platform's C toolchain for the target.
5. **Python is delivered like Rust (Design C for Python).** The launcher derives a verified rules_python tree pinned
   to the release's CPython and passes it with `--override_module=rules_python=...`. It refuses root Python
   toolchains, other versions and version files, and appends the platform's Python toolchains last. Ruff, ty, pytest
   and coverage run as Bazel actions from that tree, and `dev-platform bazel lint` covers Python as it covers Rust.
   Because overriding rules_python changes the lock digest of its non-reproducible `uv` extension, the platform
   writes the lock (`dev-platform bazel lock`, through the overlays); every other run verifies it read-only.
6. **Capabilities are central.** The platform supplies, versions and qualifies:
   - *PyO3:* rules_rust_pyo3 pinned to the platform's rules_rust, and a PyO3 toolchain bound to the release's
     CPython. The project's `pyo3` crate version is a dependency declaration; the platform states which versions and
     abi3 levels each release qualifies.
   - *Python packaging:* a platform rule that builds wheels from Bazel targets (pure and with extension modules),
     with platform tags derived from the target platform. maturin is not used.
   - *UniFFI:* the bindgen as a Bazel action with its configuration passed explicitly (no `cargo metadata`). The
     project's `uniffi` crate version is a dependency declaration that must match the bindgen version the release
     qualifies.
   - *Mobile cross-compilation:* the target triples `aarch64-apple-ios`, `aarch64-apple-ios-sim`,
     `aarch64-linux-android` and `x86_64-linux-android`. Each has a pinned `rust-std`, a Bazel platform and a `dp-*`
     configuration, alongside the existing `aarch64-unknown-none-softfloat`.
   - *Native library packaging:* XCFramework assembly for Apple targets, and jniLibs directories and AAR assembly for
     Android, as platform rules.
   - *Apple toolchain:* the release pins the Xcode version and build and the iOS and iOS-simulator SDK versions. The
     launcher verifies them (`xcodebuild -version`, `xcrun --show-sdk-version`, and the `DEVELOPER_DIR` it selects) and
     refuses a mismatch. Xcode is machine provisioning: the platform verifies it but does not install it. iOS targets
     build on `darwin-arm64` hosts only.
   - *Android NDK:* a pinned NDK fetched by sha256 through the platform's own NDK extension in the rules_rust overlay,
     only when an Android platform is built for; its clang and lld are the cc toolchains; no host install
     (rules_android_ndk only configures an NDK already on the machine). Mobile targets are built only through the
     launcher.
   Project-specific use of these (which targets, crate types, module names, bundle and package identifiers, binding
   languages) stays in the project's `BUILD` files.
7. **Specialized verification toolchains come under platform authority.** Kani, Charon and the Rust nightly it needs,
   TLA+ tools, and any further verification toolchain a project uses, are release pins with hashes. They are delivered
   like the other toolchains and run only through platform rules. A project declares no toolchain, nightly or tool
   download of its own; a nightly exists only as a platform pin with a stated purpose.
8. **Qualification is independent and external** (where and how: amended by ADR 0030). `dev-platform-qualification-fixture` is the consumer that
   qualifies each capability against a release: an independent project with only `dev-platform.toml`, its
   `dependencies.toml` and lock, and application targets. Acceptance requires all of the following from cold caches
   (fresh output base and repository cache), each with a verified run record whose `cargo_invocations` is empty:
   - host Rust with crate dependencies;
   - a dependency update through `deps update`;
   - a native C dependency (a `cc` build script, e.g. bundled SQLite);
   - a PyO3 extension imported by a `py_test`, and a wheel;
   - UniFFI bindings;
   - iOS device and simulator libraries, with their Mach-O platform checked, and an XCFramework;
   - Android libraries, with their ELF machine checked, and an AAR;
   - the negative tests of 3.
   NGA is requalified against the same release.
9. **Migration follows qualification.** MCP-RE and Parkera rätt migrate onto the qualified release, and the
   project-local mechanisms named in the context are removed in their repositories by their owners. The platform does
   not change consumer repositories or shared machine provisioning without the owner's approval.

## Consequences
- ADR 0028's limitations on Python, `dependencies.toml` and lint scope are closed by 4 and 5. Its decision 1 is
  narrowed by 1.
- ADR 0025's statement that crate_universe is outside the platform's decision is replaced by 3 and 4.
- Every release carries more pins (NDK, Xcode and SDK versions, PyO3 and UniFFI tooling, verification toolchains)
  and qualifies each against the fixture. A rules_rust or rules_python bump re-qualifies the anchors of both trees.
- The platform's own Cargo profiles (`rust-cargo`, `rust-cargo-1.99`) and its `cargo` adapter (`cargo test
  --locked`) contradict 3 and are retired.
- Projects lose freedom they have today: their own rules_rust or rules_python version, a nightly toolchain, custom
  repository rules and extensions, crate_universe, and maturin. This is intended.
- The resolver is platform code and is qualified like the toolchains. It must reproduce Cargo's feature unification
  and target-specific dependencies for the graphs the consumers use; a graph it cannot resolve is refused, never
  approximated.

## Implementation plan (focused PRs, each independently reviewable)
1. This ADR.
2. Cargo tripwire: stub component in the derived rules_rust tree, environment scrub, option refusals,
   `cargo_invocations` in the run record.
3. Static no-Cargo check (port of MCP-RE's gate, extended).
4. Static authority check of 1 (project-defined rules, aspects, repository rules, extensions, toolchains), refused
   by the verified run.
5. Retire the Cargo profiles and the `cargo` adapter.
6. Design C for Python: derived rules_python tree, launcher delivery, Python lint.
7. Dependency lifecycle: `dependencies.toml`, the resolver, `dependencies.lock`, `deps lock|update|verify`;
   crates first, then Python distributions.
8. Dependency extension: lock-only Bazel repositories for crates and wheels, including build scripts and native C.
9. PyO3 and wheel packaging.
10. Android: targets, pinned NDK, jniLibs (an AAR once a Kotlin/Java toolchain is pinned).
11. iOS: targets, Xcode and SDK verification, XCFramework.
12. UniFFI.
13. Verification toolchains (Kani, Charon with its nightly, TLA+).
14. Release qualification in `dev-platform-qualification-fixture`, with NGA requalified. Amended by ADR 0030:
    automated release qualification in this repository's CI; NGA requalification needs the owner's authorization.
