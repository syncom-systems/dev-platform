# 0030 Automated release qualification in Dev Platform CI

Status: Ratified (owner decision, 2026-12-08: "The architectural direction is approved. Establish ADR 0030 and
proceed with automated release qualification within Dev Platform CI"). Amends [ADR 0029](0029-sole-development-environment-authority.md)
§3 (*Independent qualification*), §8 and implementation step 14. The acceptance criteria of ADR 0029 §8 and the
owner's acceptance table ([qualification-0.18.0.md](../qualification-0.18.0.md)) are unchanged; this ADR changes
where and how they are executed, not what they require.

## Context
ADR 0029 §8 placed qualification in `dev-platform-qualification-fixture`, a separate private repository, run as a
recurring task commissioned by hand for each release (fixture issue #2 for 0.18.0). The properties that make
qualification worth having are independence of the acceptance criteria from the implementation, isolation of the
execution from the implementation's checkout, and a durable verdict bound to the exact release. A separate
repository is one way to get them. It is not one of them. Commissioning by hand makes qualification late,
optional and unrepeatable.

The repository already holds most of the parts. The release-mode pilot and `consumer-pilot.yml` install a
published release through its trusted installer and run it as a consumer. `consumer-pilot-attest.yml` attests
evidence in a separate job, and `verify_release.py` is an independent verifier that imports nothing from the
implementation. The pre-merge `qualify` job, `verify-toolchains` and `verify_fixture.py` run real tools, but on
the change's own checkout (`PYTHONPATH=src`), so they are implementation evidence.

## Decision
1. **Qualification is an automated CI responsibility of this repository.** The workflow `qualify-release`
   qualifies every published release. It runs when a release's records (`releases/<version>/identity.json`)
   merge to `main`, which is the first point at which the ordinary consumer path (`dev-platform install
   --version V`) can resolve the release. It can also be dispatched on `main` for any published version, including
   historical releases. Nobody commissions it, and no acceptance is recorded by hand (ADR 0024).
2. **The criteria and their enforcement are under ratified authority.**
   - The criteria are ADR 0029 §8 and the owner's acceptance table. `qualification/criteria.json` transcribes them
     as criteria, cases and required hosts.
   - The table [Ratified criteria](#ratified-criteria) below is the authority the transcription is checked
     against. A pre-merge check refuses a `criteria.json` that lacks a ratified criterion, or a required host of
     one.
   - Removing or relaxing a criterion, a case, a host or an expected outcome is a weakening. Only an owner-ratified
     amendment of that table, merged before the change that applies it, authorizes one. A separate pull request,
     a change record or a review does not.
   - The enforcement is in `qualification/` too (the case runner, the verdict and its verifier). Its changes are
     held to the same rule. It imports nothing from `dev_platform`; a test enforces this.
3. **Execution uses the published release only, through ordinary consumer interfaces.**
   - Each cell (a case group on a host) runs on a fresh GitHub-hosted runner with no `actions/cache` and empty
     platform, Bazel and repository caches.
   - The job checks out `qualification/` alone. It never holds the implementation's source tree and never sets
     `PYTHONPATH`.
   - The platform reaches the job only as the published artifacts:
     - the release's Homebrew formula from the tap, installed without `brew trust`;
     - the release archive, which `dev-platform install`/`setup` verify with the release's own pinned trusted
       installer;
     - the retained upstream artifacts.
   - Each case runs documented commands of the installed CLI: `install`, `setup`, `doctor`, `bazel`, `deps`,
     `no-cargo` and `authority`. A command a consumer cannot run is not used, even where that leaves a criterion
     unmet. The failure is the finding.
4. **The consumer is isolated in fact, not by sparse checkout.**
   - The case's consumer project is copied out of the checkout into the runner's temporary directory and made its
     own Git repository, with no parent repository and no platform files.
   - Before any case runs, the job asserts that no implementation source is reachable and that `dev-platform`
     resolves to the installed formula. It also asserts that the formula's tree digest equals the release's.
   - After every case, the consumer's tree must hold no file the platform wrote except `dev-platform.toml` and the
     committed lock (ADR 0027).
5. **The verdict distinguishes failure from incompleteness.** Each case's outcome is one of three:
   - `pass`: it ran and met its expectation.
   - `fail`: it ran and did not meet its expectation.
   - `error`: it did not complete, for example a runner fault, a timeout, cancellation, or an unreachable
     precondition outside the release.

   The aggregate verdict `dev-platform.qualification/v1` follows from the case outcomes:
   - `qualified` only when every (criterion, case, host) that the criteria require is present and `pass`;
   - `not-qualified` when any required case is `fail`;
   - `incomplete` otherwise.

   `incomplete` and `not-qualified` are never merged into one. Missing evidence is `incomplete`, never `pass`.
6. **The verdict is bound to the exact release identity.** The verdict records:
   - version, source revision, archive sha256 and tree digest, each checked against the published release and
     against `releases/<version>/identity.json`;
   - the Git tree digest of `qualification/` and the commit it came from;
   - the workflow run, its trigger, and each cell's runner image.
7. **The evidence is independently verifiable, not just digested.**
   - Each cell's complete evidence bundle is retained. The bundle holds the case records, the run records and
     the outputs that decide each outcome.
   - The verdict and every bundle are attested in a job of their own.
   - `qualification/verify_qualification.py` re-derives the verdict from the bundles and the criteria. It checks:
     - the attestations' signer (this repository's `qualify-release` workflow on `main`);
     - the release identity;
     - coverage;
     - every digest.

     It imports nothing from `dev_platform`.
   - The records step commits the verdict, the bundles and the attestation bundles to
     `releases/<version>/qualification/`. That is the existing records store; nothing new is created, and a
     published release stays immutable.
8. **Authority is separated by job.**
   - Execution jobs hold `contents: read` only. The read-only job token reaches only the release's installer
     (`gh attestation verify`).
   - Only the attest job holds `id-token` and `attestations: write`. It checks nothing out and runs nothing from
     the release.
   - No CI job holds write access to the repository. Records are written by the existing records flow (`tools/release.py`,
     the operator's pull request, merged when its checks pass) after `verify_qualification.py` accepts the
     attested run.
   - The trigger is validated before anything runs:
     - a push to `main` that adds `releases/<version>/identity.json`, or a dispatch on `main`;
     - a published, immutable, non-draft GitHub release for that tag;
     - a tag commit equal to the recorded source revision.

     Evidence is accepted only from cells of the same workflow run and attempt.
9. **Hosts and host provisioning.**
   - macOS: GitHub's hosted `xcode-27` arm64 runner, if runtime validation finds Xcode 27.2 (27B52) on it. No
     self-hosted runner is used.
   - Linux: `ubuntu-24.04`. Enabling unprivileged user namespaces on the ephemeral runner is approved
     provisioning. Refusal of a Lean check without them is itself a case.
   - Making upstream hosts unreachable on the ephemeral runner, for the retention case, is approved.
10. **What stays implementation evidence.** The pre-merge `qualify` job (profile conformance), `verify-toolchains`,
    `verify_fixture.py` and the unit tests remain merge gates. They are not qualification.
    `docs/consumer-compatibility.md` claims support from a release's `qualified` verdict.
11. **`dev-platform-qualification-fixture` is unchanged.** It keeps its ADR 0019 role (live approval-record
    qualification, `tools/qualify_live.py`). Capability qualification no longer runs there. Fixture issue #2 is
    superseded once 0.18.0 has an automated verdict.

## Ratified criteria
The authority for `qualification/criteria.json`. Hosts: `macos` is macOS arm64, `linux` is Linux x86_64.

| Id | Criterion (ADR 0029 §3, §8; acceptance table) | Hosts |
|---|---|---|
| `cold-cache` | representative builds and tests from empty caches, each run record `verified` with `cargo_invocations: []` | macos, linux |
| `deps-update` | add a crate, `deps update` one crate, re-lock; the build follows the lock; a hand-edited lock is refused | macos, linux |
| `native-c` | a crate with C sources built for the host, Android and iOS | macos, linux (iOS: macos) |
| `bindings` | a PyO3 extension imported by a `py_test` and an abi3 wheel installed and imported in the pinned CPython; UniFFI bindings generated and loaded | macos, linux |
| `mobile` | iOS device and simulator libraries with Mach-O platform checked and an XCFramework; Android libraries for arm64-v8a and x86_64 with ELF machine and 16 KB pages checked, and an AAR | iOS: macos; Android: macos, linux |
| `no-cargo` | build script and `genrule` running `cargo`/`$CARGO`, a crate_universe extension, a repository rule running `cargo`, `--repo_env=CARGO=…`, `cargo` first on `PATH`, Charon's nightly: each refused or the run not verified with the attempt recorded; `dev-platform no-cargo` flags a Cargo invocation in source | macos, linux |
| `verification-toolchains` | Kani, TLC/Apalache, Lean with Mathlib, Verus, Charon/Aeneas: positives and negatives; a project's own toolchain declaration refused | macos, linux |
| `lean-boundaries` | an undeclared import and `import Lake` fail; elaboration-time network fails; without user namespaces the check is refused | macos, linux (refusal: linux) |
| `retention` | the release's retained assets equal the manifest's pins and licences; a build with upstream unreachable fetches the pinned bytes | macos, linux |
| `host-prerequisites` | the pinned Xcode selected beside another, without changing `xcode-select`; a clean install from the tap without `brew trust` | Xcode: macos; tap: macos, linux |
| `isolation` | after setup and every case: no platform-written file in the consumer except `dev-platform.toml` and the committed lock | macos, linux |

## Authorized criteria changes

The owner decided on 2026-12-29 that the platform has one Lean, and that what was duplicated for a second Lean is
removed. These cases ran some of their tests once for each of two Leans. They now run each test once, on the release's
Lean, and the step that existed only for the second Lean is removed. No kind of check is removed.

| Case | Change |
|---|---|
| `lean-module-system-use` | evaluated and replayed: 4 tests become 2 |
| `lean-sealed-library` | 4 tests become 2; the client of the exported view is built once; the step for a private import on the second Lean is removed |
| `lean-consumer-check` | 2 tests become 1; one negative control in place of two |
| `lean-verdict-test` | 6 tests become 3 |

## Root failures and dependents
A case that fails after an earlier step of its cell failed (`preflight`, `tap-install`, or the consumer's setup) is
recorded with `blocked_by`; the verdict's `failures` lists the roots (non-passing cases that ran, and a failed
preflight) and, for each dependent, its root. This is evidence for the reader and never changes the state: a dependent
is non-passing like any other, no criterion passes on a dependent, and `incomplete` and `not-qualified` keep their
meaning (decision 5). Verdicts recorded before this field are re-derived without it.

## Consequences
- Qualification costs runner time for each release, including hosted macOS minutes. The repository is public, so
  hosted runners are not billed. The Mathlib case is the longest.
- A release can be `not-qualified` after publication. It stays published and immutable, and the fix is a new
  release. Consumers and migrations (NGA, MCP-RE, Parkera rätt) gate on a `qualified` record. None is migrated
  by this ADR.
- Independence rests on ratified criteria, a separate verifier and isolated execution, not on a second repository.
  The ratified criteria are mechanically checked; the case code is under the same rule. A reviewer still has to
  see that a change to it does not weaken a case.
- A rerun after `incomplete` is routine. A rerun after `not-qualified` produces a new verdict, and every verdict
  is retained in the records, so a later pass cannot hide an earlier failure.

## Implementation plan
1. This ADR, and the documentation it amends.
2. `qualification/`: criteria, verdict schema, case runner, verifier, ratified-criteria check, unit tests.
3. Qualification consumers and the `qualify-release` workflow (execution, aggregation, attestation).
4. Records: `tools/release.py qualification` verifies an attested run and records it.
5. 0.18.0 qualified through the workflow; fixture issue #2 superseded.
