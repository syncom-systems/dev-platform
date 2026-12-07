# Release qualification

[ADR 0030](../docs/adr/0030-automated-release-qualification.md). The workflow `qualify-release` qualifies every
published release through ordinary consumer interfaces on fresh GitHub-hosted runners.

| File | What it is |
|---|---|
| `criteria.json` | The acceptance criteria, transcribed from the ADR's ratified table. It lists the cases, their steps and expectations, and the hosts each must pass on. |
| `consumers/` | The consumer projects the cases run in. Each is copied out of the checkout and becomes its own Git repository. `dev-platform install` writes its `dev-platform.toml`. |
| `harness.py` | `resolve` validates the trigger and the published release. `run` executes one cell (a case group on one host) and writes its evidence bundle. |
| `verdict.py` | Derives the verdict (`qualified`, `not-qualified` or `incomplete`) from the criteria and the bundles. |
| `verify_qualification.py` | Independent verification of a recorded verdict: attestations, evidence digests, identity, and a re-derived verdict. |
| `check_criteria.py` | The pre-merge check. The criteria must meet the ratified table, and no criterion is weakened without a ratified authorization. |

Nothing here imports `dev_platform`; a check enforces this. Recorded verdicts and their evidence are in
`releases/<version>/qualification/<run>-<attempt>/`, written by `tools/release.py qualification`.

**Changing the criteria.** Adding a case, a step, an expectation or a host is free.
- **What counts as a weakening.** Any of these is a weakening:
  - removing or changing a criterion, case, host, step command or expectation;
  - changing a case's consumer in a way that relaxes it.
- **Authorizing one.** A weakening needs a ratified ADR, already on `main`, that lists the id under
  `## Authorized criteria changes`.
