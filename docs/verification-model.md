# Verification model

## Vocabulary

- **Check**: one authoritative definition (`[[check]]`, unique id) with an adapter, the stages it is
  executed at, an obligation, a cost, and impact inputs.
  For a profile the launcher delivers, a `bazel` check is a run of `dev-platform bazel test` and passes only when that
  run is verified ([ADR 0028](adr/0028-external-bazel-toolchain-delivery.md)).
- **Stage**: `edit` -> `pre-commit` -> `pre-merge` -> `full`. Stages say *where* a check may run.
  `pre-merge` and `full` are admission stages.
- **Obligation**: `always` (owed at every admission), `change` (owed when the change can reach the
  check's inputs), `periodic` (owed on a schedule, uncoupled to inputs).
- **Cost**: `fast | slow`. Informational. **Selection never reads it.**
- **Outcome** of an attempt: `passed | failed | unavailable | not_run`.
- **Evidence state**: `pending | verified | failed | invalidated`.

## Selection (fail closed)

For stage `S`, candidates are checks whose `stages` include `S`. At `full`, all are selected. Else:

| Situation | Effect |
|---|---|
| `always` obligation | selected |
| project's root `dev-platform.toml` changed (also as `./dev-platform.toml`) | every owed (non-periodic) check selected, ahead of `impact.global`, `impact.ignore` and check `inputs`; reason names the file |
| changed path matches a check's `inputs` | that check selected, reason names path and pattern |
| path matches `impact.global` | every owed (non-periodic) check selected |
| path matches `impact.ignore` | nothing selected for it |
| path matches no input, no ignore, no global (unmapped) | every owed check selected |
| change set unknown (no git, bad ref, nothing supplied, project not at its git worktree root, or an explicit path that is absolute or outside the project) | every owed check selected |

A check that is not selected says why: "no changed input reaches this check".

The changed configuration declares the very rules that would select its checks, so a change to it is unknown
impact (ADR 0006 §3 clarification): it cannot narrow its own selection through `impact.ignore`, `impact.global` or
check `inputs`. Only the project's root file counts; a `dev-platform.toml` elsewhere in the tree is an ordinary
path. The selection is of the checks the changed, validated configuration defines: a change that deletes a check or
weakens an obligation in that file is not detected here; that is configuration governance (for example code owners
on the file), not selection.

**Declared inputs bound selection.** Change-based selection is fail-closed for unknown and unmapped paths, but its
completeness is conditional on declared check inputs covering the check's actual dependencies. An incorrectly
mapped path can allow an affected check to remain unselected, even without evidence carry: a path the check reads
but does not declare, matched by another check's `inputs` or by `impact.ignore`, does not select it.
Nothing measures the read set; `full` runs every check regardless.

**The build graph instead of globs.** A change-triggered `bazel` check may set `impact = "bazel"`
([ADR 0032](adr/0032-bazel-graph-impact.md)). When `check` runs it for a launcher-delivered profile, each changed path is
looked up in what the check's targets depend on:

| The graph says | Effect |
|---|---|
| reached: a file the targets depend on, a file read outside the graph, a removed file or a changed BUILD file of a package they use | selected, whatever `inputs` and `impact.ignore` say |
| not reached | not selected for that path, even if `inputs` matches |
| no target declares it, in a package the targets use, or no package owns it | selected, unless `impact.ignore` matches |
| no answer (failed or slow query, a project module extension) | the check's `inputs` decide, as without `impact` |

`inputs = ["**"]` is the usual companion. It also bounds evidence reuse, which the graph does not change: any change makes
an earlier result stale. `explain` runs no Bazel, so it selects by `inputs` and may list more than `check` runs.

**Path coordinates.** Configuration patterns (`impact.global`, `impact.ignore`, check `inputs`) and explicit
`--changed` paths are relative to the project (the directory holding `dev-platform.toml`); `./` segments are
normalized, and an absolute path or one that leaves the project makes the whole change set unknown, never dropped.
Git-derived change sets (`--base`, `--staged`) are used only when the project is at its git worktree root. For a
project below the root, git reports tracked paths relative to the worktree and untracked ones relative to (and only
below) the project, so the set cannot be read in project coordinates: it is unknown impact and every owed check is
selected, even when the diff is empty. Precise incremental selection for nested projects is unsupported, not
approximated; this does not track dependencies outside the project or validate shared read sets.

## Evidence transitions

`advance(prev, impacted, outcome)` ([model.py](../src/dev_platform/model.py)):

| outcome | impacted | prev | next |
|---|---|---|---|
| passed | any | any | verified |
| failed | any | any | failed |
| unavailable / not_run | any | none | pending |
| unavailable / not_run | any | failed | failed |
| unavailable / not_run | yes | verified / invalidated | invalidated |
| unavailable / not_run | no | verified / invalidated / pending | unchanged (carry) |

Tested invariants: `verified` requires a pass or an un-impacted carry; an impacted check that did
not pass is never `verified`; `failed` persists until a pass; a never-run slow check is `pending`,
never realized. A `verified -> failed` transition is reported as a **regression**.

## Evidence identity and reuse (`--previous`)

`prev` above comes from a caller-supplied previous result only through its evidence identity
([identity.py](../src/dev_platform/identity.py); R-5(i), draft ADR B). Every check entry records
`identity`: digests of `definition` (the check entry and its runner spec), `platform` (running and pinned
release), `environment` (toolchain identity, execution mode, runtime env, runner route, infra pin),
`global` (files matching `impact.global`) and `inputs` (files matching the check's `inputs`, tracked or
untracked-not-ignored, by content), under encoding `dev-platform.evidence-identity/1`. The revision is
not a component: a commit that does not touch a check's inputs leaves its evidence applicable.
The `global`/`inputs` digests are read once before any check runs and again after the run; a
component whose content differs is withdrawn (`null`, listed in `identity.unstable`), so a check that
ran while its inputs were being edited establishes no reusable evidence; a carry whose inputs changed during the run
(for example, rewritten by another check) is withdrawn and reported `stale`. An edit undone within the
run is not detected (only the two snapshots are compared).

Each entry also records a **boundary class**: `declared` for a `change` check (its globs are a
declaration; nothing verifies they cover what the check reads), `unknown` for `always`/`periodic`
checks (their outcome is not bounded by inputs). `complete` is reserved for a measuring or
conservative mechanism; nothing produces it today. Against the previous record's entry, `reuse` says:

- `current`: every component equal, the stored `digest` consistent with the stored components, and
  neither the previous nor the current boundary `unknown`. Carried (`carried: true`), at
  development and `pre-merge` only, labelled with its boundary. A change outside a `declared` boundary
  is not detected; that is the boundary's limitation, already shared by impact selection.
- `stale` (`cause` = first differing component): history only; a `verified` previous state becomes
  `invalidated`, a `failed` one stays `failed`.
- `unknown`: invalid record (schema, project, malformed entries), no entry, no identity, other encoding,
  a component that cannot be computed now, a stored `digest` missing or inconsistent with its
  components, an `unknown` boundary (previous or current), or a `verified` entry the record
  itself does not explain (no pass, no current carry). Nothing is carried.

At `full` nothing carries. Reuse changes only the reported `state` and `regressions` (against any
valid entry's previous state): admission is decided from the checks selected and run, exactly as
without `--previous`, and certification from in-run outcomes. The record's origin is not
authenticated (`origin: unauthenticated`): matching digests show the included inputs match, not
that the record is genuine.

## Admission, certification, release

- **Admitted** (`pre-merge`/`full`): the run executed and every selected check passed. A dry run is
  never admitted. A selected check that is `unavailable`, unroutable or failed blocks.
- **Certified**: stage `full`, executed, every configured check **passed in this run** (a carried
  `verified` never substitutes; a check not defined for `full` blocks, and `doctor` warns about it),
  revision known, platform mode `pinned` (`self` and overrides never certify). **Release eligible** currently equals certified; release-specific obligations
  (provenance, signing) will extend it.

## Configuration invariants (rejected at load)

1. `always`/`change` checks must include `pre-merge`: slow-but-mandatory cannot hide in `full`.
2. `periodic` checks must include `full`. 3. `change` checks must declare `inputs`.
4. Unique ids. 5. `bazel_only` forbids direct cargo (there is no cargo adapter). 6. Unknown keys fail.

## Exit codes

`0` ok; `1` check failed or obligation unsatisfied; `2` usage/config error; `3` platform
resolution/integrity error; `5` unknown (`infra enforcement`: something could not be read or observed). Explaining (`explain`, `check --dry-run`) exits 0 if it could plan.
