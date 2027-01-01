# 0035 A complete platform for a polyglot consumer: Node, selectable runtimes, Linux targets, images, dependency security

Status: Proposed. Implements the owner directive of 2027-01-01 (Bazel is the single build and dependency-management
authority for MCP-RE, Node and TypeScript included; shared build infrastructure moves into Dev Platform). Extends
[ADR 0029](0029-sole-development-environment-authority.md) and keeps its decisions 1 to 5 unchanged.

## Context
ADR 0029 made Dev Platform the sole development environment authority. An assessment of release 0.25.0 against
MCP-RE (2026-12-31, by the MCP-RE project) found that the platform could not carry that project:

| Gap | 0.25.0 |
|---|---|
| Rust, Python and the verification tools in one build | two separate profiles; neither has both |
| Node and TypeScript | none; MCP-RE's TypeScript SDK and a demo tree are managed by npm |
| The project's own rules and toolchains | zig cross-compilation, a Node addon rule, coverage tools and image rules have no platform equivalent, so a run is never verified |
| CPython | 3.15.1 only; MCP-RE's Python SDK declares `>=3.14.5,<3.15` |
| Vulnerabilities in a project's dependencies | advisories cover platform releases only |
| Dependency updates | a manual command |
| Moving from crate_universe | refused, with no path |
| Version jump (Bazel 9.2.0 to 9.3.1, rules_rust 0.70.0 to 0.74.0, rules_python 1.7.0 to 2.4.5) | no evidence |
| Consumer CI | reads a second pin file that no command writes |

## Decision
1. **Ownership.** The boundary of ADR 0029 decision 1 is stated as a table, in
   [ownership](../ownership.md), and is the contract:
   - *The platform owns:* Bazel and its version; every ruleset a build uses; every toolchain and its version (Rust,
     CPython, Node.js, C for each target, the verification tools); every rule, aspect, repository rule and module
     extension; dependency resolution, the lock and its verification for crates, Python distributions and npm
     packages; vulnerability reporting for that lock; image base retrieval; lint and format policy.
   - *A project owns:* its source; `dependencies.toml` (what it depends on, which approved target platforms and
     which of the release's runtime versions it builds for); `BUILD` targets and macros that compose platform and
     native rules; its tests; its own policy gates, which read the platform's records.
   - *A capability that is missing is added to the platform*, never to a project. A rule stays in a project only
     as a macro over platform rules. What is project-specific is configuration: names, crate types, targets,
     image contents, proof sources.
2. **One combined profile.** `rust-python-node-verify-bazel-9.3` carries Rust, CPython, Node.js, the verification
   tools, the Linux targets and the image tools. Bazel fetches a tool only when a target needs it, so a project
   that uses a part of it pays for that part only. The narrower profiles stay as published.
3. **A project selects among the release's runtime versions; it never supplies one.** A profile may pin several
   CPython and Node.js versions, each with its hashes. `dependencies.toml` names the one the project builds on:
   ```toml
   [platforms]
   python = "3.14"        # one of the profile's CPythons; default: the profile's first
   node = "22"            # one of the profile's Node.js lines; default: the profile's first
   ```
   A version the profile does not pin is refused. Tests can run on every pinned Node.js line from one target
   (`node_versions`), since npm packages do not depend on the line.
4. **Node.js and TypeScript are delivered like Rust and Python.** The launcher derives a verified `aspect_rules_js`
   tree (with the release's `rules_nodejs`) and passes it with `--override_module`. Its policy package holds the
   platform's rules: TypeScript compilation, Vitest and Node tests, and the Node addon built from a Rust library.
   - **npm is a source of packages, not a tool.** `npm`, `npx`, `pnpm`, `yarn` and `corepack` never execute: they are
     stubbed on the launcher's `PATH` like Cargo and pip, recorded in the run record, and a run with an attempt is not
     verified. The static check reports them in a project's files.
   - **Declarations** stay where the ecosystem's tools read them: each directory's `package.json`
     (`dependencies`, `devDependencies`, `optionalDependencies`, flat `overrides`). `dependencies.toml` names the
     directories the platform manages (`[npm] directories = [...]`), so a package that is published to npm keeps
     one declaration of what it needs, and editors and type checkers see it.
   - **Resolution** is the platform's, from the npm registry's metadata: node-semver ranges and dist-tags,
     optional dependencies for every `os` and `cpu` (the lock serves every platform), peer dependencies. The lock
     records each package's tarball URL and its sha512 integrity. Git, file, link, workspace and URL dependencies,
     bundled dependencies and nested overrides are refused. A required peer is resolved into the graph; an
     optional peer is linked only to a version the graph already holds. Each directory is its own graph.
   - **Install scripts do not run by default.** A package with a lifecycle script is named in the lock. It runs, as
     a sandboxed Bazel action without network, only when `dependencies.toml` lists it under `[npm] built`.
   - **In Bazel** a platform extension in the derived tree reads only the lock, and hands rules_js the graph in the
     form it already consumes. rules_js fetches by integrity and links `node_modules`.
5. **Linux targets from either host.** `x86_64-unknown-linux-gnu` and `aarch64-unknown-linux-gnu` are approved targets
   (glibc 2.28). Their C toolchain is zig, through a verified `hermetic_cc_toolchain` tree with its pinned zig,
   on both hosts: what is built for a Linux target links against glibc 2.28 wherever it is built. A build for the
   host itself (no configuration) keeps the host's C toolchain. The dependency lock holds, for a host triple that
   is also a target, the build for it from the other host as well.
6. **Images.** A verified `rules_oci` tree is delivered the same way. A base image is declared with rules_oci's
   own `oci.pull`, by digest: the derived tree refuses a pull that names a tag or no digest, and refuses a
   project's `oci.toolchains` (the image tools are the ones rules_oci pins). A binary for an image is built for
   the image's platform with `dp_for_target`. Pushing is a `bazel run` target the project defines; the platform
   supplies no credentials.
7. **Dependency security covers every ecosystem of the lock.** `dev-platform deps audit` reads `dependencies.lock`
   and asks OSV for every crate, Python distribution and npm package in it, and the registries for yanked and
   deprecated releases.
   - **A finding stays until it is remediated.** There is no ignore list, no expiry and no reachability argument:
     the only way to clear a finding is a lock that no longer holds the affected version.
   - **The record is for the project's gates.** `--record` writes `dev-platform.deps-audit/v1`: every package
     examined, every advisory, and the sources asked. `deps inventory` writes the packages with their licenses and
     sources, for a project's license and duplicate policy.
   - **GitHub sees the same graph.** `dependency-snapshot --lock` submits the lock's packages with their `cargo`,
     `pypi` and `npm` package URLs, so the repository's Dependabot alerts cover them.
8. **Updates are automated by the platform.** The reusable workflow `deps-update.yml` runs `deps update --write`
   and `bazel lock` through the pinned release and opens one pull request with the lock's difference and the audit
   before and after. Holds are version requirements in `dependencies.toml`, which the resolver already respects.
9. **One lock per graph.** `dependencies.lock` is the only lock of a project's crates, distributions and packages.
   `deps import` writes `dependencies.toml` from what a project has today (`crate.spec` tags, `package.json`,
   `pyproject.toml`, requirements files) and prefers the versions of the existing locks, so a migration does not
   move a version. It reports every difference from the old graph. The old files are then deleted by the project.
10. **A project's Python and Node packaging come from the platform.** Wheel tags are derived from the build (an
    `abi3` wheel carries the lowest supported version it is built for), and the Node addon rule names the library
    for the platform it was built for. A manylinux tag is a claim, so it is made only on request
    (`manylinux = "2_28"`, the glibc of the Linux targets) and checked against the wheel's ELF files when the wheel
    is built; a wheel whose claim does not hold is not produced. No CPython is pinned for Linux aarch64: wheels and
    extension modules are built for it, Python programs are not.
11. **Consumer CI reads `dev-platform.toml` only.** The reusable workflow and `consumer_run.py` take the release
    identity from `[platform]`, as `setup` does since 0.17.0. `dev-platform.release-pins.json` is read only for a pin
    older than 0.17.0.
12. **Compatibility is shown, not asserted.** Each release states the versions it carries
    ([compatibility](../compatibility.md)). For a consumer that moves from other versions, the evidence is a build
    of that consumer's pinned commit through the release.

## Consequences
- MCP-RE's project-defined rules, repository rules, toolchains and extension uses each have a platform rule or a
  declaration. Its migration is described in [migration-mcp-re](../migration-mcp-re.md). It happens in MCP-RE, by its
  owner, onto a published and qualified release (ADR 0029 decision 9).
- Every project's `MODULE.bazel.lock` changes with the release that adds a module to a derived tree. The platform
  writes it (`dev-platform bazel lock`), as before.
- The npm resolver is platform code, qualified like the crate and Python resolvers. It is smaller than npm's: no
  hoisting (packages are linked the way pnpm links them), no workspaces, and a peer is linked to the version its
  directory's graph holds.
- An install script that downloads (an ffmpeg or browser installer) cannot run. A tree that needs one is not a
  build input; MCP-RE's demo video tree is of that kind, and it moves out of the repository or stays outside the
  platform-managed build with no lock of its own in it.
- The platform reports vulnerabilities; it does not decide what a project ships. A project's gate that must fail on
  a finding reads the audit's exit status.

## Qualification
The criteria of ADR 0030 gain cases for Node (resolution, TypeScript, tests on each Node.js line, the addon, the
package-manager negatives), the Linux targets, the selected CPython, an image, and the audit (a known-vulnerable
pin must be reported for each ecosystem). These are additions: no criterion, case, host or expectation is removed or
relaxed.
