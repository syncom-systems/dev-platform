# Dependencies without Cargo

[ADR 0029](adr/0029-sole-development-environment-authority.md), decision 4. Resolves the package-management question
of #190 for crates and Python distributions.

Cargo, pip and uv never run. Not for builds and not for resolution. The platform owns the whole lifecycle:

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

`lock` and `update` without `--write` print the changes and write nothing.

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

### Compared with a Cargo lockfile

`Cargo.lock` is a superset for every platform. It lists Windows, wasm and UEFI crates, and optional crates reached
only through weak `dep?/feature` references, which Cargo's feature resolver then does not build.
`dependencies.lock` holds what the approved platforms build. Against MCP-RE's 228-crate `Cargo.lock`, resolving its
declared dependencies with that lock's versions preferred reproduced every crate the two graphs share, at the same
version.
