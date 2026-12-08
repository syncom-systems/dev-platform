#!/usr/bin/env python3
"""The criteria stay under ratified authority (ADR 0030 decision 2). A pre-merge check:

    python3 -I qualification/check_criteria.py [--base origin/main]

1. **Ratified table.** Every criterion of the ADR's "Ratified criteria" table is in criteria.json with at
   least its hosts, and every (criterion, host) is covered by a case.
2. **Well-formed.** Every case names known criteria, a known group and consumer, and hosts of the criteria
   file; every consumer directory exists and holds no dev-platform.toml (the release writes it).
3. **No weakening without authority.** Against the base revision's criteria.json: no criterion, host, case,
   case host, case criterion or step is removed, no step's command changes, and no expectation of a step is
   removed or changed (new expectations, steps and cases are additions). A weakening passes only when a
   ratified ADR at the base revision lists the case or criterion id under "## Authorized criteria changes".
4. **Independent.** No file under qualification/ imports dev_platform.
5. **Every cell runs.** The workflow's static cell matrix equals the cells the criteria require.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
_ROW = re.compile(r"^\|\s*`([a-z0-9-]+)`\s*\|.*\|\s*([^|]+?)\s*\|\s*$")
_IMPORT = re.compile(r"^\s*(?:import\s+dev_platform\b|from\s+dev_platform\b)", re.M)


def ratified_table(adr_text: str) -> dict[str, set[str]]:
    """{criterion id: hosts} from the ADR's "## Ratified criteria" table (any host named in the hosts
    column)."""
    section = adr_text.split("## Ratified criteria", 1)[-1].split("\n## ", 1)[0]
    out = {}
    for line in section.splitlines():
        m = _ROW.match(line)
        if m:
            out[m[1]] = set(re.findall(r"\b(macos|linux)\b", m[2]))
    return out


def check_ratified(criteria: dict, table: dict[str, set[str]]) -> list[str]:
    problems = []
    if not table:
        return ["the ratified criteria table is missing or empty"]
    have = {c["id"]: set(c["hosts"]) for c in criteria["criteria"]}
    for cid, hosts in sorted(table.items()):
        if cid not in have:
            problems.append(f"ratified criterion {cid} is not in criteria.json")
        elif not hosts <= have[cid]:
            problems.append(
                f"criterion {cid}: hosts {sorted(have[cid])} lack ratified {sorted(hosts - have[cid])}"
            )
    every = {cid for e in criteria["every_cell"] for cid in e["criteria"]}
    for cid, hosts in have.items():
        for h in sorted(hosts):
            covered = cid in every or any(cid in c["criteria"] and h in c["hosts"] for c in criteria["cases"])
            if not covered:
                problems.append(f"criterion {cid} on {h}: no case")
    return problems


def check_shape(criteria: dict, consumers: Path) -> list[str]:
    problems = []
    ids = {c["id"] for c in criteria["criteria"]}
    hosts = set(criteria["hosts"])
    seen = set()
    for c in [*criteria["every_cell"], *criteria["cases"]]:
        if c["id"] in seen:
            problems.append(f"case {c['id']} is defined twice")
        seen.add(c["id"])
        for k in c["criteria"]:
            if k not in ids:
                problems.append(f"case {c['id']}: unknown criterion {k}")
    for c in criteria["cases"]:
        if c["group"] not in criteria["groups"]:
            problems.append(f"case {c['id']}: unknown group {c['group']}")
        elif c["consumer"] not in criteria["groups"][c["group"]]["consumers"]:
            problems.append(f"case {c['id']}: consumer {c['consumer']} is not in group {c['group']}")
        if c["consumer"] not in criteria["consumers"]:
            problems.append(f"case {c['id']}: unknown consumer {c['consumer']}")
        if not set(c["hosts"]) <= hosts or not c["hosts"]:
            problems.append(f"case {c['id']}: hosts {c['hosts']}")
        names = [s["name"] for s in c["steps"]]
        if len(names) != len(set(names)) or not names:
            problems.append(f"case {c['id']}: step names must be present and unique")
    for name in criteria["consumers"]:
        d = consumers / name
        if not d.is_dir():
            problems.append(f"consumer {name}: no directory")
        elif (d / "dev-platform.toml").exists():
            problems.append(f"consumer {name}: holds dev-platform.toml (the release's install writes it)")
    return problems


def weakenings(base: dict, new: dict) -> dict[str, list[str]]:
    """{case or criterion id: what weakens it} relative to the base criteria."""
    out: dict[str, list[str]] = {}

    def add(k: str, why: str) -> None:
        out.setdefault(k, []).append(why)

    new_crit = {c["id"]: set(c["hosts"]) for c in new["criteria"]}
    for c in base["criteria"]:
        if c["id"] not in new_crit:
            add(c["id"], "criterion removed")
        elif not set(c["hosts"]) <= new_crit[c["id"]]:
            add(c["id"], f"hosts removed: {sorted(set(c['hosts']) - new_crit[c['id']])}")
    new_every = {e["id"]: e for e in new["every_cell"]}
    for e in base["every_cell"]:
        if e["id"] not in new_every:
            add(e["id"], "every-cell case removed")
        elif not set(e["criteria"]) <= set(new_every[e["id"]]["criteria"]):
            add(e["id"], "criteria removed")
    new_cases = {c["id"]: c for c in new["cases"]}
    for c in base["cases"]:
        n = new_cases.get(c["id"])
        if n is None:
            add(c["id"], "case removed")
            continue
        if not set(c["hosts"]) <= set(n["hosts"]):
            add(c["id"], f"hosts removed: {sorted(set(c['hosts']) - set(n['hosts']))}")
        if not set(c["criteria"]) <= set(n["criteria"]):
            add(c["id"], f"criteria removed: {sorted(set(c['criteria']) - set(n['criteria']))}")
        if c["consumer"] != n["consumer"]:
            add(c["id"], "consumer changed")
        nsteps = {s["name"]: s for s in n["steps"]}
        for s in c["steps"]:
            t = nsteps.get(s["name"])
            if t is None:
                add(c["id"], f"step {s['name']!r} removed")
                continue
            if {k: v for k, v in s.items() if k != "expect"} != {k: v for k, v in t.items() if k != "expect"}:
                add(c["id"], f"step {s['name']!r} changed")
            for k, v in (s.get("expect") or {}).items():
                if (t.get("expect") or {}).get(k) != v:
                    add(c["id"], f"step {s['name']!r}: expectation {k} changed or removed")
    return out


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)


def authorized(base: str) -> set[str]:
    """Ids listed under '## Authorized criteria changes' in ratified ADRs at the base revision."""
    r = _git("ls-tree", "--name-only", base, "docs/adr/")
    ids: set[str] = set()
    for path in r.stdout.split():
        text = _git("show", f"{base}:{path}").stdout
        status = re.search(r"^Status:\s*(.+)$", text, re.M)
        if not status or not status[1].startswith("Ratified") or "## Authorized criteria changes" not in text:
            continue
        section = text.split("## Authorized criteria changes", 1)[1].split("\n## ", 1)[0]
        ids |= set(re.findall(r"`([a-z0-9-]+)`", section))
    return ids


_CELL = re.compile(
    r"^\s+- \{cell: (\S+), runs_on: (\S+), timeout_minutes: (\d+), user_namespaces: (true|false)\}\s*$", re.M
)


def check_workflow(criteria: dict, workflow_text: str) -> list[str]:
    """The workflow's matrix lists exactly the cells of the criteria (static, for runner admission)."""
    sys.path.insert(0, str(HERE))
    from harness import cells

    want = [(c["cell"], c["runs_on"], c["timeout_minutes"], c["user_namespaces"]) for c in cells(criteria)]
    have = [(m[1], m[2], int(m[3]), m[4] == "true") for m in _CELL.finditer(workflow_text)]
    return [] if have == want else [f"the workflow's cells {have} are not the criteria's {want}"]


def check_imports(root: Path) -> list[str]:
    return [
        f"{p.relative_to(root.parent)} imports dev_platform"
        for p in sorted(root.rglob("*.py"))
        if _IMPORT.search(p.read_text())
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--base", help="the base revision (e.g. origin/main) to check for weakening")
    a = ap.parse_args(argv)
    criteria = json.loads((HERE / "criteria.json").read_text())
    adr = ROOT / criteria["authority"].split("#")[0]
    problems = check_ratified(criteria, ratified_table(adr.read_text()))
    problems += check_shape(criteria, HERE / "consumers")
    problems += check_imports(HERE)
    problems += check_workflow(criteria, (ROOT / ".github" / "workflows" / "qualify-release.yml").read_text())
    if a.base:
        old = _git("show", f"{a.base}:qualification/criteria.json")
        if old.returncode == 0:
            allowed = authorized(a.base)
            for k, why in sorted(weakenings(json.loads(old.stdout), criteria).items()):
                if k not in allowed:
                    problems.append(
                        f"{k}: {'; '.join(why)} (a weakening needs a ratified ADR authorizing it)"
                    )
    for p in problems:
        print(f"criteria: {p}")
    print("criteria: ok" if not problems else f"criteria: {len(problems)} problem(s)")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
