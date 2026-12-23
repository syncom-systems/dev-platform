"""Does GitHub enforce the admission rules an infrastructure profile declares? (issue #141, ADR 0023)

`observe` extends a discovery snapshot with a repository's environments, its protected branches and the jobs
of its recent pull-request-triggered runs, by the same GET-only reader as `discover`. `verify` is an offline
function of a snapshot, a `dev-platform.infra/v1` profile and the workflow files.

Each result is `pass`, `fail` or `unknown`, and `unknown` is never a pass: what could not be read, resolved or
observed leaves the question open. The verdict is `fail` if anything failed, else `unknown` if anything is
unknown, else `pass`. The runtime part covers only the runs that were read; it proves nothing about others.
"""

from __future__ import annotations

import hashlib
import posixpath
import re
import subprocess

from dev_platform import infra_observe, prcheck, runners

SCHEMA = "dev-platform.infra-enforcement/v1"
PASS, FAIL, UNKNOWN = "pass", "fail", "unknown"
# Every trigger somebody can cause from a pull request, its reviews and comments included.
PR_EVENTS = (*prcheck.PR_REACHABLE, "pull_request_review", "pull_request_review_comment", "issue_comment")
HOSTED_GROUP = "GitHub Actions"  # the group name and id 0 GitHub reports for its standard hosted runners
FORK_APPROVAL = "all_external_contributors"
_EXPR = re.compile(r"\$\{\{.*?\}\}")
_ONLY_WILDCARDS = re.compile(r"^[*?/]+$")


# ------------------------------------------------------------------------------------------------ observation


def _environment(base: str, env: dict, get, errors: list[str]) -> dict:
    rules = env.get("protection_rules") or []
    policy = env.get("deployment_branch_policy")
    out = {
        "name": env.get("name"),
        "required_reviewers": sum(
            len(r.get("reviewers") or []) for r in rules if r.get("type") == "required_reviewers"
        ),
        "admins_can_bypass": env.get("can_admins_bypass"),
        "branch_policy": None,  # no restriction
    }
    if isinstance(policy, dict) and policy.get("protected_branches"):
        out["branch_policy"] = {"kind": "protected-branches"}
    elif isinstance(policy, dict) and policy.get("custom_branch_policies"):
        try:
            doc = get(f"{base}/environments/{env.get('name')}/deployment-branch-policies", "branch_policies")
        except ValueError as e:  # a name outside the fixed path shape is not requested
            doc = {"_error": str(e)}
        err = infra_observe._err(doc)
        if err:
            errors.append(f"environment {env.get('name')}: branch policies: {err}")
        names = None if err else sorted(str(p.get("name")) for p in doc["branch_policies"])
        out["branch_policy"] = {"kind": "custom", "patterns": names}
    return out


def _job(run: dict, j: dict) -> dict:
    return {
        "run_id": run.get("id"),
        "event": run.get("event"),
        "workflow": str(run.get("path") or "").split("@")[0],
        "job": j.get("name"),
        "status": j.get("status"),
        "conclusion": j.get("conclusion"),
        "labels": j.get("labels"),
        "runner_name": j.get("runner_name"),
        "runner_group_id": j.get("runner_group_id"),
        "runner_group_name": j.get("runner_group_name"),
    }


def observe(snap: dict, *, runs: int = 20, runner=subprocess.run) -> dict:
    """Add `enforcement` to every repository of `snap` (in place): GET only, `runs` newest runs per event."""
    if not 1 <= runs <= 100:
        raise ValueError("runs: 1 to 100 per event")
    err = infra_observe._err
    get = lambda path, items=None: infra_observe._get(path, runner, items)  # noqa: E731
    for repo, entry in snap["repos"].items():
        base, errors = f"/repos/{snap['owner']}/{repo}", []
        envs = get(f"{base}/environments", "environments")
        if err(envs):
            errors.append(f"environments: {err(envs)}")
        branches = get(f"{base}/branches?protected=true", "")
        if err(branches):
            errors.append(f"protected branches: {err(branches)}")
        jobs: list[dict] | None = []
        for event in PR_EVENTS:
            listed = get(f"{base}/actions/runs?event={event}&per_page={runs}")
            found = listed.get("workflow_runs") if isinstance(listed, dict) else None
            if not isinstance(found, list):
                errors.append(f"{event} runs: {err(listed) or 'unexpected shape'}")
                jobs = None
                break
            for r in found:
                doc = get(f"{base}/actions/runs/{r['id']}/jobs?filter=all", "jobs")
                if err(doc):
                    errors.append(f"run {r['id']}: jobs: {err(doc)}")
                else:
                    jobs += [_job(r, j) for j in doc["jobs"]]
        entry["enforcement"] = {
            "environments": None
            if err(envs)
            else [_environment(base, e, get, errors) for e in envs["environments"]],
            "protected_branches": None if err(branches) else sorted(str(b.get("name")) for b in branches),
            "runs_per_event": runs,
            "pr_jobs": jobs,
            "errors": errors,
        }
        snap["errors"] += [f"{repo}: {e}" for e in errors]
    return snap


# ----------------------------------------------------------------------------------------------- verification


def _load(files: dict[str, str]) -> dict[str, dict]:
    """{path: {"doc", "triggers", "text"} or {"error"}}, by the reader that decides admission."""
    out: dict[str, dict] = {}
    for path, text in sorted(files.items()):
        try:
            doc = prcheck.parse_yaml(text)
            if not isinstance(doc, dict) or not isinstance(doc.get("jobs"), dict):
                raise prcheck.Unsupported("no jobs mapping")
            out[path] = {"doc": doc, "triggers": prcheck._triggers(doc), "text": text}
        except prcheck.Unsupported as e:
            out[path] = {"error": str(e)}
    return out


def _callee(uses: object, loaded: dict[str, dict]) -> str | None:
    """The supplied file a job-level `uses: ./.github/workflows/x.yml` calls, else None (not visible)."""
    if not isinstance(uses, str) or not uses.startswith("./.github/workflows/"):
        return None
    hits = [p for p in loaded if posixpath.basename(p) == posixpath.basename(uses)]
    return hits[0] if len(hits) == 1 else None


def _reachable(loaded: dict[str, dict]) -> dict[str, list[str]]:
    """{path: PR events that reach it}, through local reusable workflows to a fixed point."""
    reach = {p: [t for t in w.get("triggers", []) if t in PR_EVENTS] for p, w in loaded.items()}
    changed = True
    while changed:
        changed = False
        for path, w in loaded.items():
            for job in (w.get("doc") or {}).get("jobs", {}).values():
                target = _callee(job.get("uses"), loaded) if isinstance(job, dict) else None
                missing = [e for e in reach[path] if target and e not in reach[target]]
                if missing:
                    reach[target] += missing
                    changed = True
    return reach


def _groups(snap: dict) -> dict[str, list[dict] | None]:
    return {str(g.get("name")): g.get("runners") for g in snap.get("runner_groups") or []}


def _privileged(job: dict, offered: list[dict], snap: dict) -> tuple[list | None, str | None]:
    """(what non-public runner the job can select, why unresolved). [] = every resolved set is public."""
    ro = job.get("runs-on")
    if isinstance(ro, dict):
        group, labels = prcheck._group_facts(ro)
        members = _groups(snap).get(group) if group and "${{" not in group else None
        if not members:
            return None, f"runner group {group!r}: its members are not known from the snapshot"
        return [{"group": group, "labels": labels}], None
    public = prcheck._allowed_label_sets(offered)
    try:
        guard = prcheck.guarded_runs_on(job)
        # Both branches count: whichever one an event selects, the job reaches that runner.
        sets = list(guard) if guard else prcheck._resolve_runs_on(job)
    except prcheck.Unsupported as e:
        return None, str(e)
    if guard and prcheck._unreachable(guard[1], offered):
        sets = [guard[0]]  # a sentinel no runner carries
    return [ls for ls in sets if not prcheck._runs_on_allowed(ls, public)], None


def _environment_result(name: object, admission: dict, enf: dict) -> tuple[str, str]:
    """Is the job's environment one the profile protects, and does GitHub protect it?"""
    if name is None:
        return FAIL, "no environment: nothing gates a non-public runner"
    if not isinstance(name, str) or "${{" in name:
        return UNKNOWN, f"environment {name!r} is an expression"
    if name not in admission["protected_environments"]:
        return FAIL, f"environment {name!r} is not in the profile's admission.protected_environments"
    if enf.get("environments") is None:
        return UNKNOWN, "the repository's environments could not be read"
    env = next((e for e in enf["environments"] if e["name"] == name), None)
    if env is None:
        return FAIL, f"environment {name!r} does not exist (GitHub would create it unprotected)"
    if env["required_reviewers"]:
        return PASS, f"environment {name!r} requires a reviewer"
    policy = env["branch_policy"]
    if policy is None:
        return FAIL, f"environment {name!r} has neither required reviewers nor a branch restriction"
    if policy["kind"] == "protected-branches":
        # Without any protected branch GitHub lets every branch deploy.
        if enf.get("protected_branches"):
            return PASS, f"environment {name!r} is restricted to protected branches"
        return UNKNOWN, f"environment {name!r} is restricted to protected branches, but none is known"
    if policy["patterns"] is None:
        return UNKNOWN, f"the branch policies of environment {name!r} could not be read"
    wide = [p for p in policy["patterns"] if _ONLY_WILDCARDS.match(p)]
    if wide:
        return FAIL, f"environment {name!r} admits any branch ({wide[0]})"
    return PASS, f"environment {name!r} is restricted to {policy['patterns']}"


def _name_pattern(job_id: str, job: dict) -> re.Pattern:
    """Matches the name GitHub reports for a job: its `name` (each expression matches anything) or its id,
    then a matrix suffix."""
    name = job.get("name") if isinstance(job.get("name"), str) else job_id
    parts = [re.escape(p) for p in _EXPR.split(name)]
    return re.compile("^" + ".*".join(parts) + r"(?: \(.*\))?$")


def _ran(j: dict) -> bool:
    return bool(j.get("runner_name"))


def _where(j: dict, offered: list[dict], self_hosted: set[str]) -> tuple[str, str]:
    """Where an executed job ran: PASS on a GitHub-hosted runner, FAIL on a self-hosted one, else UNKNOWN."""
    labels = j.get("labels") if isinstance(j.get("labels"), list) else []
    who = f"run {j['run_id']} ({j['event']}) job {j['job']!r}"
    private = [r for r in offered if r.get("kind") != "hosted"]
    if (
        "self-hosted" in labels
        or j["runner_name"] in self_hosted
        or (labels and any(set(labels) <= set(r["labels"]) for r in private))
    ):
        return FAIL, f"{who} ran on self-hosted runner {j['runner_name']!r} (labels {labels})"
    if j.get("runner_group_name") == HOSTED_GROUP and j.get("runner_group_id") == 0:
        return PASS, f"{who} ran on a GitHub-hosted runner"
    return UNKNOWN, f"{who} ran in group {j.get('runner_group_name')!r}: not known to be GitHub-hosted"


def verify(snap: dict, repo: str, profile: dict, files: dict[str, str]) -> dict:
    """The enforcement verdict for one repository (offline)."""
    if problems := runners.validate_profile(profile):
        raise ValueError(f"invalid infra profile: {problems}")
    if not isinstance(snap, dict) or snap.get("schema") != infra_observe.SNAPSHOT:
        raise ValueError(f"not a {infra_observe.SNAPSHOT} snapshot")
    results: list[dict] = []

    def add(check: str, status: str, detail: str, file: str | None = None, job: str | None = None) -> None:
        results.append({"check": check, "status": status, "detail": detail, "file": file, "job": job})

    entry = (snap.get("repos") or {}).get(repo) or {}
    enf = entry.get("enforcement") or {}
    if not enf:
        add("snapshot", UNKNOWN, f"the snapshot has no enforcement observations for {repo}")
    offered = [*profile.get("runners", []), *(dict(h) for h in runners.HOSTED)]
    admission = {**prcheck.DEFAULT_ADMISSION, **(profile.get("admission") or {})}

    # 1 and 2: what the workflow files declare, against what GitHub protects
    loaded = _load(files)
    if not loaded:
        add("workflows", UNKNOWN, "no workflow file was supplied")
    reach = _reachable(loaded)
    expected: list[tuple[str, str, re.Pattern]] = []
    for path, w in loaded.items():
        if "error" in w:
            add("workflows", UNKNOWN, f"not interpretable: {w['error']}", path)
            continue
        for name, job in w["doc"]["jobs"].items():
            if not isinstance(job, dict):
                add("workflows", UNKNOWN, "the job is not a mapping", path, name)
                continue
            if "uses" in job and "runs-on" not in job:
                if _callee(job["uses"], loaded) is None:
                    add("workflows", UNKNOWN, f"called workflow {job['uses']!r} is not visible", path, name)
                continue  # a visible one is judged as its own file, with its callers' events
            if reach[path]:
                expected.append((path, name, _name_pattern(name, job)))
            sets, why = _privileged(job, offered, snap)
            if sets is None:
                add("runner", UNKNOWN, f"its runner is not resolved: {why}", path, name)
                continue
            if not sets:
                continue
            env = job.get("environment")
            status, detail = _environment_result(
                env.get("name") if isinstance(env, dict) else env, admission, enf
            )
            add("protected-environment", status, detail, path, name)
            if reach[path]:
                add("pull-request-reachable", FAIL,
                    f"a non-public runner ({sets}) is reachable from {reach[path]}", path, name)  # fmt: skip

    # 3: what ran
    jobs = enf.get("pr_jobs")
    if jobs is None:
        add("runtime", UNKNOWN, "the jobs of recent pull-request runs could not be read")
    else:
        known = [r for members in _groups(snap).values() for r in members or []]
        known += entry.get("repo_level_runners") or []
        names = {str(r.get("name")) for r in known}
        for e in enf.get("errors") or []:
            if e.startswith("run "):
                add("runtime", UNKNOWN, e)
        for j in jobs:
            if _ran(j):
                status, detail = _where(j, offered, names)
                if status != PASS:
                    add("runtime", status, detail, j["workflow"], j["job"])
        for path, name, pattern in expected:
            same = posixpath.basename(path)
            mine = [
                j
                for j in jobs
                if posixpath.basename(j["workflow"]) == same
                and pattern.match(str(j["job"]).rsplit(" / ", 1)[-1])
            ]
            called = "workflow_call" in loaded[path]["triggers"]
            if called and not mine:  # GitHub reports a called job under its caller: "<caller> / <job>"
                mine = [j for j in jobs if " / " in str(j["job"])
                        and pattern.match(str(j["job"]).rsplit(" / ", 1)[-1])]  # fmt: skip
            if any(_ran(j) for j in mine):
                add("observed", PASS, f"{sum(map(_ran, mine))} executed job(s) observed", path, name)
            else:
                why = "only skipped or unstarted" if mine else "no"
                add("observed", UNKNOWN, f"{why} job in the recent pull-request runs", path, name)

    # 4: repository settings
    permissions = entry.get("default_workflow_permissions")
    add(
        "default-token",
        UNKNOWN if permissions is None else PASS if permissions == "read" else FAIL,
        f"default GITHUB_TOKEN permissions: {permissions}",
    )
    fork, private = entry.get("fork_pr_approval"), entry.get("private")
    if private is True:
        add("fork-approval", PASS, "a private repository: no fork from outside it can open a pull request")
    else:
        add(
            "fork-approval",
            UNKNOWN if fork is None else PASS if fork == FORK_APPROVAL else FAIL,
            f"fork pull request approval: {fork} (required for a public repository: {FORK_APPROVAL})",
        )

    states = {r["status"] for r in results}
    return {
        "schema": SCHEMA,
        "owner": snap.get("owner"),
        "repo": repo,
        "verdict": FAIL if FAIL in states else UNKNOWN if UNKNOWN in states else PASS,
        "results": results,
        "workflows": {p: hashlib.sha256(t.encode()).hexdigest() for p, t in sorted(files.items())},
        "observed": {"runs_per_event": enf.get("runs_per_event"), "pr_jobs": len(jobs or [])},
        "note": "covers the supplied workflow files and the runs that were read; reported only",
    }


__all__ = ["observe", "verify"]
