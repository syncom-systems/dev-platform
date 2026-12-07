# Consumer compatibility (adoption contract evidence)

`tests/test_compat.py` runs synthetic consumers against real releases that are built, packed and
installed with the operator code paths (`release build|pack|install`). No production consumer is
involved. Host tools are emulated only where a real one would make the suite non-hermetic (fake
`bazel`/`cargo` on `PATH`, a python-emulated `rustc` probe); the platform code under test is real.

| Consumer | Profile | Demonstrated |
|---|---|---|
| Python | `python` (closure digest of the interpreter file) | pinned run, `closure-verified`, certified at `full` on a clean git tree; `python-weak` admits but cannot certify |
| Rust, Bazel-only | `rust-bazel` | `bazel_only` init never proposes Cargo; Bazel adapter runs; tools `bazel-locked` (pinned toolchain archive sha256 in `MODULE.bazel` and in the resolved lock; Bazelisk-verified binary digest) |
| Mixed Python+Rust, Bazel | `mixed-bazel` | three Bazel-managed toolchains reconciled, no host tool consulted |
| Rust, Cargo | none (retired, ADR 0029) | `init` refuses a Cargo-built project (exit 2); a `cargo` adapter, or an `exec` check running cargo, cargo-*, rustup, maturin or cross, is refused |

Scenarios: side-by-side releases; upgrade and **rollback of the platform pin** (explicit edit; old
release byte-identical); tampering with an installed release (exit 3, other pins unaffected);
version mismatch (not installed, digest of another release, unknown profile); installer refusing a
wrong-digest or corrupt archive and leaving the store untouched; declaration drift (Bazel version,
toolchain digest, digest missing from the resolved graph, removed Bazelisk pin) all blocking
admission with `assurance = diagnostic`; a toolchain upgrade being a new release the consumer adopts
in two explicit steps (pin, then its own declaration).

Not covered: real Bazel/Cargo execution, Bazel repository-rule resolution beyond declared inputs,
Windows, and application-release rollback (milestone M4).

## Profile conformance (real execution) versus adoption-contract tests
`tests/test_compat.py` above exercises the adoption contract with emulated tools. It is **not**
evidence that any compiler or build-system integration works. `tools/qualify.py` (CI `qualify` job) runs each
profile on real tools, on the platforms listed, from the change's own checkout. That is implementation evidence,
a merge gate, not qualification. A release's support is claimed only from its recorded `qualified` verdict
(`releases/<version>/qualification/`, [ADR 0030](adr/0030-automated-release-qualification.md)), which qualifies the
published release through ordinary consumer interfaces. Profile conformance:

| Profile | Fixture | Real tools | Platforms | Identity established |
|---|---|---|---|---|
| `python` | `fixtures/python-only` (CI qualifies `fixtures-real/python-locked`, same checks plus a hash-locked dependency and a zipapp artifact for the application-release chain, from 0.4.0) | pinned CPython (python-build-standalone) | linux-x86_64, darwin-arm64 | `closure-verified` |
| `rust-bazel-9` | `fixtures-real/rust-bazel-9` | Bazelisk 1.29.0 -> Bazel 9.2.0 -> rules_rust 0.74.0 -> rustc 1.97.1 (edition 2024) | linux-x86_64, darwin-arm64 (CI `qualify`) | as `rust-bazel`; its undeclared-module negative case uses a module absent from the resolved graph (rules_rust 0.74 already resolves abseil-cpp) |
| `rust-bazel` | `fixtures-real/rust-bazel` | Bazelisk 1.29.0 -> Bazel 8.4.2 -> rules_rust 0.61.0 -> rustc 1.85.0 | linux-x86_64, darwin-arm64 | launcher `closure-verified`; Bazel binary digest enforced by Bazelisk at execution; rules_rust source pinned through the resolved `MODULE.bazel.lock`; `--lockfile_mode=error` |

Each conformance run also runs must-be-rejected scenarios (tampered resolved graph, undeclared module
change, declared Bazel/Rust version drift, failing test) and requires every one to be rejected.
The `rust-cargo` and `rust-cargo-1.99` profiles of earlier releases are retired (ADR 0029: Cargo never executes);
releases that contain them are unchanged. Not claimed (no shipped profile, only synthetic evidence): Python-in-Bazel
(`rules_python`) and mixed consumers, Windows, Linux aarch64.

## Consumer pilot (v0.2.0): flight
`pilot/consumers.json` + `tools/pilot.py` + workflow `pilot` install a release with the trusted installer, run
`init`/`doctor`/`check --stage full` against `syncom-systems/flight` at a pinned commit (read-only, nothing
pushed) and record findings. Observed so far (evidence about adoption friction, not qualification):
- published 0.1.2: installs and resolves; `init` proposes the wrong check for a Rust workspace with an incidental
  `.py` file (fixed in head); the pinned rustc 1.85.0 cannot build flight's locked dependencies (need >= 1.88).
- head with `rust-cargo-1.99`: linux-x86_64 admitted and certified; darwin-arm64 not certified because one test
  needs a terminal/tmux that is outside the evidence (issue #60).
