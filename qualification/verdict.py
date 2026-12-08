#!/usr/bin/env python3
"""The qualification verdict (ADR 0030 decisions 5 and 6), derived from the criteria and the cells' bundles.

    python3 -I qualification/verdict.py --resolved resolved.json --bundles DIR --out DIR/verdict.json

DIR holds one directory per cell (`<cell>/cell.json` with its records and logs), as the workflow downloads
them. The verdict lists every required (case, host), its outcome, and the sha256 of every file of every
bundle, so that the attested verdict binds the evidence. `qualified` only when every required case is present
and `pass`; `not-qualified` when any is `fail`; `incomplete` otherwise. A missing or foreign bundle is
`missing`, never `pass`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMA = "dev-platform.qualification/v1"
RELEASE_KEYS = ("version", "source_revision", "archive_sha256", "tree_digest_pin")
sys.path.insert(0, str(HERE))
from harness import BUNDLE_SCHEMA, cells, load_criteria  # noqa: E402


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def required(criteria: dict) -> list[dict]:
    """Every (case, cell) the criteria require: each case on each of its hosts, and the every-cell cases."""
    out = []
    every = [c["id"] for c in criteria["every_cell"]]
    for cell in cells(criteria):
        for cid in every:
            out.append({"case": cid, "cell": cell["cell"], "host": cell["host"]})
    for case in criteria["cases"]:
        for host in case["hosts"]:
            out.append({"case": case["id"], "cell": f"{case['group']}-{host}", "host": host})
    return out


def criteria_of(criteria: dict, case_id: str) -> list[str]:
    for c in [*criteria["every_cell"], *criteria["cases"]]:
        if c["id"] == case_id:
            return c["criteria"]
    return []


def bundle_problems(bundle: dict, cell: str, resolved: dict) -> list[str]:
    """Why a bundle cannot stand as this cell's evidence in this run."""
    problems = []
    if bundle.get("schema") != BUNDLE_SCHEMA:
        problems.append(f"schema {bundle.get('schema')!r}")
    if (bundle.get("cell") or {}).get("cell") != cell:
        problems.append(f"bundle is for cell {(bundle.get('cell') or {}).get('cell')!r}")
    ident = resolved.get("identity") or {}
    if bundle.get("release") != {k: ident.get(k) for k in RELEASE_KEYS}:
        problems.append("bundle names another release")
    if bundle.get("diagnostic") and not resolved.get("trial"):
        problems.append(
            f"bundle ran with diagnostics {bundle.get('diagnostic')}: never part of a recordable verdict"
        )
    if bundle.get("trial") != resolved.get("trial"):
        problems.append("bundle trial flag differs from the run's")
    if bundle.get("qualification") != resolved.get("qualification"):
        problems.append("bundle ran other criteria")
    trig = resolved.get("trigger") or {}
    run = bundle.get("runner") or {}
    if (run.get("run_id"), run.get("run_attempt")) != (
        trig.get("GITHUB_RUN_ID"),
        trig.get("GITHUB_RUN_ATTEMPT"),
    ):
        problems.append("bundle is from another workflow run or attempt")
    return problems


def files_of(d: Path) -> dict[str, str]:
    return {str(p.relative_to(d)): sha256_bytes(p.read_bytes()) for p in sorted(d.rglob("*")) if p.is_file()}


def derive(criteria: dict, resolved: dict, bundles: dict[str, dict]) -> dict:
    """The verdict from the criteria, the resolved run, and the bundles by cell (cell.json contents)."""
    problems: dict[str, list[str]] = {}
    usable: dict[str, dict] = {}
    for cell, b in bundles.items():
        p = bundle_problems(b, cell, resolved)
        if p:
            problems[cell] = p
        else:
            usable[cell] = b
    req = []
    for r in required(criteria):
        b = usable.get(r["cell"])
        outcome = "missing"
        if b is not None:
            outcome = ((b.get("cases") or {}).get(r["case"]) or {}).get("outcome") or "missing"
            if outcome not in ("pass", "fail", "error"):
                outcome = "missing" if outcome != "skipped" else "error"
        row = {**r, "outcome": outcome, "criteria": criteria_of(criteria, r["case"])}
        blocked = (
            ((b or {}).get("cases") or {}).get(r["case"], {}).get("blocked_by") if b is not None else None
        )
        if blocked and outcome != "pass":
            row["blocked_by"] = blocked  # the case could not meaningfully run: see failures()
        req.append(row)
    outcomes = {r["outcome"] for r in req}
    if "fail" in outcomes:
        state = "not-qualified"
    elif outcomes == {"pass"}:
        state = "qualified"
    else:
        state = "incomplete"
    by_criterion: dict[str, dict] = {}
    for c in criteria["criteria"]:
        mine = [r for r in req if c["id"] in r["criteria"]]
        o = {r["outcome"] for r in mine}
        st = "fail" if "fail" in o else ("pass" if o == {"pass"} and mine else "incomplete")
        hosts = sorted({r["host"] for r in mine})
        by_criterion[c["id"]] = {"state": st, "hosts": hosts, "required_hosts": c["hosts"]}
        if not set(c["hosts"]) <= set(hosts):
            by_criterion[c["id"]]["state"] = "incomplete" if st != "fail" else st
    ident = resolved.get("identity") or {}
    return {
        "schema": SCHEMA,
        "state": state,
        "complete": outcomes <= {"pass", "fail"},
        "recordable": not resolved.get("trial"),
        "release": {k: ident.get(k) for k in RELEASE_KEYS},
        "qualification": resolved.get("qualification"),
        "trigger": resolved.get("trigger"),
        "trial": resolved.get("trial"),
        "criteria": by_criterion,
        "required": req,
        "failures": failures(req),
        "rejected_bundles": problems,
    }


def failures(req: list[dict]) -> dict:
    """Root failures apart from the cases that could not meaningfully run because a root one failed first.

    A root is a non-passing required case that ran (or the cell's preflight). A dependent is a non-passing
    case the harness recorded as `blocked_by` an earlier step of its cell (`preflight`, `tap-install`, or
    `setup:<consumer>`, whose root is the cell's `consumer-setup`). The verdict state ignores the distinction:
    a dependent still never passes, so the evidence reads "fix these roots first", not "these are fine"."""
    roots, dependent, seen = [], [], set()
    for r in req:
        if r["outcome"] == "pass":
            continue
        by = r.get("blocked_by")
        if not by:
            roots.append({"case": r["case"], "cell": r["cell"], "outcome": r["outcome"]})
            continue
        root = {"preflight": "preflight", "tap-install": "tap-install"}.get(by, "consumer-setup")
        dependent.append(
            {
                "case": r["case"],
                "cell": r["cell"],
                "outcome": r["outcome"],
                "root": {"case": root, "cell": r["cell"]},
            }
        )
        if root == "preflight" and r["cell"] not in seen:
            seen.add(r["cell"])
            roots.append({"case": "preflight", "cell": r["cell"], "outcome": r["outcome"]})
    return {"roots": roots, "dependent": dependent}


def criteria_digest(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--resolved", required=True)
    ap.add_argument("--bundles", required=True, help="directory with one <cell>/ directory per cell")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    criteria_path = HERE / "criteria.json"
    criteria = load_criteria(criteria_path)
    resolved = json.loads(Path(a.resolved).read_text())
    root = Path(a.bundles)
    bundles, digests = {}, {}
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        f = d / "cell.json"
        if f.is_file():
            try:
                bundles[d.name] = json.loads(f.read_text())
            except json.JSONDecodeError:
                continue
            digests[d.name] = files_of(d)
    verdict = derive(criteria, resolved, bundles)
    verdict["criteria_sha256"] = criteria_digest(criteria_path)
    verdict["resolved_sha256"] = sha256_bytes(Path(a.resolved).read_bytes())
    verdict["evidence"] = digests
    Path(a.out).write_text(json.dumps(verdict, indent=2, sort_keys=True) + "\n")
    summary = {k: verdict[k] for k in ("state", "complete", "recordable")}
    summary["criteria"] = {k: v["state"] for k, v in verdict["criteria"].items()}
    summary["root_failures"] = [f"{r['case']}@{r['cell']}" for r in verdict["failures"]["roots"]]
    summary["dependent_failures"] = len(verdict["failures"]["dependent"])
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
