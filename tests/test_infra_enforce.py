"""Enforcement verdicts (issue #141): read-only observation, and `unknown` wherever the answer is open."""

import copy
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from dev_platform import cli
from dev_platform import infra_enforce as E
from dev_platform import infra_observe as O
from tests.test_infra_observe import API, fake

PROFILE = {
    "schema": "dev-platform.infra/v1",
    "runners": [
        {"id": "b1", "labels": ["self-hosted", "linux", "build"], "os": "linux", "arch": "x86_64",
         "isolation": "persistent", "trust": "trusted", "credentials": ["deploy"]},
    ],
    "admission": {"protected_environments": ["org-protected"]},
}  # fmt: skip
PR = """on: pull_request
jobs:
  test:
    runs-on: ubuntu-24.04
"""
DEPLOY = """on:
  push:
    branches: [main]
jobs:
  deploy:
    runs-on: [self-hosted, linux, build]
    environment: org-protected
"""
HOSTED = {
    "run_id": 1, "event": "pull_request", "workflow": ".github/workflows/pr.yml", "job": "test",
    "status": "completed", "conclusion": "success", "labels": ["ubuntu-24.04"],
    "runner_name": "GitHub Actions 7", "runner_group_id": 0, "runner_group_name": "GitHub Actions",
}  # fmt: skip


def env(**kw):
    return {"name": "org-protected", "required_reviewers": 1, "admins_can_bypass": False,
            "branch_policy": None, **kw}  # fmt: skip


def snapshot(**enforcement):
    return {
        "schema": O.SNAPSHOT,
        "owner": "example-org",
        "errors": [],
        "runner_groups": [{"name": "trusted-builds", "runners": [{"name": "builder-1", "labels": ["build"]}]}],
        "repos": {
            "app": {
                "private": False,
                "repo_level_runners": [],
                "default_workflow_permissions": "read",
                "fork_pr_approval": "all_external_contributors",
                "enforcement": {"environments": [env()], "protected_branches": ["main"], "runs_per_event": 20,
                                "pr_jobs": [HOSTED], "errors": [], **enforcement},
            }
        },
    }  # fmt: skip


def verify(files=None, snap=None, profile=PROFILE, **enforcement):
    files = {"w/pr.yml": PR, "w/deploy.yml": DEPLOY} if files is None else files
    return E.verify(snap or snapshot(**enforcement), "app", profile, files)


class Base(unittest.TestCase):
    def assertVerdict(self, out, verdict, check=None, text=""):
        self.assertEqual(out["verdict"], verdict, json.dumps(out["results"], indent=1))
        if check:
            hits = [r for r in out["results"] if r["check"] == check and r["status"] == verdict]
            self.assertTrue(any(text in r["detail"] for r in hits), json.dumps(out["results"], indent=1))


class Environments(Base):
    def test_a_protected_environment_and_hosted_pull_requests_pass(self):
        self.assertVerdict(verify(), "pass")

    def test_a_privileged_job_without_a_listed_environment_fails(self):
        for old, new, text in (
            ("    environment: org-protected\n", "", "no environment"),
            ("org-protected", "other", "not in the profile"),
        ):
            out = verify({"w/pr.yml": PR, "w/deploy.yml": DEPLOY.replace(old, new)})
            self.assertVerdict(out, "fail", "protected-environment", text)

    def test_the_environment_must_exist_with_protection(self):
        for environments, verdict, text in (
            ([], "fail", "does not exist"),
            ([env(required_reviewers=0)], "fail", "neither required reviewers"),
            (None, "unknown", "could not be read"),
        ):
            with self.subTest(text):
                out = verify(environments=environments)
                self.assertVerdict(out, verdict, "protected-environment", text)

    def test_branch_restrictions(self):
        custom = lambda patterns: {"kind": "custom", "patterns": patterns}
        for policy, verdict in (
            (custom(["main", "release/*"]), "pass"),
            (custom([]), "pass"),  # nothing may deploy
            (custom(["main", "**"]), "fail"),
            (custom(["*/*"]), "fail"),
            (custom(None), "unknown"),
            ({"kind": "protected-branches"}, "pass"),
        ):
            with self.subTest(policy):
                out = verify(environments=[env(required_reviewers=0, branch_policy=policy)])
                self.assertVerdict(out, verdict, "protected-environment")

    def test_protected_branches_restrict_nothing_unless_one_exists(self):
        e = [env(required_reviewers=0, branch_policy={"kind": "protected-branches"})]
        for branches in ([], None):
            self.assertVerdict(verify(environments=e, protected_branches=branches), "unknown")

    def test_an_expression_is_not_an_environment(self):
        out = verify({"w/pr.yml": PR, "w/d.yml": DEPLOY.replace("org-protected", "${{ inputs.env }}")})
        self.assertVerdict(out, "unknown", "protected-environment", "expression")


class Reachability(Base):
    def test_a_privileged_job_on_a_pull_request_fails_even_with_an_environment(self):
        for event in E.PR_EVENTS:
            with self.subTest(event):
                text = DEPLOY.replace("  push:\n    branches: [main]\n", f"  {event}:\n")
                out = verify({"w/deploy.yml": text})
                self.assertVerdict(out, "fail", "pull-request-reachable", event)

    def test_a_guard_does_not_make_it_unreachable(self):
        guard = (
            "${{ github.event.pull_request.head.repo.full_name == github.repository && "
            'fromJSON(\'["self-hosted", "linux", "build"]\') || \'dp-no-runner\' }}'
        )
        text = PR.replace("ubuntu-24.04", guard) + "    environment: org-protected\n"
        self.assertVerdict(verify({"w/pr.yml": text}), "fail", "pull-request-reachable")

    def test_through_a_local_reusable_workflow(self):
        caller = "on: pull_request\njobs:\n  call:\n    uses: ./.github/workflows/deploy.yml\n"
        called = DEPLOY.replace("  push:\n    branches: [main]\n", "  workflow_call:\n")
        out = verify({"w/caller.yml": caller, "w/deploy.yml": called})
        self.assertVerdict(out, "fail", "pull-request-reachable", "pull_request")


class Unresolved(Base):
    def test_what_cannot_be_read_from_a_workflow_is_unknown(self):
        for name, text, check in (
            ("expression", PR.replace("ubuntu-24.04", "${{ vars.RUNNER }}"), "runner"),
            ("unknown group", PR.replace("ubuntu-24.04", "\n      group: elsewhere"), "runner"),
            (
                "external call",
                "on: push\njobs:\n  c:\n    uses: a/b/.github/workflows/x.yml@v1\n",
                "workflows",
            ),
            ("anchors", "on: push\njobs: &j\n  c:\n    runs-on: x\n", "workflows"),
        ):
            with self.subTest(name):
                self.assertVerdict(verify({"w/pr.yml": text}), "unknown", check)
        self.assertVerdict(verify({}), "unknown", "workflows")

    def test_a_group_known_from_the_snapshot_is_privileged(self):
        text = PR.replace("ubuntu-24.04", "\n      group: trusted-builds")
        self.assertVerdict(verify({"w/pr.yml": text}), "fail", "pull-request-reachable")


class Runtime(Base):
    def test_a_pull_request_job_on_a_self_hosted_runner_fails_whatever_the_files_say(self):
        for change in (
            {"labels": ["self-hosted", "x"], "runner_name": "r", "runner_group_id": 1},
            {"labels": ["ubuntu-24.04"], "runner_name": "builder-1"},
            {"labels": ["build"], "runner_name": "r", "runner_group_name": "Default"},
        ):
            with self.subTest(change):
                self.assertVerdict(verify(pr_jobs=[HOSTED, {**HOSTED, **change}]), "fail", "runtime")

    def test_an_unidentified_group_is_unknown(self):
        for change in ({"runner_group_name": "Larger", "runner_group_id": 4}, {"runner_group_id": 9}):
            self.assertVerdict(verify(pr_jobs=[HOSTED, {**HOSTED, **change}]), "unknown", "runtime")

    def test_a_job_not_observed_is_unknown(self):
        skipped = {**HOSTED, "conclusion": "skipped", "runner_name": None}
        self.assertVerdict(verify(pr_jobs=[]), "unknown", "observed", "no job")
        self.assertVerdict(verify(pr_jobs=[skipped]), "unknown", "observed", "skipped")
        self.assertVerdict(verify(pr_jobs=None), "unknown", "runtime")
        self.assertVerdict(verify(errors=["run 9: jobs: HTTP 502"]), "unknown", "runtime", "run 9")

    def test_reported_names_match_the_declared_job(self):
        named = "on: pull_request\njobs:\n  t:\n    name: unit ${{ matrix.os }}\n    runs-on: ubuntu-24.04\n"
        for reported, verdict in (("unit linux (a, b)", "pass"), ("other", "unknown")):
            out = verify({"w/pr.yml": named}, pr_jobs=[{**HOSTED, "job": reported}])
            self.assertVerdict(out, verdict)


class Settings(Base):
    def test_token_and_fork_approval(self):
        for key, value, verdict in (
            ("default_workflow_permissions", "write", "fail"),
            ("default_workflow_permissions", None, "unknown"),
            ("fork_pr_approval", "first_time_contributors", "fail"),
            ("fork_pr_approval", None, "unknown"),
        ):
            with self.subTest(key=key, value=value):
                snap = snapshot()
                snap["repos"]["app"][key] = value
                self.assertVerdict(verify(snap=snap), verdict)

    def test_an_unknown_repository_or_a_plain_snapshot_is_unknown(self):
        snap = snapshot()
        del snap["repos"]["app"]["enforcement"]
        self.assertVerdict(verify(snap=snap), "unknown", "snapshot")
        self.assertVerdict(verify(snap={**snapshot(), "repos": {}}), "unknown", "snapshot")

    def test_not_a_snapshot_or_an_invalid_profile_is_refused(self):
        with self.assertRaises(ValueError):
            verify(snap={"schema": "x"})
        with self.assertRaises(ValueError):
            verify(profile={"schema": "x"})


class Observe(unittest.TestCase):
    def api(self):
        api = copy.deepcopy(API)
        base = "/repos/example-org/app"
        api[f"{base}/environments"] = {
            "environments": [
                {
                    "name": "org-protected",
                    "can_admins_bypass": True,
                    "protection_rules": [{"type": "required_reviewers", "reviewers": [{"type": "User"}]}],
                    "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True},
                }
            ]
        }
        api[f"{base}/environments/org-protected/deployment-branch-policies"] = {
            "branch_policies": [{"name": "main"}]
        }
        api[f"{base}/branches"] = [{"name": "main"}]
        api[f"{base}/actions/runs"] = {
            "workflow_runs": [{"id": 5, "event": "pull_request", "path": ".github/workflows/pr.yml@main"}]
        }
        api[f"{base}/actions/runs/5/jobs"] = {"jobs": [{"name": "test", "labels": ["ubuntu-24.04"]}]}
        return api

    def test_get_only_and_every_fact(self):
        calls = []
        run = fake(self.api(), calls)
        snap = E.observe(O.discover("example-org", ["app"], run), runner=run)
        self.assertEqual(snap["errors"], [])
        got = snap["repos"]["app"]["enforcement"]
        self.assertEqual(got["environments"][0]["required_reviewers"], 1)
        self.assertEqual(got["environments"][0]["branch_policy"], {"kind": "custom", "patterns": ["main"]})
        self.assertEqual(got["protected_branches"], ["main"])
        self.assertEqual(len(got["pr_jobs"]), len(E.PR_EVENTS))
        self.assertEqual(got["pr_jobs"][0]["workflow"], ".github/workflows/pr.yml")
        for argv in calls:
            self.assertEqual(argv[:4], ["gh", "api", "--method", "GET"])
            self.assertNotIn("secret", argv[-1])

    def test_unreadable_is_recorded_never_empty(self):
        run = fake(API, [])
        snap = E.observe(O.discover("example-org", ["app"], run), runner=run)
        got = snap["repos"]["app"]["enforcement"]
        self.assertEqual([got[k] for k in ("environments", "protected_branches", "pr_jobs")], [None] * 3)
        self.assertTrue(all(e.startswith("app: ") for e in snap["errors"]))
        self.assertEqual(verify(snap=snap)["verdict"], "unknown")

    def test_an_environment_name_outside_the_path_shape_is_not_requested(self):
        api = self.api()
        api["/repos/example-org/app/environments"]["environments"][0]["name"] = "../x y"
        run = fake(api, [])
        snap = E.observe(O.discover("example-org", ["app"], run), runner=run)
        policy = snap["repos"]["app"]["enforcement"]["environments"][0]["branch_policy"]
        self.assertEqual(policy, {"kind": "custom", "patterns": None})


class ExitCodes(unittest.TestCase):
    def test_pass_fail_and_unknown_are_distinct(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "w").mkdir()
            (d / "w" / "pr.yml").write_text(PR)
            (d / "p.json").write_text(json.dumps(PROFILE))
            bad = snapshot()
            bad["repos"]["app"]["default_workflow_permissions"] = "write"
            for snap, code in ((snapshot(), 0), (bad, 1), (snapshot(pr_jobs=None), 5)):
                (d / "s.json").write_text(json.dumps(snap))
                with redirect_stdout(StringIO()):
                    got = cli.main(["infra", "enforcement", str(d / "s.json"), "--repo", "app",
                                    "--infra-profile", str(d / "p.json"), "--workflows", str(d / "w")])  # fmt: skip
                self.assertEqual(got, code)


if __name__ == "__main__":
    unittest.main()
