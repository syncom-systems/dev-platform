#!/usr/bin/env python3
"""Consumer-side dependency update (ADR 0035 decision 9): re-resolve a project's `dependencies.lock` with the
project's pinned platform release, and say what moved and what the audit finds, for a pull request.

  python3 tools/consumer_deps.py --consumer-dir consumer --work "$RUNNER_TEMP/dp" --report report \\
      [--dev-platform-checkout <dir at the pinned revision>] [--package NAME ...] [--allow-unaccepted]

It is the reusable `deps-update.yml` workflow's one step with logic, and runs the same way on a developer's
machine. The platform is selected exactly as `consumer_run.py` selects it: the release identity in the
consumer's `dev-platform.toml`, the trusted installer and verifier at the pinned revision, a verified install.
Then, with that release:

  deps update --write [NAME ...]   re-resolve (everything, or the named packages) and write dependencies.lock
  deps verify                      the lock is the declarations' lock
  bazel lock                       MODULE.bazel.lock follows, through the launcher
  deps audit --record              advisories and withdrawn releases for what the new lock holds

The only files it changes in the consumer are `dependencies.lock` and `MODULE.bazel.lock`. It never commits,
pushes or opens a pull request (the workflow does, with the caller's token, which no process here receives
except the installer's attestation check). Exit 0: the update was made (or nothing moved) and the lock
verifies; the audit's verdict is in the report, not in the exit code, so a pull request that fixes three
advisories and leaves one is still opened, with the one named.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import consumer_run as C


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--consumer-dir", type=Path, required=True)
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument(
        "--report", type=Path, required=True, help="directory for summary.md, audit.json, update.json"
    )
    ap.add_argument("--dev-platform-repo", default=C.DEFAULT_REPO)
    ap.add_argument("--dev-platform-checkout", type=Path)
    ap.add_argument("--package", action="append", default=[], help="re-resolve only these (default: all)")
    ap.add_argument("--allow-unaccepted", action="store_true")
    a = ap.parse_args(argv)
    cd, work, report = a.consumer_dir.resolve(), a.work.resolve(), a.report.resolve()
    misplaced = [str(p) for p in (work, report) if C.inside(p, cd)]
    if misplaced:
        print(
            f"inside the consumer working tree (use sibling directories): {'; '.join(misplaced)}",
            file=sys.stderr,
        )
        return 1
    work.mkdir(parents=True, exist_ok=True)
    report.mkdir(parents=True, exist_ok=True)
    credentials = C.take_credentials(os.environ)
    rec: dict = {"schema": "dev-platform.consumer-deps-update/v1", "steps": {}}

    def finish(code: int, problem: str | None = None) -> int:
        if problem:
            rec["problem"] = problem
            print(problem, file=sys.stderr)
        (report / "update.json").write_text(json.dumps(rec, indent=2, sort_keys=True) + "\n")
        return code

    pins, _cfg, problems = C.read_pins(cd)
    if problems:
        return finish(1, "; ".join(problems))
    ver = pins["version"]
    pinned_dir, why = C.pinned_tools(pins, work, a.dev_platform_repo, a.dev_platform_checkout)
    if pinned_dir is None:
        return finish(1, why)
    vp = pins["verifier_pins"]
    inst = [sys.executable, str(pinned_dir / "tools" / "install_release.py"), "--version", ver,
            "--store", str(work / "store"), "--verifier-sha256", vp["verify_release.py_sha256"],
            "--policy", str(pinned_dir / "policy.json"), "--policy-sha256", vp["trust_policy_sha256"],
            "--archive-sha256", pins["archive_sha256"], "--tree-sha256", pins["tree_digest_pin"],
            "--source-revision", pins["source_revision"]]  # fmt: skip
    if a.allow_unaccepted:
        inst.append("--allow-unaccepted")
    r = C.run(inst, env={**os.environ, **credentials})  # the only process that receives the token
    if r.returncode:
        return finish(1, (r.stdout + r.stderr).strip()[-400:])
    env = {**os.environ, "DEV_PLATFORM_STORE": str(work / "store"),
           "PYTHONPATH": str(work / "store" / ver / "src")}  # fmt: skip
    dp = [sys.executable, "-m", "dev_platform"]
    common = ["--project", str(cd), "--cache", str(work / "cache")]

    def step(name: str, argv: list[str]) -> tuple[int, str]:
        r = C.run(argv, env=env, cwd=str(work))
        rec["steps"][name] = r.returncode
        return r.returncode, (r.stdout + r.stderr).strip()

    code, out = step("update", [*dp, "deps", "update", "--write", *a.package, *common])
    if code:
        return finish(1, f"deps update failed:\n{out[-2000:]}")
    moved = [line.strip() for line in out.splitlines() if " -> " in line]
    rec["moved"] = moved
    code, out = step("verify", [*dp, "deps", "verify", "--project", str(cd)])
    if code:
        return finish(1, f"deps verify failed:\n{out[-2000:]}")
    if (cd / "MODULE.bazel").is_file():
        code, out = step(
            "bazel_lock",
            [
                *dp,
                "bazel",
                "--project",
                str(cd),
                "--cache",
                str(work / "cache"),
                "--output-user-root",
                str(work / "bazel-root"),
                "lock",
            ],
        )
        if code:
            return finish(1, f"dev-platform bazel lock failed:\n{out[-2000:]}")
    code, out = step(
        "audit", [*dp, "deps", "audit", "--project", str(cd), "--record", str(report / "audit.json")]
    )
    rec["audit_clean"] = code == 0
    audit_lines = [line for line in out.splitlines() if line.strip()]
    lines = [
        f"Dependency update with dev-platform {ver} (`deps update --write"
        + ("".join(f" {p}" for p in a.package))
        + "`).",
        "",
        f"**{len(moved)} package(s) moved.**"
        if moved
        else "**Nothing moved:** every locked version is the newest that satisfies its declaration.",
        "",
        *(f"- `{m}`" for m in moved),
        "",
        "**Audit of the new lock** (`deps audit`; a finding stays until the lock no longer holds the version):",
        "",
        "```",
        *audit_lines[-60:],
        "```",
    ]
    (report / "summary.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return finish(0)


if __name__ == "__main__":
    sys.exit(main())
