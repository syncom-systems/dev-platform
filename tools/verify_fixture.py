#!/usr/bin/env python3
"""Run the verification toolchains of the verify profile on fixtures-real/verify, by REAL execution, and record
what happened: every positive target through the launcher (`dev-platform bazel test //...`), optionally the
Lean check of Aeneas's models (`--models`: builds Aeneas's library and the Mathlib it needs), then each negative,
which must fail for its stated reason. The Cargo negative runs last, in its own output root: a run in which Cargo
was attempted leaves that output root unverifiable by design.

    python tools/verify_fixture.py --out verify-evidence.json [--models also|only]

This is implementation evidence on the host it runs on. It is not qualification: qualification is independent,
in dev-platform-qualification-fixture, against a release.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROFILE = "rust-aarch64-none-verify-bazel-9.3"

# Lean's error for an `import all` of a module whose private parts it was not given
_PRIVATE = r"missing data file for module Sealed\.Counter"
# the consumer check on a client that takes a counter apart
_REJECTED = r"consumer: REJECTED Sealed\.peeked uses Sealed\.Counter\.casesOn"
# (name, bazel command, target, what the output must say)
NEGATIVES = [
    ("lean sorry", "build", "//leanbad:sorry", r"declaration uses [`']sorry"),
    # Lean's own error for a module it cannot find (not the progress line naming the module)
    (
        "lean undeclared import",
        "build",
        "//leanbad:undeclared",
        r"unknown module prefix 'Bad'|object file \S+ of module Bad\.Clean does not exist",
    ),
    ("lean option weakening the check", "build", "//leanbad:weak_options", r"warningAsError is not allowed"),
    ("lean importing Lake", "build", "//leanbad:lake", r"unknown module prefix 'Lake'"),
    ("lean reaching the network", "build", "//leanbad:network", r"no network while checking"),
    ("golden file differs", "test", "//lean:audit_wrong_golden", r"the report differs from its golden file"),
    ("proof gate: a defect", "test", "//leangate:defect_undeclared", r"declaration: Spec\.cheat is axiom"),
    (
        "lean report reading an undeclared file",
        "build",
        "//lean:names_undeclared",
        r"no such file or directory",
    ),
    (
        "proof gate: a sound suite declared defective",
        "test",
        "//leangate:sound_declared_defective",
        r"not refused for the expected reasons",
    ),
    (
        "proof gate: nothing is recorded for a refused suite",
        "run",
        "//leangate:defect_undeclared_record",
        r"nothing recorded: the suite has problems no record can answer",
    ),
    (
        "lean replay of an unchecked proof",
        "build",
        "//leangate:kernel_bypass_replay",
        r"declaration type mismatch",
    ),
    ("sealed lean library: a private import", "build", "//leansealed:ungranted", _PRIVATE),
    ("sealed lean library: a private import, Lean 4.31", "build", "//leansealed:ungranted_4_31", _PRIVATE),
    (
        "sealed lean library: read in full unsaid",
        "build",
        "//leansealed:outside_unsaid",
        r"name the dependency in unsealed_deps",
    ),
    ("sealed lean library: a sorry above it", "build", "//leansealed:unproved", r"declaration uses `sorry`"),
    ("sealed lean library: a rejected client", "build", "//leansealed:peek", _REJECTED),
    ("sealed lean library: a rejected client, replayed", "build", "//leansealed:peek_replay", _REJECTED),
    (
        "sealed lean library: a control that expects too much",
        "build",
        "//leansealed:peek_control_wrong",
        r"did not reject this negative control for exactly: Sealed\.honest Sealed\.peeked",
    ),
    (
        "lean test: a control that Lean accepts",
        "test",
        "//leansealed:control_accepted_test",
        r"Lean accepted the file; it must reject it",
    ),
    (
        "lean test: a control refused for another reason",
        "test",
        "//leansealed:control_other_reason_test",
        r"Lean did not print: Unknown constant",
    ),
    (
        "lean test: a refused file",
        "test",
        "//leansealed:refused_test",
        r"Lean rejected the file; it must accept it",
    ),
    (
        "lean test: evaluation without the compiled code",
        "test",
        "//leansealed:evaluates_unsaid_test",
        r"Lean rejected the file; it must accept it",
    ),
    ("charon user sysroot", "build", "//extract:own_sysroot", r"the sysroot is the release's"),
]
# a proof of a sealed module, and another of the same statement from the same axioms
RESEALED = ("value_zero : value zero = 0 := by simp [", "value_zero : value zero = 0 := by simp only [")
# tests every positive run must pass: a test silently dropped from the fixture fails the evidence
POSITIVE_TESTS = 13
# the proof gate on each of its suites, accepted and defective (manual: not in //...)
GATE_SUITES = 30
# Aeneas's models type-checked against Aeneas's library (and Mathlib), a proof over one, and its axiom audit
MODEL_TARGETS = [
    "//extract:money_check",
    "//extract:user_check",
    "//extract:arith_proofs",
    "//extract:arith_audit_test",
    # Lake's library as a declared dependency, directly and through a package module that imports it
    "//extract:uses_lake",
]
MODEL_NEGATIVES = [
    ("a false theorem about a model", "build", "//extract:arith_false", r"unsolved goals"),
]
CARGO_NEGATIVE = ("cargo on charon's nightly", "build", "//extract:tw_llbc", r"Cargo was invoked in this run")


def launcher(
    work: Path, project: Path, root: str, record: Path, args: list[str], bazel: str
) -> tuple[int, str]:
    argv = [
        sys.executable, "-m", "dev_platform", "bazel", "--project", str(project),
        "--manifest", str(ROOT / "toolchains" / "manifest.json"), "--bazel", bazel,
        "--cache", str(work / "cache"), "--output-user-root", str(work / root),
        "--repository-cache", str(work / "repository-cache"), "--record", str(record), *args,
    ]  # fmt: skip
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    start = time.monotonic()
    r = subprocess.run(argv, cwd=ROOT, env=env, text=True, capture_output=True)
    out = r.stdout + r.stderr
    sys.stderr.write(f"[{time.monotonic() - start:7.1f}s] exit {r.returncode}: {' '.join(args)}\n")
    return r.returncode, out


def summary(record: Path) -> dict:
    if not record.exists():
        return {"record": None}
    rec = json.loads(record.read_text())
    return {
        "verified": rec.get("verified"),
        "cargo_invocations": [
            {"tool": Path(c.get("tool", "")).name, "args": c.get("args")}
            for c in rec.get("cargo_invocations") or []
        ],
    }


def tail(text: str, n: int = 40) -> str:
    return "\n".join(text.strip().splitlines()[-n:])


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument(
        "--work", type=Path, help="scratch directory outside the checkout (default: in the platform cache)"
    )
    ap.add_argument("--bazel", default="bazel", help="the Bazelisk launcher (default: bazel on PATH)")
    ap.add_argument(
        "--models",
        choices=["no", "also", "only"],
        default="no",
        help="check Aeneas's models with Lean: this builds Aeneas's library and the Mathlib it needs (slow)",
    )
    ap.add_argument("--jobs", type=int, help="Bazel's --jobs (Mathlib modules take gigabytes of memory each)")
    a = ap.parse_args()
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "dev-platform"
    work = (a.work or cache / "verify-fixture").resolve()
    if work == ROOT or ROOT in work.parents:
        raise SystemExit("--work must be outside the checkout (ADR 0027)")
    project = work / "fixture"
    shutil.rmtree(project, ignore_errors=True)
    # every run starts from fresh output roots and no Cargo ledger: Bazel leaves its outputs read-only, and a root
    # an earlier Cargo negative poisoned stays refused until both are gone
    for d in (work / "root", work / "root-cargo", work / "cache" / "bazel" / "cargo-tripwire"):
        if d.exists():
            subprocess.run(["chmod", "-R", "u+w", str(d)], check=False)
            shutil.rmtree(d)
    shutil.copytree(ROOT / "fixtures-real" / "verify", project)
    flags = ["--symlink_prefix=/", "--test_output=errors", *([f"--jobs={a.jobs}"] if a.jobs else [])]
    ev: dict = {
        "schema": "dev-platform.verify-fixture/v1",
        "profile": PROFILE,
        "host": {"system": platform.system(), "machine": platform.machine(), "release": platform.release()},
        "claims": "implementation evidence on this host; not qualification",
        "steps": [],
    }
    ok = True
    last_output = ""

    def step(
        name: str,
        args: list[str],
        root: str,
        expect_ok: bool,
        pattern: str | None = None,
        tests: int | None = None,
    ) -> None:
        nonlocal ok, last_output
        record = work / f"record-{len(ev['steps'])}.json"
        code, out = launcher(work, project, root, record, args, a.bazel)
        last_output = out
        s = {"name": name, "command": args, "exit": code, **summary(record)}
        if expect_ok:
            s["tests_passed"] = len(re.findall(r" PASSED in ", out))
            s["tests_expected"] = tests
            counted = tests is None or s["tests_passed"] == tests
            s["passed"] = code == 0 and not s.get("cargo_invocations") and counted
        else:
            s["matched"] = bool(pattern and re.search(pattern, out))
            s["passed"] = code != 0 and s["matched"]
        if not s["passed"]:
            s["output"] = tail(out)
        ok = ok and s["passed"]
        ev["steps"].append(s)

    if a.models != "only":
        step("positive: every test", ["test", *flags, "//..."], "root", True, tests=POSITIVE_TESTS)
        suites = ["test", *flags, "//leangate:suites"]
        step("positive: every suite of the proof gate", suites, "root", True, tests=GATE_SUITES)
        names = ["test", *flags, "//lean:names_test"]
        step("positive: a lean report reads its declared file", names, "root", True, tests=1)
        other = ["test", *flags, "//leangate:other_rules"]
        step("positive: module-system code evaluated, and replayed", other, "root", True, tests=4)
        sealed = ["test", *flags, "//leansealed:sealed"]
        step("positive: sealed lean libraries, and replayed", sealed, "root", True, tests=4)
        controls = ["//leansealed:peek_control", "//leansealed:peek_control_4_31"]
        guarded = ["test", *flags, "//leansealed:guarded_clients", *controls]
        step("positive: a library that carries a consumer check", guarded, "root", True, tests=2)
        checks = ["test", *flags, "//leansealed:checks"]
        step("positive: files that lean must accept or refuse", checks, "root", True, tests=6)
        # another proof in a sealed module: that module is checked again, and nothing that imports it
        source = project / "leansealed" / "Sealed" / "Counter.lean"
        text = source.read_text()
        source.write_text(text.replace(*RESEALED))
        clients = ["//leansealed:client", "//leansealed:client_4_31"]
        step("positive: a private change", ["build", *flags, "--subcommands", *clients], "root", True)
        checked = sorted(set(re.findall(r"action 'Checking Lean module (\S+) \(Lean (\S+)\)'", last_output)))
        ev["steps"][-1]["checked"] = [" ".join(c) for c in checked]
        ev["steps"][-1]["passed"] &= [m for m, _ in checked] == ["Sealed.Counter"] * 2
        ok = ok and ev["steps"][-1]["passed"]
        source.write_text(text)
    if a.models != "no":
        step(
            "models checked by Lean, a proof over one, its axioms",
            ["test", *flags, *MODEL_TARGETS],
            "root",
            True,
            tests=1,  # arith_audit_test; the other targets are builds
        )
        for name, cmd, target, pattern in MODEL_NEGATIVES:
            step(f"negative: {name}", [cmd, *flags, target], "root", False, pattern)
    if a.models != "only":
        for name, cmd, target, pattern in NEGATIVES:
            step(f"negative: {name}", [cmd, *flags, target], "root", False, pattern)
            if target == "//leanbad:network":
                # the control: the same probe outside the sandbox reaches the network, so the negative's failure
                # is the sandbox's doing, not a host without network
                probe = ["/usr/bin/curl", "-sS", "-m", "20", "-o", "/dev/null", "https://github.com"]
                control = subprocess.run(probe, capture_output=True, text=True).returncode == 0
                ev["steps"][-1]["control_network_reachable"] = control
                ev["steps"][-1]["passed"] = ev["steps"][-1]["passed"] and control
                ok = ok and control
        name, cmd, target, pattern = CARGO_NEGATIVE
        step(f"negative: {name}", [cmd, *flags, target], "root-cargo", False, pattern)
        cargo = ev["steps"][-1]
        # both stubs record the build script's attempts: the nightly toolchain's $CARGO and the one first on PATH
        cargo["passed"] = cargo["passed"] and len(cargo.get("cargo_invocations") or []) >= 2
        ok = ok and cargo["passed"]
    ev["passed"] = ok
    a.out.write_text(json.dumps(ev, indent=2) + "\n")
    print(json.dumps({"passed": ok, "steps": [(s["name"], s["passed"]) for s in ev["steps"]]}, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
