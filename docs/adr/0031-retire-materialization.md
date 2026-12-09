# 0031 Retire materialization

Status: Ratified (owner authorization, 2026-12-09: the audit findings are "completion and cleanup obligations under our
existing architecture"). Supersedes [ADR 0025](0025-platform-owned-bazel-configuration.md). Completes
[ADR 0028](0028-external-bazel-toolchain-delivery.md) (Design C) and [ADR 0029](0029-sole-development-environment-authority.md).

## Context
ADR 0025 had the platform render its Bazel configuration (`MODULE.bazel` fragments, `.bazelrc`, lint and test rules,
tool policy files) into a project's `dev-platform/` directory and hook it into the project's `MODULE.bazel` and
`.bazelrc`. ADR 0027 forbade that write; ADR 0028 replaced it with the launcher, which derives verified overlays of
`rules_rust` and `rules_python` and passes them to Bazel from outside the repository. Materialization stayed in the code
as a superseded path: `toolchain materialize`, `--bazel-delivery`, the `bazel-config` conformance item and its
findings, the templates, `bound_to` / `declared_in` declarations in the manifest, and the conformance fixtures, which
still exercised it.

## Decision
1. **Materialization is removed.** The command `toolchain materialize`, the `--bazel-delivery` option, the
   `bazel-config` environment item and the generated-file conformance (`missing`, `stale`, `foreign`, `unexpected`,
   `hook`, the independent-declaration findings) no longer exist. A profile with a `bazel` section is delivered by the
   launcher; that is decided by the profile, not by an option.
2. **No project-file declarations.** In such a profile no tool has `declared_in` or `bound_to`, and manifest validation
   refuses them. Profiles without a `bazel` section keep the project-declared reconciliation they always had.
3. **Templates are deleted.** Only the sources the launcher derives from (overlay fragments, the Python tool lock) stay
   under `src/dev_platform/bazel/`.
4. **Conformance fixtures are launcher-driven.** `tools/qualify.py` runs a baseline profile through
   `dev-platform bazel` only: lock, test and lint are verified runs with no Cargo, pip or uv invocation and nothing
   written into the project; host-independence runs with decoy tools on `PATH`; cross-compilation is checked on the
   produced objects; each must-be-rejected change must end in a run that is not verified. The fixtures declare
   `bazel_dep` on the platform's rules modules and load the rules from them; they contain no generated files.
5. **Historical evidence is untouched.** Published releases, their records and ADR 0025 itself are immutable; releases up
   to 0.19.0 keep the behavior they shipped.

6. **The platform's own Python tools use the dependency lifecycle.** pytest, pytest-cov, coverage and ty are declared in
   `src/dev_platform/bazel/pytools/dependencies.toml`, locked with `dev-platform deps lock --write` and delivered by the
   lock-only `pypi` extension (`pypi.tools`, hub `dp_pytools`), exactly as a project's distributions are. The separate
   `pip.parse` and `python_lock.txt` are gone; no alternative dependency authority exists.
7. **Package managers are prevented and detected at run time.** pip, pipx, uv and uvx are stubbed first on the
   launcher's PATH like Cargo (every attempt is a ledger entry and the run is not verified), their environment
   configuration (`PIP_*`, `PIPX_*`, `UV_*`) is removed from the inherited environment and refused in options and rc
   files, the rules_python overlay fails the resolution when any module but its own declares `pip.*` or `uv.*` tags,
   and `--audit` reads the command line of every action (`aquery`) for a package manager, including `python -m pip`
   and shell commands that name one.

8. **Qualification establishes these properties.** `qualification/criteria.json` gains the criterion
   `no-package-manager` (macOS and Linux) and four cases on the Cargo consumer: a genrule running `uv`, a genrule
   running `pip` (each not verified, the attempt recorded in `package_manager_invocations`), an action naming
   `python -m pip` found by the action audit, and `--repo_env=PIP_INDEX_URL` refused. The Cargo control case also
   expects `package_manager_invocations: 0`. These are additions; no criterion, case, host or expectation is
   removed or relaxed, and the Ratified criteria table of ADR 0030 is unchanged. Dev Platform's own compliance is
   tested in `tests/test_repo_compliance.py`: no package manager is invoked, no materialization or pip
   requirements file remains, and the platform's tools are locked by its own lifecycle.

## Consequences
- Pinning a release never changes a project and no platform-generated file exists in one.
- Upgrading a project is a version change in two `bazel_dep` lines and `dev-platform bazel lock`.
- `tools/bootstrap_acceptance.py`, which accepted the materialized flow, is removed; acceptance is the automated
  qualification of ADR 0030.
