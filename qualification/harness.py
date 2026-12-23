#!/usr/bin/env python3
"""Release qualification (ADR 0030): resolve what to qualify, and run one cell of it.

    python3 -I qualification/harness.py resolve --repo OWNER/REPO --out resolved.json
    python3 -I qualification/harness.py run --cell app-linux --resolved resolved.json --work W --evidence E

`resolve` validates the trigger and the release before anything runs: the event (a push to main that adds
releases/<version>/identity.json, a dispatch on main naming a version, or a pull request, which is a trial
and is never recorded), the recorded identity, and the published GitHub release (published, not a draft,
immutable, its tag naming the recorded source revision, its archive asset carrying the recorded digest).

`run` executes one cell, a group of cases on one host, on a fresh runner. The platform reaches it only as
the published release: the release's Homebrew formula from the tap, and the release itself, which `dev-
platform install` verifies with the release's own pinned trusted installer. Every case runs documented
commands of the installed CLI in a consumer project copied out of the checkout into its own Git repository.
The cell's evidence bundle holds a record of every case and step, the run records and the output that
decided each outcome.

Nothing here imports dev_platform, and the cell refuses to start when implementation source is reachable.
Outcomes: `pass` (ran, met its expectation), `fail` (ran, did not), `error` (did not complete: a runner
fault, a timeout, a precondition outside the release). A case blocked by an earlier failure inherits that
outcome.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CRITERIA = HERE / "criteria.json"
CONSUMERS = HERE / "consumers"
BUNDLE_SCHEMA = "dev-platform.qualification-cell/v1"
TAP = "syncom-systems/dev-platform"
FORMULA = f"{TAP}/dev-platform"
TAP_WAIT_SECONDS = 900  # the tap merge follows the records merge that starts a qualification run
TOKEN_VARS = ("GH_TOKEN", "GITHUB_TOKEN")
# files a consumer may hold besides its own: the pin and the committed locks (ADR 0027)
ALLOWED_PLATFORM_FILES = ("dev-platform.toml", "dependencies.lock", "MODULE.bazel.lock")
OUTPUT_TAIL = 400
_SEMVER = re.compile(r"^\d+\.\d+\.\d+$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_REV = re.compile(r"^[0-9a-f]{40}$")
_IDENTITY = re.compile(r"^releases/(\d+\.\d+\.\d+)/identity\.json$")
# the documented way to use a prepared project in a shell (docs/installation.md)
SHELL_ENV = 'cli="$1"; shift; exports="$("$cli" setup --print-env)" && eval "$exports" && exec "$cli" "$@"'
_EXPECT_KEYS = frozenset(
    {
        "exit",
        "verified",
        "cargo_invocations",
        "package_manager_invocations",
        "output",
        "not_output",
        "tests_passed",
        "xcode_pinned",
        "path_cargo_ran",
        "lock_mentions",
    }
)


class Refused(Exception):
    """The trigger or the release is not one to qualify."""


def load_criteria(path: Path = CRITERIA) -> dict:
    return json.loads(path.read_text())


def cells(criteria: dict) -> list[dict]:
    """The cells (group x host) the criteria require, in a stable order."""
    out = []
    for group, spec in criteria["groups"].items():
        hosts = sorted({h for c in criteria["cases"] if c["group"] == group for h in c["hosts"]})
        for host in hosts:
            out.append(
                {
                    "cell": f"{group}-{host}",
                    "group": group,
                    "host": host,
                    "runs_on": criteria["hosts"][host]["runs_on"],
                    "timeout_minutes": spec["timeout_minutes"],
                    # Linux: unprivileged user namespaces (ADR 0030 §9), which linux-sandbox needs
                    "user_namespaces": host == "linux",
                }
            )
    return out


# ---------------------------------------------------------------------------------------------------- resolve


def _gh_json(argv: list[str]) -> dict:
    r = subprocess.run(["gh", *argv], capture_output=True, text=True)
    if r.returncode:
        raise Refused(f"gh {' '.join(argv)}: {(r.stdout + r.stderr).strip()[-300:]}")
    return json.loads(r.stdout)


def versions_added(event: dict, repo: str | None = None) -> list[str]:
    """Versions whose identity record a push adds: each commit's added files as the event lists them, and the
    files GitHub's compare of the push's before and after revisions reports as added. The event's per-commit
    list is empty for a merge commit (0.18.1's records), so the comparison is what finds those."""
    paths = [p for c in event.get("commits") or [] for p in c.get("added") or []]
    before, after = event.get("before"), event.get("after")
    if repo and before and after and not set(before) <= {"0"}:
        cmp = _gh_json(["api", f"repos/{repo}/compare/{before}...{after}"])
        paths += [f["filename"] for f in cmp.get("files") or [] if f.get("status") == "added"]
    found = []
    for path in paths:
        m = _IDENTITY.match(path)
        if m and m[1] not in found:
            found.append(m[1])
    return found


def latest_recorded(root: Path) -> str:
    vs = [p.parent.name for p in (root / "releases").glob("*/identity.json") if _SEMVER.match(p.parent.name)]
    if not vs:
        raise Refused("no recorded release")
    return max(vs, key=lambda v: tuple(int(x) for x in v.split(".")))


def choose_version(
    env: dict, event: dict, root: Path, dispatched: str | None
) -> tuple[str | None, bool, str]:
    """(version or None, trial, why). Only main may produce a recordable verdict."""
    name, ref = env.get("GITHUB_EVENT_NAME", ""), env.get("GITHUB_REF", "")
    if name == "pull_request":
        return latest_recorded(root), True, "pull request: a trial against the latest recorded release"
    if ref != "refs/heads/main":
        raise Refused(f"{name} on {ref}: only main qualifies a release")
    if name == "workflow_dispatch":
        if not dispatched or not _SEMVER.match(dispatched):
            raise Refused(f"dispatch: version {dispatched!r} is not MAJOR.MINOR.PATCH")
        return dispatched, False, "dispatch on main"
    if name == "push":
        added = versions_added(event, env.get("GITHUB_REPOSITORY"))
        if not added:
            return None, False, "push to main adds no releases/<version>/identity.json"
        if len(added) > 1:
            raise Refused(f"one push adds several release records {added}: dispatch each version")
        return added[0], False, "release records merged to main"
    raise Refused(f"event {name!r} does not trigger qualification")


def check_identity(identity: dict, version: str) -> list[str]:
    problems = []
    if identity.get("version") != version:
        problems.append(f"identity version {identity.get('version')!r} != {version}")
    if identity.get("state") != "verified":
        problems.append(f"identity state {identity.get('state')!r}: only a verified release is qualified")
    if identity.get("git_tag") != f"v{version}":
        problems.append(f"identity git_tag {identity.get('git_tag')!r}")
    if not _REV.match(str(identity.get("source_revision"))):
        problems.append("identity source_revision malformed")
    for k in ("archive_sha256", "tree_digest_pin"):
        if not _SHA.match(str(identity.get(k))):
            problems.append(f"identity {k} malformed")
    return problems


def check_published(repo: str, identity: dict) -> tuple[dict, list[str]]:
    """The published GitHub release for the identity's tag: published, immutable, tag at the source revision,
    archive asset with the recorded digest."""
    tag = identity["git_tag"]
    rel = _gh_json(["api", f"repos/{repo}/releases/tags/{tag}"])
    problems = []
    if rel.get("draft"):
        problems.append(f"{tag} is a draft")
    if rel.get("prerelease"):
        problems.append(f"{tag} is a pre-release")
    if rel.get("immutable") is not True:
        problems.append(f"{tag} is not immutable")
    archive = next((a for a in rel.get("assets") or [] if a.get("name") == identity["archive"]), None)
    if archive is None:
        problems.append(f"{tag} has no asset {identity['archive']}")
    elif archive.get("digest") != f"sha256:{identity['archive_sha256']}":
        problems.append(
            f"{identity['archive']} digest {archive.get('digest')} != the recorded archive_sha256"
        )
    ref = _gh_json(["api", f"repos/{repo}/git/ref/tags/{tag}"])["object"]
    while ref.get("type") == "tag":  # an annotated tag: follow it to the commit
        ref = _gh_json(["api", f"repos/{repo}/git/tags/{ref['sha']}"])["object"]
    if ref.get("sha") != identity["source_revision"]:
        problems.append(f"{tag} names {ref.get('sha')}, not the recorded source revision")
    seen = {
        "release_id": rel.get("id"),
        "published_at": rel.get("published_at"),
        "tag_commit": ref.get("sha"),
    }
    return seen, problems


def git_tree(root: Path, path: str) -> str:
    r = subprocess.run(["git", "-C", str(root), "rev-parse", f"HEAD:{path}"], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def cmd_resolve(a: argparse.Namespace) -> int:
    root = Path(a.root).resolve()
    env = dict(os.environ)
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text()) if env.get("GITHUB_EVENT_PATH") else {}
    out: dict = {"schema": "dev-platform.qualification-resolved/v1"}
    try:
        version, trial, why = choose_version(env, event, root, a.version)
        out.update({"version": version, "trial": trial, "why": why})
        if version is not None:
            identity = json.loads((root / "releases" / version / "identity.json").read_text())
            problems = check_identity(identity, version)
            if not problems:
                seen, problems = check_published(a.repo, identity)
                out["published"] = seen
            if problems:
                raise Refused("; ".join(problems))
            out["identity"] = identity
            out["qualification"] = {
                "commit": env.get("GITHUB_SHA", ""),
                "tree": git_tree(root, "qualification"),
            }
            out["trigger"] = {
                k: env.get(k, "")
                for k in (
                    "GITHUB_EVENT_NAME",
                    "GITHUB_REF",
                    "GITHUB_SHA",
                    "GITHUB_RUN_ID",
                    "GITHUB_RUN_ATTEMPT",
                )
            }
    except (Refused, OSError, json.JSONDecodeError) as e:
        out.update({"refused": str(e)})
        Path(a.out).write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
        print(f"refused: {e}", file=sys.stderr)
        return 1
    Path(a.out).write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
    print(json.dumps({k: out.get(k) for k in ("version", "trial", "why")}))
    return 0


# ---------------------------------------------------------------------------------------------------- inspect


def elf_facts(data: bytes) -> dict:
    """ELF class, machine and the alignment of every LOAD segment (no external tools)."""
    if data[:4] != b"\x7fELF":
        return {"elf": False}
    is64, little = data[4] == 2, data[5] == 1
    e = "<" if little else ">"
    machine = struct.unpack_from(e + "H", data, 18)[0]
    if is64:
        (phoff,) = struct.unpack_from(e + "Q", data, 32)
        phentsize, phnum = struct.unpack_from(e + "HH", data, 54)
    else:
        (phoff,) = struct.unpack_from(e + "I", data, 28)
        phentsize, phnum = struct.unpack_from(e + "HH", data, 42)
    aligns = []
    for i in range(phnum):
        off = phoff + i * phentsize
        p_type = struct.unpack_from(e + "I", data, off)[0]
        if p_type == 1:  # PT_LOAD
            align = struct.unpack_from(e + ("Q" if is64 else "I"), data, off + (48 if is64 else 28))[0]
            aligns.append(align)
    names = {183: "aarch64", 62: "x86_64", 40: "arm", 3: "x86"}
    return {
        "elf": True,
        "class": 64 if is64 else 32,
        "machine": names.get(machine, str(machine)),
        "load_align": aligns,
    }


def _macho_platforms(data: bytes) -> list[int]:
    """LC_BUILD_VERSION platforms of one thin 64-bit Mach-O object."""
    if data[:4] != b"\xcf\xfa\xed\xfe":
        return []
    ncmds = struct.unpack_from("<I", data, 16)[0]
    off, out = 32, []
    for _ in range(ncmds):
        cmd, size = struct.unpack_from("<II", data, off)
        if cmd == 0x32:  # LC_BUILD_VERSION
            out.append(struct.unpack_from("<I", data, off + 8)[0])
        elif cmd == 0x25:  # LC_VERSION_MIN_IPHONEOS: the pre-LC_BUILD_VERSION spelling of platform 2 (iOS)
            out.append(2)
        off += size
    return out


def macho_platforms(data: bytes) -> list[int]:
    """Platforms of a Mach-O object or of every object in a static library (ar archive)."""
    if not data.startswith(b"!<arch>\n"):
        return sorted(set(_macho_platforms(data)))
    found, off = set(), 8
    while off + 60 <= len(data):
        header = data[off : off + 60]
        name, size = header[:16].decode("latin-1").strip(), int(header[48:58].decode().strip())
        body = data[off + 60 : off + 60 + size]
        if name.startswith("#1/"):  # BSD long name: stored at the start of the body
            n = int(name[3:])
            body = body[n:]
        found.update(_macho_platforms(body))
        off += 60 + size + (size % 2)
    return sorted(found)


def inspect_files(kind: str, files: list[Path], expect: dict) -> tuple[bool, dict]:
    """Judge built outputs. Returns (met, facts)."""
    facts: dict = {"files": [str(f) for f in files]}
    if kind == "elf":
        libs = [f for f in files if f.suffix == ".so"]
        facts["elf"] = [elf_facts(f.read_bytes()) for f in libs]
        ok = (
            len(libs) == expect.get("files", len(libs))
            and bool(libs)
            and all(
                x.get("elf")
                and x["machine"] == expect["machine"]
                and x["load_align"]
                and all(al >= expect["page_size"] for al in x["load_align"])
                for x in facts["elf"]
            )
        )
        return ok, facts
    if kind == "macho":
        libs = [f for f in files if f.suffix in (".a", ".dylib", ".o")]
        facts["platforms"] = [macho_platforms(f.read_bytes()) for f in libs]
        ok = (
            len(libs) == expect.get("files", len(libs))
            and bool(libs)
            and all(p == [expect["platform"]] for p in facts["platforms"])
        )
        return ok, facts
    if kind == "jnilibs":
        found, ok = {}, bool(files)
        for abi, machine in expect["abis"].items():
            so = [
                p
                for f in files
                for p in ([f] if f.is_file() else f.rglob("*"))
                if p.is_file() and p.name == expect["soname"] and p.parent.name == abi
            ]
            found[abi] = [elf_facts(p.read_bytes()) | {"path": str(p)} for p in so]
            ok = (
                ok
                and len(so) == 1
                and found[abi][0].get("machine") == machine
                and all(al >= expect["page_size"] for al in found[abi][0].get("load_align") or [0])
            )
        facts["abis"] = found
        return ok, facts
    if kind == "aar":
        aars = [f for f in files if f.suffix == ".aar"]
        if len(aars) != 1:
            return False, facts | {"problem": "no single .aar output"}
        with zipfile.ZipFile(aars[0]) as z:
            names = z.namelist()
        facts["entries"] = names
        return all(e in names for e in expect["entries"]), facts
    if kind == "xcframework":
        xcf = [f for f in files if f.suffix == ".xcframework"]
        if len(xcf) != 1:
            return False, facts | {"problem": "no single .xcframework output"}
        plist = (xcf[0] / "Info.plist").read_bytes() if (xcf[0] / "Info.plist").is_file() else b""
        facts["plist_lint"] = _plutil(xcf[0] / "Info.plist")
        ok = facts["plist_lint"] in (True, None)
        slices = {}
        for ident, plat in expect["slices"].items():
            libs = [p for p in (xcf[0] / ident).rglob("*.a")] if (xcf[0] / ident).is_dir() else []
            slices[ident] = [macho_platforms(p.read_bytes()) for p in libs]
            ok = ok and ident.encode() in plist and len(libs) == 1 and slices[ident] == [[plat]]
        facts["slices"] = slices
        return ok, facts
    raise ValueError(f"unknown inspection {kind!r}")


def _plutil(path: Path) -> bool | None:
    if not shutil.which("plutil") or not path.is_file():
        return None if shutil.which("plutil") is None else False
    return subprocess.run(["plutil", "-lint", str(path)], capture_output=True).returncode == 0


# ---------------------------------------------------------------------------------------------------- run


def tail(text: str, n: int = OUTPUT_TAIL) -> str:
    return "\n".join(text.splitlines()[-n:])


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def judge(expect: dict, code: int | None, out: str, record: dict | None, extra: dict) -> list[str]:
    """Unmet expectations of one command (empty: met)."""
    unknown = set(expect) - _EXPECT_KEYS
    if unknown:
        return [f"unknown expectation {sorted(unknown)}"]
    unmet = []
    want = expect.get("exit")
    if want == 0 and code != 0:
        unmet.append(f"exit {code}, expected 0")
    if want == "nonzero" and code == 0:
        unmet.append("exit 0, expected a refusal")
    rec = record or {}
    if "verified" in expect:
        if record is None:
            unmet.append("no run record")
        elif rec.get("verified") is not expect["verified"]:
            unmet.append(f"verified {rec.get('verified')!r}, expected {expect['verified']!r}")
    if "cargo_invocations" in expect:
        n = len(rec.get("cargo_invocations") or []) if record is not None else None
        c = expect["cargo_invocations"]
        if n is None:
            unmet.append("no run record for cargo_invocations")
        elif isinstance(c, dict) and n < c["min"]:
            unmet.append(f"{n} Cargo invocations recorded, expected at least {c['min']}")
        elif isinstance(c, int) and n != c:
            unmet.append(f"{n} Cargo invocations recorded, expected {c}")
    if "package_manager_invocations" in expect:
        n = len(rec.get("package_manager_invocations") or []) if record is not None else None
        c = expect["package_manager_invocations"]
        if n is None:
            unmet.append("no run record for package_manager_invocations")
        elif isinstance(c, dict) and n < c["min"]:
            unmet.append(f"{n} pip, uv or uvx invocations recorded, expected at least {c['min']}")
        elif isinstance(c, int) and n != c:
            unmet.append(f"{n} pip, uv or uvx invocations recorded, expected {c}")
    if "output" in expect and not re.search(expect["output"], out):
        unmet.append(f"output does not match {expect['output']!r}")
    if "not_output" in expect and re.search(expect["not_output"], out):
        unmet.append(f"output matches {expect['not_output']!r}")
    if "tests_passed" in expect:
        n = len(re.findall(r" PASSED in ", out))
        if n != expect["tests_passed"]:
            unmet.append(f"{n} tests passed, expected {expect['tests_passed']}")
    if "xcode_pinned" in expect:
        x = rec.get("xcode") or {}
        sel = x.get("selected") or x
        if not (
            isinstance(sel, dict) and sel.get("build") and sel.get("build") == extra.get("xcode_pin_build")
        ):
            unmet.append(f"run record's Xcode {x!r} is not the pinned build {extra.get('xcode_pin_build')}")
    if "path_cargo_ran" in expect and extra.get("path_cargo_ran") is not expect["path_cargo_ran"]:
        unmet.append(f"the cargo first on PATH ran: {extra.get('path_cargo_ran')}")
    if "lock_mentions" in expect and expect["lock_mentions"] not in extra.get("lock", ""):
        unmet.append(f"dependencies.lock does not name {expect['lock_mentions']!r}")
    return unmet


class Cell:
    def __init__(self, a: argparse.Namespace, criteria: dict, resolved: dict):
        self.a, self.criteria, self.resolved = a, criteria, resolved
        self.identity = resolved["identity"]
        self.version = self.identity["version"]
        spec = next((c for c in cells(criteria) if c["cell"] == a.cell), None)
        if spec is None:
            raise SystemExit(f"unknown cell {a.cell!r}")
        self.spec = spec
        self.work = Path(a.work).resolve()
        self.ev = Path(a.evidence).resolve()
        self.deadline = time.monotonic() + spec["timeout_minutes"] * 60 - 300
        self.tokens = {k: os.environ[k] for k in TOKEN_VARS if k in os.environ}
        self.base_env = {k: v for k, v in os.environ.items() if k not in TOKEN_VARS and k != "PYTHONPATH"}
        self.n = 0
        self.diagnostic = [d for d in os.environ.get("QUALIFICATION_DIAGNOSTIC", "").split(",") if d]
        self.diagnostic_manifest: Path | None = None
        if self.diagnostic and not resolved.get("trial"):
            raise SystemExit("QUALIFICATION_DIAGNOSTIC is for pull-request trials only")
        if self.diagnostic not in ([], ["manifest"]):
            raise SystemExit(f"unknown diagnostic {self.diagnostic}")
        self.bundle: dict = {
            "schema": BUNDLE_SCHEMA,
            "cell": spec,
            "release": {
                k: self.identity[k]
                for k in ("version", "source_revision", "archive_sha256", "tree_digest_pin")
            },
            "trial": resolved.get("trial"),
            "qualification": resolved.get("qualification"),
            "runner": {
                "system": platform.system(),
                "machine": platform.machine(),
                "release": platform.release(),
                "image": {k: os.environ.get(k) for k in ("ImageOS", "ImageVersion")},
                "runner_name": os.environ.get("RUNNER_NAME"),
                "runner_environment": os.environ.get("RUNNER_ENVIRONMENT"),
                "run_id": os.environ.get("GITHUB_RUN_ID"),
                "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
                "job": os.environ.get("GITHUB_JOB"),
                "workflow_ref": os.environ.get("GITHUB_WORKFLOW_REF"),
            },
            "diagnostic": self.diagnostic,
            "preflight": {},
            "setup": {},
            "cases": {},
        }

    # ---- evidence
    def _save(self, name: str, text: str) -> str:
        p = self.ev / "logs" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(tail(text, 4000))
        return f"logs/{name}"

    def write(self) -> None:
        (self.ev / "cell.json").write_text(json.dumps(self.bundle, indent=2, sort_keys=True) + "\n")

    # ---- commands
    def remaining(self) -> float:
        return max(60.0, self.deadline - time.monotonic())

    def exec(self, argv: list[str], cwd: Path, env: dict, label: str) -> dict:
        self.n += 1
        start = time.monotonic()
        try:
            r = subprocess.run(
                argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=self.remaining()
            )
            code, out = r.returncode, r.stdout + r.stderr
            timed_out = False
        except subprocess.TimeoutExpired as e:
            code = None
            out = (
                (e.stdout or b"").decode(errors="replace")
                if isinstance(e.stdout, bytes)
                else (e.stdout or "")
            )
            out += (
                (e.stderr or b"").decode(errors="replace")
                if isinstance(e.stderr, bytes)
                else (e.stderr or "")
            )
            timed_out = True
        except OSError as e:
            code, out, timed_out = None, f"{type(e).__name__}: {e}", False
        log = self._save(f"{self.n:03d}-{re.sub(r'[^A-Za-z0-9_.-]+', '_', label)[:60]}.log", out)
        return {
            "argv": argv,
            "exit": code,
            "seconds": round(time.monotonic() - start, 1),
            "timed_out": timed_out,
            "log": log,
            "output_tail": tail(out, 60),
            "_out": out,
        }

    def dp(self, args: list[str], cwd: Path, *, token: bool = False, env: dict | None = None) -> dict:
        e = dict(env or self.base_env)
        if token:
            e.update(self.tokens)
        if self.diagnostic_manifest and args and args[0] in ("bazel", "deps"):
            args = [args[0], "--manifest", str(self.diagnostic_manifest), *args[1:]]
        return self.exec([self.cli, *args], cwd, e, " ".join(args[:3]))

    # ---- preflight and installation
    def preflight(self) -> list[str]:
        problems = []
        host = self.criteria["hosts"][self.spec["host"]]
        if platform.system() != host["system"] or platform.machine() not in (
            host["machine"],
            host["machine"].upper(),
        ):
            problems.append(f"runner is {platform.system()} {platform.machine()}, the cell needs {host}")
        if "PYTHONPATH" in os.environ:
            problems.append("PYTHONPATH is set")
        ws = Path(os.environ.get("GITHUB_WORKSPACE") or HERE.parent)
        present = sorted(p.name for p in ws.iterdir()) if ws.is_dir() else []
        stray = [p for p in present if p not in ("qualification", ".git")]
        if stray:
            problems.append(f"the checkout holds more than qualification/: {stray}")
        r = subprocess.run(
            [sys.executable, "-I", "-c", "import dev_platform"], capture_output=True, cwd=self.work
        )
        if r.returncode == 0:
            problems.append("dev_platform is importable before installation")
        if shutil.which("dev-platform"):
            problems.append(f"a dev-platform is already on PATH: {shutil.which('dev-platform')}")
        self.bundle["preflight"] = {"workspace": present, "problems": problems}
        return problems

    def install_cli(self) -> dict:
        """The tap-install case: the release's formula, installed as a user does, without `brew trust`."""
        steps, unmet = [], []
        env = self.base_env | {
            "HOMEBREW_NO_AUTO_UPDATE": "1",
            "HOMEBREW_NO_INSTALL_CLEANUP": "1",
            "HOMEBREW_NO_ANALYTICS": "1",
            "HOMEBREW_NO_ENV_HINTS": "1",
        }
        brew = shutil.which("brew") or next(
            (
                b
                for b in ("/opt/homebrew/bin/brew", "/home/linuxbrew/.linuxbrew/bin/brew")
                if Path(b).exists()
            ),
            None,
        )
        if not brew:
            return {"outcome": "error", "steps": [], "unmet": ["no Homebrew on the runner"]}
        env["PATH"] = f"{Path(brew).parent}{os.pathsep}{env['PATH']}"
        self.base_env["PATH"] = env["PATH"]
        tap = self.exec([brew, "tap", TAP], self.work, env, "brew tap")
        steps.append(tap)
        if tap["exit"] != 0:
            return {"outcome": "error", "steps": steps, "unmet": ["brew tap failed (runner or network)"]}
        repo = subprocess.run(
            [brew, "--repository", TAP], capture_output=True, text=True, env=env
        ).stdout.strip()
        formula = Path(repo) / "Formula" / "dev-platform.rb"

        def tap_version() -> tuple[str, str | None]:
            text = formula.read_text() if formula.is_file() else ""
            m = re.search(r'^\s*url "([^"]+)"', text, re.M)
            v = re.search(r"/v(\d+\.\d+\.\d+)/", m[1]) if m else None
            return text, v[1] if v else None

        # The operator merges the formula to the tap right after the records that start this run. A release
        # the tap does not offer yet is waited for (bounded); one it still lacks is installed from history.
        deadline = time.monotonic() + TAP_WAIT_SECONDS
        text, current = tap_version()
        while current != self.version and time.monotonic() < deadline:
            time.sleep(30)
            self.exec([brew, "tap", TAP], self.work, env, "brew tap (refresh)")
            subprocess.run([brew, "update", "--force", "--quiet"], capture_output=True, env=env)
            text, current = tap_version()
        historical = current != self.version
        if not historical:
            name = FORMULA
        else:  # the documented rollback path: the formula from the tap's history (docs/installation.md §5)
            steps.append(
                self.exec(
                    [brew, "tap-new", "--no-git", "local/dev-platform-versions"], self.work, env, "tap-new"
                )
            )
            extract = [brew, "extract", f"--version={self.version}", FORMULA, "local/dev-platform-versions"]
            steps.append(self.exec(extract, self.work, env, "brew extract"))
            name = f"local/dev-platform-versions/dev-platform@{self.version}"
            repo = subprocess.run(
                [brew, "--repository", "local/dev-platform-versions"], capture_output=True, text=True, env=env
            ).stdout.strip()
            formula = Path(repo) / "Formula" / f"dev-platform@{self.version}.rb"
            text = formula.read_text() if formula.is_file() else ""
        ins = self.exec([brew, "install", name], self.work, env, "brew install")
        steps.append(ins)
        trust = subprocess.run([brew, "help", "trust"], capture_output=True, env=env).returncode == 0
        url = f"https://github.com/{TAP.split('/')[0]}/dev-platform/releases/download/v{self.version}/{self.identity['archive']}"
        checks = {
            "formula_url": f'url "{url}"' in text,
            "formula_sha256": f'sha256 "{self.identity["archive_sha256"]}"' in text,
            "formula_tree_pin": f'"{self.identity["tree_digest_pin"]}"' in text,
            "installed": ins["exit"] == 0,
            "trusted_formula_logged": (not trust) or historical or "Trusted formula" in ins["_out"],
        }
        prefix = subprocess.run(
            [brew, "--prefix", name], capture_output=True, text=True, env=env
        ).stdout.strip()
        self.cli = str(Path(prefix) / "bin" / "dev-platform")
        if checks["installed"]:
            v = self.exec([self.cli, "--version"], self.work, self.base_env, "version")
            d = self.exec(
                [self.cli, "digest", str(Path(prefix) / "libexec")], self.work, self.base_env, "digest"
            )
            steps += [v, d]
            checks["cli_version"] = v["_out"].strip() == f"dev-platform {self.version}"
            checks["cli_tree_digest"] = d["_out"].strip() == self.identity["tree_digest_pin"]
        unmet = [k for k, ok in checks.items() if not ok]
        return {
            "outcome": "pass" if not unmet else "fail",
            "path": "tap" if not historical else "tap history (brew extract)",
            "brew_trust_available": trust,
            "brew_trust_run": False,
            "checks": checks,
            "unmet": unmet,
            "steps": steps,
        }

    def setup_consumer(self, name: str) -> dict:
        """Copy the consumer out of the checkout into its own repository, pin the release, lock, commit."""
        spec = self.criteria["consumers"][name]
        root = self.work / "consumers" / name
        shutil.copytree(CONSUMERS / name, root)
        git = [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=qualification",
            "-c",
            "user.email=qualification@localhost",
        ]
        for argv in (
            ["git", "init", "-q", str(root)],
            [*git, "add", "-A"],
            [*git, "commit", "-qm", "consumer"],
        ):
            subprocess.run(argv, check=True, capture_output=True)
        steps, unmet = [], []
        ins = self.dp(["install", "--version", self.version, "--profile", spec["profile"]], root, token=True)
        steps.append(ins)
        if ins["exit"] != 0:
            unmet.append("dev-platform install failed")
        pin_file = root / "dev-platform.toml"
        pin = pin_file.read_text() if pin_file.is_file() else ""
        want = {
            "version": self.version,
            "sha256": self.identity["tree_digest_pin"],
            "source_revision": self.identity["source_revision"],
            "archive_sha256": self.identity["archive_sha256"],
            "profile": spec["profile"],
        }
        wrong_pin = [k for k, v in want.items() if not re.search(rf'^{k}\s*=\s*"{re.escape(v)}"', pin, re.M)]
        unmet += [f"dev-platform.toml {k} is not {want[k]}" for k in wrong_pin]
        # A failure after a correct pin (e.g. toolchain preparation refused) fails this setup, which fails the
        # verdict; the cases still run, so that the evidence covers every criterion.
        usable = not wrong_pin
        if usable:
            setup = self.dp(["setup"], root, token=True)
            steps.append(setup)
            if setup["exit"] != 0:
                unmet.append("dev-platform setup failed")
        if (root / "dependencies.toml").is_file() and usable:
            lock = self.dp(["deps", "lock", "--write"], root)
            steps.append(lock)
            if lock["exit"] != 0:
                unmet.append("dev-platform deps lock --write failed")
        if spec.get("bazel_lock", True) and usable:
            rec = self.ev / "records" / f"setup-{name}-lock.json"
            rec.parent.mkdir(parents=True, exist_ok=True)
            lk = self.dp(["bazel", "--project", str(root), "--record", str(rec), "lock"], root)
            steps.append(lk)
            if lk["exit"] != 0:
                unmet.append("dev-platform bazel lock failed")
        iso = self.isolation(root)
        if iso:
            unmet.append(f"setup wrote into the project: {iso}")
        subprocess.run([*git, "add", "-A"], check=True, capture_output=True)
        subprocess.run(
            [*git, "commit", "-qm", "pins and locks", "--allow-empty"], check=True, capture_output=True
        )
        return {
            "outcome": "pass" if not unmet else "fail",
            "usable": usable,
            "root": str(root),
            "steps": steps,
            "unmet": unmet,
        }

    @staticmethod
    def isolation(root: Path) -> list[str]:
        """Changed or new paths other than the pin and the committed locks (symlinks included)."""
        r = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain=v1", "-uall", "--ignored"],
            capture_output=True,
            text=True,
            check=True,
        )
        paths = [line[3:] for line in r.stdout.splitlines() if line]
        return [p for p in paths if p not in ALLOWED_PLATFORM_FILES]

    # ---- cases
    def bazel_argv(self, step: dict, root: Path, record: Path) -> list[str]:
        argv = ["bazel", "--project", str(root), "--record", str(record)]
        if step.get("audit"):
            argv.append("--audit")
        if step.get("root"):
            argv += ["--output-user-root", str(self.work / "roots" / step["root"])]
        cmd, *rest = step["args"]
        if cmd in ("build", "test", "run", "coverage"):
            rest = ["--symlink_prefix=/", *rest]
            jobs = self.criteria["groups"][self.spec["group"]].get(f"jobs_{self.spec['host']}")
            if jobs:
                rest = [f"--jobs={jobs}", *rest]
        return [*argv, cmd, *rest]

    def run_step(self, case: dict, step: dict, root: Path) -> dict:
        kind = step["do"]
        res: dict = {"name": step["name"], "do": kind}
        expect = step.get("expect") or {}
        if kind in ("bazel", "dp"):
            env = dict(self.base_env)
            extra: dict = {"xcode_pin_build": self.xcode_pin.get("build")}
            marker = self.work / "path-cargo-ran"
            if step.get("path_cargo"):
                fake = self.work / "path-cargo"
                fake.mkdir(exist_ok=True)
                (fake / "cargo").write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 0\n")
                (fake / "cargo").chmod(0o755)
                env["PATH"] = f"{fake}{os.pathsep}{env['PATH']}"
            if kind == "bazel":
                record = self.ev / "records" / f"{case['id']}-{self.n + 1:03d}.json"
                record.parent.mkdir(parents=True, exist_ok=True)
                argv = self.bazel_argv(step, root, record)
            else:
                record = None
                argv = [a.replace("{consumer}", str(root)) for a in step["args"]]
            if step.get("shell_env"):
                r = self.exec(["/bin/sh", "-c", SHELL_ENV, "sh", self.cli, *argv], root, env, step["name"])
            else:
                r = self.dp(argv, root, env=env)
            rec = json.loads(record.read_text()) if record is not None and record.is_file() else None
            extra["path_cargo_ran"] = marker.exists()
            lock = root / "dependencies.lock"
            extra["lock"] = lock.read_text() if lock.is_file() else ""
            res.update({k: v for k, v in r.items() if k != "_out"})
            if record is not None:
                res["record"] = str(record.relative_to(self.ev)) if record.is_file() else None
            if r["exit"] is None:
                return res | {"outcome": "error", "unmet": ["timed out or could not start"]}
            unmet = judge(expect, r["exit"], r["_out"], rec if record is not None else None, extra)
            return res | {"outcome": "fail" if unmet else "pass", "unmet": unmet}
        if kind == "inspect":
            env = dict(self.base_env)
            record = self.ev / "records" / f"{case['id']}-{self.n + 1:03d}-cquery.json"
            q = self.dp(
                [
                    "bazel",
                    "--project",
                    str(root),
                    "--record",
                    str(record),
                    "cquery",
                    *step["args"],
                    "--output=files",
                    step["target"],
                ],
                root,
                env=env,
            )
            i = self.dp(
                ["bazel", "--project", str(root), "info", *step["args"], "execution_root"], root, env=env
            )
            res["commands"] = [{k: v for k, v in x.items() if k != "_out"} for x in (q, i)]
            if q["exit"] != 0 or i["exit"] != 0:
                return res | {"outcome": "fail", "unmet": ["cannot locate the outputs (cquery/info failed)"]}
            roots = [ln.strip() for ln in i["_out"].splitlines() if ln.strip().startswith("/")]
            if not roots:
                return res | {"outcome": "fail", "unmet": ["`bazel info execution_root` printed no path"]}
            exe = Path(roots[0])
            files = [
                exe / line.strip() for line in q["_out"].splitlines() if line.strip().startswith("bazel-out/")
            ]
            ok, facts = inspect_files(step["kind"], [f for f in files if f.exists()], expect)
            return res | {
                "facts": facts,
                "outcome": "pass" if ok else "fail",
                "unmet": [] if ok else [f"{step['kind']} expectation {expect} unmet"],
            }
        if kind == "edit":
            try:
                if "append" in step:
                    p, text = step["append"]
                    with open(root / p, "a") as f:
                        f.write(text)
                elif "copy" in step:
                    src, dst = step["copy"]
                    shutil.copyfile(root / src, root / dst)
                elif "corrupt_lock" in step:
                    lock = root / "dependencies.lock"
                    backup = self.work / f"{root.name}-dependencies.lock"
                    if not backup.exists():
                        shutil.copyfile(lock, backup)
                    text = backup.read_text()
                    crate, field = step["corrupt_lock"]
                    new = _corrupt(text, crate, field)
                    if new == text:
                        return res | {"outcome": "error", "unmet": ["nothing to edit in dependencies.lock"]}
                    lock.write_text(new)
                elif "restore_lock" in step:
                    backup = self.work / f"{root.name}-dependencies.lock"
                    shutil.copyfile(backup, root / "dependencies.lock")
                elif "revert" in step:
                    for p in step["revert"]:
                        subprocess.run(["git", "-C", str(root), "checkout", "--", p], capture_output=True)
                        if (
                            subprocess.run(
                                ["git", "-C", str(root), "ls-files", "--error-unmatch", p],
                                capture_output=True,
                            ).returncode
                            != 0
                        ):
                            (root / p).unlink(missing_ok=True)
                return res | {"outcome": "pass", "unmet": []}
            except OSError as e:
                return res | {"outcome": "error", "unmet": [str(e)]}
        if kind == "host":
            argv = (["sudo", "-n"] if step.get("sudo") else []) + step["argv"]
            r = self.exec(argv, self.work, self.base_env, step["name"])
            res.update({k: v for k, v in r.items() if k != "_out"})
            return res | {
                "outcome": "pass" if r["exit"] == 0 else "error",
                "unmet": [] if r["exit"] == 0 else ["host step failed"],
            }
        if kind == "block":
            lines = "".join(f"0.0.0.0 {h}\n:: {h}\n" for h in step["hosts"])
            r = subprocess.run(
                ["sudo", "-n", "tee", "-a", "/etc/hosts"], input=lines, capture_output=True, text=True
            )
            if platform.system() == "Darwin":
                subprocess.run(["sudo", "-n", "dscacheutil", "-flushcache"], capture_output=True)
                subprocess.run(["sudo", "-n", "killall", "-HUP", "mDNSResponder"], capture_output=True)
            return res | {
                "outcome": "pass" if r.returncode == 0 else "error",
                "blocked": step["hosts"],
                "unmet": [],
            }
        if kind == "reach":
            r = subprocess.run(
                ["curl", "-sS", "-m", "20", "-o", "/dev/null", step["url"]], capture_output=True, text=True
            )
            reached = r.returncode == 0
            ok = reached is expect["reachable"]
            return res | {
                "reached": reached,
                "outcome": "pass" if ok else "error",
                "unmet": [] if ok else [f"{step['url']} reachable={reached}"],
            }
        if kind == "xcode":
            facts = self.xcode_facts()
            unmet = []
            if (
                "installed_min" in expect
                and len({x.get("build") for x in facts["installed"]}) < expect["installed_min"]
            ):
                unmet.append(f"fewer than {expect['installed_min']} distinct Xcodes installed")
            if expect.get("pinned_installed") and not any(
                x.get("build") == self.xcode_pin.get("build") for x in facts["installed"]
            ):
                return res | {
                    "facts": facts,
                    "outcome": "error",
                    "unmet": ["the runner has no pinned Xcode (host prerequisite)"],
                }
            if expect.get("selection_unchanged") and facts["selected"] != self.xcode_selected_before:
                unmet.append(f"xcode-select changed: {self.xcode_selected_before} -> {facts['selected']}")
            # fewer than two Xcodes: the runner cannot show selection beside another (not a release failure)
            outcome = "pass" if not unmet else ("error" if "installed_min" in expect else "fail")
            return res | {"facts": facts, "outcome": outcome, "unmet": unmet}
        if kind == "retained":
            return res | self.retained(expect)
        raise ValueError(f"unknown step kind {kind!r}")

    def xcode_facts(self) -> dict:
        sel = subprocess.run(["xcode-select", "-p"], capture_output=True, text=True).stdout.strip()
        installed = []
        for app in sorted(Path("/Applications").glob("Xcode*.app")):
            dev = app / "Contents" / "Developer"
            r = subprocess.run(
                ["xcodebuild", "-version"],
                capture_output=True,
                text=True,
                env={**self.base_env, "DEVELOPER_DIR": str(dev)},
            )
            m = re.search(r"^Xcode (\S+)\s*$.*^Build version (\S+)\s*$", r.stdout, re.M | re.S)
            installed.append({"path": str(app), "version": m and m[1], "build": m and m[2]})
        return {"selected": sel, "installed": installed, "pin": self.xcode_pin}

    def retained(self, expect: dict) -> dict:
        """The release's retained pins against the assets that hold them: each has an asset of the pinned
        digest whose licence file is the recorded one, and the record's attestation verifies. A pin is held by
        the release that retained it (`retain.release`: this one, or an earlier one the manifest still points
        at), so each such release's record is downloaded and verified for its own pins."""
        manifest = json.loads((self.prefix_libexec / "release.json").read_text())["toolchains"]
        pins: dict[str, dict] = {}
        for prof, p in manifest["profiles"].items():
            for tool, t in (p.get("tools") or {}).items():
                for host, s in ((t.get("source") or {}) if isinstance(t.get("source"), dict) else {}).items():
                    if isinstance(s, dict) and s.get("retain"):
                        pins[f"profiles.{prof}.tools.{tool}.source.{host}"] = s
        unmet, steps = [], []
        by_release: dict[str, dict[str, dict]] = {}
        for place, s in pins.items():
            by_release.setdefault(str(s["retain"].get("release")), {})[place] = s
        for rel, mine in sorted(by_release.items()):
            u, st = self.retained_of(rel, mine)
            unmet += u
            steps += st
        if len(pins) < expect.get("min_artifacts", 1):
            unmet.append(f"{len(pins)} retained pins, expected {expect.get('min_artifacts', 1)} or more")
        return {
            "outcome": "pass" if not unmet else "fail",
            "unmet": unmet,
            "pins": sorted(pins),
            "releases": sorted(by_release),
            "steps": steps,
        }

    def retained_of(self, release: str, pins: dict[str, dict]) -> tuple[list[str], list[dict]]:
        """The pins that release `release` retained, against that release's record and assets."""
        d = self.work / "retained" / release
        d.mkdir(parents=True, exist_ok=True)
        repo = f"{TAP.split('/')[0]}/dev-platform"
        env = self.base_env | self.tokens
        name = f"dev-platform-{release}.retained.json"
        dl = self.exec(
            [
                "gh",
                "release",
                "download",
                f"v{release}",
                "-R",
                repo,
                "-p",
                name,
                "-p",
                "upstream-*",
                "-D",
                str(d),
                "--clobber",
            ],
            self.work,
            env,
            "gh release download",
        )
        if dl["exit"] != 0 or not (d / name).is_file():
            return [f"cannot download the retained assets of release {release}"], [dl]
        att = self.exec(
            [
                "gh",
                "attestation",
                "verify",
                str(d / name),
                "-R",
                repo,
                "--signer-workflow",
                f"{repo}/.github/workflows/release.yml",
            ],
            self.work,
            env,
            "attestation",
        )
        rec = json.loads((d / name).read_text())
        unmet = []
        if att["exit"] != 0:
            unmet.append(f"release {release}: the retained record's provenance attestation does not verify")
        by_place = {place: a for a in rec.get("artifacts") or [] for place in a.get("pinned_by") or []}
        for place, s in sorted(pins.items()):
            a = by_place.get(place)
            if a is None:
                unmet.append(f"{place}: no retained artifact in release {release}")
                continue
            if a.get("sha256") != s.get("sha256") or a.get("license") != s["retain"].get("license"):
                unmet.append(
                    f"{place}: record {a.get('sha256')} {a.get('license')} != pin "
                    f"{s.get('sha256')} {s['retain'].get('license')}"
                )
            asset = d / a["asset"]
            if not asset.is_file() or sha256_file(asset) != a["sha256"]:
                unmet.append(f"{place}: asset {a['asset']} missing or not the pinned bytes")
                continue
            if _licence_digest(asset, a.get("license_file", "")) != a.get("license_file_sha256"):
                unmet.append(f"{place}: licence file {a.get('license_file')} differs from the record")
        return unmet, [{k: v for k, v in x.items() if k != "_out"} for x in (dl, att)]

    def run(self) -> int:
        self.work.mkdir(parents=True, exist_ok=True)
        self.ev.mkdir(parents=True, exist_ok=True)
        self.cli = ""
        self.xcode_pin, self.xcode_selected_before = {}, ""
        cases = [
            c
            for c in self.criteria["cases"]
            if c["group"] == self.spec["group"] and self.spec["host"] in c["hosts"]
        ]
        results = self.bundle["cases"]
        problems = self.preflight()
        if problems:
            for c in [*self.criteria["every_cell"], *cases]:
                results[c["id"]] = {"outcome": "error", "blocked_by": "preflight", "unmet": problems}
            self.write()
            return 1
        tap = self.install_cli()
        results["tap-install"] = tap
        self.prefix_libexec = Path(self.cli).parent.parent / "libexec"
        if self.diagnostic == ["manifest"] and tap["outcome"] == "pass":
            # pull-request trials only (refused otherwise): hand the installed release's own manifest to
            # `bazel` and `deps`, so that the cases' expectations are exercised on a release whose default
            # manifest lookup fails (0.18.0). Such a bundle never counts toward a recordable verdict.
            rel = json.loads((self.prefix_libexec / "release.json").read_text())
            self.diagnostic_manifest = self.work / "diagnostic-manifest.json"
            self.diagnostic_manifest.write_text(json.dumps(rel["toolchains"]))
        if tap["outcome"] != "pass":
            for c in cases:
                results[c["id"]] = {"outcome": tap["outcome"], "blocked_by": "tap-install"}
            results["isolation"] = {"outcome": tap["outcome"], "blocked_by": "tap-install"}
            results["consumer-setup"] = {"outcome": tap["outcome"], "blocked_by": "tap-install"}
            self.write()
            return 1
        try:
            rel = json.loads((self.prefix_libexec / "release.json").read_text())
            for prof in rel["toolchains"]["profiles"].values():
                if (prof.get("bazel") or {}).get("xcode"):
                    self.xcode_pin = prof["bazel"]["xcode"]
        except (OSError, KeyError, json.JSONDecodeError):
            pass
        if platform.system() == "Darwin":
            self.xcode_selected_before = subprocess.run(
                ["xcode-select", "-p"], capture_output=True, text=True
            ).stdout.strip()
        isolation: dict = {"outcome": "pass", "consumers": {}}
        for name in self.criteria["groups"][self.spec["group"]]["consumers"]:
            mine = [c for c in cases if c["consumer"] == name]
            if not mine:
                continue
            setup = self.setup_consumer(name)
            self.bundle["setup"][name] = _clean(setup)
            root = Path(setup["root"])
            if not setup["usable"]:
                for c in mine:
                    results[c["id"]] = {"outcome": setup["outcome"], "blocked_by": f"setup:{name}"}
            else:
                for c in mine:
                    results[c["id"]] = self.run_case(c, root)
                    if setup["outcome"] != "pass" and results[c["id"]]["outcome"] != "pass":
                        # the consumer's setup failed first: this case did not run on a consumer set up as the
                        # release says, so its failure is a consequence to be read after the setup failure
                        results[c["id"]]["blocked_by"] = f"setup:{name}"
            stray = self.isolation(root)
            isolation["consumers"][name] = stray
            if stray:
                isolation["outcome"] = "fail"
            self.write()
        results["isolation"] = isolation
        setups = {n: x["outcome"] for n, x in self.bundle["setup"].items()}
        results["consumer-setup"] = {
            "outcome": "pass" if setups and all(o == "pass" for o in setups.values()) else "fail",
            "consumers": setups,
        }
        self.write()
        return 0 if all(r.get("outcome") == "pass" for r in results.values()) else 1

    def run_case(self, case: dict, root: Path) -> dict:
        steps, outcome, unmet = [], "pass", []
        for step in case["steps"]:
            # an `always` step (the project reverting its own edits) runs after a failure too
            if outcome != "pass" and not step.get("always"):
                steps.append({"name": step["name"], "outcome": "skipped"})
                continue
            try:
                s = self.run_step(case, step, root)
            except Exception as e:  # the harness failed, not the release
                s = {"name": step["name"], "outcome": "error", "unmet": [f"{type(e).__name__}: {e}"]}
            steps.append(s)
            if s["outcome"] != "pass" and outcome == "pass":
                outcome, unmet = s["outcome"], s.get("unmet", [])
        return {"outcome": outcome, "unmet": unmet, "steps": steps}


def _corrupt(text: str, crate: str, field: str) -> str:
    """A hand edit of dependencies.lock (JSON): the crate's `version` (to 0.0.1, nothing else changed) or
    one digit of its `sha256`."""
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        return text
    for c in doc.get("crates") or []:
        if c.get("name") != crate:
            continue
        if field == "sha256" and _SHA.match(c.get("sha256") or ""):
            c["sha256"] = ("1" if c["sha256"][0] != "1" else "2") + c["sha256"][1:]
        elif field == "version" and c.get("version") not in (None, "0.0.1"):
            c["version"] = "0.0.1"
        else:
            return text
        indent = 1 if text.startswith('{\n "') else 2
        return json.dumps(doc, indent=indent, sort_keys=True) + ("\n" if text.endswith("\n") else "")
    return text


def _licence_digest(archive: Path, member: str) -> str | None:
    """sha256 of the licence file at the archive's top-level directory."""
    import tarfile

    try:
        with tarfile.open(archive) as t:
            for m in t.getmembers():
                parts = m.name.split("/", 1)
                if len(parts) == 2 and parts[1] == member and m.isfile():
                    f = t.extractfile(m)
                    return hashlib.sha256(f.read()).hexdigest() if f else None
    except (OSError, tarfile.TarError):
        return None
    return None


def _clean(d: dict) -> dict:
    out = dict(d)
    out["steps"] = [{k: v for k, v in s.items() if k != "_out"} for s in d.get("steps", [])]
    return out


def cmd_run(a: argparse.Namespace) -> int:
    resolved = json.loads(Path(a.resolved).read_text())
    cell = Cell(a, load_criteria(), resolved)
    code = cell.run()
    # strip internal fields from install steps before writing the final bundle
    tap = cell.bundle["cases"].get("tap-install")
    if isinstance(tap, dict) and "steps" in tap:
        cell.bundle["cases"]["tap-install"] = _clean(tap)
    cell.write()
    print(
        json.dumps({k: v.get("outcome") for k, v in cell.bundle["cases"].items()}, indent=1, sort_keys=True)
    )
    return code


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("resolve")
    r.add_argument("--repo", required=True)
    r.add_argument("--root", default=str(HERE.parent), help="checkout holding releases/ (default: this one)")
    r.add_argument("--version", help="workflow_dispatch: the version to qualify")
    r.add_argument("--out", required=True)
    u = sub.add_parser("run")
    u.add_argument("--cell", required=True)
    u.add_argument("--resolved", required=True)
    u.add_argument("--work", required=True)
    u.add_argument("--evidence", required=True)
    m = sub.add_parser("matrix", help="print the cells as a JSON list")
    m.set_defaults()
    a = ap.parse_args(argv)
    if a.cmd == "resolve":
        return cmd_resolve(a)
    if a.cmd == "run":
        return cmd_run(a)
    print(json.dumps(cells(load_criteria())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
