#!/usr/bin/env python3
"""Qualify a toolchain profile by REAL execution.

A profile is only claimed supported when this passes on the platforms it claims: it builds and
installs a release from this checkout (the operator code path), runs the real build system and
compiler on a real fixture under that profile at the `full` stage on a clean git tree, and requires
a certified result. No tool is emulated. Synthetic consumer tests (tests/test_compat.py) exercise
the adoption contract only and are NOT evidence of qualification.

    python tools/qualify.py --fixture fixtures-real/rust-bazel --profile rust-bazel --out qual.json

Environment: the profile's tools must already be realized and on PATH (tools/setup_env.py).
Exit status 0 only when the result is certified.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Outside the checkout (ADR 0027): the built release that runs the checks is not the checkout's own code, so it
# may not write into the checkout; the platform's own cache directory is where its output belongs.
WORK = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "dev-platform" / "qualify"


def rmtree(path: Path) -> None:
    """Remove a tree that may contain read-only (frozen) directories."""
    for dirpath, dirnames, _ in os.walk(path):
        for d in dirnames:
            os.chmod(Path(dirpath) / d, 0o700)
    if path.exists():
        os.chmod(path, 0o700)
    shutil.rmtree(path, ignore_errors=True)


def run(argv, cwd, env, check=True):
    r = subprocess.run(argv, cwd=cwd, env=env, text=True, capture_output=True)
    if check and r.returncode != 0:
        sys.stderr.write(r.stdout + r.stderr)
        raise SystemExit(f"command failed ({r.returncode}): {' '.join(map(str, argv))}")
    return r


def make_store(env: dict, store: Path) -> str:
    m = re.search(r'^__version__ = "([^"]+)"', (ROOT / "src/dev_platform/__init__.py").read_text(), re.M)
    assert m
    version = m.group(1)
    out = WORK / "release"
    for d in (out, store):
        rmtree(d)
    py = [sys.executable, "-m", "dev_platform"]
    run(
        [*py, "release", "build", "--version", version, "--out", str(out), "--src", str(ROOT / "src")],
        ROOT,
        env,
    )
    arc = WORK / "release.tar.gz"
    packed = run([*py, "release", "pack", str(out / version), "--out", str(arc)], ROOT, env).stdout
    m = re.search(r"sha256 = (\w+)", packed)
    assert m
    sha = m.group(1)
    run([*py, "release", "install", str(arc), "--archive-sha256", sha, "--store", str(store)], ROOT, env)
    return version


def _sub(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text, f"{path}: {old!r} not found"
    path.write_text(text.replace(old, new, 1))


def _lock_tamper_of(module: str):
    def tamper(c: Path) -> None:
        lock = json.loads((c / "MODULE.bazel.lock").read_text())
        hit = [k for k in lock["registryFileHashes"] if f"/{module}/" in k and k.endswith("source.json")]
        # an overridden platform module has no registry entry: tamper with every registry hash the lock holds
        hit = hit or list(lock["registryFileHashes"])
        assert hit, "the lock records no registry file"
        for k in hit:
            lock["registryFileHashes"][k] = "0" * 64
        (c / "MODULE.bazel.lock").write_text(json.dumps(lock, indent=2))

    return tamper


_lock_tamper = _lock_tamper_of("rules_rust")


def _bazel_cases(other_bazel: str, rust: str, other_rust: str, dep: str, dep_version: str) -> list:
    """`dep` must NOT already be in the resolved graph (rules_rust 0.74 already pulls abseil-cpp)."""
    return [
        ("resolved graph tampered", _lock_tamper, "environment"),
        ("undeclared module change (lockfile_mode=error)", lambda c: _sub(c / "MODULE.bazel", 'module(name = "rust_demo", version = "0.1.0")', 'module(name = "rust_demo", version = "0.1.0")\nbazel_dep(name = "' + dep + '", version = "' + dep_version + '")'), "check"),
        ("declared bazel version differs", lambda c: (c / ".bazelversion").write_text(other_bazel + "\n"), "environment"),
        ("declared rust version differs", lambda c: _sub(c / "MODULE.bazel", rust, other_rust), "environment"),
        ("failing test", lambda c: _sub(c / "src/lib.rs", "assert_eq!(super::add(2, 3), 5)", "assert_eq!(super::add(2, 3), 6)"), "check"),
    ]  # fmt: skip


# profile -> [(name, mutation, what must be true afterwards)]. Each must end NOT certified.
NEGATIVE = {
    "rust-bazel": None,  # built by _bazel_cases below
    "python": [
        ("failing test", lambda c: _sub(c / "app.py", "a + b", "a - b"), "check"),
    ],
}  # fmt: skip


def _append(path_in_consumer: str, text: str):
    def mutate(c: Path) -> None:
        with open(c / path_in_consumer, "a") as f:
            f.write(text)

    return mutate


def _write(path_in_consumer: str, text: str):
    def mutate(c: Path) -> None:
        (c / path_in_consumer).write_text(text)

    return mutate


def _retarget(rel: str, pattern: str, repl: str):
    def mutate(c: Path) -> None:
        text = (c / rel).read_text()
        new, n = re.subn(pattern, repl, text, count=1)
        assert n == 1, f"{rel}: {pattern!r} not found"
        (c / rel).write_text(new)

    return mutate


BASELINE = {
    "rust-bazel-9.3": (True, False),
    "python-ty-bazel-9.3": (False, True),
    "rust-python-ty-bazel-9.3": (True, True),
    "rust-aarch64-none-bazel-9.3": (True, False),
    "rust-python-ty-aarch64-none-bazel-9.3": (True, True),
}
BASELINE_TARGETS = {
    "rust-aarch64-none-bazel-9.3": ("aarch64-unknown-none-softfloat",),
    "rust-python-ty-aarch64-none-bazel-9.3": ("aarch64-unknown-none-softfloat",),
}


def _launcher_cases(rust: bool, python: bool) -> list:
    """Profiles with a `bazel` section are delivered by the launcher (ADR 0028): each of these changes to the
    project must end in a run that is not verified. (name, mutation, launcher command)."""
    cases = [
        ("undeclared module change (lockfile_mode=error)", lambda c: _append("MODULE.bazel", 'bazel_dep(name = "yaml-cpp", version = "0.8.0")\n')(c), "test"),
        ("project rc replaces a platform module", _write(".bazelrc", "common --override_module=rules_rust=/tmp/elsewhere\n"), "test"),
        ("project rc registers its own toolchain", _write(".bazelrc", "common --extra_toolchains=//:mine\n"), "test"),
        ("project rc sets a Cargo variable", _write(".bazelrc", "build --repo_env=CARGO=/usr/bin/cargo\n"), "test"),
        ("action runs uv (PATH stub)", _append("pylib/BUILD.bazel" if python else "rs/BUILD.bazel", 'genrule(name = "g_uv", outs = ["g_uv.txt"], cmd = "uv pip install x && touch $@")\n'), "test"),
        ("action runs python -m pip (audit)", _append("pylib/BUILD.bazel" if python else "rs/BUILD.bazel", 'genrule(name = "g_pip", outs = ["g_pip.txt"], cmd = "echo python3 -m pip install x > $@")\n'), "test"),
        ("project rc sets a pip variable", _write(".bazelrc", "build --repo_env=PIP_INDEX_URL=https://example.invalid/simple\n"), "test"),
    ]  # fmt: skip
    if rust:
        cases += [
            ("resolved graph tampered (rules_rust)", _lock_tamper_of("rules_rust"), "test"),
            ("second Rust toolchain declared", _append("MODULE.bazel", 'rust = use_extension("@rules_rust//rust:extensions.bzl", "rust")\nrust.toolchain(versions = ["1.80.0"])\n'), "test"),
            ("failing Rust test", lambda c: _sub(c / "rs/src/lib.rs", "assert_eq!(super::add(2, 3), 5)", "assert_eq!(super::add(2, 3), 6)"), "test"),
            ("Rust lint finding", _append("rs/src/lib.rs", "pub fn lint(a: i32) -> i32 {\n    return a;\n}\n"), "lint"),
            ("Rust formatting finding", _append("rs/src/lib.rs", "pub fn ugly( a:i32 )->i32{a}\n"), "lint"),
        ]  # fmt: skip
    if rust and not python:
        cases += [
            ("overlay replaces a file that is not a source", lambda c: _sub(c / "facts/BUILD.bazel", '"src/lib.rs": ":subtracts_lib"', '"src/gone.rs": ":subtracts_lib"'), "test"),
            ("compile facts for a platform that is not named", lambda c: _sub(c / "facts/BUILD.bazel", '    platform = ":optimized",\n', ""), "test"),
        ]  # fmt: skip
    if python:
        cases += [
            ("resolved graph tampered (rules_python)", _lock_tamper_of("rules_python"), "test"),
            ("second Python runtime declared", _append("MODULE.bazel", 'python = use_extension("@rules_python//python/extensions:python.bzl", "python")\npython.toolchain(python_version = "3.11")\n'), "test"),
            ("failing Python test", lambda c: _sub(c / "pylib/lib.py", "a + b", "a - b"), "test"),
            ("Python lint finding", _append("pylib/lib.py", "\nimport os\n"), "lint"),
            ("Python type error", _append("pylib/lib.py", "\n\ndef bad() -> int:\n    return 'x'\n"), "lint"),
            ("project uv.configure", _append("MODULE.bazel", 'uv = use_extension("@rules_python//python/uv:uv.bzl", "uv")\nuv.configure(version = "0.13.5")\n'), "test"),
            ("project pip.parse", _append("MODULE.bazel", 'pip = use_extension("@rules_python//python/extensions:pip.bzl", "pip")\npip.parse(hub_name = "mine", python_version = "3.15.1", requirements_lock = "//:r.txt")\n'), "test"),
        ]  # fmt: skip
    return cases


NEGATIVE["rust-bazel"] = _bazel_cases("8.4.1", "1.85.0", "1.84.0", "abseil-cpp", "20250127.1")
NEGATIVE["rust-bazel-9"] = _bazel_cases("9.1.0", "1.99.1", "1.99.0", "yaml-cpp", "0.8.0")


def commit_all(consumer: Path, genv: dict, msg: str) -> None:
    run(["git", "add", "-A"], consumer, genv)
    run(["git", "commit", "-qm", msg, "--allow-empty"], consumer, genv)


def negative_cases(profile: str, consumer: Path, genv: dict, env: dict, py: list) -> list[dict]:
    out = []
    for name, mutate, kind in NEGATIVE.get(profile, []):
        mutate(consumer)
        commit_all(consumer, genv, name)
        res = consumer.parent / f"{profile}.negative.json"
        run(
            [*py, "check", "--project", str(consumer), "--stage", "full", "--result", str(res)],
            ROOT,
            env,
            check=False,
        )
        doc = json.loads(res.read_text())
        bad_env = doc["environment"]["conformant"] is not True
        bad_check = any(c["state"] != "verified" for c in doc["checks"])
        ok = not doc["certification"]["certified"] and (bad_env if kind == "environment" else bad_check)
        out.append({"case": name, "rejected": ok, "blockers": doc["certification"]["blockers"]})
        run(["git", "reset", "-q", "--hard", "HEAD~1"], consumer, genv)
    return out


def _ar_members(path: Path) -> dict[str, bytes]:
    """Members of a GNU ar archive (an rlib is one)."""
    data = path.read_bytes()
    assert data[:8] == b"!<arch>\n", f"{path} is not an ar archive"
    out, pos = {}, 8
    while pos + 60 <= len(data):
        name = data[pos : pos + 16].decode().strip().rstrip("/")
        size = int(data[pos + 48 : pos + 58].decode().strip())
        out[name] = data[pos + 60 : pos + 60 + size]
        pos += 60 + size + (size & 1)
    return out


def launcher(consumer: Path, profile: str, env: dict, command: str, args: list[str], tag: str,
             root: str = "root", extra_env: dict | None = None, opts: tuple = ()) -> tuple[int, dict, str]:  # fmt: skip
    """`dev-platform bazel` (ADR 0028) in `consumer` with its own output root: (exit, run record, output)."""
    record = WORK / "records" / f"{profile}.{tag}.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.unlink(missing_ok=True)
    argv = [sys.executable, "-m", "dev_platform", "bazel", "--project", str(consumer), "--profile", profile,
            "--manifest", str(ROOT / "toolchains" / "manifest.json"), "--cache", str(WORK / "cache"),
            "--output-user-root", str(WORK / root), "--repository-cache", str(WORK / "repository-cache"),
            "--record", str(record), *opts, command, *args]  # fmt: skip
    r = run(argv, ROOT, {**env, **(extra_env or {})}, check=False)
    rec = (
        json.loads(record.read_text()) if record.is_file() else {"verified": False, "problems": ["no record"]}
    )
    return r.returncode, rec, r.stdout + r.stderr


def launcher_positive(consumer: Path, profile: str, env: dict, rust: bool, python: bool) -> dict:
    """The project updates its own lock, then test and lint through the launcher: every run is verified, no
    Cargo, pip or uv was invoked, and nothing was written into the project but its lock."""
    steps: dict = {}
    lock = launcher(consumer, profile, env, "lock", [], "lock")
    steps["lock"] = lock[:2]
    if lock[0]:
        sys.stderr.write(lock[2][-3000:])
    before = {p.relative_to(consumer).as_posix() for p in consumer.rglob("*") if p.is_file()}
    for name, command, args in (
        ("test", "test", ["--test_output=errors", "//..."]),
        ("lint", "lint", ["//..."]),
    ):
        # --audit: every rustc an action names is the release's, and no action runs a package manager
        opts = ("--audit",)
        got = launcher(consumer, profile, env, command, args, name, opts=opts)
        steps[name] = got[:2]
        if got[0]:
            sys.stderr.write(f"--- {name} ---\n{got[2][-3000:]}\n")
    after = {p.relative_to(consumer).as_posix() for p in consumer.rglob("*") if p.is_file()}
    out = {"steps": {}, "written": sorted(after - before)}
    ok = not out["written"]
    for name, (code, rec) in steps.items():
        entry = {"exit": code, "verified": rec.get("verified"),
                 "cargo_invocations": len(rec.get("cargo_invocations") or []),
                 "package_manager_invocations": len(rec.get("package_manager_invocations") or [])}  # fmt: skip
        if name == "lint":
            entry["lint"] = (rec.get("lint") or {}).get("summary")
        out["steps"][name] = entry
        ok = ok and code == 0 and rec.get("verified") is True and not entry["cargo_invocations"] \
            and not entry["package_manager_invocations"]  # fmt: skip
    out["ok"] = ok
    return out


def launcher_negatives(profile: str, fixture: Path, env: dict, rust: bool, python: bool) -> list[dict]:
    """Each mutation of a fresh copy of the fixture must end in a launcher run that is not verified."""
    out = []
    for i, (name, mutate, command) in enumerate(_launcher_cases(rust, python)):
        consumer = WORK / "negative" / f"{i}"
        rmtree(consumer)
        shutil.copytree(ROOT / fixture, consumer, ignore=shutil.ignore_patterns("bazel-*", "target"))
        # the project's own lock first (a clean state), then the mutation
        code, rec, _ = launcher(consumer, profile, env, "lock", [], f"neg{i}-lock", root="root-neg")
        if code != 0:
            out.append({"case": name, "rejected": False, "why": "the clean fixture did not lock"})
            continue
        mutate(consumer)
        args = ["--test_output=errors", "//..."] if command == "test" else ["//..."]
        code, rec, _ = launcher(
            consumer,
            profile,
            env,
            command,
            args,
            f"neg{i}",
            root="root-neg",
            opts=("--audit",) if command == "test" else (),
        )
        out.append({"case": name, "rejected": code != 0 or rec.get("verified") is not True,
                    "exit": code, "problems": (rec.get("problems") or [])[:2]})  # fmt: skip
    return out


def launcher_cross(consumer: Path, profile: str, env: dict) -> dict:
    """Real Bazel cross-compilation for every approved extra target of the profile, through the launcher: the
    build is verified, rustc was run with `--target=<triple>`, and the code objects of the produced rlib are ELF
    objects for the target's architecture (EM_AARCH64 for aarch64)."""
    sys.path.insert(0, str(ROOT / "src"))
    from dev_platform import bazelconf

    manifest = json.loads((ROOT / "toolchains" / "manifest.json").read_text())
    machines = {"aarch64": 183}
    rec: dict = {"ok": True, "targets": []}
    for triple in bazelconf.extra_targets(manifest["profiles"][profile]):
        cfg = bazelconf.TARGETS[triple]["config"]
        t: dict = {"triple": triple, "config": cfg}
        code, brec, _ = launcher(
            consumer, profile, env, "build", [f"--config={cfg}", "//nostd:kernel_core"], "cross"
        )
        t["build_exit"], t["verified"] = code, brec.get("verified")
        _, _, files = launcher(consumer, profile, env, "cquery",
                               [f"--config={cfg}", "--output=files", "//nostd:kernel_core"], "cross-files")  # fmt: skip
        rlibs = [consumer / f for f in files.split() if f.endswith(".rlib")]
        _, _, aq = launcher(consumer, profile, env, "aquery",
                            [f"--config={cfg}", "--output=text", "mnemonic(\"Rustc\", //nostd:kernel_core)"], "cross-aq")  # fmt: skip
        t["rustc_target_flag"] = f"--target={triple}" in aq
        elf = []
        for r in rlibs:
            if r.is_file():
                for name, blob in _ar_members(r).items():
                    if blob[:4] == b"\x7fELF":
                        elf.append({"member": name, "class": blob[4],
                                    "machine": int.from_bytes(blob[18:20], "little")})  # fmt: skip
        t["objects"] = elf
        want = machines[triple.split("-")[0]]
        t["ok"] = bool(code == 0 and brec.get("verified") and rlibs and t["rustc_target_flag"] and elf
                       and all(e["machine"] == want and e["class"] == 2 for e in elf))  # fmt: skip
        rec["targets"].append(t)
        rec["ok"] = rec["ok"] and t["ok"]
    return rec


DECOYS = ("rustc", "cargo", "rustup", "rustdoc", "clippy-driver", "python", "python3", "pip", "pip3", "pipx",
          "uv", "uvx", "pytest", "coverage", "ruff", "ty")  # fmt: skip


def host_independence(consumer: Path, profile: str, env: dict) -> dict:
    """Test and lint through the launcher with decoy compilers, interpreters and package managers on the
    inherited PATH: the launcher puts its own stubs first, so a host tool that was used is recorded and fails
    (exit 97); a decoy that ran anyway is in the log."""
    import tempfile

    with tempfile.TemporaryDirectory(prefix="dp-decoy-") as td:
        decoy, log = Path(td) / "decoy", Path(td) / "decoy.log"
        decoy.mkdir()
        log.write_text("")
        for name in DECOYS:
            p = decoy / name
            p.write_text(f'#!/bin/sh\necho "$0 $*" >> "{log}"\nexit 97\n')
            p.chmod(0o755)
        penv = {"PATH": f"{decoy}:{env.get('PATH', '')}"}
        results = {}
        for name, command, args in (
            ("test", "test", ["--test_output=errors", "//..."]),
            ("lint", "lint", ["//..."]),
        ):
            code, rec, _ = launcher(
                consumer, profile, env, command, args, f"decoy-{name}", root="root-decoy", extra_env=penv
            )
            results[name] = {"exit": code, "verified": rec.get("verified")}
        invoked = [ln for ln in log.read_text().splitlines() if ln.strip()]
    return {"results": results, "decoy_invocations": invoked[:5],
            "ok": not invoked and all(r["exit"] == 0 and r["verified"] for r in results.values())}  # fmt: skip


def launcher_check(consumer: Path, profile: str, env: dict, py: list, genv: dict) -> dict:
    """`dev-platform check` of the installed release over the starter `bazel` check: it runs the launcher, is
    admitted on a pass and blocked on a failing test, and writes nothing into the project. With
    `impact = "bazel"` (ADR 0032) it runs for a source its targets use and not for a file they do not."""
    cenv = {**env, "DEV_PLATFORM_CACHE": str(WORK / "cache")}
    commit_all(consumer, genv, "the project's lock")

    def check(tag: str, *scope: str) -> dict:
        res = WORK / "records" / f"{profile}.{tag}.json"
        res.unlink(missing_ok=True)
        r = run([*py, "check", "--project", str(consumer), "--result", str(res),
                 *(scope or ("--stage", "full"))],
                ROOT, cenv, check=False)  # fmt: skip
        doc = json.loads(res.read_text()) if res.is_file() else {"checks": []}
        rows = [c for c in doc["checks"] if c["adapter"] == "bazel"]
        out = r.stdout + r.stderr
        return {
            "exit": r.returncode,
            "admission": doc.get("admission"),
            "outcomes": [c["outcome"] for c in rows],
            "selected": [c["selected"] for c in rows],
            "reasons": [r for c in rows for r in c["reasons"]],
            "launcher": bool(rows) and all("dev_platform" in c.get("command", []) for c in rows),
            "verified": "dev-platform bazel test: verified" in out,
            "tail": out[-2000:],
        }

    good = check("check")
    written = run(["git", "status", "--porcelain", "--ignored"], consumer, genv).stdout.split("\n")
    written = [w for w in written if w and not w.endswith("__pycache__/")]
    broken = next(p for p in ("rs/src/lib.rs", "pylib/lib.py") if (consumer / p).is_file())
    if broken.endswith(".rs"):
        _sub(consumer / broken, "assert_eq!(super::add(2, 3), 5)", "assert_eq!(super::add(2, 3), 6)")
    else:
        _sub(consumer / broken, "a + b", "a - b")
    bad = check("check-negative")
    run(["git", "checkout", "-q", "--", broken], consumer, genv)
    _sub(consumer / "dev-platform.toml", 'adapter = "bazel"\n', 'adapter = "bazel"\nimpact = "bazel"\n')
    (consumer / "unrelated").mkdir()
    (consumer / "unrelated" / "BUILD.bazel").write_text('exports_files(["note.txt"])\n')
    (consumer / "unrelated" / "note.txt").write_text("x\n")
    commit_all(consumer, genv, "graph impact")
    reached = check("impact-reached", "--stage", "pre-merge", "--changed", broken)
    unreached = check("impact-unreached", "--stage", "pre-merge", "--changed", "unrelated/note.txt")
    graph = (reached["selected"] == [True] and "in the build graph" in reached["reasons"][0]
             and reached["admission"] == "admitted" and unreached["selected"] == [False])  # fmt: skip
    ok = (graph and good["exit"] == 0 and good["admission"] == "admitted" and good["launcher"] and good["verified"]
          and not written and bad["exit"] == 1 and bad["admission"] == "blocked" and bad["launcher"])  # fmt: skip
    if not ok:
        for x in (good, bad, reached, unreached):
            sys.stderr.write(f"--- check ---\n{x['tail']}\n")
    for x in (good, bad, reached, unreached):
        del x["tail"]
    return {"ok": ok, "positive": good, "negative": bad, "written": written, "impact": [reached, unreached]}


def baseline_main(a, consumer: Path, version: str, env: dict, py: list, genv: dict) -> int:
    """A profile with a `bazel` section (ADR 0028): real execution through the launcher, never plain `bazel`.
    The project updates its own lock; test and lint are verified runs with no Cargo, pip or uv invocation;
    decoy host tools are never used; extra targets are cross-compiled for the right architecture; and each
    must-be-rejected change ends in a run that is not verified."""
    rust, python = BASELINE[a.profile]
    summary: dict = {
        "profile": a.profile,
        "platform": f"{sys.platform}-{os.uname().machine}",
        "delivery": "launcher",
    }
    summary["launcher"] = launcher_positive(consumer, a.profile, env, rust, python)
    ok = summary["launcher"]["ok"]
    if ok:
        summary["check"] = launcher_check(consumer, a.profile, env, py, genv)
        ok = summary["check"]["ok"]
    if ok:
        summary["host_independence"] = host_independence(consumer, a.profile, env)
        ok = summary["host_independence"]["ok"]
    if ok and a.profile in BASELINE_TARGETS:
        summary["cross_compile"] = launcher_cross(consumer, a.profile, env)
        ok = summary["cross_compile"]["ok"]
    if a.negative and ok:
        summary["negative"] = launcher_negatives(a.profile, a.fixture, env, rust, python)
        ok = all(n["rejected"] for n in summary["negative"])
    if a.app_release:
        # the application-release chain runs over a certified `dev-platform check` result; a launcher profile's
        # verified evidence is the run record (ADR 0028), which the chain does not take
        summary["app_release"] = {"skipped": "a launcher-delivered profile: evidence is the run record"}
    if a.out:
        a.out.write_text(json.dumps({"summary": summary}, indent=2, sort_keys=True) + "\n")
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("--fixture", type=Path, required=True)
    ap.add_argument("--profile", required=True)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--isolate-env", action="store_true", help="run the checks with a scrubbed environment")
    ap.add_argument("--negative", action="store_true", help="also run the must-be-rejected scenarios")
    ap.add_argument(
        "--app-release",
        action="store_true",
        help="also run the application-release chain over the certified result, with rejection cases",
    )
    a = ap.parse_args(argv)
    WORK.mkdir(parents=True, exist_ok=True)
    store = WORK / "store"
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "DEV_PLATFORM_STORE": str(store)}
    version = make_store(env, store)
    consumer = WORK / "consumer"
    rmtree(consumer)
    shutil.copytree(ROOT / a.fixture, consumer, ignore=shutil.ignore_patterns("bazel-*", "target"))
    py = [sys.executable, "-m", "dev_platform"]
    run(
        [*py, "init", "--project", str(consumer), "--platform-version", version, "--profile", a.profile],
        ROOT,
        env,
    )
    genv = {**env, "GIT_AUTHOR_NAME": "q", "GIT_AUTHOR_EMAIL": "q@example.invalid",
            "GIT_COMMITTER_NAME": "q", "GIT_COMMITTER_EMAIL": "q@example.invalid"}  # fmt: skip
    for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "fixture"]):
        run(["git", *cmd], consumer, genv)
    if a.profile in BASELINE:
        return baseline_main(a, consumer, version, env, py, genv)
    result = consumer.parent / f"{a.profile}.result.json"
    r = run(
        [*py, "check", "--project", str(consumer), "--stage", "full", "--result", str(result)]
        + (["--isolate-env"] if a.isolate_env else []),
        ROOT,
        env,
        check=False,
    )
    sys.stderr.write(r.stdout[-2000:])
    doc = json.loads(result.read_text())
    cert = doc["certification"]
    env_rec = doc["environment"]
    summary = {
        "profile": a.profile,
        "platform": f"{sys.platform}-{os.uname().machine}",
        "admission": doc["admission"],
        "checks": {c["id"]: c["state"] for c in doc["checks"]},
        "environment": {
            "assurance": env_rec["assurance"],
            "conformant": env_rec["conformant"],
            "tools": {t["name"]: t["identity"] for t in env_rec["tools"]},
            "identity_digest": env_rec["identity_digest"],
        },
        "execution": doc.get("execution"),
        "certified": cert["certified"],
        "blockers": cert["blockers"],
    }
    ok = cert["certified"]
    rust_profile = (
        "rust-toolchain"
        in json.loads((ROOT / "toolchains" / "manifest.json").read_text())["profiles"][a.profile]["tools"]
    )
    if rust_profile and ok:
        # Bazel must have compiled with its declared Rust toolchain, not a host rustc (issue #111).
        proof_file = WORK / f"{a.profile}.bazel-rust-proof.json"
        run([*py, "toolchain", "prove-bazel-rust", "--project", str(consumer), "--out", str(proof_file)],
            ROOT, env, check=False)  # fmt: skip
        proof = json.loads(proof_file.read_text()) if proof_file.is_file() else {"ok": False}
        summary["bazel_rust_toolchain"] = proof
        ok = bool(proof.get("ok"))
    if a.negative and ok:
        summary["negative"] = negative_cases(a.profile, consumer, genv, env, py)
        ok = all(n["rejected"] for n in summary["negative"])
    if a.app_release and ok:
        sys.path.insert(0, str(ROOT / "tools"))
        import qualify_app_release

        summary["app_release"] = qualify_app_release.run(consumer, result, env, WORK / "app-release")
        ok = summary["app_release"].get("all_ok", False) or "skipped" in summary["app_release"]
    if a.out:
        a.out.write_text(json.dumps({"summary": summary, "result": doc}, indent=2, sort_keys=True) + "\n")
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
