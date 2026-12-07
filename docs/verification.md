# Verification toolchains

[ADR 0029](adr/0029-sole-development-environment-authority.md), decision 7.

## Ground rules

Verification tools are release pins with hashes, and they run only through the platform's rules in
`@rules_rust//dev_platform:verify.bzl`. A project declares no verification toolchain, nightly or tool download of
its own. A Rust nightly exists only as a pin that serves one tool, and its purpose is stated in the manifest.

Bazel fetches a tool only when one of its targets runs. Like mobile targets, verification tools are built only
through `dev-platform bazel` (Design C).

The profile `rust-aarch64-none-verify-bazel-9.3` is `rust-aarch64-none-bazel-9.3` with the verification tools.

## Kani

| Pin | Version | Pinned by |
|---|---|---|
| `kani` | 0.68.0 | the SHA-256 digest GitHub publishes for each release asset |
| `rust-nightly-kani` | nightly-2026-08-21 (rustc 1.100.0-nightly 8925ea358) | the Rust channel manifest of that date |

`rust-nightly-kani` provides `rustc` and `rust-std`. Its purpose: Kani's compiler links that nightly's
`rustc_driver`.

```starlark
load("@rules_rust//dev_platform:verify.bzl", "dp_kani_test")

dp_kani_test(
    name = "order_proofs",
    srcs = ["lib.rs", "order.rs"],
    crate_root = "lib.rs",
    edition = "2024",
    harnesses = ["antisymmetric", "total"],   # each must be checked and verified
)

dp_kani_test(
    name = "order_mutant_rejected",           # a negative control
    srcs = [":mutant_crate"],
    crate_root = "mutant/lib.rs",
    must_fail = True,                          # Kani must report a failing harness
)
```

### How it runs

Kani runs standalone, from the bundle with the nightly beside it. It never uses `cargo kani`, rustup, or
`~/.kani`.

The test copies the crate into its scratch directory with its package layout. It puts the bundle's `bin` and the
nightly's `bin` first on `PATH` and removes Cargo and rustup variables from the environment.

### When the test passes

A test passes only if Kani exits 0, no harness fails, and every named harness was checked. A `must_fail` test
passes only if Kani exits non-zero and reports at least one failing harness.

### Evidence for the first release

- **Positive.** Two harnesses, with a satisfied `kani::cover!`, are verified.
- **Negative control.** A mutant (`<` changed to `<=`) is rejected on the antisymmetry harness, with the
  assertion named.
- **No Cargo.** Both tests are verified, and the run record shows no Cargo invocations.

## TLA+

| Pin | Version | Pinned by |
|---|---|---|
| `tla2tools` (TLC, SANY) | 1.7.4 | SHA-256 measured at admission (the release publishes no digest; it equals NGA's independent pin) |
| `apalache` | 0.62.3 | GitHub's asset digest |
| `jdk` | Temurin 21.0.13.1+2 | Adoptium's published checksums |

The JDK's stated purpose is to run TLC and Apalache, and it runs nothing else.

```starlark
load("@rules_rust//dev_platform:verify.bzl", "dp_apalache_test", "dp_tla_tool", "dp_tlc_test")

dp_tlc_test(
    name = "mutex_tlc_test",
    spec = "MC_Mutex.tla",
    config = "MC_Mutex.cfg",
    deps = ["Mutex.tla"],                 # modules the spec extends or instantiates
    workers = 4,
)

dp_tlc_test(
    name = "broken_mutex_rejected",
    spec = "BrokenMutex.tla",
    config = "BrokenMutex.cfg",
    must_fail = True,                     # a property must be violated
)

dp_apalache_test(
    name = "mutex_apalache_test",
    spec = "ApMutex.tla",
    inv = ["MutualExclusion"],
    length = 6,                           # also init, next, config
)

dp_tla_tool(name = "tlc", tool = "tlc")   # or sany, apalache: for tests that drive a tool themselves
```

**TLC.** A TLC test passes when TLC exits 0 and reports that no error was found. A `must_fail` test passes only on
a property violation, exit 10 to 13 (assumption, deadlock, safety, liveness). Any other failure, such as a parse
or configuration error, fails it.

**Apalache.** An Apalache test passes when the outcome is `NoError`. A `must_fail` test passes only on a
counterexample (exit 12).

**Isolation.** Each test runs in its own scratch directory, and the JVM's temporary directory is inside it.

### Evidence for the first release

- **TLC.** A mutual-exclusion model is checked: 4 distinct states, no error. A broken variant violates
  `MutualExclusion`, exit 12.
- **Apalache.** The same invariant holds up to length 6 (`NoError`). A broken next-state relation yields a
  counterexample, exit 12.
- **No Cargo.** All are verified with no Cargo invocations.

## Lean

| Pin | Version | Pinned by |
|---|---|---|
| `lean` | 4.35.0 | GitHub's asset digest for the official release archive (equal to NGA's independent pins) |

Lean runs standalone from the release archive: the `lean` binary, its shared libraries and the compiled core
library (`Init`, `Std`, `Lean`). There is no elan, no Lake and no package fetch, so a proof depends only on what
ships in the archive.

```starlark
load("@rules_rust//dev_platform:verify.bzl", "dp_golden_test", "dp_lean_library", "dp_lean_report")

dp_lean_library(
    name = "order",
    srcs = ["Order/Basic.lean", "Order/Total.lean"],
    modules = {                           # module -> the modules of this library it imports
        "Order.Basic": [],
        "Order.Total": ["Order.Basic"],
    },
    deps = [],                            # other dp_lean_library targets
)

dp_lean_report(name = "audit", src = "Audit.lean", deps = [":order"])     # e.g. an axiom audit
dp_golden_test(name = "audit_test", report = ":audit", golden = "register.golden")
```

- **One action per module.** Each module is checked by its own action, so a change re-checks only that module
  and what depends on it.
- **Declared imports only.** An action sees only its declared imports' compiled files, so an undeclared import
  fails.
- **Warnings are errors.** A `sorry` therefore fails the build.
- **Golden test.** `dp_golden_test` passes only when the report equals its golden file byte for byte.

### Evidence for the first release

- **Positive.** A two-module library checks. Its axiom audit (`Lean.collectAxioms`) equals the golden file.
- **Negatives.**
  - A `sorry` fails with "declaration uses `sorry`".
  - An undeclared import fails, because the module's object file is not visible.
  - A golden file that omitted `Quot.sound` failed the audit test.
- **No Cargo.** All are verified with no Cargo invocations.

### Not yet: Lake and Mathlib

Lean projects built with Lake against Mathlib, such as MCP-RE's Lean 4.31.0 proofs, need a second Lean version
and Mathlib's sources and caches under platform authority. That is a separate decision.

## Verus

| Pin | Version | Pinned by |
|---|---|---|
| `verus` | 0.2026.10.18.7d82994 | GitHub's asset digest for the release archive (equal to MCP-RE's pin) |

`rust_verify` links the `librustc_driver` of the Rust it was built with. Verus therefore runs on the release's
own Rust toolchain, the one registered with rules_rust, and validation refuses a Verus pin built for another Rust
version. This release was built for 1.99.1, the profile's stable pin. It runs with no rustup
(`VERUS_USE_RUSTUP=0`), on the release's Z3, and with Cargo and rustup variables removed.

```starlark
load("@rules_rust//dev_platform:verify.bzl", "dp_verus_test", "dp_verus_verify")

dp_verus_verify(name = "arith_verus", crate = ":arith")                 # the ordinary rust_library
dp_verus_verify(name = "user_verus", crate = ":user", verus_deps = [":arith_verus"])

dp_verus_test(name = "arith_test", verification = ":arith_verus", min_verified = 2)
dp_verus_test(name = "broken_rejected", verification = ":broken_verus", must_fail = True)
```

- **`dp_verus_verify`.** It reads the crate's sources, root, edition and dependencies from the Bazel target, so
  Verus checks exactly the crate Bazel builds. `spec_features` turns on specification features for this run only.
- **Recorded results.** The prover's report, log and exit status are recorded, so a failed proof is a result
  rather than a build error.
- **Verified dependencies.** A dependency named in `verus_deps` is replaced by its Verus build and exported
  specifications. rustc's build of that dependency is never used.
- **`dp_verus_test`.** It passes on exit 0 with no errors and at least `min_verified` verified functions. With
  `must_fail`, it passes only when Verus reports an error.

### Evidence for the first release

- **Positive.** A library verifies with 2 functions. A dependent crate verifies against the library's exported
  specification.
- **Negative control.** A false postcondition is rejected with "postcondition not satisfied".
- **No Cargo.** All are verified with no Cargo invocations.
