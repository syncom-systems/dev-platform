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

## TLA+

| Pin | Version | Pinned by |
|---|---|---|
| `tla2tools` (TLC, SANY) | 1.7.4 | SHA-256 measured at admission (the release publishes no digest; it equals NGA's independent pin) |
| `apalache` | 0.62.3 | GitHub's asset digest |
| `jdk` | Temurin 21.0.13.1+2 | Adoptium's published checksums |

The JDK's stated purpose is to run TLC and Apalache, and it runs nothing else.

```starlark
load("@rules_rust//dev_platform:verify.bzl", "dp_apalache_test", "dp_tla_tool", "dp_tlc_test")

dp_tlc_test(
    name = "mutex_tlc_test",
    spec = "MC_Mutex.tla",
    config = "MC_Mutex.cfg",
    deps = ["Mutex.tla"],                 # modules the spec extends or instantiates
    workers = 4,
)

dp_tlc_test(
    name = "broken_mutex_rejected",
    spec = "BrokenMutex.tla",
    config = "BrokenMutex.cfg",
    must_fail = True,                     # a property must be violated
)

dp_apalache_test(
    name = "mutex_apalache_test",
    spec = "ApMutex.tla",
    inv = ["MutualExclusion"],
    length = 6,                           # also init, next, config
)

dp_tla_tool(name = "tlc", tool = "tlc")   # or sany, apalache: for tests that drive a tool themselves
```

**TLC.** A TLC test passes when TLC exits 0 and reports that no error was found. A `must_fail` test passes only on
a property violation, exit 10 to 13 (assumption, deadlock, safety, liveness). Any other failure, such as a parse
or configuration error, fails it.

**Apalache.** An Apalache test passes when the outcome is `NoError`. A `must_fail` test passes only on a
counterexample (exit 12).

**Isolation.** Each test runs in its own scratch directory, and the JVM's temporary directory is inside it.

### Evidence for the first release

- **TLC.** A mutual-exclusion model is checked: 4 distinct states, no error. A broken variant violates
  `MutualExclusion`, exit 12.
- **Apalache.** The same invariant holds up to length 6 (`NoError`). A broken next-state relation yields a
  counterexample, exit 12.
- **No Cargo.** All are verified with no Cargo invocations.

## Lean

| Pin | Version | Pinned by |
|---|---|---|
| `lean` | 4.37.1 | GitHub's asset digest for the official release archive |

Lean runs standalone from the release archive: the `lean` binary, its shared libraries and the compiled core
library (`Init`, `Std`, `Lean`). There is no elan, no Lake and no package fetch, so a proof depends only on what
ships in the archive. The section [What a Lean check can reach](#what-a-lean-check-can-reach) states which
boundaries are enforced, and how.

```starlark
load("@rules_rust//dev_platform:verify.bzl", "dp_golden_test", "dp_lean_library", "dp_lean_report")

dp_lean_library(
    name = "order",
    srcs = ["Order/Basic.lean", "Order/Total.lean"],
    modules = {                           # module -> the modules of this library it imports
        "Order.Basic": [],
        "Order.Total": ["Order.Basic"],
    },
    deps = [],                            # other dp_lean_library targets
)

dp_lean_report(name = "audit", src = "Audit.lean", deps = [":order"])     # e.g. an axiom audit
dp_golden_test(name = "audit_test", report = ":audit", golden = "register.golden")
```

- **One action per module.** Each module is checked by its own action, so a change re-checks only that module
  and what depends on it.
- **Declared imports only.** An action sees only its declared imports' compiled files, so an undeclared import
  fails. The sandbox enforces this: the launcher always runs Lean's actions sandboxed, and refuses a project's
  strategy for them.
- **Warnings are errors.** A `sorry` therefore fails the build. An option that would turn this off, or skip the
  kernel's check (`warningAsError`, `debug.*`), is refused in `options`.
- **The axiom audit is the guarantee.** Source can still change options (`set_option ... in`), so warnings as
  errors is a first line only. What a proof rests on is shown by its axiom audit: a `dp_lean_report` that runs
  `#print axioms`, pinned with `dp_golden_test`. A proof whose audit lists `sorryAx`, or any axiom beyond
  `propext`, `Quot.sound` and `Classical.choice`, is not a proof.
- **Only the release's Lean.** `dp_lean_toolchain` is accepted only in the release's Lean repository. A
  project's own is refused by the authority check and at analysis.
- **Cargo is trapped.** Lean can run processes while it elaborates, so each Lean action puts a recording `cargo`
  and `rustup` first on its `PATH` and fails if either ran.
- **A report's data.** A check program that reads files of the project names them in `data`, and opens them by their path
  from the root of the workspace (`IO.FS.lines "pkg/names.txt"`). A file it does not name is not there.
- **Heavy modules.** `heavy_modules` names the modules whose check takes many gigabytes, such as large kernel
  computations. Bazel reserves 20 GB for each, so on a machine with up to 48 GB no two run side by side.
- **Sealed libraries.** With `sealed = True`, an importer of the library reads each module's exported view only: what it
  states, not its proofs, private declarations or unexposed bodies. See [below](#sealed-libraries).
- **Shared module names.** Lean looks for `A.B` and `A.C` in one directory. Libraries of one Bazel package that share a
  top-level name `A` therefore name the same `out_dir`.
- **Replay.** `dp_lean_replay(name = "replay", library = ":order")` has the kernel check every declaration of a library
  again, private parts and the project's libraries it depends on included. Its report has a line `replayed <module>` for
  each, and a refused module fails the build. The [proof gate](#the-proof-gate) does this for the library it judges;
  this rule is for modules that no gate judges.
- **Golden test.** `dp_golden_test` passes only when the report equals its golden file byte for byte.
- **For a suite, use the [proof gate](#the-proof-gate).** An axiom audit covers the theorems it names, and says nothing
  about whether their premises can hold or whether a definition changed under them.

### Sealed libraries

Lean's module system (a file that starts with `module`) lets a module hide proofs, private declarations and the bodies of
definitions. Any importer can still ask for them with `import all`. A sealed library does not hand them out:

```starlark
dp_lean_library(
    name = "counter",
    srcs = ["Counter.lean"],
    modules = {"Counter": []},
    module_system = ["Counter"],
    sealed = True,
)

dp_lean_library(
    name = "inside",
    srcs = ["Inside.lean"],
    modules = {"Inside": []},
    module_system = ["Inside"],
    import_all = {"Inside": ["Counter"]},    # Inside may `import all Counter`
    deps = [":counter"],
)
```

- **Private access is granted by name.** Without the grant, `import all Counter` fails: the private parts are not among
  the action's files. This holds between the modules of the sealed library too.
- **A change to a proof stays local.** Importers are checked again only when the exported view changes. That view holds
  the statements, the exposed bodies and the axioms each theorem rests on, so another proof of the same statement from
  the same axioms re-checks its own module and no importer.
- **Files outside the module system** get every part of what they import, because Lean always reads all of it. Their
  library says so with `unsealed_deps` in place of `deps`. It then has no module in `module_system`.
- **Checks still see everything.** `dp_lean_report`, `dp_lean_replay` and the proof gate read all parts of a sealed
  library.
- **Not hidden.** Lean generates public eliminators (`casesOn`, `rec`) for every inductive type, so an importer can still
  take a value apart, also when its constructor is private. A consumer check (below) can refuse that.
- **Tactics and macros.** An importer that runs a library's own tactics or macros needs their compiled code, which is not
  in the exported view. Leave such a library unsealed.

**Consumer checks.** A sealed library can carry a check of its own that everything built on it must pass:

```starlark
dp_lean_consumer_check(
    name = "counter_clients",
    module = "CounterClients",              # defines the command
    command = "#check_counter_clients",
    deps = [":counter_clients_lib"],
)

dp_lean_library(
    name = "counter",
    # ...
    sealed = True,
    consumer_checks = [":counter_clients"],
)
```

- **It cannot be left out.** The check runs over the library itself and over every library that depends on it, directly
  or not. They do not name it. Until it has passed, no rule can read their modules.
- **What the command does.** It gets the names of a library's modules and reads them in full, proofs included. It prints
  `consumer: ok`, or fails after a line `consumer: REJECTED <declaration> <why>` for each declaration it refuses and
  `consumer: FAIL <why>` for any other problem.
- **Show that it can fail.** A `testonly` library with `consumer_check_rejects = ["A.b"]` builds only if the check rejects
  exactly those declarations. No library may depend on it, and the proof gate refuses it.
- **Not checked:** a library that reads the sealed one through `unsealed_deps`. That it reads everything is declared in its
  build file, for review.

**Testing an interface.** `dp_lean_test` runs Lean on one file and tests the verdict. The file reads what an importer reads,
so a test can show both what the interface allows and what it refuses:

```starlark
dp_lean_test(
    name = "client_computes_test",
    src = "controls/Compute.lean",
    module = "Controls.Compute",
    module_system = True,
    rejects = "Tactic `decide` failed",    # Lean must refuse the file and print this
    deps = [":counter"],
)
```

- Without `rejects`, Lean must accept the file. `prints` names text it must then print, for example the result of `#eval`.
- `evaluates = True` adds the compiled code of the sealed modules, which `meta import` and `#eval` need. It adds no proof,
  private declaration or unexposed body.
- A file that is refused with another message fails the test, and so does Lean ended by a signal.
- For a program that reads everything, such as an audit, use `dp_lean_report`.

### What a Lean check can reach

These are the boundaries as enforced, each with the fixture case that shows it.

**Imports.** Lean resolves an import in two places only.
- **Its core library, at the real directory of its binary.** Lean finds it from its own executable's resolved
  path, so it reads the core library from the toolchain's repository directly, never through an action's sandbox.
  Declaring fewer files to Bazel therefore cannot narrow it. What narrows it is the repository's content:
  - That directory keeps only `Init`, `Std`, `Lean` and the runtime's shared libraries.
  - The `lake` tool and Lean's other tool libraries (`LeanChecker`, `LeanIR`, `LeanExport`, `Leanc`) are
    deleted when the repository is made.
  - Lake's compiled library is moved out of the directory (see below).
  - An undeclared `import Lake` fails: "unknown module prefix 'Lake'" (`//leanbad:lake`).
- **`LEAN_PATH`.** It holds only the declared dependencies' output roots, as execroot-relative paths. The launcher
  runs Lean's actions in the host's real sandbox, so only declared inputs exist at those paths. An undeclared
  import fails even when its output exists elsewhere in the output base (`//leanbad:undeclared`).

**Lake's library is a declared dependency.**
- Mathlib (`Mathlib.Tactic.Linter.TextBased`) and ImportGraph (`ImportGraphLake.CurrentModule`) import
  modules of Lake's library, such as `Lake.Util.Casing`. Without them, `import Mathlib` and
  `import Mathlib.Tactic` would fail.
- So the Lean repository moves Lake's compiled library to `lake/` and offers it as the target
  `@dp_lean//:Lake`. A module reaches it only by declaring that target, through `LEAN_PATH` and the
  sandbox, like any package.
- Package modules that import Lake get the dependency automatically. A project's module declares it in `deps`
  (`//extract:uses_lake` does both).
- Lake the build tool never runs: its binary is deleted. Only `dp_lean_toolchain` and `dp_lean_lake` in the
  release's Lean repository are accepted; a project's own is refused.

**Network.** Lean runs code while it elaborates (`#eval`, tactics, macros). Its actions carry `block-network`, so
that code has no network (`//leanbad:network`: `curl` fails inside the check).

**The sandbox is the host's real one.** The launcher runs Lean's actions with `darwin-sandbox` on macOS and
`linux-sandbox` on Linux, never with Bazel's generic `sandboxed` strategy. Where the real sandbox is missing,
`sandboxed` falls back to `processwrapper-sandbox`, which lays out only declared inputs but leaves the network
open. The verify-toolchains run on Ubuntu 24.04 showed this: there `//leanbad:network` reached the network.
- **Linux prerequisite.** `linux-sandbox` needs unprivileged user namespaces. Ubuntu 24.04 restricts them with
  AppArmor (`kernel.apparmor_restrict_unprivileged_userns=1`).
- **Without them, Lean checks are refused.** Bazel finds no usable strategy for the action, so the check is never
  run with less isolation.
- **Who enables them.** Enabling them is the machine's provisioning, not something dev-platform does. The CI
  workflow enables them on its ephemeral runner.

**Cargo.** A recording `cargo` and `rustup` come first on the action's `PATH`, as above.

**Not a boundary: reading files by absolute path.** Bazel's sandboxes on macOS and Linux limit what an action
can write and which inputs exist in its execroot. They do not stop elaboration-time code from reading a host file
by absolute path, for example `include_str` of an absolute path or `IO.FS.readFile`. Such a read is outside the
declared inputs, so the check would not be hermetic. Nothing detects it, and the action cache would not notice
the file changing. A project's Lean sources are trusted not to do this; a review of the sources is what finds it.

### Evidence for the first release

- **Positive.** A two-module library checks. Its axiom audit (`Lean.collectAxioms`) equals the golden file.
- **Negatives.**
  - A `sorry` fails with "declaration uses `sorry`".
  - An undeclared import fails, because the module's object file is not visible.
  - A golden file that omitted `Quot.sound` failed the audit test.
- **No Cargo.** All are verified with no Cargo invocations.

### The proof gate

`dp_lean_proof_gate` ([ADR 0033](adr/0033-lean-proof-gate.md)) judges a whole Lean suite: a `dp_lean_library` and every
library of the project it depends on. A build shows that Lean accepted the files. The gate shows what they claim, and
that the claim was not changed or emptied.

```starlark
load("@rules_rust//dev_platform:verify.bzl", "dp_lean_library", "dp_lean_proof_gate")

dp_lean_proof_gate(
    name = "proof_gate",
    library = ":order",
    theorems = ["Order.sorted_unique"],           # the claim, by full name
    relations = {"Order.Next": "determinate"},    # inputs -> outcome -> Prop; or "total", "total_determinate"
    decisions = ["Order.admit"],                  # every outcome must be reached by some input
    statements = "proof_gate.statements",         # recorded, committed and reviewed
    definitions = "proof_gate.definitions",
)
```

Create the two recorded files empty, then `dev-platform bazel run //pkg:proof_gate_record` fills them. It records
nothing while the suite has any other problem.

| The test refuses for | When |
|---|---|
| `facts` | the declarations of a module were not read, or not to the end |
| `replay` | the kernel, asked again, does not accept every declaration of a module; or a module brings a program that acts on Lean or the world (an elaborator, an initializer, `IO`) |
| `declaration` | a declaration anywhere in the suite uses `sorry`, an axiom beyond `propext`, `Classical.choice` and `Quot.sound`, or is opaque, unsafe, partial, `implemented_by` or `extern` |
| `register` | nothing is registered, or a registered name is no theorem of the suite |
| `vacuity` | a registered theorem has a hypothesis, or a variable of a type Lean finds no instance for, and no theorem `<name>.witness` shows that they can hold together |
| `determinacy`, `totality`, `emptiness` | a declared relation lacks the theorem its kind owes: `<name>.determinate`, `<name>.total`, `<name>.related_somewhere` |
| `outcome` | an outcome of a declared decision is not shown to be reached: `<name>.reaches_<constructor>`, or `<name>.holds_somewhere` and `<name>.fails_somewhere` for a predicate |
| `statement` | what a registered theorem states differs from the recorded file |
| `definition` | a definition or inductive type differs from the recorded file, was added or was removed |

- **Programs Lean attaches itself.** For a type `T` with several constructors Lean derives `T.ctorIdx`, the position of a
  value's constructor, and attaches a program that reads the constructor's tag. The gate compares both bodies whole and
  accepts exactly those. Any other `implemented_by` or `unsafe` constant is refused, under that name too.
- **The refusal says what to prove.** For a missing or different theorem it prints the exact statement owed.
- **Cost.** One kernel check per module, each a cached action, so a change repeats it for that module and what depends
  on it. A module takes about as long to check again as its proofs took the kernel the first time.
- **A new Lean version may change the recorded digests** where Lean prints or elaborates something differently. The
  statements stay readable in the recorded file, so the diff shows whether a claim changed.
- **What an accepted suite does not establish** is printed with every pass: first that a statement says what its author
  meant, and that the recorded files are the ratified ones. Whoever may change those files may change the claim, so
  review them as the claim.
- **`rejects`** makes a target a negative control: the suite must be refused for exactly the named categories, each with
  the named text.

The fixtures are `fixtures-real/verify/leangate`: six accepted suites, and 24 with one defect
each that compile and must be refused for the stated reason. A new way to get a false or empty claim past the gate
belongs there first.

### One Lean, and Mathlib

The owner decided on 2026-12-29 that a release has one Lean: the newest stable version that both Mathlib and Aeneas's
library are published for. This replaces the ruling of 2026-12-07, which allowed versions side by side. Mathlib is an
optional, pinned dependency under platform authority, and Lake may not bypass the platform's dependency, hermeticity or
reproducibility requirements.

| Pin | Version | Why |
|---|---|---|
| `leanpkg-mathlib` | v4.37.1 (`58f6e1ab`) | the release for this Lean; required by Aeneas's library (`lake-manifest.json` at its commit) |
| `leanpkg-batteries`, `-qq`, `-aesop`, `-plausible`, `-proofwidgets`, `-leansearchclient`, `-importgraph` | the commits in that manifest | what Mathlib imports |
| `leanpkg-aeneas` | `5a1b6eb7` | the library Aeneas's models import, at the commit for this Lean |

**Moving to another Lean** moves Lean, Mathlib with its packages, Aeneas with its library, and Charon together. Aeneas
publishes a build a day, so the library for a new Lean may be of a commit that has no build. The manifest then pins the
build of the nearest commit and states in `aeneas_difference` what the two commits differ in outside the Lean files.

**Admission.** GitHub publishes no digest for a commit archive, so admission measures each package's source
archive at its pinned commit. Two independent downloads gave the same digests.

**Packages without Lake.** Lake never runs.
- **One target per module.** Each package is a repository with one target per module (`dp_lean_module`). Its
  imports are read from the module's header, including the `module`, `public`, `meta` and `import all` forms.
- **Bazel's cache is the cache.** Each module is compiled by its own action, so the
  "Mathlib cache" is Bazel's action cache, filled from pinned sources.
- **Module system.** A module that uses it writes five files (`.olean`, `.olean.server`, `.olean.private`, `.ir` and
  `.ir.sig`). All five are declared, because an importer reads them.
- **Options.** The Lean options a package's lakefile sets for compilation are pinned with it. For Mathlib these
  are `autoImplicit=false`, `maxSynthPendingDepth=3` and `pp.unicode.fun=true`. Its `weak.` linters report but
  change nothing, so they are not run.
- **Package data.** A module that reads package files at elaboration (`include_str`, as ProofWidgets reads its
  committed JavaScript) gets the package's non-Lean files staged at their package paths. npm is never run.
- **Validation.** It refuses:
  - a second Lean;
  - a package for another Lean than the pinned one;
  - a library in two packages;
  - a package with different sources per host;
  - an Aeneas library that was not admitted with the pinned Aeneas, or that is of another commit and does not say how the
    two differ.

A project imports what it uses from the release's extension. It may not declare one:

```starlark
# MODULE.bazel
verify = use_extension("@rules_rust//dev_platform:verify.bzl", "verify")
use_repo(verify, "dp_leanpkg_aeneas")    # or dp_leanpkg_mathlib, ...

# BUILD.bazel: an Aeneas model checked by Lean, and a proof over it
dp_lean_library(name = "arith_check", srcs = [":arith_model"], src_root = "arith_model",
                module_system = ["Arith"], modules = {"Arith": []}, deps = ["@dp_leanpkg_aeneas//:Aeneas"])
dp_lean_library(name = "arith_proofs", srcs = ["ArithProofs.lean"], modules = {"ArithProofs": []},
                deps = [":arith_check"])
```

A module that has a `module` header, as every model Aeneas writes, is listed in `module_system`. A module in the module system that
is not listed fails with a message saying so.

### Evidence for Lean packages

These ran on macOS arm64, with real Bazel through the launcher.

- **Repository generation.** Mathlib's repository has 8,170 module targets. Aeneas's import closure is 1,649
  modules, of which 1,146 are Mathlib's. That equals an independent count over the same sources.
- **Models type-check.** `Money.lean` (serde dependency) and `User.lean` (local dependency) type-check against
  Aeneas's library. That build compiled the whole closure in 1,651 actions, about 7 minutes on 14 cores. The run
  was verified with no Cargo invocations.
- **A proof over a model.** `arith::max` returns a value at least as large as both arguments
  (`ArithProofs.lean`, proved with Aeneas's `scalar_tac`). Its axiom audit is `[propext, Quot.sound]`, so it has
  no `sorryAx`.
- **Negative.** A false theorem (`max a b = ok a`) fails with "unsolved goals".
- **Linux.** `.github/workflows/verify-toolchains.yml` runs all of this through `tools/verify_fixture.py` on
  ubuntu-24.04 (x86_64) and macos-15 (arm64), on GitHub's runners with empty caches. Run 47829906843 at 3d66624
  passed on both:
  - 13 tests;
  - the models checked, with the proof and its audit;
  - every negative failing for its stated reason;
  - Cargo on Charon's nightly not verified, with 2 attempts recorded.

  This is implementation evidence, not qualification.

## Verus

| Pin | Version | Pinned by |
|---|---|---|
| `verus` | 0.2026.10.18.7d82994 | GitHub's asset digest for the release archive (equal to MCP-RE's pin) |

`rust_verify` links the `librustc_driver` of the Rust it was built with. Verus therefore runs on the release's
own Rust toolchain, the one registered with rules_rust, and validation refuses a Verus pin built for another Rust
version. This release was built for 1.99.1, the profile's stable pin. It runs with no rustup
(`VERUS_USE_RUSTUP=0`), on the release's Z3, and with Cargo and rustup variables removed.

```starlark
load("@rules_rust//dev_platform:verify.bzl", "dp_verus_test", "dp_verus_verify")

dp_verus_verify(name = "arith_verus", crate = ":arith")                 # the ordinary rust_library
dp_verus_verify(name = "user_verus", crate = ":user", verus_deps = [":arith_verus"])

dp_verus_test(name = "arith_test", verification = ":arith_verus", min_verified = 2)
dp_verus_test(name = "broken_rejected", verification = ":broken_verus", must_fail = True)
```

- **`dp_verus_verify`.** It reads the crate's sources, root, edition, dependencies (with their aliases) and cfg
  flags (`crate_features`, `--cfg` in `rustc_flags`) from the Bazel target, so Verus checks the crate Bazel builds.
  `spec_features` turns on specification features for this run only.
  - **Environment:** the crate's `rustc_env` (rules_rust's `CARGO_PKG_*` and `CARGO_CFG_*` values among it) is
    Verus's environment, under the same refusals as Charon's.
  - **Refused:** `rustc_env_files`, and a crate built for a target other than the host.
- **Recorded results.** The prover's report, log and exit status are recorded, so a failed proof is a result
  rather than a build error.
- **Verified dependencies.** A dependency named in `verus_deps` is replaced by its Verus build and exported
  specifications. rustc's build of that dependency is never used.
- **`dp_verus_test`.** It passes on exit 0 with no errors and at least `min_verified` verified functions. With
  `must_fail`, it passes only when Verus reports an error.

### Evidence for the first release

- **Positive.** A library verifies with 2 functions. A dependent crate verifies against the library's exported
  specification.
- **Negative control.** A false postcondition is rejected with "postcondition not satisfied".
- **No Cargo.** All are verified with no Cargo invocations.

## Charon and Aeneas

| Pin | Version | Pinned by |
|---|---|---|
| `charon` | nightly-2026.12.16 | GitHub's asset digest |
| `rust-nightly-charon` | nightly-2026-11-25 (`rustc`, `rust-std`) | the Rust channel manifest of that date |
| `aeneas` | nightly-2026.12.25-e70d34e | GitHub's asset digest |

Charon and Aeneas are pinned as a pair: Aeneas reads the LLBC of its own Charon. `rust-nightly-charon` has one
purpose, stated in the manifest: Charon's driver links its `rustc_driver`, and Charon is the only thing that uses
it.

```starlark
load("@rules_rust//dev_platform:verify.bzl", "dp_aeneas_lean", "dp_charon_llbc", "dp_golden_test")

dp_charon_llbc(name = "arith_llbc", crate = ":arith", start_from = [])   # the ordinary rust_library
dp_aeneas_lean(name = "arith_model", llbc = ":arith_llbc", outs = ["Arith.lean"])
dp_golden_test(name = "arith_model_test", report = ":arith_model", golden = "Arith.lean.golden")
```

### How Cargo is kept out

- **No rustup.** Charon runs from its pinned nightly on `PATH` (`CHARON_TOOLCHAIN_IS_IN_PATH`).
- **No sysroot build.** The sysroot is always rustc's distributed one (`--sysroot=default`), and a `--sysroot`
  flag is refused. Without it, Charon runs `cargo miri setup` to build a sysroot.
- **A trap.** A `cargo` that records the attempt and fails is first on the action's `PATH`. If anything tries to
  run Cargo, the action fails and names the attempt. Aeneas's action has the same trap.
- **A crate's `rustc_env` cannot replace the trap.** Keys that would (`PATH`, `HOME`, `DYLD_*`, `LD_*`, `CARGO*`,
  `RUSTUP*`, `RUSTC*`, `CHARON_*`, `VERUS_*`) are refused. The build values rules_rust sets for every crate
  (`CARGO_PKG_*`, `CARGO_CFG_*`, `CARGO_MANIFEST_*`, `CARGO_CRATE_NAME`) are data and pass.
- **`outs` is required to check a model.** Without `outs`, the model is a directory, which `dp_lean_library` does
  not accept.

### Dependencies

Charon's driver can load only crates built by its own nightly. The release registers that nightly as a rules_rust
toolchain on the `nightly` channel (`@rules_rust//rust/toolchain/channel`). It is the only toolchain there, and
it is built from the same pinned `rustc` and `rust-std`. `dp_charon_llbc` builds its crate's dependencies through
a transition to that channel. The dependencies can be other targets, crates from `dependencies.lock`, proc macros,
or crates with build scripts. Charon is then given each direct dependency (`--extern`) and the search path of the
rest.

- **Lazy toolchain.** Only the toolchain declarations are read when the stable channel builds. Charon and its
  nightly are fetched only when an LLBC is built.
- **Cargo stub.** The toolchain's `cargo` is the release's stub, and the launcher's `cargo` stub stays first on
  `PATH`. A build script on the nightly that runs `$CARGO` or `cargo` is recorded, and the run is not verified.
- **Build script on the extracted crate.** Only the crate being extracted may not have one: its outputs are not
  passed to Charon, so such a crate is refused. A dependency's build script is fine.
- **Opaque dependencies.** Charon translates the extracted crate. A dependency's functions appear in the model as
  opaque declarations (`axiom dep.one : Result Std.U32`).

### Evidence for the first release

- **Positive.** A crate is extracted and translated, and `Arith.lean` equals its golden file.
- **Changed code.** A changed function (`* 2` to `* 3`) fails the golden test.
- **Refusals at analysis.** A user `--sysroot` is refused.
- **Trap.** With the forced sysroot removed as an experiment, Charon's
  `cargo miri setup --target=aarch64-apple-darwin --print-sysroot` hit the trap, and the build failed.
- **No Cargo.** All are verified with no Cargo invocations.

### Evidence for dependencies

- **Local dependency.** `user` calls `dep::one`. Its model defines `two` over the opaque `dep.one`.
- **crates.io dependency.** `money` derives `serde::Serialize` and depends on serde 1.0.229 from
  `dependencies.lock`. That pulls in build scripts (serde, serde_core, proc-macro2) and a proc macro
  (serde_derive), all built on the nightly. `money::add` is extracted and translated.
- **Cargo on the nightly.** A dependency's build script that runs `$CARGO metadata` and `cargo --version` is
  recorded twice: once by the toolchain's stub and once by the stub on `PATH`. The run is not verified.
- **Stable builds.** A stable build from a fresh output root fetched `dp_charon_toolchains`, but not
  `dp_charon`.
