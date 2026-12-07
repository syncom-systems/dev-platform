# 0.18.0: the candidate for qualification (ADR 0029, ADR 0030)

This brief states what the candidate claims and where the implementation evidence is. Implementation evidence is
not qualification. Qualification is a consumer using a **published release** through the documented consumer
path, never this repository's implementation checkout. Under [ADR 0030](adr/0030-automated-release-qualification.md)
it runs automatically in this repository's `qualify-release` workflow, against criteria transcribed in
`qualification/criteria.json` from the table below (and ADR 0029 §8). It supersedes the request in
`dev-platform-qualification-fixture` issue #2 once 0.18.0 has an automated verdict.

## What the qualifier starts from

- **The published release `v0.18.0`.** Take its archive, identity record, retained upstream artifacts
  (`dev-platform-0.18.0.retained.json`) and Homebrew formula from the release and the tap. Do not take them from
  this repository.
- **The owner's decisions on host prerequisites** ([decisions](decisions-adr-0029.md)):
  - Xcode 27.2 (27B52) is installed on the qualifying Mac by its provisioning. Dev Platform finds and selects
    it.
  - The NDK comes through Bazel.
  - Homebrew needs no trust step beyond the qualified install.
  - A Linux host needs unprivileged user namespaces for Lean's sandbox
    ([What a Lean check can reach](verification.md#what-a-lean-check-can-reach)).
- **Not qualified yet.** 0.18.0 is not qualified until a `qualified` verdict for these released artifacts is
  recorded in `releases/0.18.0/qualification/`. The implementation's CI, the verify-toolchains evidence and the
  unit tests are not qualification.

## Acceptance criteria (the owner's ruling) and what qualifies each

| Criterion | The candidate's mechanism | What the qualifier must show, from the published release | Implementation evidence (not qualification) |
|---|---|---|---|
| Representative **cold-cache** builds | the launcher with fresh `--output-user-root`, `--repository-cache` and platform cache; every fetch is pinned by sha256 | a build and test from empty caches on each host (macOS arm64, Linux x86_64), with the run record `verified` and `cargo_invocations: []` | `verify-toolchains` CI (fresh runner caches); local runs |
| **Dependency updates** | `dev-platform deps lock/update/verify` (crates), the Python lock; `dependencies.lock` read by the crate extension, never resolved by Cargo | add a crate, `deps update` one crate, re-lock; the build follows the lock; a hand-edited lock is refused | #203/#204/#206 PR evidence |
| **Native C dependencies** | build scripts with cc-rs on the platform's cc toolchains (host, NDK, Xcode) | a crate with C sources (e.g. `ring`) built for host, Android and iOS | #204 (ring, rustls), #208/#209 (ring's C and assembly per target) |
| **Rust/Python bindings** | `dp_pyo3_module`, `dp_py_wheel` (abi3), UniFFI without Cargo | build a PyO3 abi3 wheel, install it into the pinned CPython and import it; UniFFI bindings generated and loaded | #205 (wheel in 3.15.1 and 3.9), #207 |
| **iOS and Android builds** | pinned Xcode verified before Bazel; XCFramework; NDK r30 Bazel-managed; jniLibs | XCFramework for device and simulator; `.so` for arm64-v8a and x86_64, inspected (ELF, 16 KB pages) | #208, #209 (macOS only so far) |
| **Negative: Cargo cannot execute** | structural prevention (no cargo component, stub `cargo`, crate_universe refused, no-cargo check), detection (tripwire ledger per output root), refusal (run not verified) | a build script and a `genrule` that run `cargo` and `$CARGO` → the run is **not verified** and the attempts are recorded; the same on Charon's nightly; `dev-platform no-cargo` flags a Cargo invocation in source | #197, #198, #216; `verify-toolchains` cargo negative |
| Verification toolchains under authority | Kani, TLC/Apalache, Lean 4.35 + 4.31 with Mathlib (no Lake tool; Lake's library only as a declared target), Verus, Charon/Aeneas with dependencies | each tool's positive and negative from the published release; a project's own declaration of a verification toolchain is refused | `verify-toolchains` CI; docs/verification.md |
| Lean's enforced boundaries | core directory holds only Init/Std/Lean; LEAN_PATH of declared roots; host's real sandbox with `block-network` | an undeclared import (also `import Lake`) fails; elaboration-time network fails; on Linux without user namespaces the check is refused | `verify-toolchains` CI (#218), docs/verification.md |
| Retention of upstream artifacts | commit archives retained as release assets with an attested provenance record; Bazel falls back to them under the same digest | the release's retained assets equal the manifest's pins and licences; a build with the upstream URL unreachable still fetches the pinned bytes | docs/artifact-retention.md, unit tests |
| Host prerequisites | Xcode selected and verified by the launcher (no `xcode-select` change); `brew install` by qualified name, no `brew trust` | a Mac with the pinned Xcode beside another builds iOS with the pinned one; a clean machine installs from the tap without `brew trust` | unit tests; homebrew CI (#202); tap run 47600254267 |
| Repository isolation and Design C preserved | only `dev-platform.toml` written by the platform; overlays from outside the repository | the qualification repository's tree after setup and builds: no platform-written files besides `dev-platform.toml` (and the committed lock) | #192, ADR 0027/0028 |

## Then

- **NGA** is requalified against the same release, when the owner authorizes it.
- **MCP-RE and Parkera rätt** may migrate to it later; that is outside the current authorization. Their current
  setups (Lake, `/opt` installs, Docker, Cargo) are reference evidence only. They are not the platform's design.
