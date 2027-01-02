# Changelog

## Unreleased
Fixed:
- **`bazel` and `deps` in a CI job find the release that `setup` installed.** 0.26.0 runs them in the repository's
  release and looked for it in the user's store, while `setup` had put it in the job's (`$RUNNER_TEMP`); they failed
  with "platform 0.26.0 is not installed" unless the job had loaded `setup`'s environment (the setup action does).
  Every command now looks where `setup` installs. A CI job without `RUNNER_TEMP`, `DEV_PLATFORM_HOME` or
  `DEV_PLATFORM_STORE` is refused, as `setup` refuses it: releases in a shared home are not used.
- **`dp_napi_addon` writes a real `.node` file.** It was a symbolic link to the library, which Node.js reads as
  JavaScript when a resolver follows links, as Vitest's workers do.
- `env sync` needs `--profile` only once for a repository on the public default.
- `env adopt`, `use`, `sync`, `rollback` and `history` print the environment that `env show` and results give. For a
  project that chooses its profile in its own file they printed another value.

Added:
- `env content` also lists scripts that parse the release out of `dev-platform.toml`, scripts that load the
  platform's environment into a shell, and formatter or linter files that only repeat the platform's settings.
  `env adopt` names the scripts that will find no release once the pin is moved out.
- The published assignment lists `syncom-systems/mcp-tool-catalog-integrity`.

## 0.26.0
Environments outside the repository ([ADR 0036](docs/adr/0036-environments-outside-the-repository.md)). A
repository that pins its release in `dev-platform.toml` is unchanged.

Added:
- **`dev-platform env show|use|adopt|history|rollback`.** A repository's release identity can be assigned outside
  the repository (`<data root>/environments`, an append-only chained history) instead of being committed in
  `[platform]`. `env adopt --write` moves an existing pin out. One source only: a pin and a different assignment
  are refused. See [docs/environments.md](docs/environments.md).
- A result records `platform.environment` (the environment's identity) and `platform.environment_source`.
- **The published assignment** (ADR 0036, O-1). Each stable release publishes `dev-platform-<V>.environments.json`:
  the exact release of every listed public repository, and a public default. `dev-platform env sync` verifies its
  attestation with the trust policy the CLI carries (exact repository, release workflow, tag, issuer, hosted runner,
  artifact name and digest, and the release archive in the same signed statement) and makes it the repository's
  assignment. An existing assignment changes only with `--update`. The setup action uses it for a repository that pins
  no release, so a workflow names none.
- An assigned release is installed only when its trust policy names the same signer, issuer and runner as the policy
  the CLI carries.
- `dev-platform env strip`: takes the platform's Bazel selections (versions of the modules the launcher replaces,
  `.bazelversion`) out of a repository (ADR 0036, O-4).
- `dev-platform env content`: what a repository still holds that the platform owns or selects (read-only).
- **`.github/actions/setup`** (and `cleanup`): the job entry point for a consumer. It installs and verifies the
  repository's release for the job and puts `dev-platform` on `PATH`; a repository carries no wrapper or action of
  its own.
- **A repository needs no `dev-platform.toml`.** With an assigned environment that names the profile it is a
  project without checks of its own; `setup`, `doctor`, `check`, `bazel` and `deps` run in the assigned release,
  and writes into its tree are refused as for any project.

Changed:
- **`dev-platform bazel` and `dev-platform deps` run in the repository's release** (pinned or assigned), verified,
  as `check` does. Before, they used the toolchains of whichever release was started, so a project had to start its
  pinned release itself. A repository with no environment, and a run with `--manifest`, are as before.

A complete platform for a project in Rust, Python and TypeScript with formal verification
([ADR 0035](docs/adr/0035-complete-polyglot-platform.md)). Existing profiles, and projects on them, are unchanged.

Added:
- **Profile `rust-python-node-verify-bazel-9.3`.** Rust 1.99.1, CPython 3.15.1 and 3.14.9, Node.js 20, 22, 24 and 26,
  Kani, TLA+ (TLC, Apalache), Verus, Charon, Aeneas and Lean, the Linux targets and image rules, in one build.
- **A project selects among the release's runtimes**: `[platforms] python = "3.14"`, `node = "22"` in
  `dependencies.toml`. A version the release does not pin is refused.
- **Node.js and TypeScript under Bazel.** A verified `aspect_rules_js` 3.6.1 tree with `rules_nodejs` 6.7.7. npm
  packages are declared in each directory's `package.json`, named by `[npm] directories`, resolved by the platform
  (node-semver, peers, optional dependencies for every platform) into the `npm` section of `dependencies.lock`, and
  fetched by sha512. Rules: `dp_ts_project`, `dp_vitest_test`, `dp_node_test`, `dp_npm_run`, `dp_npm_test`
  (`@aspect_rules_js//dev_platform:defs.bzl`), with `node_versions` for a target per pinned line. `npm`, `npx`,
  `pnpm`, `yarn` and `corepack` never run: they are stubbed and recorded like Cargo and pip, and `no-cargo` reports
  them in a project that declares `[npm]`. Install scripts run only for packages named in `[npm] built`.
- **`dp_napi_addon`** (`@rules_rust//dev_platform:napi.bzl`): a Rust library as a Node.js addon named for its
  platform, with its type definitions. **`dp_rust_coverage_tools`** (`coverage.bzl`): the toolchain's `llvm-cov`
  and `llvm-profdata`.
- **`dp_py_wheel(manylinux = "2_28")`**: `manylinux_2_28_x86_64` and `manylinux_2_28_aarch64` wheels, each checked
  against its ELF files (architecture, glibc symbol versions, libraries) when it is built. `linux_aarch64` is a
  wheel platform. **`dp_pyo3_module(package = ...)`** places the module in a Python package.
- **Linux targets from either host.** `x86_64-unknown-linux-gnu` and `aarch64-unknown-linux-gnu` (glibc 2.28),
  `--config=dp-linux-x86_64` and `dp-linux-aarch64`. zig 0.15.2, through a verified `hermetic_cc_toolchain` 4.3.0
  tree, links them on both hosts. **`dp_for_target`** (`cross.bzl`) builds chosen targets for one of them inside a
  host build.
- **Images.** A verified `rules_oci` 2.3.5 tree. `oci.pull` must name its image by digest; a tag is refused.
- **`deps audit`**: advisories (OSV), yanked and deprecated releases for every crate, Python distribution and npm
  package in the lock, direct or transitive. Exit 1 on a finding; `--record` writes `dev-platform.deps-audit/v1`.
  There is no ignore list. **`deps inventory [--licenses]`** lists the components for a project's own policy gates.
  **`dependency-snapshot --lock`** submits them to GitHub's dependency graph.
- **`deps import`**: a project's first `dependencies.toml` and lock from its `crate.spec` tags, `package.json` and
  Python requirement files, keeping the versions of its old locks and reporting every difference.
- **`deps-update.yml`**, a reusable workflow: re-resolves with the project's pinned release, audits, and opens one
  pull request.
- [Ownership](docs/ownership.md), [compatibility](docs/compatibility.md) and the
  [MCP-RE migration](docs/migration-mcp-re.md).
- Qualification: a `polyglot` consumer and cells, with criteria `polyglot`, `linux-targets`, `images`,
  `runtime-selection` and `dependency-audit`. Nothing is removed or relaxed.

Changed:
- **Consumer CI needs one pin file.** `consumer-pilot.yml` and `tools/consumer_run.py` take the release identity from
  `[platform]` of `dev-platform.toml`. `dev-platform.release-pins.json` is read only for a pin older than 0.17.0.
- The launcher passes a verified tree only for a module the project depends on (Bazel refuses an override of a
  module outside the graph): the Node.js and image trees need `bazel_dep(name = "aspect_rules_js")` and
  `bazel_dep(name = "rules_oci")`.
- `deps audit` and `deps inventory` read the lock alone and need no profile.

Moving a project:
- Nothing changes for a project that stays on its profile. Its `MODULE.bazel.lock` is rewritten by
  `dev-platform bazel lock`, as with every release.
- To move to the combined profile: set `[platform] profile`, run `dev-platform setup`, and declare what is new in
  `dependencies.toml` ([dependencies](docs/dependencies.md)). From crate_universe, npm or pip: `deps import`.

## 0.25.0
Changed:
- The verify profile has one Lean, 4.37.1, the newest version that Mathlib and Aeneas's library are both published for.
  It replaces 4.35.0 and, for Mathlib and Aeneas's library, 4.31.0. With it move Mathlib (v4.37.1) and the packages it
  needs, Aeneas (nightly-2026.12.25-e70d34e, its library at the next commit), Charon (nightly-2026.12.16) and Charon's
  Rust nightly (2026-11-25).
- The proof gate accepts the program that Lean 4.37 attaches to `T.ctorIdx` of a type with several constructors, and only
  that program: both bodies are compared.

Fixed:
- `check --base` and `check --staged` report a file rewritten, to the same size, in the second it was last added. Git
  was asked on a copy of its index that carried a new time, and then trusted the file's size and time.

Removed:
- `@dp_lean_4_31`, and the `lean` attribute of the Lean rules. Every Lean rule uses the release's Lean.

Moving a project:
- Delete `dp_lean_4_31` from `use_repo` and `lean = …` from the Lean targets.
- In check programs, `env.constants.map₁` is no longer a hash map: iterate over it (`for (n, ci) in env.constants.map₁ do`)
  or use its `toArray` in place of `toList`.
- A check program that refuses every `implemented_by` or `unsafe` constant meets Lean's own `T.ctorIdx._impl`.
- Aeneas writes its models as modules of Lean's module system: list each in `module_system` of its `dp_lean_library`, and
  record a golden model again (its header changes).
- `ImportGraph.Util.CurrentModule` is now `ImportGraphLake.CurrentModule`. `BatteriesRecycling` no longer exists.
- Review the recorded files of a proof gate and of a register of axioms. Three changes come from Lean itself: a definition
  `T.ctorIdx._impl` for each type with several constructors; `Classical.choice` below theorems that did not use it
  before; and, in a list literal of more than 32 elements, another name for a bound variable (`have x :=` for
  `have y :=`), which changes the hash of a definition that holds one.

## 0.24.0
Added:
- `dp_rust_compile_facts` ([docs](docs/rust-compile-facts.md)): writes the command line, environment and inputs of every
  compile of the named crates below a target, and every action that reads their sources. A test can then judge how a
  crate is really built. Every launcher-delivered Rust profile ships it.
- `dp_source_overlay`: a copy of a set of source files in which some are replaced, for tests that must fail on a changed
  source.
- `dp_lean_test` (verify profile): runs Lean on one file against the libraries it depends on and tests the verdict. Lean
  must accept the file, or refuse it with a given message. Of a sealed library the file reads the exported view only, and
  with `evaluates` also the compiled code. A project can so test what its interfaces allow and what they refuse.
- `dev-platform bazel --no-wait`: fails with Bazel's exit code 9 when another Bazel command is running for the project,
  instead of waiting for it. For editor and agent hooks, which must not hang during a long build.

Changed:
- `--audit` reads the version of a rustc that no compile has used yet from the toolchain repository it belongs to. It
  used to fail for a compile that was only analysed, as `dp_rust_compile_facts` does. The run record says which with
  `linked`.

## 0.23.0
Added:
- `dp_lean_library` takes `sealed` (ADR 0034): importers of the library read each module's exported view only, not its
  proofs, private declarations or unexposed bodies. A change to a proof then does not re-check them. `import_all` grants a
  module the private parts of the sealed modules it names, and `unsealed_deps` gives a library outside the module system
  all parts of what it depends on. Libraries that are not sealed are read as before.
- `dp_lean_consumer_check`: a check that a sealed library carries (`consumer_checks`). It runs over that library and over
  every library that depends on it, and nothing can read their modules before it passed. `consumer_check_rejects` declares
  a negative control.
- `dp_lean_library` takes `out_dir`, so that several libraries of one package can share a top-level module name.

## 0.22.0
Added:
- `dp_lean_report` takes `data`: files of the project that the check program reads.
- `dp_lean_library` takes `heavy_modules`: modules whose check takes many gigabytes. Bazel reserves 20 GB for each, so
  that no two run side by side on a machine with up to 48 GB.
- `dp_lean_replay`: the kernel checks every declaration of a library again, for modules that no proof gate judges.

Fixed:
- A check program can evaluate definitions of Lean 4.35's module system. The Lean rules did not pass on one of the files
  that Lean 4.35 writes for such a module (`.ir.sig`), so evaluation failed with "IR of declaration ... not available".
  No proof or verdict was affected. A part the rules do not know now fails the check that wrote it.

## 0.21.0
Fixed:
- `check` runs a `bazel` check of a launcher-delivered profile through the pinned release's `dev-platform bazel test`
  (ADR 0028, amendment of 2026-12-23), so it passes only on a verified run. Up to 0.20.0 it ran plain `bazel test`,
  without the release's toolchains and without the Cargo and package-manager stubs. No `bazel-*` links are left in the
  project. `tools/consumer_run.py` no longer asks for the plain-`bazel` Rust proof of such a profile.

Added:
- `dp_lean_proof_gate` (ADR 0033): a test that a Lean suite proves the theorems it registers. It reads every compiled
  declaration, has the kernel check them again, refuses `sorry`, foreign axioms and unchecked declarations, asks for a
  witness that each theorem's premises can hold, and compares what the theorems state and what every definition is with
  two recorded files. `<name>_record` writes those. The verify profile ships it; its fixtures are `//leangate`.
- `infra discover --enforcement` and `infra enforcement` (issue #141): whether GitHub enforces the admission rules a
  profile declares (protected environments, pull-request reachability, where recent pull-request jobs ran, token and fork
  settings). Read-only, `unknown` is never `pass`, and exit status 5 is new for it.
- `impact = "bazel"` for a change-triggered `bazel` check (ADR 0032, issue #16): `check` asks the build graph whether a
  changed path reaches the check's targets, and falls back to `inputs` where the graph has no answer. Opt-in; checks
  without it are selected as before.
- A Claude Code plugin, `integrations/claude-code` (issue #18): the skills `explain` and `check` over the CLI's JSON. No
  hook, permission or rule of its own, and not part of a release.

Qualification: the cases `check-launcher` and `check-launcher-refuses` run `dev-platform check` as a consumer does.
`lean-proof-gate` runs the proof gate on its 30 suites and shows that the gate's own test can fail.

## 0.20.0
Added (ADR 0031): the launcher records `package_manager_invocations` (pip, pipx, uv and uvx stubs first on PATH, like
Cargo), `--audit` also reads every action's command line for a package manager (`audit_package_managers`), the
rules_python overlay refuses `pip.*` and `uv.*` tags of any module but its own.

Qualification (ADR 0031): criterion `no-package-manager` with the cases `pm-genrule-uv`, `pm-genrule-pip`,
`pm-action-audit` and `pm-env-refused`; the harness understands `package_manager_invocations` and a step's `audit`.

Removed (ADR 0031: materialization is retired):
- `toolchain materialize`, `--bazel-delivery`, the `bazel-config` environment item, the generated-file conformance and
  the Bazel templates. A profile with a `bazel` section is delivered by the launcher. The manifest declares no
  `declared_in` / `bound_to` for such profiles, and validation refuses them.
- The platform's own `pip.parse` and `python_lock.txt`: its Python tools (pytest, pytest-cov, coverage, ty) are declared in
  `pytools/dependencies.toml`, locked with `deps lock` and delivered by the same lock-only `pypi` extension as a
  project's distributions (`pypi.tools`, hub `dp_pytools`). The launcher also refuses `PIP_*`, `PIPX_*` and `UV_*`
  environment options.
- Dead code (an unused pin helper, leftover declaration tables, two unused constants), the retired `cargo` adapter
  name (an unknown adapter like any other) and a second file hasher (`digest.file_sha256` is the one).
- Cargo archives from every manifest profile; `toolchain.validate` refuses them structurally.
- The conformance fixtures and `tools/qualify.py` run through `dev-platform bazel`; `tools/bootstrap_acceptance.py` is removed.

## 0.19.0
Changed (ADR 0029: Cargo, uv, uvx and pip never execute, in this repository too):
- Development, CI, provisioning and release publication no longer run uv, uvx or pip. `tools/setup_env.py` provisions the
  pinned ruff as the publisher's standalone binary (hash-checked; it has the closure digests the manifest already
  pinned); the `setup-uv` steps, `uv run`, the wheel installer environment (`tools/requirements.*`) and the pip
  Dependabot ecosystem are removed; the hash-locked zipapp of the qualification fixture is built with the platform's own
  wheel resolver. `toolchains/manifest.json`: the `dev-platform` profile no longer pins `uv` and probes `ruff`
  directly, and `dev-platform-release` gives `ruff` its pinned source.
- `dev-platform no-cargo` also reports `uv`, `uvx`, `pip` and `pipx` invocations (shell, workflows, Python, Rust,
  JavaScript, Starlark, TOML argv, Markdown commands), `python -m pip|ensurepip|uv`, uv and pip installers, `setup-uv`
  and similar actions, `setup-python`'s `cache: pip`, Dependabot's `pip`, `uv` and `cargo` ecosystems, `uv.lock` and
  `[tool.uv]`, each with selftest cases.
- `tests/test_repo_compliance.py` runs that check on this repository, with seeded violations that must be caught.
- Qualification: the `no-package-manager-static` case (criterion `no-cargo`) runs the check on a consumer that calls
  uv, uvx and pip.

Fixed:
- The public-boundary scan no longer reads a capitalised final label (`Aesop.Options.Internal`, a Lean identifier in a
  recorded build log) as an internal host name; lower- and upper-case host names are still refused.

## 0.18.3
Fixed:
- `toolchain provision` no longer realizes Bazel-managed tools on the host (Lean `.tar.zst`, Verus `.zip` and the
  like): Bazel fetches and digest-checks them, and the host's gzip extractor failed on them ("not a gzip file"),
  which stopped `setup` of the verification profile.
- The qualification harness waits (bounded) for the tap to offer a release the operator has just published, instead
  of taking the rollback path for a release that is moments from being current.

## 0.18.2
Fixed:
- `doctor`, `check` and `setup`'s final diagnosis verify a Bazel profile with launcher delivery when the project holds no
  `dev-platform/generated.json` (0.18.1's `setup` prepared the toolchain, then refused at `doctor`). Those records list
  the Bazel-managed tools as `launcher-delivered` (weak: their `assurance` is `diagnostic`); `toolchain verify
  --bazel-delivery launcher --require-certifiable` accepts them for the host tools only.
- The qualification harness verifies a retained pin against the release that retained it, and the AAR consumer project
  grants `//aar` visibility of its jniLibs.

## 0.18.1
Decided:
- [ADR 0030](docs/adr/0030-automated-release-qualification.md): release qualification is an automated CI
  responsibility of this repository (the `qualify-release` workflow, against the published release through ordinary
  consumer interfaces), amending ADR 0029 §3, §8 and step 14. The pre-merge `qualify` job is profile conformance,
  implementation evidence.

Added:
- Release qualification (ADR 0030): `qualification/` (criteria, consumer projects, case runner, verdict, independent
  verifier, ratified-criteria check in pre-merge), the `qualify-release` workflow (cells on fresh hosted runners,
  verdict, attestation in its own job) and `tools/release.py qualification` (verify and record a run).

- `dp_android_aar` (`android.bzl`): an AAR (manifest, empty `classes.jar`, `R.txt`, `jni/<abi>/lib….so`) from a
  `dp_android_jnilibs` target, assembled with Bazel's zipper; no Kotlin/Java toolchain (ADR 0029 §8, native libraries
  only).
- The qualification verdict's `failures`: root failures apart from dependent cases that failed after a failed prerequisite
  (`preflight`, `tap-install`, a consumer's setup). The state and the criteria are unchanged: a dependent never passes.

Fixed:
- `install` and `setup` of a Bazel profile under repository isolation (ADR 0027, 0028): `toolchain prepare` no longer
  refuses a project without `dev-platform/generated.json`. It verifies the host tools and records the Bazel-managed tools
  as `launcher-delivered` (`toolchain verify --bazel-delivery launcher`); `dev-platform bazel` verifies them on every run.
  Nothing is written into the project. A project holding the legacy generated files is verified against them as before.
- `dev-platform bazel` and `dev-platform deps` without `--manifest` work in an installed release (the store or the
  Homebrew formula), which holds the manifest only in its `release.json`. In 0.18.0 they refused (`bazel`) or failed
  with a traceback (`deps`) unless run from a checkout. Another release's `release.json` is refused.
- The generated Homebrew formula's provenance comment is wrapped to pass `brew audit --strict` (line length 118);
  the retained formulas are re-rendered. The formula's content is otherwise unchanged.

## 0.18.0
Added (experimental; [ADR 0028](docs/adr/0028-external-bazel-toolchain-delivery.md), not yet used by `check` or workflows):
- `dev-platform bazel <command>` runs Bazel in a project that stays its own root module with the release's verified
  rules_rust supplied from outside the repository (`--override_module`, re-derived from the pinned BCR source on every run,
  declaring the release's Rust toolchain and failing closed on a conflicting root `rust.toolchain`), the platform's
  toolchains first (`--extra_toolchains`), the committed `MODULE.bazel.lock` verified read-only (`--lockfile_mode=error`), and
  options that could replace platform-owned modules, repositories or toolchains (`--override_repository`, `--override_module`,
  `--extra_toolchains`, `--registry`, ...) refused in the project's `.bazelrc` chain and on the command line. `lint` proves from
  the Build Event Protocol that clippy and rustfmt checked every applicable Rust target (or records why not); `--audit` reads
  the version of every rustc the actions name; `--record` writes a `dev-platform.bazel-run/v1` record, and only a record with
  `verified: true` is verified Dev Platform execution.

Added (Cargo never executes; [ADR 0029](docs/adr/0029-sole-development-environment-authority.md)):
- Under `dev-platform bazel`, the derived rules_rust has no cargo component. Its toolchain `cargo` (CARGO for build
  scripts, `$(CARGO)`) is a platform stub that records the attempt and exits 97, and crate_universe fails closed. The
  same stub comes first on `PATH` for Bazel and its repository rules, and on the action and host-action `PATH`
  (`<stubs>:/bin:/usr/bin:/usr/local/bin`). `CARGO*` and `RUSTUP*` are removed from Bazel's environment, and
  `--repo_env`, `--action_env`, `--host_action_env`, `--test_env` and `--define` are refused when they set `CARGO*`,
  `RUSTUP*` or an explicit `PATH`.
- The run record gains `cargo_tripwire` and `cargo_invocations`. The stubs record into a ledger kept per Bazel output
  root, because an action that ran Cargo is cached and not executed again. A run is not verified, even when Bazel exits
  0, while the ledger holds any attempt, from this run or an earlier one. Clearing it means removing the output base and
  the ledger. The ledger's stub path is part of every action's `PATH` and of the toolchain's `cargo`, so cached results
  are never shared across ledgers.

Added (Design C for Python; [ADR 0029](docs/adr/0029-sole-development-environment-authority.md) decision 5):
- A profile that pins rules_python also gets its verified rules_python tree from `dev-platform bazel`
  (`--override_module=rules_python=...`). The tree is derived from the pinned BCR `source.json`, its archive, and its
  registry patches, which are verified by their integrity and applied exactly or not at all. rules_python's own module
  then declares the release's CPython (version, archives and hashes) as the default runtime, with the platform's
  pinned pytest, coverage, ruff and ty. Its extension reads defaults and overrides from rules_python, not from the
  root module. It fails closed on `python.defaults`, `python.override`, `python.single_version*_override` in any other
  module, and on a `python.toolchain` with another version. The launcher adds the platform's Python toolchains last
  and runs binaries and tests with `bootstrap_impl=script`.
- `@rules_python//dev_platform:python.bzl` provides `dp_py_test` (pytest, LCOV under `bazel coverage`).
  `dev-platform bazel lint` applies the platform's ruff and ty aspect to the project's py_* targets and proves from
  the Build Event Protocol that each was checked.
- `dev-platform bazel lock` writes `MODULE.bazel.lock` through the platform's overlays (`bazel mod deps`, update
  mode). This is needed because an overridden rules_python changes its non-reproducible `uv` extension's usages, so a
  lock written by plain Bazel cannot verify under Design C. Every other command still verifies the lock read-only.
- The Cargo ledger is kept per output base (output root and project), not per output root.

Added (dependencies without Cargo; [ADR 0029](docs/adr/0029-sole-development-environment-authority.md) decision 4,
[docs/dependencies.md](docs/dependencies.md)):
- `dev-platform deps lock|update [--write]` resolves the crates a project declares in `dependencies.toml` from the
  crates.io sparse index, Cargo-compatibly but without Cargo. The resolution covers semver classes, features,
  optional, weak and renamed dependencies, platform specifications for the approved triples, the profile's Rust
  version, and yanked releases. It verifies every archive against the index's sha256 and reads (never executes) its
  `Cargo.toml`. It writes `dependencies.lock` only with `--write`: every crate with its source, sha256, metadata and
  edges, plus per build (native and cross) the features and dependencies of each crate for the target and the
  host. `deps verify` checks the lock offline against the declarations.
- `[python]` in `dependencies.toml` declares Python distributions (PEP 440 specifiers, extras, markers). `deps lock`
  resolves them without pip or uv: one version for `darwin-arm64` and `linux-x86_64` on the profile's CPython,
  wheels only, from the index's JSON API with metadata checked by sha256. `@rules_python//dev_platform:pypi.bzl`
  fetches the locked wheels by sha256 and exposes `@pypi//:<name>`.
- The Python lint aspect reports a target `checked` only when ruff and ty both passed.
- UniFFI (`@rules_rust//dev_platform:uniffi.bzl`): `dp_uniffi_library` and `dp_uniffi_bindings` build a component
  and its Kotlin, Swift and Python bindings with a platform generator in library mode; Cargo never runs. `deps lock`
  refuses crates that run Cargo (`cargo_metadata`, `escargot`, `cargo`). See [UniFFI bindings](docs/uniffi.md).
- iOS: the profile `rust-python-ty-mobile-bazel-9.3` builds Rust for `aarch64-apple-ios` (`--config=dp-ios`) and
  `aarch64-apple-ios-sim` (`--config=dp-ios-sim`). It pins Xcode 27.2 (27B52) and its SDKs, and the launcher
  verifies the selected Xcode before Bazel runs, refusing another. `@rules_rust//dev_platform:apple.bzl`'s
  `dp_apple_xcframework` packages a static library for both. See [Mobile targets](docs/mobile.md).
- Android: the mobile profile also builds `aarch64-linux-android` (`--config=dp-android-arm64`) and
  `x86_64-linux-android` (`--config=dp-android-x86_64`) with the pinned Android NDK r30 (API 24). Bazel fetches
  the NDK by sha256 only when an Android platform is built for, and its clang and lld become the cc toolchains.
  `dp_android_jnilibs` lays out a shared library for every ABI as `jniLibs`. Mobile targets are built only through
  `dev-platform bazel`; generated project files refuse them.
- Kani: the profile `rust-aarch64-none-verify-bazel-9.3` pins Kani 0.68.0 and, for it only, Rust
  nightly-2026-08-21. `dp_kani_test` (`@rules_rust//dev_platform:verify.bzl`) runs Kani standalone, with no
  Cargo, and supports negative controls (`must_fail`). See [Verification toolchains](docs/verification.md).
- TLA+: the verify profile pins TLC (tla2tools 1.7.4), Apalache 0.62.3 and, for them only, Temurin JDK
  21.0.13.1+2. `dp_tlc_test`, `dp_apalache_test` (with `must_fail` negative controls) and `dp_tla_tool` run them.
- Lean: the verify profile pins Lean 4.35.0 (official archive, no elan/Lake). `dp_lean_library` checks modules
  one action each with warnings as errors; `dp_lean_report` and `dp_golden_test` run and pin audits.
- Verus: the verify profile pins Verus 0.2026.10.18.7d82994, which runs on the release's Rust (validated equal).
  `dp_verus_verify` verifies an ordinary crate (with verified dependencies); `dp_verus_test` judges the result.
- Charon and Aeneas: the verify profile pins Charon nightly-2026.09.04 with its Rust nightly-2026-08-18 and Aeneas
  nightly-2026.09.07-8d58d14. `dp_charon_llbc` runs Charon with no rustup and a Cargo trap; `dp_aeneas_lean`
  writes the model.
- Charon with dependencies: Charon's nightly is a rules_rust toolchain on the `nightly` channel (cargo is the
  release's stub), and `dp_charon_llbc` builds its crate's dependencies on it (targets, locked crates, proc
  macros, build scripts). A stable build fetches only the toolchain declarations.
- A second Lean, `lean-4.31` (4.31.0), pinned for Aeneas's Lean library and Mathlib v4.31.0. Lean packages
  (`leanpkg-*`: Mathlib, what it imports, Aeneas's library) are built by Bazel module by module from source
  archives at pinned commits, never by Lake. Projects import them with `use_repo` on the release's `verify`
  extension (now a platform extension for the authority check). `dp_lean_library` and `dp_lean_report` take
  `lean` (the default is 4.35.0) and `module_system`. Aeneas's models are type-checked against Aeneas's library.
- Hardening of the verification rules: only the release's Lean repositories may declare a Lean
  (`dp_lean_toolchain`, refused in projects); `warningAsError` and `debug.*` are refused in Lean `options`; Lean
  actions always run sandboxed (`--strategy_regexp` and a project's strategy for them are refused); Lean, Verus and
  Aeneas actions trap `cargo` and `rustup` on their own `PATH`; a crate's `rustc_env` cannot replace Charon's
  environment; Verus reads the crate's cfg flags and dependency aliases and refuses `rustc_env` and non-host
  targets; Charon's nightly links through the C toolchain on Linux; TLC's `Assert` violation (exit 14) counts.
- Lean's enforced boundaries ([What a Lean check can reach](docs/verification.md#what-a-lean-check-can-reach)):
  - Lean reads its core library from its binary's real directory, not through the sandbox. So that directory
    now keeps only `Init`, `Std` and `Lean`, and the `lake` tool and Lean's tool libraries are deleted.
  - Lake's library moves to its own target, `@dp_lean[_M_m]//:Lake`. A module, or a package module, that imports
    Lake declares it and reaches it through `LEAN_PATH` like any dependency. This is what lets Mathlib's linter
    and ImportGraph import Lake. An undeclared `import Lake` fails.
  - Lean actions carry `block-network` and run in the host's real sandbox (`darwin-sandbox`, `linux-sandbox`):
    the generic `sandboxed` fallback on Linux left the network open. A Linux host needs unprivileged user
    namespaces, or its Lean checks are refused.
  - `--xcode_version` is the pinned Xcode build, which Bazel resolves to exactly the verified Xcode.
  - New fixture cases cover each of these.
- Retention of upstream artifacts ([policy](docs/artifact-retention.md)):
  - A pinned commit archive must carry a `retain` record (licence, licence file, the release holding the
    copy). Today these are the nine Lean package sources.
  - `dev-platform release retain` fetches each by its digest and checks its licence file. `release.yml` publishes
    the copies and `dev-platform-<version>.retained.json` with the release, and attests the record.
  - Bazel tries upstream first, then the release's copy, under one digest.
  - `tools/release.py` checks the copies before tagging and after publishing.
- Xcode, a managed host prerequisite ([decisions](docs/decisions-adr-0029.md)):
  - The launcher measures the installed Xcodes and selects the one equal to the pin, its build and SDKs
    included, for its own run (`DEVELOPER_DIR`). It never needs or suggests `xcode-select -s`.
  - Profiles without Apple targets run no Xcode command.
- `tools/verify_fixture.py` and the `verify-toolchains` workflow run `fixtures-real/verify` through the launcher on
  ubuntu-24.04 and macos-15, positives and negatives: implementation evidence, not qualification.
- The admission tool sends `GITHUB_TOKEN`, when set, to GitHub's API (rate limit).
- The crate extension gives an un-renamed dependency its own lib name (`weedle2` is `weedle`); only a dependency
  renamed in its dependent's manifest gets an alias.

Added (crates in Bazel without Cargo; [ADR 0029](docs/adr/0029-sole-development-environment-authority.md) decision 4):
- `@rules_rust//dev_platform:crates.bzl` (in the verified rules_rust tree) builds the crates of `dependencies.lock`.
  It fetches each archive by its sha256 and declares `rust_library`/`rust_proc_macro` and `cargo_build_script`
  targets with the lock's per-platform features and dependencies, for the target and the host. It exposes
  `@crates//:<name>`. It never resolves; crate_universe stays refused.
- `dev-platform bazel` refuses to start when `dependencies.lock` does not verify against `dependencies.toml`.

Added (PyO3 and wheels; [ADR 0029](docs/adr/0029-sole-development-environment-authority.md) decision 6,
[docs/python-native.md](docs/python-native.md)):
- `@rules_rust//dev_platform:pyo3.bzl` `dp_pyo3_module` builds a CPython extension module from Rust with PyO3.
  PyO3's build scripts read the platform's interpreter configuration, never a host Python. The module does not
  link libpython, and the `abi3-py3*` features apply as usual.
- `@rules_python//dev_platform:wheel.bzl` `dp_py_wheel` builds wheels tagged for the platform's CPython, its
  stable ABI (`cp39-abi3-…`) or pure Python, for the build platform (`macosx_11_0_arm64`, `linux_x86_64`).
- The crate extension passes `DEP_<links>_*` from a `links` dependency's build script to its dependents' build
  scripts (`link_deps`), as Cargo does.

Added (authority check; [ADR 0029](docs/adr/0029-sole-development-environment-authority.md) decision 1):
- `dev-platform authority [--project P] [--record F]` reads a project's Starlark files (`.bzl`, `BUILD`, `MODULE.bazel`
  and included module files) and reports:
  - definitions in `.bzl` files of `rule`, `aspect`, `transition`, `repository_rule` and `module_extension`;
  - `toolchain` and `toolchain_type` targets, and `register_toolchains`;
  - repositories the project fetches itself (`use_repo_rule`);
  - module extensions the platform does not supply;
  - overrides of the modules the platform supplies (`rules_rust`, `rules_python`);
  - `WORKSPACE` files.

  It exits 1 on any finding. Macros and providers stay the project's. `dev-platform bazel` records the findings
  (`authority`), and a run with any is not verified.
Added (static no-Cargo check; [ADR 0029](docs/adr/0029-sole-development-environment-authority.md)):
- `dev-platform no-cargo [--project P] [--record F] [--selftest]` reads a project's files for Cargo *invocations* and exits 1
  on any. It never counts mentions, `Cargo.toml` or lock files. It reads workflows, shell, Dockerfiles, hooks, Python, Rust,
  JS/TS, `package.json`, TOML, maintained command documents and extensionless scripts (rules from MCP-RE's gate,
  Apache-2.0, see NOTICE.md), and adds rules for:
  - Bazel files: command strings, `repository_ctx.execute`, `$(CARGO)`, crate_universe, and `CARGO*`/`RUSTUP*` in rc
    options;
  - build scripts that read `CARGO`;
  - `cargo_metadata` and UniFFI's library mode;
  - Gradle and Xcode build phases;
  - command prefixes (`uv run`, `python -m`, `npx`).

  The record is `dev-platform.no-cargo/v1`, and `--selftest` proves every rule can fail.
Removed (breaking; [ADR 0029](docs/adr/0029-sole-development-environment-authority.md): Cargo never executes):
- The `rust-cargo` and `rust-cargo-1.99` profiles, the `cargo` adapter, the `fixtures-real/rust-cargo` qualification and the
  `flight` pilot rows. Releases that contain them are unchanged.
- `adapter = "cargo"` stays valid configuration syntax (config schema v1 is unchanged) but is refused with the reason.
  An `exec` check whose program is `cargo`, `cargo-*`, `rustup`, `maturin` or `cross` is refused, with or without
  `bazel_only`.
- `init` refuses a Cargo-built project instead of proposing `cargo test`. A Bazel workspace with `Cargo.toml` files
  is configured for Bazel as before.

Added (infrastructure workflow analysis):
- `pr-check`, `infra check` and `infra validate --workflows` read one guarded `runs-on` shape (same-repository guard,
  fallback or unreachable sentinel) by proving which events reach each branch; they do not evaluate expressions. The
  new `--same-repo-pr-opt-in` is the operator's statement that same-repository pull requests are trusted, as for
  `infra event-trust`; without it, and for `pull_request_target` always, a privileged label set is a violation. Any
  other expression stays `unavailable`. Facts carry a `guard` object. See docs/infra-integration.md.

## 0.17.0
Changed (repository isolation; [ADR 0027](docs/adr/0027-repository-isolation.md)):
- A project holds one platform file, `dev-platform.toml`. `[platform]` now carries the release identity (`source_revision`,
  `archive_sha256`, `[platform.verifier_pins]`); `setup` reads `dev-platform.release-pins.json` only for a pin before 0.17.0. Releases, toolchains
  and the infrastructure store stay under the user's data directory; `setup`, `doctor` and `check` write nothing into the project.
- New `dev-platform install` (creates `dev-platform.toml` on first installation from the published release identity and,
  optionally, the exact Infra configuration release; then installs and verifies what the file pins; never changes an existing
  file, so repeating it is idempotent) and `dev-platform update` (proposes a diff of the same file; `--write` applies it).
- `toolchain prepare` no longer writes the Bazel configuration into the project. A Bazel profile is refused unless the project
  already holds `dev-platform/generated.json`; `setup` refuses pins of 0.15.0 to 0.16.x. Not yet supported under isolation:
  platform-managed Bazel integration, the `consumer-pilot` CI path, workflows. The `bootstrap` CI job (older Bazel
  releases installed by the current launcher) is retired.

Changed (repository isolation, completion; [ADR 0027](docs/adr/0027-repository-isolation.md) §6-13):
- Output-path guard: any destination the caller chooses (output flags, evidence and store locations, `toolchain provision
  --dest`, installation roots, `DEV_PLATFORM_*` and XDG overrides) is resolved through symlinks and refused when it lies inside
  a consuming project's working tree or Git metadata. The platform's own repository and `dev-platform.toml` are exempt.
  Behavior change: `check --result` and `toolchain provision --dest` (default `.devenv`) can no longer point into a project.
- `toolchain materialize` writes nothing into a project (`--check` and `--dry-run` remain). Legacy repository files
  (`dev-platform.release-pins.json`, `.dev-platform/infra-profile.json`, `dev-platform/`, entry lines) are reported and never
  consumed implicitly; `doctor` no longer reads the vendored profile.
- `install` requires `--version` on a first installation (no default to the CLI's version) and `--infra-digest` with
  `--infra-release`; `update` requires the digest too. Dry-run and update output name the bootstrap CLI and the release that
  executes. New optional `[infra].source`. One infrastructure store location for `install` and `infra` commands.
- `dev-platform infra resolve`: an untrusted event gets `public-default` without any installed policy (a trusted event
  without one still resolves nothing); a conformance case covers it. A resolution is not runner enforcement (documented).
- Migration from a pin before 0.17.0 is `update --to 0.17.0 --write`, which writes only `dev-platform.toml`.

## 0.16.0
Changed (Python type checking):
- Ty is the only type checker. The profiles `python-bazel-9.3` and `rust-python-bazel-9.3`, their templates and tool
  pins, and the `bazel.type_checker` setting are removed; `python-ty-bazel-9.3` and `rust-python-ty-bazel-9.3` are the
  Python profiles (the aarch64-none profiles are unchanged). Projects pinned to an earlier release keep working; a
  project moving to this release selects the `-ty-` profile of its languages (docs/rust-python-baseline.md).
- Reading another installed release (`rollback select`, advisory impact, `init`) checks its integrity but no longer
  judges its toolchain manifest with this release's schema.

## 0.15.0
Changed (installation; [ADR 0026](docs/adr/0026-stable-bootstrap-contract.md)):
- The CLI is only the bootstrap: it verifies the pinned release (trusted installer, archive, revision, provenance, SBOM,
  attestations, tree digest) and runs it from a verified snapshot. It no longer validates the release record or
  toolchain manifest with its own schema (the cause of `invalid release` on 0.12.1/0.13.0 and `release X is newer than
  this CLI` on 0.14.0 for a release using newer manifest features); the release validates itself when it runs. A CLI's
  age no longer decides which pinned release a project can install.
- New `toolchain prepare` (bootstrap contract 1, declared in `src/dev_platform/bootstrap-contract.json`): the release
  verifies or provisions its own profile and answers with one JSON record. Releases 0.8.0 to 0.14.0 are driven through the
  same function over their manifest (read, not validated). A release declaring a contract the CLI does not implement,
  or one at 0.15.0 or later declaring none, is refused before it runs.
- `tools/release.py ready` has a bootstrap-compatibility gate (`trust/bootstrap-compat.json`): the candidate must declare
  a contract every supported bootstrap implements, and the built release must install and run verified through the
  launcher; a contract change blocks publication until a migration path is published.
- Documented limitation: CLIs up to 0.14.0 are immutable and still reject releases with newer manifest features; one
  upgrade of the CLI ([distribution](docs/distribution.md#bootstrap-contract-and-upgrading-the-cli)) ends it. New
  acceptance tool `tools/bootstrap_acceptance.py` (fresh install, older CLIs, repeat setup) runs in CI on macOS and Linux.

## 0.14.0
Added (cross-compilation; additive):
- Profiles `rust-aarch64-none-bazel-9.3` and `rust-python-ty-aarch64-none-bazel-9.3`: the Rust (and Python/Ty) baseline plus
  the `aarch64-unknown-none-softfloat` target. A profile's `bazel.extra_target_triples` (approved triples only) requires a
  `rust-std-<triple>` tool pinning the official archive per host; the generated toolchain declares the triple and every
  sha256, `dev-platform/BUILD.bazel` defines the platform, and `--config=dp-aarch64-none` selects it. New macro
  `dp_rust_no_std_library` and check `bazel.cross.dp-aarch64-none`. Qualified with a real `no_std` AArch64 build (rustc
  `--target`, ELF `EM_AARCH64` objects) and negative cases: wrong or missing archive hash, target removed, unsupported
  target, hosted code in the `no_std` crate.

Fixed (found by NGA's trial of 0.13.0):
- The generated Bazel module no longer declares `platforms` or `bazel_skylib`, which collided with a project's own
  declarations (`The repo name 'platforms' cannot be defined by a bazel_dep ...`). Nothing generated refers to either
  module: the ruff binary is wrapped by a platform rule and selected with `@bazel_tools` conditions. The
  `baseline-mixed` fixture now declares `platforms` 1.1.0 and `bazel_skylib` 1.9.2 itself and uses them, so every
  qualification of the mixed profiles resolves and builds an existing workspace with overlapping dependencies.
- `setup` (and `toolchain materialize`) report a project's `.bazelversion` that selects another Bazel than the profile
  pins, with the file, the observed and the pinned version and the correction, before anything is provisioned or
  run. The file is never edited. `toolchain materialize --check` and conformance report it as `bazel-version`.

Changed:
- A release pinned at a version newer than the running CLI that the CLI cannot validate is reported as such (`release X is
  newer than this dev-platform CLI (Y) ... upgrade the CLI`, validation result appended, nothing executed) instead of
  `invalid release`. Validation is unchanged. The upgrade path is documented
  ([distribution](docs/distribution.md#upgrading-the-cli)); published releases and CLIs are not modified.

Added (Ty as the platform type checker; additive, the published mypy profiles are unchanged):
- Profiles `python-ty-bazel-9.3` and `rust-python-ty-bazel-9.3`: the 0.13 baseline with Ty 0.0.91 (hash-locked, Bazel-managed)
  in place of mypy. A profile's `bazel.type_checker` (`mypy` by default, or `ty`) selects the generated `ty.toml`, lint
  aspect, wrapper and lock; a stray `ty.toml` or `[tool.ty]` is a conformance conflict like the other tool policies.
  Qualified with the same real-execution, host-independence and must-be-rejected scenarios as the mypy profiles.
  Pyright is not used anywhere in the platform.

## 0.13.0
Added (Bazel Rust and Python baseline, [ADR 0025](docs/adr/0025-platform-owned-bazel-configuration.md),
[guide](docs/rust-python-baseline.md); additive: no existing profile, release or consumer build changes):
- Profiles `rust-bazel-9.3`, `python-bazel-9.3` and `rust-python-bazel-9.3`: Bazel 9.3.1 (Bazelisk 1.30.0), rules_rust
  0.74.0 with Rust 1.99.1 (rustc, rust-std, rustfmt, clippy, rustdoc, rust-src, every component archive hash-pinned),
  rules_python 2.4.5 with CPython 3.15.1, Ruff 0.17.2, pytest 9.1.1, pytest-cov 7.1.0, coverage 7.17.0 and mypy 2.4.0
  (hash-locked). The host tools (Rust without Cargo including rust-analyzer, CPython, ruff, Bazelisk) are closure-verified
  on darwin-arm64 and linux-x86_64; Bazel is told to fetch the same bytes.
- A profile with a `bazel` section owns the project's Bazel configuration. `dev-platform toolchain materialize
  [--pinned] [--add-hooks] [--dry-run] [--check]` writes the files the release generates (module declarations, hashes,
  `.bazelrc` policy, rustfmt/clippy/ruff (target py315, the pinned Python minor)/mypy/coverage policy, `dp_py_test`, a Python lint aspect, `dp_rust_library`);
  it refuses foreign files and never edits project-owned ones. `setup` runs it (generated files only; entry lines only
  into files that do not exist) and refuses with the correction otherwise. Conformance (`check`, `toolchain verify`, `setup`) gains a
  `bazel-config` item that fails on missing or edited generated files and on independently maintained settings that
  conflict (second rules_rust/rules_python or toolchain, compiler or Python version pinned elsewhere, other formatter,
  linter, type-checker, pytest or coverage configuration), each with the action that resolves it. New identity strength
  `config-locked`; Bazel-managed tools can be `bound_to` the `bazel-config` item.
- `dev-platform init` adds the checks `bazel.lint` (`--config=dp-lint`) and `bazel.coverage` for a project whose
  configuration is materialized.
- `tools/admit_baseline.py` authors the profiles from the publishers' checksums; `tools/qualify.py` qualifies them
  (fixtures `fixtures-real/baseline-{rust,python,mixed}`), including host-independence (decoy compilers and interpreters
  first on PATH) and must-be-rejected scenarios for conflicting local settings.
- The dependency-graph submission now lists the PyPI tools of the new profiles, so they can raise Dependabot alerts.

Constraints reported by the admission (not worked around): rules_python 2.4.5 knows CPython 3.15.0rc3, so 3.15.1 is
declared to Bazel with `single_version_platform_override` and the same hash-pinned archive as the host; rules_rust 0.74.0
has no hashes for Rust 1.99.1, so the generated module supplies them; its toolchain still fetches (not invokes)
`cargo` and `llvm-tools`.
Added (toolchain manifest, additive; existing profiles and releases are unchanged):
- Source type `rust-components`: individually hashed official Rust component archives (`rustc`, `rust-std`, `rustfmt`,
  `clippy`, `rust-analyzer`, `rust-src`), assembled on the host from each component's `manifest.in`. Components marked
  `bazel_only` (`cargo`, `llvm-tools`) are pinned for the Bazel toolchain declaration and are not installed, so a host
  toolchain built this way has no Cargo. The SBOM and the independent verifier carry one pin per component archive.
- Archive sources accept `into`, extracting under a subdirectory of the tool's version directory (for a `bin/` layout).

## 0.12.1
Fixed:
- `dev-platform.infra/v1`: a provider profile can mark a runner `kind: "hosted"` (optional; absent means `self-hosted`, so
  existing profiles and immutable provider releases are unchanged). Previously every provider runner was treated as
  self-hosted, so a project's `fallback: "none"` did not exclude a GitHub-hosted runner the provider listed. A hosted runner
  must be ephemeral, public-trust and credential-less; the schema, validator, contract documentation and conformance kit
  (`contracts/infra/v1`) carry the field. A profile using `kind` is rejected by earlier releases (unknown key).

## 0.12.0
Single-owner release authority ([ADR 0024](docs/adr/0024-single-owner-release-authority.md)): a release that passes every
check of the independent verifier is `verified`, is published as a normal (latest) GitHub release and installs without
extra flags. Pushing a protected version tag is the release decision; no approval record exists or is read. Releases
up to 0.11.0 keep their policies, records and states (`verified-unaccepted`; 0.2.1 `accepted`) and still need
`--allow-unaccepted`.

Security and toolchains:
- uv 0.12.3 -> 0.13.4 (GHSA-hq85-5cpj-mr62: versions before 0.13.4 trust an emSign root whose intermediate CA keys are
  compromised) in the `dev-platform` profile and the `setup-uv` steps of both workflows.
- Rust 1.97.1 / 1.99.0 -> 1.99.1 in the `rust-bazel-9` and `rust-cargo-1.99` profiles (as mcp-re); new closure digests
  measured on darwin-arm64 and linux-x86_64.

Added:
- `tools/release.py`: `ready` gives one verdict (READY TO RELEASE or BLOCKED: predecessor identity, version policy
  with derived change kinds, tests, lint, docs, two identical builds from an export of the tracked files, predecessor
  continuity); `publish` performs the whole routine release (version and notes pull request, tag, release workflow,
  verification of the published release outside CI, `releases/<version>/` records, Homebrew tap), each pull request
  merged when its required checks pass, resumable and stopping at the first failure; `records` runs the follow-up only.
- Schema `trust-v2` (`dev-platform.trust/v2`: signers, runner and evidence requirements, continuity predecessor).

Declared incompatibilities (0.x minor; consumers reach them only by pinning this release):
- `trust/policy.json` is `dev-platform.trust/v2`; `tools/verify_release.py` refuses a `trust/v1` policy (exit 2, check
  `policy-schema`) and has no `--authorization`. Stable releases are `verified` instead of `verified-unaccepted` or
  `accepted`; the verification record's `acceptance` holds `state`, `reasons` and `not_conferred` only (`verification/v1`
  now allows `verified` and no longer requires `authorization`).
- `tools/install_release.py` admits `verified`; `install()` has no `authorizations` or `allow_unaccepted` parameters and
  `--authorization` is gone. `--allow-unaccepted` is still accepted and has no effect.
- `release.yml` publishes `verified` as a normal release titled `dev-platform <version>`; `.github/workflows/accept.yml`
  is removed. Lifecycle: `independently-verified -> released` for these releases. The 1.0.0 criterion
  `owner-accepted-baseline` is now `stable-baseline-released`.
- An application policy with `require_acceptance` accepts a `verified` platform release (application verifier of this
  release or later), and no platform authorization state is read for it; `tools/verify_platform_current.py` reports
  `verified` (exit 0) for such a release.
- A CLI up to 0.11.0 refuses to reuse an installed release of this version or later from the store ("the pinned
  release is verified; it is not admitted") unless run with `--reverify`; upgrade the CLI.
- The Homebrew formula's caveat no longer mentions `--allow-unaccepted` from this version on (formulas of earlier
  releases render unchanged).

## 0.11.0 (stable candidate; verified-unaccepted until an authenticated owner authorization exists)
Evidence correctness: certification needs a pass in the certifying run, carried evidence is bound to its identity,
and change sets cannot be narrowed by the configuration they change. Infrastructure modules, `dev-platform.infra/v1`,
the resolver protocol and the toolchain manifest are unchanged from 0.10.0.

Added (prototype, informational):
- `dev-platform assurance evaluate --projection FILE [--json]` evaluates claims, units, premises, reviews and closure
  from a `dev-platform.assurance-projection/v1` document (new schemas `assurance-projection-v1` and
  `assurance-evaluation-v1`). Conjunctive support only; `any-of` and other forms are reported `unsupported-form`.
  Producer verdicts are compared, and a disagreement is `projection-inconsistent`, never `PASS`. Read-only: runs and
  writes nothing, and its verdict satisfies no admission, certification, release or acceptance obligation. Draft ADR A
  is not ratified ([details](docs/assurance-evaluation.md)).

Declared incompatibilities (0.x minor; consumers reach them only by pinning 0.11.0):
- Certification requires every configured check to have **passed in the certifying run** (ADR 0006 §6,
  clarified). Previously a `verified` state carried via `--previous` satisfied certification for a check
  not defined for `full`, so a hand-supplied file could certify a check that never ran. Such a check is
  now a certification blocker (`check <id> did not pass in this run (not defined for stage full)`),
  `doctor` warns about it, and application-release assembly refuses a result that lists any check not
  passed. Development-stage carry and `pre-merge` admission are unchanged.
- `--previous` carries evidence only when its **evidence identity** still applies (R-5(i)). Each check entry
  in `result/v1` gains `identity` (component digests, encoding, boundary class) and `reuse`
  (`current | stale | unknown`, cause, carried, boundary, origin); the result gains `previous` (validation
  of the supplied record). All additive. Input digests are taken before the checks run; inputs edited during
  the run withdraw the identity (`identity.unstable`). A record without identities (any record from 0.10.0 or earlier),
  of another project, or malformed carries nothing; it no longer crashes the run. Stale evidence is reported
  with its cause. Nothing carries at `full`. `always`/`periodic` checks never carry. Admission is unchanged.
- A change to the root `dev-platform.toml` selects every non-periodic check: the selection configuration cannot
  narrow the change that edits it (#152, ADR 0006 §3 clarification).
- Change sets have one coordinate system (#153): `--base`/`--staged` give a known set only for a project at its
  git worktree root (a nested project, or a project outside a worktree, is unknown impact: every owed check runs),
  and `--changed` paths are project-relative (`./` is normalized; an absolute, `.`, `..` or escaping path makes
  the whole set unknown).

Fixed:
- `setup` refuses a host the pinned release has no toolchain sources for (Linux arm64, an Intel Mac) by name,
  before provisioning, instead of provisioning nothing and failing verification without saying why. From 0.11.0,
  `toolchain provision` also refuses a tool sourced only for other platforms instead of skipping it.

Documentation:
- [Installation runbook](docs/installation.md): fresh install, upgrade (including from 0.9.0), consumer pins,
  explicit unaccepted opt-in, diagnosis, CLI and release rollback, job-local CI, hosted-only and private
  infrastructure modes, the configuration-repository access boundary. Stale statements corrected in README,
  distribution and consumer quickstart (`check.yml` is an unfinished placeholder; use `consumer-pilot.yml`).

## 0.10.0 (stable candidate; verified-unaccepted until an authenticated owner authorization exists)
One public product with optional, explicitly configured infrastructure capabilities (ADR 0023). Nothing is activated
by installing or upgrading the CLI.

Declared incompatibilities (0.x minor; consumers reach them only by pinning 0.10.0):
- A resolver result with `decision: resolved` and an incomplete or missing `authorization_policy {id, revision, digest}`
  is now `unavailable` (it was accepted). Every known provider already sends the identity.
- `[infra] config_digest_kind` is new; releases before 0.10.0 reject it as an unknown key, so declare it only together
  with a 0.10.0 or later platform pin. Pins without it mean exactly what they meant before.

- Generic provider: release content that is not plain files (symlink, special file, missing directory) is denied as
  `release-unreadable`, as the previous private provider did; `release-tampered` stays for digest mismatches and
  generated files (#140).
- Infrastructure consolidation, stage 1 (ADR 0023, `docs/infra-consolidation.md`): generic configuration releases
  (`infra_release`: CalVer, release-tree digest = `tree_digest`, append-only index, `dev-platform infra release verify`,
  `infra digest releases/<v>`), the current authorization policy that narrows and never grants (`infra_authz`,
  `infra authorization check`) and the generic provider (`infra_provider`, `dev-platform infra resolve --root DIR`).
  Releases in the previous private layout resolve unchanged; results are identical to the previous private provider.
- Infrastructure consolidation, stages 2-3 (`docs/infrastructure.md`): `dev-platform.infra-config/v1`
  (`schemas/infra-config-v1.schema.json`, `infra_config`): runners (github-hosted or self-hosted), runner groups,
  caches, credential references, repositories, admission; fail-closed validation and projection onto per-repository
  `dev-platform.infra/v1` profiles. `dev-platform infra init` (templates `github-hosted`, `self-hosted`; writes files
  only), `infra validate` (config, profile, policy or repository; `--workflows` checks admission and undeclared runner
  groups), `infra profile`, `infra release build`. Validated examples in `examples/infra/`.
- `dev-platform workflow`: the proposed GitHub Actions workflow (reusable `consumer-pilot.yml` at the pinned release,
  GitHub-hosted runner) on stdout or a new file; never commits or enables anything.
- `dev-platform infra store fetch|import|sync|list` (exact selection only, write-once, forward-only policy, sources
  always named), `infra doctor` (identities only), `infra discover` (`gh api` GET only), `infra audit`, `infra drift`.
- Non-activation and boundary regressions (`tests/test_non_activation.py`, `tests/test_public_boundary.py`, `homebrew`
  workflow): installing or running the CLI creates no service, launch agent or home-directory file and reaches GitHub
  only from the explicit commands (GET only); an upgrade leaves an infrastructure store and `[infra]` pins unchanged;
  the public tree carries no secret shapes, private addresses or internal hosts (`DEV_PLATFORM_PRIVATE_DENYLIST` adds
  an organization's own identifiers). `infra doctor --config-release`.
- `[infra] config_digest_kind = "release-tree" | "profile-file"` (optional; omitted means exactly what it meant before).
- The engine refuses a `resolved` result without a complete `authorization_policy {id, revision, digest}`
  (incomplete authorization facts); new resolution conformance cases.

## 0.9.0 (stable candidate; verified-unaccepted until an authenticated owner authorization exists)
- Homebrew (ADR 0022, `docs/homebrew.md`): `tools/homebrew_formula.py` renders the formula of the public CLI from a release
  identity (release asset URL, archive sha256, test of the installed tree digest; depends on `gh` and `python@3.14`). The tap is
  `syncom-systems/homebrew-dev-platform`. Workflow `homebrew` installs, upgrades (`brew upgrade`) and rolls back (`brew extract`)
  the CLI through a local tap on macOS and Linux and checks that the store and the project pins are unchanged.
- `dev-platform setup`: finds the project (`dev-platform.toml` + `dev-platform.release-pins.json`, upwards), requires the pins to
  agree, installs exactly the pinned release with the trusted installer, verifier and policy taken at the pinned revision and
  checked against the pinned digests (or re-checks an installed one: tree digest and the installer's record; a different tree is
  refused, exit 3, and left untouched), verifies or provisions the profile with the pinned release itself and runs its `doctor`.
  Never writes the project. `--dry-run`, `--json`, `--print-env`, `--reverify`, `--allow-unaccepted`, `--allow-prerelease`.
  Supports pinned releases from 0.8.0.
- Locations (`dev_platform.locations`): `DEV_PLATFORM_HOME`, `DEV_PLATFORM_TOOLCHAINS`, `DEV_PLATFORM_CACHE` (and flags) beside
  `DEV_PLATFORM_STORE`; user-scoped XDG defaults; job-local `$RUNNER_TEMP/dev-platform` in CI. The launcher's store lookup
  honours `DEV_PLATFORM_HOME`.
- `pr-check --facts`: structured `runs_on` group/labels and per-job `non_public_label_sets` (#128), first released here.
- `DEV_PLATFORM_PYTHON`: the launcher re-executes the pinned release on this interpreter (setup exports a profile's provisioned
  python, which the release verifies). `doctor` now delegates to the pinned release like `check` and `explain`.

## 0.8.2 (stable candidate; verified-unaccepted until an authenticated owner authorization exists)
Corrective patch for the reusable consumer workflow, found by the first real consumer pilot (NGA, with an inline copy of the workflow):
- `consumer-pilot.yml` gives `gh attestation verify` the job's read-only token (`GH_TOKEN`, a step variable only; checkouts persist no
  credentials). `consumer_run.py` hands the token to the installer alone and removes it from the environment of every other process,
  including the consumer's builds and tests. Before, every install was refused ("attestation-signature ... failed").
- `consumer-pilot.yml` needs only `contents: read`. Attestation moved to the separate `consumer-pilot-attest.yml`, called as its own job
  by a caller that chooses it; the `attest` input is removed (a caller passing it now fails loudly instead of the whole workflow failing at
  startup unless the caller granted `id-token`/`attestations` write). No working caller existed before this release.
- The consumer, the platform source and the evidence are sibling directories (`consumer/`, `platform/`, `evidence/`), so a run no longer
  leaves untracked files in the consumer's tree (which failed certification: "working tree has uncommitted changes"); `consumer_run.py` refuses
  a work, evidence or platform directory inside the consumer directory.
- Regression tests: `tests/test_consumer_workflows.py` and additions to `tests/test_consumer_run.py`.

## 0.8.1 (stable candidate; verified-unaccepted until an authenticated owner authorization exists)
- Fix: `consumer_run.py` ran the Bazel Rust toolchain proof over `//...`; it now examines exactly the consumer's own Bazel check targets
  (`toolchain prove-bazel-rust --target` is repeatable; the build and the Rustc aquery use the same set). A consumer with a large
  workspace (for example one with bare-metal and QEMU targets) would otherwise have been rebuilt in full.
- Consumer evidence verdict renamed `consistent` / `inconsistent` (was `verified` / `rejected`): consistency with the consumer's pins
  is not trustworthy execution. `verification.json` gains `not_established` (job honesty, fabrication, current private-infrastructure
  authorization, the consumer's own gates). The pilot expectations follow.
- `contracts/infra/v1/reference-resolver.py` (a conformance aid showing the resolver wire format) with tests; the reusable workflow
  gets job timeouts (60/10 minutes); docs: verifier anchor lineage (791713d0 -> a2d53075 reconciled across 0.2.1-0.8.0), consumer
  integration limits.

## 0.8.0 (stable candidate; verified-unaccepted until an authenticated owner authorization exists)
- `dev-platform pr-check --facts` (#114, #100): per-file triggers/PR reachability and per-job `runs_on` label sets (or unresolved + reason),
  environment, reusable-workflow `uses` and source line, from the same reader that decides admission; opt-in, never changes the decision.
- `dev-platform toolchain prove-bazel-rust` (#111): evidence that Bazel compiles with the declared Rust toolchain, not a host
  installation: Rustc action paths via external repositories, version equals the `MODULE.bazel` declaration, decoy host
  `rustc`/`cargo` never executed in a forced re-execution. Runs Bazel and the Bazel-provided `rustc --version` only (no
  Cargo). Part of the rust-bazel qualification on linux and darwin.
- Deterministic provisioning (#112): `toolchain provision --pinned --verify` realizes the pinned release's profile and verifies it
  against the same manifest in one step (exit 1 unless conformant and certifiable); the identity digest is identical for repeated
  clean provisioning (qualified in the pilot).
- Consumer evidence (#113): `tools/verify_consumer_evidence.py` (independent) checks a result record against the consumer's own
  pins (platform version/tree digest/profile, infra pin, Bazel Rust proof); `tools/consumer_run.py` and the reusable workflow
  `.github/workflows/consumer-pilot.yml` select the pinned release from public data only, provision, execute and verify; the
  pilot gains the public Bazel reference consumer (`fixtures-real/rust-bazel-9`) and attests the evidence bundle.
  `docs/consumer-integration.md` is the runbook (NGA phase 2 stays the owner's decision).
- Consumer-owned infrastructure configuration pin (ADR 0021, #99, #110): `[infra] provider/config_release/config_digest`
  in `dev-platform.toml`; the engine refuses any resolved identity that differs from the pin; untrusted events never call a
  provider and use only a vendored profile whose sha256 equals the pin; trusted events may use an operator-supplied
  resolver. The result record gains `infra`. `dev-platform infra digest` and `infra check-resolution`; conformance cases in
  `contracts/infra/v1/resolution-cases.json`. Breaking for 0.x: an infra profile without a pin is `unpinned` (not used).

## 0.7.0 (stable candidate; verified-unaccepted until an authenticated owner authorization exists)
- New authorization provider `github-environment-approval` (ADR 0020): the owner accepts a platform release by approving a run
  of the manual `accept` workflow on the `owner-approval` environment; the workflow attests the resulting record and
  `verify_release.py` verifies it. Trust anchor change (new `verify_release.py` digest); `github-signed-commit` unchanged.

## 0.6.0 (stable candidate; verified-unaccepted until an authenticated owner authorization exists)
- A current authorization state that cannot be established is its own result, `indeterminate` (exit 5), no longer folded
  into `failed` (breaking for 0.x consumers that matched `failed`): `approval.authorization_state`
  (`authorized`|`unauthorized`|`indeterminate`|`historical`|`not-established`), coded `currency.reasons`, and the same
  per-candidate `authorization_state` in `rollback select` rejections. `unapproved` keeps meaning the state was read
  and nobody authorizes the release; a defective release stays `failed`.
- Scalable evidence-history audit: up to 10 000 commits are listed (was 500 audited one by one);
  `--audit-state DIR` (verifier, `verify_platform_current.py`, `rollback select`) reuses per-commit facts between runs
  and candidates, saves progress when a run exceeds its budget (`audit-incomplete`), and notices a rewritten history
  (`history-rewritten`). The state caches immutable commit facts only; outcomes with and without it are identical.
- Recovery from deleted records: restore by an approver, or list the removal in the pinned application policy
  (`authorization.acknowledged_removals`); an acknowledged record is read from before its deletion and still counts.
- `docs/owner-acceptance-0.2.1.md` split into agent-executable and owner-only parts.

## 0.5.0 (stable candidate; verified-unaccepted until an authenticated owner authorization exists)
- Authorization freshness is mandatory (ADR 0019 item 12; breaking for 0.x). `tools/verify_app_release.py` defaults to
  the `operational` purpose: every record in the policy's evidence repository is read at one commit and judged, the
  history is audited for deleted records, and the result is `failed` when the current state cannot be established.
  `--discover-authorizations` is removed (it is no longer optional). `--historical` is the explicit inspection
  purpose: it never yields `approved` (it yields `historical-approval`, exit 4). Records carry `currency`
  (`observed_at`, `valid_until`, evidence commit); `AppVerifier` rejects an `approved` record that is not a fresh
  current-state one. Policy `freshness.max_age_seconds` (default 300).
- Platform acceptance required by an application policy is read as current state too; new
  `tools/verify_platform_current.py` answers "is this platform release currently accepted?" without changing
  `tools/verify_release.py` (the trust anchor).
- Test and qualification doubles model one repository (history, trees, deletions); new end-to-end negative cases:
  a revocation published independently of an old bundle, outage, deleted record, ref moving while read.

## 0.4.0 (stable candidate; verified-unaccepted until an authenticated owner authorization exists)
- Application policies may require an owner-accepted Dev Platform release (`require_acceptance` +
  `archive_sha256` + `source_revision` in `platform_releases`; schema-added, optional). `verify_app_release.py` and
  `rollback select` re-run the platform verifier (`--platform-*`) and add the `platform-acceptance` check; application
  and platform authority stay separate.
- `--discover-authorizations` (verifier and `rollback select`): records in the evidence repository are judged too, so
  a revocation missing from a bundle still counts. `rollback select` rejections now carry the authorization evidence.
- Qualification: Python profile application-release chain over a hash-locked dependency (`fixtures-real/python-locked`,
  zipapp built with `pip --require-hashes`); rollback refusal suite through the complete bundle/CLI/verifier path
  (`tools/qualify_rollback.py`); live GitHub signature/history qualification against a controlled fixture repository
  (`tools/qualify_live.py`; never reaches `approved`, see ADR 0019 item 13). 0.3.0's qualification claims are unchanged.
- Predecessor continuity: 0.3.0 (digest-pinned in the policy; verified-unaccepted) re-runs the full stage over this source.

## 0.3.0 (stable candidate; verified-unaccepted until an authenticated owner authorization exists)
- Application-release approval trust (ADR 0019, #52): `tools/verify_app_release.py` (independent, reuses the ADR 0016
  provider registry under a pin) authenticates application approvals, enforces an application-owned policy
  (`dev-platform.app-trust/v1`), binds source/dependencies/platform/toolchain/evidence/artifacts to the exact release
  digest, and handles revocation, supersession and advisories. `rollback select` now requires the pinned verifier
  (`--unauthenticated` is a labelled diagnostic). Shape validator aligned with the verified assertion shape.
- Immutable evidence bundles (`dev-platform evidence bundle|bundle-verify`, `verify_app_release.py --bundle`), retention
  contract, `rollback select --bundle`; qualification `--app-release` rejection cases over real results; pilot assembles
  and refuses to approve (flight). Stray `uv.lock` removed.
- Owner steps for formal acceptance of 0.2.1: `docs/owner-acceptance-0.2.1.md` (nothing pre-made).
- Dependency submission (#6): `dev-platform dependency-snapshot` and a workflow submit toolchain tool components to GitHub's
  dependency graph; observed on this repository: accepted, components listed, 0 alerts (only pypi purls can alert).
- Predecessor continuity: 0.2.1 (digest-pinned in the policy; verified-unaccepted) re-runs the full stage over this source.

## 0.2.1 (stable candidate; verified-unaccepted until an authenticated owner authorization exists)
- Installer consumes the predecessor-continuity record (found by independent verification of 0.2.0, whose tag's
  installer could not install it). 0.2.0 is retained verified-unaccepted and superseded.

## 0.2.0 (stable candidate; verified-unaccepted until an authenticated owner authorization exists)
- Declared host requirements (#60): `[[host]]` in dev-platform.toml, recorded in environment evidence (gates
  conformance, never raises assurance). New profiles `rust-cargo-1.99` and `rust-bazel-9` (qualified in CI).
  `toolchain provision [--pinned]`; `init` derives checks from build markers; `infra check|event-trust`;
  consumer pilot harness (flight); docs: infra integration, consumer quickstart, nga pilot plan.
- Advisory impact analysis (#7): version ranges, severity enum, `affected --impact [--github REPO]` with fix/patch/
  upgrade actions per release and pinned consumers. Proposals only.
- Predecessor continuity (#4): `tools/run_continuity.py`, `dev-platform.continuity/v1`, `continuity` check in the
  verifier, release workflow jobs `continuity`/`attest-continuity`; policy pins v0.1.2 as predecessor. Evidence only.
- ADR 0018: single admission policy contract. `runners.event_trust` (normative), optional `admission` section in
  `dev-platform.infra/v1`, `dev-platform pr-check` (violations / incomplete / indicators), conformance cases.
- Lifecycle: unauthenticated notices only suspend (warning); revocation is read from the pinned verifier's
  authenticated evidence. `plan queue`: milestone priority is not an exclusive queue.
- Release planning (ADR 0017): `dev-platform plan` (readiness, assign, version-check, patches, notes, manifest,
  state), `planning/release-policy.json` (versioning policy, assurance profiles), lifecycle state machine with no
  edge to `accepted` (observed only from a run of the pinned verifier), `release-plan.yml` (assign/report only),
  release milestones v0.1.3/v0.2.0/v0.3.0 and a Project; M1-M6 retired. v0.1.2 stays verified-unaccepted.
- Authorization trust boundary (ADR 0016): the verifier authenticates authorization records through a provider
  registry, enforces an approver registry in the trust policy, scope, validity, supersession and revocation; the
  separate validate_authorization tool is removed. Policy switch to waive authorization removed. Fixes the defect
  that any non-git provider name sufficed for `accepted` (v0.1.0 had no authorization and is unaffected).
- Infra contract conformance kit (contracts/infra/v1) and strict profile validation; schema $ids use the real org.
- Version-keyed toolchain store; scrubbed-environment execution mode (docs/execution-isolation.md).
- Owner acceptance packet for 0.1.0 (releases/0.1.0/ACCEPTANCE-PACKET.md), unsigned authorization template, and
  tools/validate_authorization.py (pinned-owner signed-commit validation). No authorization exists; 0.1.0 stays
  verified-unaccepted.
- 0.1.0 stable candidate (published verified-unaccepted; acceptance needs an owner authorization record):
  environment evidence states non-hermetic scope and limitations (also copied into certification);
  verifier checks the attested build-environment record against the manifest pins; policy requires
  it; workflow publishes by verified state, never implying acceptance. Supported scope is exactly the
  qualified combinations; others fail closed to diagnostic.
- 0.1.0-rc.4 candidate (0.1.0-rc.3 failed at the build-environment gate, see releases/0.1.0-rc.3): tool identity by runtime closure (`closure-verified`; a bare executable digest no
  longer certifies), pinned hash-locked release-profile environment, SBOM correspondence and SBOM
  attestation verification, trusted installer (`tools/install_release.py`), real Bazel/rules_rust and
  CPython qualification in CI, Bazel binary pinned and enforced at execution, Dependabot for Actions and
  pip, immutable-release probe and post-publish assertion. ADR 0015.
- 0.1.0-rc.2 pre-release: first fully verified pipeline run (see releases/0.1.0-rc.2).
- 0.1.0-rc.1 pre-release: first exercise of the release pipeline (never accepted; see docs/release-trust.md).
- Revision 2: releases are environments (toolchain manifest + profiles + SBOM, `release build|verify`);
  environment verification recorded in results (`environment`, breaking pre-release change to
  `dev-platform.result/v1`); verified-snapshot launcher closes the verify/exec race; self-hosted
  results are no longer certifiable; `platform.profile` is required in pins; app-release,
  authorization and advisory record contracts with `validate` and `affected`; ADRs 0010-0014
  (supersede 0009, part of 0003).
- Foundation: config schema v1, result schema v1, infra profile v1, launcher with digest-pinned
  releases, detection, selection and evidence state machine, adapters (bazel, python, cargo, exec),
  logical runner routing, CLI (init, detect, doctor, explain, check, digest), ADRs 0001-0009.
