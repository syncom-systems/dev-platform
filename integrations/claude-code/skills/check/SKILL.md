---
name: check
description: Run the dev-platform checks a change owes and report the result. Use in a project with a dev-platform.toml when asked to run the checks, verify a change, or find out whether it can be merged.
argument-hint: "[stage] [base ref]"
---

Run from the project root (the directory with `dev-platform.toml`):

```sh
dev-platform check --json --stage <stage> --base <ref>
```

- Stage: `pre-merge` unless the user names another (`edit`, `pre-commit`, `pre-merge`, `full`).
- Base: the ref the change is compared with, normally `origin/main`. Use `--staged` for the staged change only.
- Checks can take minutes. The result is JSON on standard output; the checks' own output is on standard error.

Report from the JSON and the exit status, never from the checks' output alone:

- `admission`: `admitted` or `blocked`; `unsatisfied_obligations` says by what. `environment` there means the tools do not
  match the pinned profile (see `environment.tools`), not that the code is wrong.
- `checks[]`: `outcome` for each selected check. `not_run` and `unavailable` are not passes. For a failure, quote the
  relevant lines of its output.
- `certification.certified` is expected to be `false` outside a full run; mention it only if asked.

Never make a check pass by editing `dev-platform.toml`, a pin, a lock or the check itself unless the user asks for that
change. A green result here is not the project's gate: the required CI checks are.
