#!/usr/bin/env python3
"""Run fixtures-real/polyglot on the combined profile by REAL execution, and record what happened (ADR 0035).

One project, one `dev-platform bazel test //...`: Rust, a PyO3 module on the selected CPython, TypeScript and
Vitest on the selected Node.js line and on every other pinned line, a Rust Node.js addon, and Kani, TLA+ (TLC and
Apalache), Verus, Charon, Aeneas and Lean. Then both Linux targets (zig links the one this host cannot), the
images, the dependency audit, and the negatives, each of which must fail for its stated reason. The package
manager negative runs last, in its own output root: a run in which npm was attempted leaves that root
unverifiable by design.

    python tools/polyglot_fixture.py --out polyglot-evidence.json [--work DIR] [--no-audit]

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
PROFILE = "rust-python-node-verify-bazel-9.3"
# tests every positive run must pass: a test silently dropped from the fixture fails the evidence
#   rs 1, ext 1, web: test 1 + matrix 3 + native_test 4, proofs: kani 2, tla 3, verus 2, extract 1, lean 1
POSITIVE_TESTS = 19
# ELF e_machine of what a Linux configuration must produce
LINUX = {"dp-linux-x86_64": 62, "dp-linux-aarch64": 183}
CROSS_TARGETS = ["//rs:digest_tool", "//ext:fastmath", "//ext:wheel", "//web:native"]


def run_dp(args: list[str], cwd: Path = ROOT) -> tuple[int, str]:
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    start = time.monotonic()
    r = subprocess.run(
        [sys.executable, "-m", "dev_platform", *args], cwd=cwd, env=env, text=True, capture_output=True
    )
    sys.stderr.write(f"[{time.monotonic() - start:7.1f}s] exit {r.returncode}: {' '.join(args[:6])} ...\n")
    return r.returncode, r.stdout + r.stderr


def tail(text: str, n: int = 40) -> str:
    return "\n".join(text.strip().splitlines()[-n:])


def elf_machine(path: Path) -> int | None:
    head = path.read_bytes()[:20]
    return int.from_bytes(head[18:20], "little") if head[:4] == b"\x7fELF" else None


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--work", type=Path, help="scratch directory outside the checkout")
    ap.add_argument("--bazel", default="bazel", help="the Bazelisk launcher (default: bazel on PATH)")
    ap.add_argument("--no-audit", action="store_true", help="skip `deps audit` (it asks OSV and the indexes)")
    a = ap.parse_args()
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "dev-platform"
    work = (a.work or cache / "polyglot-fixture").resolve()
    if work == ROOT or ROOT in work.parents:
        raise SystemExit("--work must be outside the checkout (ADR 0027)")
    project = work / "fixture"
    shutil.rmtree(project, ignore_errors=True)
    for d in (work / "root", work / "root-pm", work / "cache" / "bazel" / "cargo-tripwire"):
        if d.exists():
            subprocess.run(["chmod", "-R", "u+w", str(d)], check=False)
            shutil.rmtree(d)
    shutil.copytree(ROOT / "fixtures-real" / "polyglot", project)
    manifest = str(ROOT / "toolchains" / "manifest.json")
    flags = ["--symlink_prefix=/", "--test_output=errors"]
    ev: dict = {
        "schema": "dev-platform.polyglot-fixture/v1",
        "profile": PROFILE,
        "host": {"system": platform.system(), "machine": platform.machine(), "release": platform.release()},
        "claims": "implementation evidence on this host; not qualification",
        "steps": [],
    }
    ok = True

    def add(step: dict, out: str) -> dict:
        nonlocal ok
        if not step["passed"]:
            step["output"] = tail(out)
        ok = ok and step["passed"]
        ev["steps"].append(step)
        return step

    def bazel(name: str, args: list[str], root: str = "root", expect_ok: bool = True, pattern: str | None = None,
              tests: int | None = None, audit: bool = False) -> tuple[dict, str]:  # fmt: skip
        record = work / f"record-{len(ev['steps'])}.json"
        code, out = run_dp(
            ["bazel", "--project", str(project), "--manifest", manifest, "--bazel", a.bazel,
             "--cache", str(work / "cache"), "--output-user-root", str(work / root),
             "--repository-cache", str(work / "repository-cache"), "--record", str(record),
             *(["--audit"] if audit else []), *args]
        )  # fmt: skip
        rec = json.loads(record.read_text()) if record.exists() else {}
        attempts = [
            {"tool": Path(c.get("tool") or "").name, "args": c.get("args")}
            for c in (rec.get("package_manager_invocations") or []) + (rec.get("cargo_invocations") or [])
        ]
        s = {"name": name, "command": args, "exit": code, "verified": rec.get("verified"),
             "selection": rec.get("selection"), "package_manager_attempts": attempts}  # fmt: skip
        if expect_ok:
            s["tests_passed"] = len(re.findall(r" PASSED in ", out))
            s["tests_expected"] = tests
            s["passed"] = code == 0 and not attempts and (tests is None or s["tests_passed"] == tests)
        else:
            s["matched"] = bool(pattern and re.search(pattern, out))
            s["passed"] = code != 0 and s["matched"]
        return add(s, out), out

    def plain(name: str, args: list[str], expect_ok: bool = True, pattern: str | None = None) -> str:
        code, out = run_dp(args)
        s = {"name": name, "command": args, "exit": code}
        if expect_ok:
            s["passed"] = code == 0
        else:
            s["matched"] = bool(pattern and re.search(pattern, out))
            s["passed"] = code != 0 and s["matched"]
        add(s, out)
        return out

    # ---- the project as committed
    plain(
        "the lock is the declarations' lock (offline)",
        ["deps", "verify", "--project", str(project), "--manifest", manifest],
    )
    plain("no project-defined rule, toolchain or extension", ["authority", "--project", str(project)])
    step, _ = bazel("positive: every test, every language and verifier", ["test", *flags, "//..."],
                    tests=POSITIVE_TESTS, audit=True)  # fmt: skip
    sel = step.get("selection") or {}
    step["passed"] = (
        step["passed"]
        and step["verified"] is True
        and str(sel.get("node")) == "22"
        and str(sel.get("python", "")).startswith("3.14.")
    )
    ok = ok and step["passed"]

    # ---- both Linux targets from this host: zig links the one the host cannot
    for config, machine in LINUX.items():
        step, _ = bazel(f"linux: {config}", ["build", *flags, f"--config={config}", *CROSS_TARGETS])
        _, out = bazel(f"linux: {config}: what was built",
                       ["cquery", "--symlink_prefix=/", f"--config={config}", "--output=files",
                        f"set({' '.join(CROSS_TARGETS)})"])  # fmt: skip
        files = [
            line
            for line in out.splitlines()
            if line.startswith("bazel-out/") and line.endswith((".so", ".node", "digest_tool"))
        ]
        arch = "x86_64" if machine == 62 else "aarch64"
        wheels = [line for line in out.splitlines() if line.endswith(f"-manylinux_2_28_{arch}.whl")]
        info = subprocess.run([a.bazel, f"--output_user_root={work / 'root'}", "info", "execution_root"],
                              cwd=project, capture_output=True, text=True).stdout.strip()  # fmt: skip
        found = {f: elf_machine(Path(info) / f) for f in files if (Path(info) / f).is_file()}
        last = ev["steps"][-1]
        last["elf_machine"] = found
        last["wheels"] = [w.rsplit("/", 1)[-1] for w in wheels]
        last["passed"] = (
            last["passed"] and len(found) >= 3 and set(found.values()) == {machine} and len(wheels) == 1
        )
        ok = ok and last["passed"]

    # ---- images for both architectures, from a base named by digest
    bazel("images: linux/amd64 and linux/arm64", ["build", *flags, "//image/..."])

    # ---- every ecosystem of the lock is audited
    if not a.no_audit:
        record = work / "audit.json"
        out = plain("deps audit: crates, Python distributions and npm packages",
                    ["deps", "audit", "--project", str(project), "--manifest", manifest, "--record", str(record)])  # fmt: skip
        if record.exists():
            counts = json.loads(record.read_text())["components"]
            ev["steps"][-1]["components"] = counts
            ev["steps"][-1]["passed"] = ev["steps"][-1]["passed"] and all(
                counts.get(e) for e in ("crates.io", "PyPI", "npm")
            )
            ok = ok and ev["steps"][-1]["passed"]
        # the control: a lock that pins a release with published advisories in each ecosystem is reported in each
        plain(
            "negative: deps audit on known-vulnerable pins",
            ["deps", "audit", "--project", str(project / "known-vulnerable")],
            expect_ok=False,
            pattern=r"(?s)FINDING: PyPI requests 2\.19\.0.*FINDING: crates\.io time 0\.1\.43.*FINDING: npm lodash 4\.17\.15",
        )

    # ---- negatives
    toml = project / "dependencies.toml"
    text = toml.read_text()
    toml.write_text(text.replace('node = "22"', 'node = "18"'))
    bazel("negative: a Node.js line the release does not pin", ["build", *flags, "//rs:digest"], expect_ok=False,
          pattern=r"this profile pins Node\.js")  # fmt: skip
    toml.write_text(text.replace('python = "3.14"', 'python = "3.12"'))
    bazel("negative: a CPython the release does not pin", ["build", *flags, "//rs:digest"], expect_ok=False,
          pattern=r"this profile pins CPython")  # fmt: skip
    toml.write_text(text)

    lock = project / "dependencies.lock"
    locked = lock.read_text()
    doc = json.loads(locked)
    pkg = doc["npm"]["directories"]["web"]["packages"][0]
    pkg["tarball"] = "https://example.invalid/" + pkg["tarball"].rsplit("/", 1)[-1]
    lock.write_text(json.dumps(doc, indent=2) + "\n")
    bazel("negative: an npm package from outside the registry", ["build", *flags, "//web:dist"], expect_ok=False,
          pattern=r"dependencies\.lock|registry")  # fmt: skip
    lock.write_text(locked)

    pkg_json = project / "web" / "package.json"
    declared = pkg_json.read_text()
    pkg_json.write_text(declared.replace('"semver"', '"left-pad": "^1.3.0",\n    "semver"', 1))
    bazel("negative: package.json changed without a new lock", ["build", *flags, "//web:dist"], expect_ok=False,
          pattern=r"dependencies\.lock")  # fmt: skip
    pkg_json.write_text(declared)

    module = project / "MODULE.bazel"
    declared = module.read_text()
    tagged = re.sub(r'    digest = "sha256:[0-9a-f]{64}",\n', '    tag = "latest",\n', declared)
    module.write_text(tagged)
    bazel("negative: a base image named by tag", ["build", *flags, "//image/..."], expect_ok=False,
          pattern=r"must name its image by")  # fmt: skip
    module.write_text(declared)

    step, _ = bazel("negative: an action that runs npm", ["build", *flags, "//web:npm_attempt"], root="root-pm",
                    expect_ok=False, pattern=r"npm was invoked in this run")  # fmt: skip
    step["passed"] = (
        step["passed"]
        and step["verified"] is False
        and any(x["tool"] == "npm" for x in step["package_manager_attempts"])
    )
    ok = ok and step["passed"]

    ev["passed"] = ok
    a.out.write_text(json.dumps(ev, indent=2) + "\n")
    print(json.dumps({"passed": ok, "steps": [(s["name"], s["passed"]) for s in ev["steps"]]}, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
