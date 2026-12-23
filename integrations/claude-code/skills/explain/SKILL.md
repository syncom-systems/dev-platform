---
name: explain
description: Show which dev-platform checks a change owes and why, without running any. Use in a project with a dev-platform.toml when asked what will be checked, why a check is selected or skipped, or what blocks admission.
argument-hint: "[stage] [base ref]"
---

Run from the project root (the directory with `dev-platform.toml`):

```sh
dev-platform explain --json --stage <stage> --base <ref>
```

- Stage: `pre-merge` unless the user names another (`edit`, `pre-commit`, `pre-merge`, `full`).
- Base: the ref the change is compared with, normally `origin/main`. Use `--staged` for the staged change only. Without
  either, the change is unknown and every check is owed.

Report from the JSON, not from your own reading of `dev-platform.toml`:

- `checks[]`: `id`, `selected` and `reasons`. Summarize long reason lists; quote the reason for a check the user asks about.
- `unsatisfied_obligations` is what still has to pass. This is a dry run, so `admission` is always `blocked` and no
  `outcome` is a result.
- A check with `impact = "bazel"` may be listed here and still not run in `check`, which asks the build graph.

If the command fails, show its error. Do not install, change or bypass anything to get past it.
