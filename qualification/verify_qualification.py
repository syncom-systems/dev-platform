#!/usr/bin/env python3
"""Independent verification of a recorded qualification (ADR 0030 decision 7).

    python3 -I qualification/verify_qualification.py --dir releases/<v>/qualification/<run> \\
        --identity releases/<v>/identity.json --criteria <criteria.json at the verdict's commit> \\
        [--repo OWNER/REPO] [--no-attestations]

DIR holds `verdict.json`, `resolved.json`, `cells/<cell>/...` and, unless --no-attestations, the attestation
bundles `attestations/verdict.json.jsonl` and `attestations/<cell>.cell.json.jsonl`. Checks, all of which
must pass:
  - the attestations of the verdict and of every cell.json, signed by this repository's qualify-release
    workflow on main (`gh attestation verify --bundle`);
  - every evidence file's sha256 equals the verdict's, and no cell holds a file the verdict does not list;
  - resolved.json's digest equals the verdict's; the run was on main, not a trial, from a push or a dispatch;
  - the release identity equals releases/<v>/identity.json;
  - the criteria's digest equals the verdict's, and the verdict re-derived from the criteria, resolved.json
    and the cells equals the recorded one.
Imports nothing from dev_platform. Exit 0 with the state printed; 1 when any check fails.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from verdict import RELEASE_KEYS, derive, files_of  # noqa: E402

WORKFLOW = ".github/workflows/qualify-release.yml"


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def attestation_ok(subject: Path, bundle: Path, repo: str) -> bool:
    if not bundle.is_file():
        return False
    argv = ["gh", "attestation", "verify", str(subject), "--bundle", str(bundle), "-R", repo,
            "--signer-workflow", f"{repo}/{WORKFLOW}", "--source-ref", "refs/heads/main"]  # fmt: skip
    return subprocess.run(argv, capture_output=True).returncode == 0


def verify(
    d: Path, identity: dict, criteria_path: Path, repo: str, attestations: bool
) -> tuple[dict, list[str]]:
    problems: list[str] = []
    verdict = json.loads((d / "verdict.json").read_text())
    resolved_p = d / "resolved.json"
    resolved = json.loads(resolved_p.read_text())
    cells_dir = d / "cells"
    cells = sorted(p for p in cells_dir.iterdir() if p.is_dir()) if cells_dir.is_dir() else []
    if attestations:
        if not attestation_ok(d / "verdict.json", d / "attestations" / "verdict.json.jsonl", repo):
            problems.append("verdict.json: attestation does not verify")
        for c in cells:
            if not attestation_ok(c / "cell.json", d / "attestations" / f"{c.name}.cell.json.jsonl", repo):
                problems.append(f"{c.name}/cell.json: attestation does not verify")
    listed = verdict.get("evidence") or {}
    for c in cells:
        if files_of(c) != listed.get(c.name):
            problems.append(f"{c.name}: files differ from the verdict's digests")
    for name in set(listed) - {c.name for c in cells}:
        problems.append(f"{name}: listed in the verdict, not present")
    if sha256(resolved_p) != verdict.get("resolved_sha256"):
        problems.append("resolved.json differs from the verdict's")
    trig = resolved.get("trigger") or {}
    if resolved.get("trial") or verdict.get("trial") or not verdict.get("recordable"):
        problems.append("a trial run (pull request) is never recorded")
    if trig.get("GITHUB_REF") != "refs/heads/main" or trig.get("GITHUB_EVENT_NAME") not in (
        "push",
        "workflow_dispatch",
    ):
        problems.append(f"trigger {trig.get('GITHUB_EVENT_NAME')} on {trig.get('GITHUB_REF')}: not main")
    want = {k: identity.get(k) for k in RELEASE_KEYS}
    if verdict.get("release") != want or (resolved.get("identity") or {}).get("version") != identity.get(
        "version"
    ):
        problems.append("the verdict's release is not releases/<version>/identity.json")
    if sha256(criteria_path) != verdict.get("criteria_sha256"):
        problems.append("criteria.json is not the one the verdict was derived from")
    criteria = json.loads(criteria_path.read_text())
    bundles = {
        c.name: json.loads((c / "cell.json").read_text()) for c in cells if (c / "cell.json").is_file()
    }
    again = derive(criteria, resolved, bundles)
    for k in (
        "state",
        "complete",
        "required",
        "criteria",
        "release",
        *(("failures",) if "failures" in verdict else ()),
    ):
        if again.get(k) != verdict.get(k):
            problems.append(f"re-derived {k} differs from the recorded verdict")
    return verdict, problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--dir", required=True, type=Path)
    ap.add_argument("--identity", required=True, type=Path)
    ap.add_argument("--criteria", required=True, type=Path)
    ap.add_argument("--repo", default="syncom-systems/dev-platform")
    ap.add_argument("--no-attestations", action="store_true", help="skip attestations (tests, local reading)")
    a = ap.parse_args(argv)
    verdict, problems = verify(
        a.dir, json.loads(a.identity.read_text()), a.criteria, a.repo, not a.no_attestations
    )
    print(
        json.dumps({"state": verdict.get("state"), "verified": not problems, "problems": problems}, indent=1)
    )
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
