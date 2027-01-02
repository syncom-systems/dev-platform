# Environments: which release a repository is built with

[ADR 0036](adr/0036-environments-outside-the-repository.md). A repository's **environment** is the exact
platform release it is built with and its toolchain profile. It comes from one of two places:

| Source | Where | Commands |
|---|---|---|
| `repository` | `[platform]` of `dev-platform.toml` holds the release identity ([ADR 0027](adr/0027-repository-isolation.md)) | `install`, `update` |
| `assigned` | `<data root>/environments/<repository>/history.jsonl`, outside the repository | `env sync`, `env use`, `env adopt`, `env rollback` |

If both exist and name different releases, every command refuses. A repository with neither is built with the
release that was started.

```
dev-platform env show                      # the environment, its identity, where it comes from
dev-platform env sync                      # assign what the platform publishes for this repository
dev-platform env use --version 0.26.0      # or assign a release yourself (exact; there is no "latest")
dev-platform setup                         # install and verify what is assigned
dev-platform env history                   # every assignment of this repository
dev-platform env rollback [--to N]         # assign an earlier environment again
```

`env use` reads the release's published identity (`releases/<version>/identity.json`, which must name the commit
its tag names). Nothing is trusted by that: `setup` verifies the archive against these pins and the release's
attestations, and every run checks the installed tree against the assigned digest.

## The published assignment

A new clone needs two commands and no account on any private system: `dev-platform env sync` and
`dev-platform setup`. `sync` reads the assignment that the newest platform release published
(`dev-platform-<V>.environments.json`): the entry of the repository if it is listed, else the public default. The
default names a release and no profile; the project chooses it in `dev-platform.toml`, or `--profile P` does, once.

- **It is authenticated before it is read**, with a policy that is part of the installed CLI: the release workflow of
  `syncom-systems/dev-platform`, at the tag of the release that publishes it, in the statement that also names that
  release's archive. Any other attestation is refused. There is no option for another policy; a policy change arrives
  with another release of the CLI.
- **It never changes a build by itself.** A repository that is assigned keeps its environment; `sync` then prints what
  is published and exits 1. `sync --update` replaces it.
- **An older one is not used silently**: older than the CLI, or than the one last used for the repository, needs
  `--from V`. `env sync --from V` also reproduces what release V published.

The entries are `environments/assignments.json` in the platform repository: exact versions, changed by pull request
and published with the next release. Only public repositories are listed.

## Moving a pin out of the repository

```
dev-platform env adopt            # shows the change to dev-platform.toml; writes nothing
dev-platform env adopt --write    # records the pinned release as the assignment, then removes the pin
```

`[platform]` keeps `profile`; `version`, `sha256`, `source_revision`, `archive_sha256` and
`[platform.verifier_pins]` go; every other line stays. Scripts of the repository that parse the release out of the
file are named, because they find none there afterwards. The pinned release must be 0.26.0 or later: an older
release reads its pin from the file only. To go back, write the identity keys
that `env show --json` prints into `[platform]` again: a pin and an assignment of the same release agree.

## Platform versions in Bazel files

```
dev-platform env strip            # shows the change; writes nothing
dev-platform env strip --write
```

takes out what the launcher decides: `version` in the `bazel_dep` of `rules_rust`, `rules_python`, `aspect_rules_js`,
`rules_nodejs`, `rules_oci` and `hermetic_cc_toolchain`, and the file `.bazelversion`. Every other line stays, and
`MODULE.bazel.lock` does not change by it. Afterwards the repository is built with `dev-platform bazel`; Bazel started
by itself has no version for these modules. The command refuses a repository without an environment. Profiles
`rust-bazel` and `rust-bazel-9` read the project's `.bazelversion`, so it stays there.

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

The action installs and verifies the release the repository pins, else the published assignment (`env sync`), or the
one given as `version`, under `$RUNNER_TEMP`, and puts `dev-platform` on `PATH`. The
commit after `@` is only the launcher and selects nothing: the release that runs is verified against its own
pins and attestations. A repository needs no wrapper script and no action of its own. Inputs: `token`
(required; reads public attestations in that step only), `project` (default `.`), `version`, `profile`,
`python` (default `python3`, 3.11 or later).

## What a repository still holds

`dev-platform env content` lists, without changing or judging anything, what a repository holds that the
platform owns or selects: the release pin and the infrastructure pin in `dev-platform.toml`, `.bazelversion`,
versions of modules the launcher replaces in `MODULE.bazel`, scripts and local actions that start the platform
themselves, load its environment into a shell or parse its release, `rustfmt.toml`, `clippy.toml` and `ruff.toml`
that only repeat the platform's settings, and workflows that name its release. It looks at the root files and under `tools/`, `scripts/`,
`ci/` and `.github/`. It is the measure of a migration: the list of a migrated repository is empty, apart from
the infrastructure pin, which stays for now (ADR 0036, O-5).

## What is recorded

`env show --json` and each result (`platform.environment`, `platform.environment_source`) give the identity:
`sha256:` of the release identity and the profile. Two repositories on the same release and profile show the same
value. The history file is append-only and chained: a changed, removed or foreign line is refused, and nothing is
appended to a broken history.

## Limits

- An assignment is per machine and per data root. A CI job has a job-local data root, so it takes the published
  assignment of that moment: when the platform changes the entry, the next run changes. A repository that must not
  move with it pins its release, or names `version` in its workflow.
- `MODULE.bazel.lock` records a digest of the platform's module extensions, so a release that changes one needs
  `dev-platform bazel lock` in the repository. Until then a build is refused, not run with other content. A
  repository that follows the published assignment in CI sees that refusal when its entry moves.
- The public default is for every repository that is not listed: changing it is a change for all that rely on it.
- A repository needs no `dev-platform.toml`. With an assignment that names the profile
  (`env use --version V --profile P`) it is a project without checks of its own, named after its repository:
  `setup`, `doctor`, `check`, `bazel` and `deps` run in the assigned release, and the output-path guard protects
  its tree as it protects a project with the file. A project that declares checks keeps them in its file.
- The repository does not say which environment an old commit was built in; the result of that build does.
