# 0032 Bazel graph impact

Status: Proposed. Extends [ADR 0006](0006-verification-semantics.md) decision 3; builds on
[ADR 0028](0028-external-bazel-toolchain-delivery.md) (issue #16).

## Context
Change selection reads globs that a person maintains. Globs are either broad, so every change runs everything, or
precise, and then they drift from the real dependencies. Bazel knows those dependencies. Two things made the obvious
query, `rdeps(//..., file)`, unsuitable:
- Cost: it loads the whole repository. In one consumer it measured more than 30 minutes
  ([investigation](../investigation.md)).
- Soundness: it does not see toolchains, platforms and flags that only `MODULE.bazel` or `.bazelrc` name, or files that
  Bazel and module extensions read themselves. It answers "nothing depends on this" for them.

## Decision
1. **Opt-in per check.** `impact = "bazel"` is valid for a change-triggered check of the `bazel` adapter. `inputs` stays
   required: it decides wherever the graph does not, and it bounds evidence reuse as before.
2. **Ask forwards.** The query is what the check's own targets depend on: sources, BUILD files and loaded `.bzl` files.
   The cost follows the check, and `//...` is loaded only by a check whose targets are `//...`. One query per check,
   plus one per package that owns an otherwise unexplained file.
3. **What the graph cannot see counts for every check.** Bazel's own files (`MODULE.bazel`, its lock and includes, rc
   files, `.bazelversion`, `.bazelignore`, `tools/bazel`), the platform's `dependencies.toml` and `dependencies.lock`,
   and every project file or directory those files name are global inputs. Targets they name (registered toolchains with
   their implementation, platforms, flags) are added to every check's query.
4. **No answer is never "not reached".** A failed or slow query (300 seconds), a file that is not understood, and a
   project-defined module extension or repository rule leave the decision to `inputs`. A removed file or a changed BUILD
   file reaches every check that uses the package, or the package around it. A file no target declares reaches the
   checks that use its package; `impact.ignore` may excuse such a file, never one in the graph.
5. **The launcher runs the query.** It is a verified `dev-platform bazel query`, only in an executing `check`, and only for
   launcher-delivered profiles. `explain` runs nothing and reports the selection by `inputs`, which can be larger.
6. **Full validation is unchanged.** At `full` every check runs, and certification never rests on selection.

## Limitations
- A file that an external module's extension finds by itself, without `MODULE.bazel` naming it, is not seen. List it in
  `impact.global`.
- A test that reads undeclared files (for example one tagged to run outside the sandbox) is not seen, as in Bazel itself.
- The graph follows every `select()` branch, so it can select more than one platform needs.
