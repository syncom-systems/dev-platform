# Compatibility: what a release carries, what it was shown with, and how a project moves between versions

[ADR 0035](adr/0035-complete-polyglot-platform.md) decision 12. A version here is one the platform pins by hash
in `toolchains/manifest.json`; a project selects among them and supplies none.

## Profile `rust-python-node-verify-bazel-9.3`

| Component | Version | Notes |
|---|---|---|
| Bazel (Bazelisk 1.30.0, binary digest enforced) | 9.3.1 | `.bazelversion` in the project names the same version |
| rules_rust | 0.74.0 | verified tree; crate_universe and Cargo removed |
| rules_python | 2.4.5 | verified tree; `pip.parse` and uv removed |
| aspect_rules_js, rules_nodejs | 3.6.1, 6.7.7 | verified trees; supplied when the project depends on `aspect_rules_js` |
| rules_oci | 2.3.5 | verified tree; supplied when the project depends on `rules_oci` |
| hermetic_cc_toolchain, zig | 4.3.0, 0.15.2 | verified tree; C for the Linux targets |
| Rust (rustc, rust-std, clippy, rustfmt, rust-src, llvm-tools) | 1.99.1 | edition 2024 default; a target states its own |
| CPython | 3.15.1 (default), 3.14.9 | `[platforms] python = "3.14"` |
| Node.js | 24.24.0 (default), 20.20.2, 22.24.0, 26.15.1 | `[platforms] node`; `node_versions` on test rules |
| Ruff, Ty, pytest, pytest-cov, coverage | 0.17.2, 0.0.91, 9.1.1, 7.1.0, 7.17.0 | locked for each CPython line |
| Kani | 0.68.0 (its nightly 2026-08-21) | |
| Verus | 0.2026.10.18.7d82994 | |
| Lean, Mathlib | 4.37.1, v4.37.1 | with Aesop, Batteries, Plausible, ProofWidgets, Qq, ImportGraph |
| Charon, Aeneas | nightly-2026.12.16, nightly-2026.12.25-e70d34e | Charon's Rust nightly 2026-11-25 |
| TLA+ tools, Apalache (JDK) | 1.7.4, 0.62.3 (21.0.13.1+2) | |

| | Supported |
|---|---|
| Hosts | macOS arm64, Linux x86_64 |
| Targets | the host; `x86_64-unknown-linux-gnu` and `aarch64-unknown-linux-gnu` (glibc 2.28) from either host |
| Node.js addons (`dp_napi_addon`) | `darwin-arm64`, `linux-x64-gnu`, `linux-arm64-gnu` |
| Python wheels (`dp_py_wheel`) | `macosx_11_0_arm64`; `manylinux_2_28_x86_64` and `manylinux_2_28_aarch64` (checked) |

Combinations outside the table (another Bazel, another rules_rust, a Rust nightly of the project's choosing, a
CPython or Node.js the release does not pin, Windows, musl) are not supported and are refused where the launcher
can tell.

## What each combination was shown with

| Evidence | What it covers | Where |
|---|---|---|
| Unit | the launcher's derivation of each tree, the resolvers, the lock's verification, the audit | `tests/` (CI `check`) |
| Real execution, both hosts | every row of the first table in one build: `fixtures-real/polyglot` | `tools/polyglot_fixture.py` (CI `polyglot`) |
| Node.js lines | Vitest on 22, 24 and 26; a Rust addon loaded on 20, 22, 24 and 26 | `//web:matrix_node*`, `//web:native_test_node*` |
| CPython lines | a PyO3 `abi3` module imported on 3.14.9 (this fixture) and on 3.15.1 (`fixtures-real/baseline-mixed`) | `//ext:fm_test` |
| Linux targets | a binary with C sources (ring), a PyO3 module and an addon, for both targets, ELF machine checked | `--config=dp-linux-x86_64`, `--config=dp-linux-aarch64` |
| Qualification | the same, from the published release, as a consumer installs it | `qualification/criteria.json`, cells `polyglot-*` |
| A real consumer | MCP-RE at its commit of 2027-01-01, moved from Bazel 9.2.0, rules_rust 0.70.0 and rules_python 1.7.0 | [migration](migration-mcp-re.md) |

Vitest 5 needs Node.js 22.12 or later, so its matrix starts at 22; a project on Vitest 3 can include 20.

## Moving between versions

A project moves by pinning a release: `dev-platform update --write`, then `dev-platform bazel lock`. It does not
edit a toolchain version, because it declares none. What can change under it:

| Change in a release | What a project sees | Where it is stated |
|---|---|---|
| Bazel patch or minor (9.2 to 9.3) | `.bazelversion`; `MODULE.bazel.lock` rewritten by `bazel lock` | CHANGELOG "Moving a project" |
| rules_rust, rules_python, rules_js, rules_oci | the `bazel_dep` version; attributes a newer ruleset renamed or removed | CHANGELOG "Moving a project" |
| Rust | new lints (a project's `lint_config` decides what is an error); `rust-version` of newer crates | CHANGELOG |
| CPython, Node.js | a line is added freely; a line is removed only in a release that says so, one release after it is marked | CHANGELOG, this page |
| Lean, Mathlib, Charon, Aeneas | proofs and generated models may need porting: the release says what changed | CHANGELOG "Moving a project" |

The evidence for a version jump is not a statement here: it is a build of the consumer's pinned commit through the
release, before the consumer changes its pin. For the jump MCP-RE makes (Bazel 9.2.0 to 9.3.1, rules_rust 0.70.0
to 0.74.0, rules_python 1.7.0 to 2.4.5, Lean 4.31 to 4.37.1) that build and its findings are in
[migration](migration-mcp-re.md#what-the-version-jump-changed).
