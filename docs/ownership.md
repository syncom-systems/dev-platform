# Ownership: what the platform owns, what a project owns, and how the platform is extended

[ADR 0029](adr/0029-sole-development-environment-authority.md) decision 1 and
[ADR 0035](adr/0035-complete-polyglot-platform.md) decision 1. `dev-platform authority` checks the boundary in a
project's files; `dev-platform bazel` checks it on every run.

## The boundary

| | The platform owns | A project owns |
|---|---|---|
| Bazel | the version (Bazelisk holds it to the release), the enforced options, the run record | `.bazelrc` options that do not weaken them; `--config` names of its own |
| Rulesets | `rules_rust`, `rules_python`, `aspect_rules_js`, `rules_nodejs`, `rules_oci`, `hermetic_cc_toolchain`: verified trees, passed with `--override_module` | a `bazel_dep` on each it uses, without a version (`env strip`); any other registry module that defines no toolchain the platform supplies (`rules_pkg`, `tar.bzl`, `bazel_skylib`, ...) |
| Toolchains | Rust (stable, and Charon's nightly), CPython, Node.js, C for each non-native target (zig), Kani, Verus, Lean, Charon, Aeneas, TLA+ tools; their versions and hashes | which of the release's CPython and Node.js versions it builds on (`[platforms]` in `dependencies.toml`) |
| Rules | every rule, aspect, transition, repository rule and module extension | `BUILD` targets; **macros** over platform and native rules |
| Dependencies | resolution, `dependencies.lock`, its verification, the fetch by hash, for crates, Python distributions and npm packages | `dependencies.toml` and each `package.json`: what it depends on, in which versions |
| Security | the audit of the lock, the inventory, the dependency submission, the update pull request | its policy: which findings block a merge or a release, which licenses it accepts |
| Targets | the approved target triples, their platforms and `--config` names | which of them it builds for (`[platforms] targets`) |
| Images | the image rules and tools; base images fetched by digest | image contents, names, the push target and its credentials |
| Environment | the release identity (version, digests, verifier pins): in `[platform]` of `dev-platform.toml` ([ADR 0027](adr/0027-repository-isolation.md)) or assigned outside the repository ([ADR 0036](adr/0036-environments-outside-the-repository.md)): the published assignment, or the machine's own) | `[platform] profile`: which of the release's profiles it builds on |
| CI | the job entry point (`.github/actions/setup`), the reusable workflows (`consumer-pilot.yml`, `deps-update.yml`), the evidence format | its own workflows and required checks; runners |

What is project-specific is configuration, never mechanism: crate names and types, feature sets, which
verification a crate gets and with which flags, proof sources, image layers.

## What `authority` refuses in a project

In `.bzl` files: a `rule(`, `aspect(`, `transition(`, `repository_rule(` or `module_extension(` definition. In
`BUILD` and `.bzl` files: `toolchain(`, `toolchain_type(`, a project's own Lean (`dp_lean_toolchain`,
`dp_lean_lake`). In `MODULE.bazel` and the files it includes: `register_toolchains`, `use_repo_rule`,
`use_extension` of an extension the platform does not supply (rules_js's `npm` and `pnpm`, crate_universe, a
project's own), and any override of a platform module. A `WORKSPACE` file. A file that cannot be read as Starlark
is a finding, never a pass.

The derived trees refuse the rest when Bazel evaluates the module: `rust.toolchain` and `python.toolchain` tags,
`pip.parse`, `crate.*`, an `oci.pull` without a digest, a project's `oci.toolchains`. A run with a finding is not
verified.

## A project needs something the platform does not have

It is added to the platform. The order of preference:

1. **A macro in the project.** If the need is a composition of platform rules (a house policy for
   `rust_library`, a naming convention), it is a macro and stays in the project. Nothing to request.
2. **An attribute or option of a platform rule.** A flag a verifier needs, another output of a rule. Small,
   and every consumer gets it.
3. **A new platform rule.** A build step no platform rule performs. It is written in the platform's policy
   package (`src/dev_platform/bazel/`), loaded as `@rules_rust//dev_platform:<name>.bzl` (or the Python or
   Node.js tree's), and shipped in a release.
4. **A new toolchain or a new version of one.** A tool with its archives by sha256 in
   `toolchains/manifest.json`, admitted by `tools/admit_baseline.py`.
5. **A new ruleset.** A module added to the profile's verified trees, with a `derive_*` function that states
   what the platform changes in it (or that it is supplied as published).
6. **A new language.** All of the above for it: toolchain, ruleset, dependency source, lock section, audit
   ecosystem. Node.js (ADR 0035) is the worked example; the list below is what it took.

The project opens an issue that states the need, with the rule or toolchain it uses today. Until the release that
carries it, the project stays on what it has: the platform does not accept "a temporary project rule", because a
run with one is not verified and the temporary rule has no owner.

## How a platform rule or toolchain is tested

Every addition comes with all four, in the same change:

| Level | Where | What it shows |
|---|---|---|
| Unit | `tests/` | the launcher's derivation (anchors fail closed when the ruleset's source differs), the manifest's validation, resolver and lock logic against invented registries |
| Real execution | `fixtures-real/<name>` through `tools/<name>_fixture.py`, on both hosts in CI | the rule builds and tests a real project through the launcher; each negative fails for its stated reason |
| Qualification | `dev-platform-qualification-fixture`, against the published release ([ADR 0030](adr/0030-automated-release-qualification.md)) | the release, as a consumer installs it, does the same |
| Consumer evidence | the consumer's pinned commit built through the release | the move from the consumer's current versions ([compatibility](compatibility.md)) |

A criterion of qualification is only ever added.

## Adding a language: what Node.js took

| Piece | For Node.js | File |
|---|---|---|
| Runtimes, by hash, several lines | `node-20` ... `node-26` tools | `toolchains/manifest.json`, `tools/admit_baseline.py` |
| The ruleset as a verified tree | `aspect_rules_js` + `rules_nodejs`, the platform's package inside | `bazel_launch.derive_js` |
| Toolchain registration the project cannot change | the platform's `node` extension; `--extra_toolchains` last | `bazel/js_overlay/toolchains.bzl.tmpl`, `bazel_launch.enforced_flags` |
| Selection by the project | `[platforms] node` | `bazelconf.select_node` |
| Dependency declarations and resolver | `package.json`, `[npm]`; node-semver, the registry's metadata | `npmdeps.py`, `npm_semver.py` |
| Lock section and its offline verification | `npm` in `dependencies.lock` | `npmdeps.lock`, `npmdeps.verify` |
| Lock-only extension | `npm.from_lock` | `bazel/js_overlay/npm.bzl` |
| Rules | `dp_ts_project`, `dp_vitest_test`, `dp_node_test`, `dp_npm_run`, `dp_npm_test`, `dp_napi_addon` | `bazel/js_overlay/defs.bzl`, `bazel/napi.bzl` |
| Package managers never run | stubs on `PATH`, the ledger, the static scan | `bazel_launch.PM_TOOLS`, `nocargo.NPM_RULES` |
| Authority | the module and extension are the platform's | `authority.py` |
| Audit ecosystem | `npm` in OSV; deprecations | `depaudit.py` |
| Import from what projects have | `package.json` + `package-lock.json` | `depimport.py` |
| Real execution, negatives | `fixtures-real/polyglot` | `tools/polyglot_fixture.py` |
