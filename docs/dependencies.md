# Dependencies without Cargo, pip or npm

[ADR 0029](adr/0029-sole-development-environment-authority.md), decision 4, and
[ADR 0035](adr/0035-complete-polyglot-platform.md), decisions 4 and 7 to 9. Resolves the package-management question
of #190 for crates, Python distributions and npm packages.

Cargo, pip, uv, npm, pnpm and yarn never run. Not for builds and not for resolution. One lock holds every graph,
and the platform owns the whole lifecycle:

| File | Owner | Written by |
|---|---|---|
| `dependencies.toml` | project | the project |
| `dependencies.lock` | project | `dev-platform deps lock --write` / `deps update --write`, on the owner's command |

Both are committed. Neither is generated or rewritten by any other platform command.

## Declarations

```toml
[crates]
serde = { version = "1.0", features = ["derive"] }
libc = "0.2"
cc = { version = "1", kind = "build" }               # for the project's own build scripts (host)
nix = { version = "0.29", target = "cfg(unix)" }
my_rand = { package = "rand", version = "0.8", default-features = false }

[platforms]
targets = ["aarch64-apple-ios"]                      # beyond the profile's
python = "3.14"                                      # one of the release's CPythons (default: its first)
node = "22"                                          # one of the release's Node.js lines (default: its first)

[npm]
directories = ["sdk/typescript"]                     # each has a package.json: that is the declaration
built = ["esbuild"]                                  # packages whose install scripts may run (default: none)

[python]
requests = ">=2.31,<3"                               # a PEP 440 specifier; an operator is required
httpx = { version = ">=0.27", extras = ["http2"] }
uvloop = { version = ">=0.19", marker = "sys_platform == 'linux'" }
```

What a declaration can contain:

- **Version.** Cargo's requirement syntax: `^`, `~`, `=`, comparisons and wildcards. A plain version means caret.
- **Source.** Only crates.io releases. Git and path sources are refused.
- **`kind`.** `normal` (default) or `build`. `dev` is refused, because Bazel targets declare their own test
  dependencies from the same set.
- **`target`.** A Cargo platform specification (`cfg(...)` or a triple), evaluated against the approved triples.

## Commands

| Command | Effect |
|---|---|
| `dev-platform deps lock [--write]` | Resolves and keeps every version the current lock chose while it still satisfies the declarations. |
| `dev-platform deps update [crate ...] [--write]` | Re-resolves the named crates (or all) to the newest satisfying release. |
| `dev-platform deps verify` | Offline check, described below. Exit 1 on any problem. |
| `dev-platform deps audit [--record FILE] [--strict]` | Known vulnerabilities and withdrawn releases in the lock. Exit 1 on a finding. [Below](#audit). |
| `dev-platform deps inventory [--licenses] [--out FILE]` | Every locked component with its package URL, hashes and sources, for a project's own policy gates. |
| `dev-platform deps import [--write] [--npm-directory DIR ...]` | A project's first `dependencies.toml` and lock, from what it has today. [Below](#moving-from-other-tools). |

`lock` and `update` without `--write` print the changes and write nothing. They cover all three ecosystems; a name
given to `update` is a crate, a distribution or an npm package.

`deps verify` checks that the lock was resolved from these declarations (a digest of their parsed content), for
the platform's Rust version. It also checks that:

- every declared crate is satisfied;
- every recorded edge satisfies its requirement;
- every crate is reachable;
- no semver-compatibility class holds two versions;
- every archive is a crates.io archive with a sha256.

## Resolution

Resolution follows Cargo's rules, without Cargo:

- **Versions.** One version per semver-compatibility class (`1.x`, `0.4.x`, `0.0.3`); the newest release satisfies
  every requirement on that class. Yanked releases are not used. A release whose `rust-version` exceeds the
  profile's Rust toolchain is not used either.
- **Features.** `default`, `dep:`, `dep/feature`, weak `dep?/feature`, implicit features of optional dependencies.
  Optional dependencies are activated only by features.
- **Platform-specific dependencies.** Included when their specification matches one of the resolved triples:
  - the platform's hosts (`aarch64-apple-darwin`, `x86_64-unknown-linux-gnu`);
  - the profile's extra targets;
  - `[platforms].targets`.

  A cfg the platform does not set (`cfg(curve25519_dalek_backend = "fiat")`) is false.
- **Archives.** Every selected archive is downloaded from `static.crates.io` and checked against the index's
  sha256. Its `Cargo.toml` is read, never executed, for what Bazel needs: library name and path, proc-macro, build
  script, edition, `links`. Two crates claiming the same `links` fail resolution.

The lock lists each crate with its source, sha256, metadata and dependency edges. Under `platforms` it gives, for
each build (`<target>` natively, `<target> on <host>` for a cross build; `target_triple`, `host_triple`), the features
and dependencies of every crate in two contexts:

- `target`: built for the target;
- `host`: build scripts, their dependencies, proc-macros and theirs.

This is what the platform's Bazel extension reads. It never resolves.

## In Bazel

```starlark
crates = use_extension("@rules_rust//dev_platform:crates.bzl", "crates")
crates.from_lock(lock = "//:dependencies.lock")
use_repo(crates, "crates")
```

The extension ships in the platform's verified rules_rust tree; `dev-platform authority` accepts it as a platform
extension. `dev-platform bazel` verifies the lock against `dependencies.toml` before Bazel starts (offline,
`deps verify`) and refuses a lock that does not verify. The extension:

- **Fetches.** Every crate's archive, by the lock's sha256 (a different archive fails the fetch).
- **Declares.** Each crate's targets from the lock:
  - `lib` (built for the target) and `lib_host` (for build scripts and proc-macros);
  - `crate_features`, dependencies, proc-macro dependencies and renames per platform (`select` on the approved
    platforms' constraints; an unlisted platform fails);
  - a `cargo_build_script` where the crate has a build script, with its build dependencies from the host context
    and `links`.

  Host-context features are unified over every build on that host, as Cargo unifies them within a build.
- **Exposes.** `@crates//:<name>` for each declared crate. For a `kind = "build"` or proc-macro crate, that is its
  host build.

Build scripts run as Bazel actions. `CARGO` is the platform's stub, so a build script that runs Cargo is recorded
and the run is not verified. Native C code compiled by the `cc` crate uses Bazel's C toolchain for the target.
External crates are compiled with `--cap-lints=allow` and are not part of `dev-platform bazel lint`.

### Python distributions

One version of each distribution serves every platform environment:

| Environment | Platform | Wheels accepted |
|---|---|---|
| `darwin-arm64` | macOS on Apple silicon | `macosx_10_9` to `macosx_15` arm64 and universal2 |
| `linux-x86_64` | Linux x86_64 | manylinux wheels needing glibc 2.28 or older |

Both use the profile's CPython. Resolution reads the package index's JSON API (PEP 691) and each release's metadata
(PEP 658, or the wheel's `METADATA`), checking both against the index's sha256. It then:

- evaluates environment markers per environment, including those that depend on extras;
- leaves out pre-releases unless only a pre-release satisfies;
- respects `Requires-Python`;
- chooses for each environment the best-ranked wheel (native before `abi3` before pure).

Only wheels are used: a distribution without a wheel for a needed environment fails resolution, and nothing is built
from source. The lock's `python` section records each distribution with, per environment, its wheel (file, URL,
sha256) and its dependencies with their specifiers. `deps verify` checks all of it offline.

In Bazel:

```starlark
pypi = use_extension("@rules_python//dev_platform:pypi.bzl", "pypi")
pypi.from_lock(lock = "//:dependencies.lock")
use_repo(pypi, "pypi")
```

`@pypi//:<name>` is a declared distribution for the platform being built for. Each wheel is fetched by its sha256
and declared as a `py_library` with the lock's dependencies for that environment. A project `pip.parse` is not
used.

### npm packages

A directory's `package.json` is its declaration: `dependencies`, `devDependencies`, `optionalDependencies` and
flat `overrides` (`"name": "requirement"`). `[npm] directories` names the directories the platform manages; each
is its own graph. npm does not run, so `scripts` in a `package.json` do nothing: what they did is Bazel targets.

| In `package.json` | |
|---|---|
| `"^1.2.3"`, `"~1.2"`, `"1.x"`, `">=1 <3"`, `"1.2.3 - 2"`, `"a \|\| b"`, `"*"` | node-semver ranges, as npm reads them (pre-releases only where the range names one) |
| `"latest"`, `"next"` | a dist-tag, resolved when the lock is written |
| `"npm:other@^1"` | an alias |
| `git+...`, `github:...`, a URL, `file:`, `link:`, `workspace:` | refused: the lock holds registry packages by their published sha512 |
| `workspaces`, `bundleDependencies`, nested `overrides` | refused |

Resolution reads the registry's metadata and nothing else:

- **Versions.** A requirement takes the version its directory's graph already holds if one satisfies, else the
  version the earlier lock held, else the registry's `latest` if it satisfies, else the newest that does. Two
  requirements that no one version satisfies get two versions, side by side, as in `node_modules`.
- **Peers.** A required peer is resolved into the graph like a dependency. An optional peer is linked to the
  version the graph holds, if it holds one, and is otherwise left out.
- **Optional dependencies.** Locked for every `os` and `cpu`, so one lock serves both hosts; Bazel links the
  ones that match the platform it builds for.
- **Integrity.** Every package has the registry's sha512; one without is refused.
- **Install scripts.** A package that has them is marked in the lock. They run, as sandboxed actions without
  network, only for the names in `[npm] built`. A name there that no locked package with scripts has is an error.
- **Deprecations** are recorded and reported by `deps audit` as notices.

In Bazel:

```starlark
bazel_dep(name = "aspect_rules_js", version = "3.6.1")

npm = use_extension("@aspect_rules_js//dev_platform:npm.bzl", "npm")
npm.from_lock(lock = "//:dependencies.lock")
use_repo(npm, "npm")
```

```starlark
load("@aspect_rules_js//dev_platform:defs.bzl", "dp_node_test", "dp_ts_project", "dp_vitest_test")
load("@npm//:defs.bzl", "npm_link_all_packages")
load("@rules_rust//dev_platform:napi.bzl", "dp_napi_addon")

npm_link_all_packages()                 # :node_modules/<name> for what this directory's package.json declares

dp_ts_project(name = "dist", srcs = glob(["src/**/*.ts"]) + ["package.json"], deps = [":node_modules/@types/node"])

dp_vitest_test(name = "test", srcs = glob(["test/**/*.ts"]) + ["package.json", ":dist"], config = "vitest.config.mts")

dp_vitest_test(name = "matrix", srcs = [...], node_versions = ["22", "24", "26"])   # :matrix_node22, ...

dp_napi_addon(name = "native", srcs = ["native/lib.rs"], binary_name = "my-addon",
              deps = ["@crates//:napi"], proc_macro_deps = ["@crates//:napi-derive"])

dp_node_test(name = "native_test", entry_point = "native_test.cjs", data = [":native"],
             node_versions = ["20", "22", "24", "26"])
```

| Rule | |
|---|---|
| `dp_ts_project` | `tsc` from the directory's `typescript` package over `tsconfig.json`; outputs in `out_dir` |
| `dp_vitest_test` | `vitest run` from the directory's `vitest` package |
| `dp_node_test` | a script run by Node.js; passes on exit 0 |
| `dp_npm_run`, `dp_npm_test` | any locked package's `bin` as a build action or a test (a bundler, a linter, a code generator) |
| `dp_napi_addon` | a Rust `cdylib` as `<binary_name>.<platform>.node` (`darwin-arm64`, `linux-x64-gnu`, `linux-arm64-gnu`), in `out_dir` if given (where the package's loader looks, such as `native`), and its type definitions as `<name>_type_defs`; no `@napi-rs/cli` |

`node_versions` makes one target per pinned Node.js line; without it a target runs on the project's selected line.
The extension reads only the lock and hands rules_js the graph in the form it consumes; rules_js fetches each
tarball by its integrity and links `node_modules` the way pnpm does (no hoisting). The static check
(`dev-platform no-cargo`) reports `npm`, `npx`, `pnpm`, `yarn` and `corepack` commands in a project that declares
`[npm]`, and `scripts` in its managed `package.json` files; publishing (`npm publish`, `npm pack`) is not a build
and is not reported.

## Audit

`dev-platform deps audit` reads `dependencies.lock` and asks, for every crate, Python distribution and npm package
in it, direct or transitive:

| Source | Finding |
|---|---|
| [OSV](https://osv.dev) (RustSec, PyPA, GitHub advisories for crates.io, PyPI and npm) | an advisory that affects the locked version |
| the crates.io index, PyPI's simple API | a yanked release |
| the npm registry (recorded in the lock) | a deprecated release: a notice, a finding with `--strict` |

RustSec's `unmaintained` and `notice` advisories are notices; `unsound` is a finding. An advisory the database
withdrew is not reported.

- **A finding stays until the lock no longer holds the version.** There is no ignore list, no expiry date, no
  "not reachable from our code" verdict, and no option that adds one: the command takes a lock and nothing else.
  The remediation is a lock with a fixed version (`deps update --write <name>`, or an `overrides` entry or a
  tighter requirement where an intermediate package holds the old one back). Where no fixed version exists, the
  finding stays visible, and what the project ships meanwhile is its owner's decision, made in the project's gate
  and recorded there.
- **No answer is not "nothing found".** If OSV or an index cannot be asked, the audit fails.
- **The record.** `--record FILE` writes `dev-platform.deps-audit/v1`: how many components of each ecosystem were
  examined, each finding and notice (advisory id, aliases, severity, fixed versions, whether the component is
  direct, where it is used), and the sources asked.

A project's supply-chain gate runs `deps audit` and fails on its exit status. Policies the platform does not own
(licenses, duplicate versions, banned packages, registries) read `deps inventory --licenses`, which lists every
component with its license, package URL, hashes and source URLs; the gate compares that with the project's policy
file. `dev-platform dependency-snapshot --lock dependencies.lock` submits the same components to GitHub's
dependency graph, so Dependabot alerts cover them between audits.

### Updates

`.github/workflows/deps-update.yml` is a reusable workflow. A project calls it on a schedule:

```yaml
on:
  schedule: [{cron: "17 4 * * 1"}]
  workflow_dispatch:
permissions: {contents: write, pull-requests: write}
jobs:
  update:
    uses: syncom-systems/dev-platform/.github/workflows/deps-update.yml@<source_revision>
    with: {platform_source_revision: <source_revision>}
```

It installs the project's pinned release (verified, as `consumer-pilot.yml` does), runs `deps update --write`,
`deps verify`, `dev-platform bazel lock` and `deps audit`, and opens or updates one pull request with what moved
and what the audit still finds. Nothing is merged: the project's gates judge the pull request. A version is held
back by its requirement in `dependencies.toml` or `package.json`, which the resolver respects.

## Moving from other tools

`dev-platform deps import` writes a project's first `dependencies.toml` and `dependencies.lock` from what it has:

| Read | Becomes |
|---|---|
| `crate.spec(...)` tags of crate_universe in `MODULE.bazel` (and the files it includes) | `[crates]`, with `features` and `default-features` as declared |
| the Cargo-format lock the extension names | the versions the new lock prefers |
| `package.json` with dependencies (all, or `--npm-directory`) and its `package-lock.json` | `[npm] directories`; the versions the new lock prefers |
| `requirements*.txt`, `requirements*.in`, `pyproject.toml` dependencies and groups, `uv.lock` | `[python]`; the pinned versions the new lock prefers |

Without `--write` it prints the declarations and the attention list and writes nothing. With `--write` it
resolves with the old locks' versions preferred and then compares: every component whose version differs from the
old lock, and every component only one of them holds, is listed. No feature is dropped silently: what has no
equivalent is in the attention list (`crate.annotation`, git and path sources, a second major version of one
crate and the name it gets, `scripts` in `package.json`, two files that require different versions of one
distribution, a build backend). The old files (`Cargo.lock`, `package-lock.json`, `uv.lock`, requirement files)
are then deleted by the project, so one lock remains for each graph.

On MCP-RE at its commit of 2027-01-01: 40 `crate.spec` with their features, 6 Python requirements and
`sdk/typescript` imported; 228 crates, 36 Python distributions and 217 npm packages locked; no crate version
differs from `bazel/crates.lock` and the npm graph equals `package-lock.json`
([migration](migration-mcp-re.md)).

### Compared with a Cargo lockfile

`Cargo.lock` is a superset for every platform. It lists Windows, wasm and UEFI crates, and optional crates reached
only through weak `dep?/feature` references, which Cargo's feature resolver then does not build.
`dependencies.lock` holds what the approved platforms build. Against MCP-RE's 228-crate `Cargo.lock`, resolving its
declared dependencies with that lock's versions preferred reproduced every crate the two graphs share, at the same
version.
