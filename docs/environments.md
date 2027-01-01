# Environments: which release a repository is built with

[ADR 0036](adr/0036-environments-outside-the-repository.md) (proposed). A repository's **environment** is the exact
platform release it is built with and its toolchain profile. It comes from one of two places:

| Source | Where | Commands |
|---|---|---|
| `repository` | `[platform]` of `dev-platform.toml` holds the release identity ([ADR 0027](adr/0027-repository-isolation.md)) | `install`, `update` |
| `assigned` | `<data root>/environments/<repository>/history.jsonl`, outside the repository | `env use`, `env adopt`, `env rollback` |

If both exist and name different releases, every command refuses. A repository with neither is built with the
release that was started.

```
dev-platform env show                      # the environment, its identity, where it comes from
dev-platform env use --version 0.26.0      # assign a release (exact; there is no "latest")
dev-platform setup                         # install and verify what is assigned
dev-platform env history                   # every assignment of this repository
dev-platform env rollback [--to N]         # assign an earlier environment again
```

`env use` reads the release's published identity (`releases/<version>/identity.json`, which must name the commit
its tag names). Nothing is trusted by that: `setup` verifies the archive against these pins and the release's
attestations, and every run checks the installed tree against the assigned digest.

## Moving a pin out of the repository

```
dev-platform env adopt            # shows the change to dev-platform.toml; writes nothing
dev-platform env adopt --write    # records the pinned release as the assignment, then removes the pin
```

`[platform]` keeps `profile`; `version`, `sha256`, `source_revision`, `archive_sha256` and
`[platform.verifier_pins]` go; every other line stays. The pinned release must be 0.26.0 or later: an older
release reads its pin from the file only. To go back, write the identity keys
that `env show --json` prints into `[platform]` again: a pin and an assignment of the same release agree.

## In a GitHub Actions job

```yaml
steps:
  - uses: actions/checkout@<sha>
    with: {persist-credentials: false}
  - uses: syncom-systems/dev-platform/.github/actions/setup@<full commit sha>
    with: {token: "${{ github.token }}"}
  - run: dev-platform bazel test //...
  - uses: syncom-systems/dev-platform/.github/actions/cleanup@<same sha>   # self-hosted runners
    if: always()
```

The action installs and verifies the release the repository pins, or the one given as `version` (with
`profile` when the repository's file chooses none), under `$RUNNER_TEMP`, and puts `dev-platform` on `PATH`. The
commit after `@` is only the launcher and selects nothing: the release that runs is verified against its own
pins and attestations. A repository needs no wrapper script and no action of its own. Inputs: `token`
(required; reads public attestations in that step only), `project` (default `.`), `version`, `profile`,
`python` (default `python3`, 3.11 or later).

## What a repository still holds

`dev-platform env content` lists, without changing or judging anything, what a repository holds that the
platform owns or selects: the release pin and the infrastructure pin in `dev-platform.toml`, `.bazelversion`,
versions of modules the launcher replaces in `MODULE.bazel`, scripts and local actions that start the platform
themselves, and workflows that name its release. It looks at the root files and under `tools/`, `scripts/`,
`ci/` and `.github/`. It is the measure of a migration: the list of a migrated repository is empty, apart from
what an open decision of ADR 0036 still leaves there.

## What is recorded

`env show --json` and each result (`platform.environment`, `platform.environment_source`) give the identity:
`sha256:` of the release identity and the profile. Two repositories on the same release and profile show the same
value. The history file is append-only and chained: a changed, removed or foreign line is refused, and nothing is
appended to a broken history.

## Limits

- An assignment is per machine and per data root. A CI job has a job-local data root: it assigns in a step of its
  own (`dev-platform env use --version V`) until the platform publishes assignments (ADR 0036, decision 10).
- A repository needs no `dev-platform.toml`. With an assignment that names the profile
  (`env use --version V --profile P`) it is a project without checks of its own, named after its repository:
  `setup`, `doctor`, `check`, `bazel` and `deps` run in the assigned release, and the output-path guard protects
  its tree as it protects a project with the file. A project that declares checks keeps them in its file.
- The repository does not say which environment an old commit was built in; the result of that build does.
