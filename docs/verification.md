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
