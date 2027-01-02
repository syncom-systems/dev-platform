"""`dev-platform setup`: make a consumer project ready on this machine from the project's own committed pins.

It composes the existing mechanisms; it is not a second release-management system (ADR 0022):
  1. find the project (`dev-platform.toml`, from the working directory upwards); its `[platform]` table
     holds the whole release identity (version, tree digest, source revision, archive digest, verifier pins);
  2. the pinned platform release. If the store holds that version, its tree digest must equal the pin (any
     other tree is refused and left untouched) and the trusted installer's verification record must be beside
     it. Otherwise the trusted installer, verifier and policy are taken from the public platform repository at
     the pinned revision, must equal the pinned digests, and `install_release.py` verifies provenance, SBOM
     and build-environment attestations before anything is extracted (ADR 0014). A `verified` release
     is admitted; a pre-release (`--allow-prerelease`) or a release published before 0.12.0 as
     verified-unaccepted (`--allow-unaccepted`) is the consumer's decision (ADR 0024);
  3. the pinned release itself, run from a verified private snapshot exactly as the launcher runs it,
     verifies the provisioned toolchain profile, or provisions it (`toolchain provision --pinned --verify`);
  4. the pinned release's `doctor` checks the environment.
The project's files are only read (repository isolation, ADR 0027): the only platform-managed file in a
project is dev-platform.toml, and setup writes nothing into the project tree. Setup never writes or changes
a pin, so it cannot upgrade a project, and the CLI that runs it is only the launcher: its own version
never selects the project's release.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from dev_platform import __version__, bootstrap, legacy, prepare
from dev_platform.config import CONFIG_FILENAME, VERIFIER_PINS, load
from dev_platform.digest import tree_digest
from dev_platform.errors import (
    EXIT_OK,
    EXIT_PLATFORM,
    EXIT_UNSATISFIED,
    EXIT_USAGE,
    DevPlatformError,
)
from dev_platform.locations import STORE_ENV, Locations
from dev_platform.prepare import (  # noqa: F401
    child,
    first_json,
    interpreter,
    tail,
    unsupported_tools,
    with_path,
)
from dev_platform.provision import tool_dirs
from dev_platform.resolve import OVERRIDE_ENV, PACKAGE_ROOT, PYTHON_ENV, REEXEC_ENV, reexec_env, resolve

PINS_FILE = "dev-platform.release-pins.json"
DEFAULT_REPO = "https://github.com/syncom-systems/dev-platform"
ISOLATION_GAP = ((0, 15, 0), (0, 17, 0))  # releases whose own toolchain preparation writes into the project
MIN_VERSION = (0, 8, 0)  # the first release with `toolchain provision --pinned --verify`
TOKEN_VARS = ("GH_TOKEN", "GITHUB_TOKEN")  # for the installer's `gh attestation verify` only
PINNED_TOOLS = (
    ("tools/verify_release.py", "tools/verify_release.py", "verify_release.py_sha256"),
    ("trust/policy.json", "policy.json", "trust_policy_sha256"),
    ("tools/install_release.py", "tools/install_release.py", "install_release.py_sha256"),
)
ADMISSION = {"verified-unaccepted": "--allow-unaccepted", "pre-release": "--allow-prerelease"}
_SHA = re.compile(r"^[0-9a-f]{64}$")
_REV = re.compile(r"^[0-9a-f]{40}$")
_VER = re.compile(r"^(\d+)\.(\d+)\.(\d+)(-[0-9A-Za-z.]+)?$")

Run = Callable[..., subprocess.CompletedProcess]


class Refused(DevPlatformError):
    def __init__(self, msg: str, code: int = EXIT_UNSATISFIED):
        super().__init__(msg)
        self.exit_code = code


def run_process(argv, *, env=None, cwd=None, text=True) -> subprocess.CompletedProcess:
    return subprocess.run(argv, env=env, cwd=cwd, capture_output=True, text=text, check=False)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def find_project(start: Path, explicit: bool) -> Path:
    """The directory holding dev-platform.toml: `start` when given explicitly, else the nearest ancestor."""
    start = start.resolve()
    for d in [start] if explicit else [start, *start.parents]:
        if (d / CONFIG_FILENAME).is_file():
            return d
    # a repository with an assigned environment needs no dev-platform.toml (ADR 0036)
    from dev_platform import environment

    assigned = environment.assigned_root(start)
    if assigned is not None and (not explicit or assigned == start):
        return assigned
    where = start if explicit else f"{start} or any parent directory"
    raise Refused(f"no {CONFIG_FILENAME} in {where}", EXIT_USAGE)


def legacy_pins(root: Path, cfg) -> dict:
    """The release identity of a project from before 0.17.0: `dev-platform.release-pins.json`, which must
    agree with dev-platform.toml. Only read; `read_pins` still refuses releases that write into projects."""
    try:
        pins = json.loads((root / PINS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Refused(f"{PINS_FILE}: {e}", EXIT_USAGE) from None
    if not isinstance(pins, dict):
        raise Refused(f"{PINS_FILE}: not a JSON object", EXIT_USAGE)
    vp = pins.get("verifier_pins") if isinstance(pins.get("verifier_pins"), dict) else {}
    need = {
        "version": isinstance(pins.get("version"), str) and bool(_VER.match(pins["version"])),
        "source_revision": bool(_REV.match(str(pins.get("source_revision")))),
        "archive_sha256": bool(_SHA.match(str(pins.get("archive_sha256")))),
        "tree_digest_pin": bool(_SHA.match(str(pins.get("tree_digest_pin")))),
        **{f"verifier_pins.{name}": bool(_SHA.match(str(vp.get(name)))) for _, _, name in PINNED_TOOLS},
    }
    problems = [f"{PINS_FILE}: {k} missing or malformed" for k, ok in need.items() if not ok]
    if pins.get("version") != cfg.platform.version:
        problems.append(
            f"{PINS_FILE} version {pins.get('version')} != {CONFIG_FILENAME} {cfg.platform.version}"
        )
    if pins.get("tree_digest_pin") != cfg.platform.sha256:
        problems.append(f"{PINS_FILE} tree_digest_pin != {CONFIG_FILENAME} platform.sha256")
    if problems:
        raise Refused("; ".join(problems), EXIT_USAGE)
    return pins


def read_pins(root: Path):
    """(Config, release pins) from dev-platform.toml; a project from before 0.17.0 still has its pins file."""
    cfg = load(root)
    plat = cfg.platform
    if plat.self_hosted:
        raise Refused(
            f"{root / CONFIG_FILENAME} is self-hosted (the platform repository): not a consumer", EXIT_USAGE
        )
    if plat.source_revision is not None:
        pins = {
            "version": plat.version,
            "source_revision": plat.source_revision,
            "archive_sha256": plat.archive_sha256,
            "tree_digest_pin": plat.sha256,
            "verifier_pins": {
                f"{name}_sha256" if name == "trust_policy" else f"{name}.py_sha256": plat.verifier_pins[name]
                for name in VERIFIER_PINS
            },
        }
    elif (root / PINS_FILE).is_file():
        pins = legacy_pins(root, cfg)  # releases before 0.17.0: read, never written
    else:
        raise Refused(
            f"{CONFIG_FILENAME} [platform] lacks source_revision, archive_sha256 and verifier_pins; "
            "`dev-platform update --to <version>` proposes them (docs/installation.md)",
            EXIT_USAGE,
        )
    m = _VER.match(pins["version"])
    version = tuple(int(x) for x in m.groups()[:3])
    if version < MIN_VERSION:
        raise Refused(
            f"the pinned release {pins['version']} predates `toolchain provision --pinned --verify` "
            f"({'.'.join(map(str, MIN_VERSION))}); install it with tools/install_release.py "
            "(docs/consumer-quickstart.md)",
            EXIT_USAGE,
        )
    if ISOLATION_GAP[0] <= version < ISOLATION_GAP[1]:
        first = ".".join(map(str, ISOLATION_GAP[1]))
        raise Refused(
            f"the pinned release {pins['version']} predates repository isolation ({first}): its toolchain "
            f"preparation writes Bazel files into the project. Run `dev-platform update --to {first}`",
            EXIT_USAGE,
        )
    return cfg, pins


def recorded_state(record_file: Path, pins: dict) -> str | None:
    """The admitted state the trusted installer recorded for exactly this release, or None."""
    try:
        rec = json.loads(record_file.read_text())
        subject = rec["subject"]
    except (OSError, json.JSONDecodeError, KeyError, TypeError):
        return None
    if (subject.get("version"), subject.get("tree_digest"), subject.get("archive_sha256")) != (
        pins["version"],
        pins["tree_digest_pin"],
        pins["archive_sha256"],
    ):
        return None
    return (rec.get("installation") or {}).get("admitted_state") or (rec.get("acceptance") or {}).get("state")


def admit(state: str, *, allow_unaccepted: bool, allow_prerelease: bool) -> None:
    allowed = {
        "verified": True,
        "accepted": True,
        "verified-unaccepted": allow_unaccepted,
        "pre-release": allow_prerelease,
    }
    if not allowed.get(state, False):
        flag = ADMISSION.get(state)
        raise Refused(
            f"the pinned release is {state}"
            + (f"; using it is the consumer's decision: pass {flag}" if flag else "; it is not admitted"),
        )


def pinned_tools(
    pins: dict, cache: Path, out: Path, repo_url: str, run: Run, env: dict, assigned: bool = False
) -> Path:
    """Write the trusted installer, verifier and policy at the pinned revision into `out`; each must equal its
    pin.
    The git objects are cached, but never trusted: the bytes are re-checked against the pins on every use.
    An `assigned` release's pins come from outside the repository: its trust policy must also be the one this
    CLI carries, so that an assignment cannot choose who may sign what it assigns (ADR 0036, O-1)."""
    from dev_platform import published

    git = cache / "platform.git"
    if not (git / "HEAD").is_file():
        git.mkdir(parents=True, exist_ok=True)
        run(["git", "init", "-q", "--bare", str(git)], env=env)
    rev = pins["source_revision"]
    g = ["git", "--git-dir", str(git)]
    if run([*g, "cat-file", "-e", f"{rev}^{{commit}}"], env=env).returncode:
        r = run([*g, "fetch", "-q", "--depth", "1", repo_url, rev], env=env)
        if r.returncode:
            raise Refused(f"cannot fetch the pinned platform revision {rev} from {repo_url}: {tail(r, 200)}")
    for rel, dest, pin_name in PINNED_TOOLS:
        r = run([*g, "show", f"{rev}:{rel}"], env=env, text=False)
        if r.returncode:
            raise Refused(f"cannot read {rel} at the pinned revision {rev}")
        if sha256(r.stdout) != pins["verifier_pins"][pin_name]:
            raise Refused(
                f"{rel} at the pinned revision {rev} does not equal [platform] verifier_pins.{pin_name}: "
                "the release pins and the platform repository disagree; nothing was installed",
                EXIT_PLATFORM,
            )
        if assigned and pin_name == "trust_policy_sha256":
            why = published.release_policy_problems(r.stdout)
            if why:
                raise Refused(
                    f"the trust policy of the assigned release {pins['version']} is not the one this CLI "
                    f"carries ({'; '.join(why)}): nothing was installed",
                    EXIT_PLATFORM,
                )
        target = out / dest
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(r.stdout)
    return out


def ensure_release(pins, loc: Locations, *, opts: dict, run: Run, env: dict, creds: dict) -> dict:
    ver, pin = pins["version"], pins["tree_digest_pin"]
    dest = loc.store / ver
    record_file = loc.store / ".records" / f"{ver}.verification.json"
    out = {"version": ver, "path": str(dest), "record": str(record_file)}
    existed = dest.exists()
    if existed:
        try:
            actual = tree_digest(dest)
        except (OSError, ValueError) as e:
            raise Refused(f"cannot digest {dest}: {e}", EXIT_PLATFORM) from None
        if actual != pin:
            raise Refused(
                f"{dest} holds tree {actual}, not the pinned {pin} (corrupted, or a different release under "
                f"this version). It was not modified: inspect it, remove it yourself (chmod -R u+w {dest} && "
                f"rm -rf {dest}) and run setup again",
                EXIT_PLATFORM,
            )
        state = recorded_state(record_file, pins)
        if state and not opts["reverify"]:
            admit(state, allow_unaccepted=opts["allow_unaccepted"], allow_prerelease=opts["allow_prerelease"])
            return {
                **out,
                "action": "present",
                "state": state,
                "verified": "by the pinned trusted installer at installation; tree digest re-checked now",
            }
        if not state and not opts["reverify"]:
            raise Refused(
                f"{dest} equals the pin but has no verification record from the trusted installer "
                f"({record_file}); run setup with --reverify to verify the release now"
            )
    if not shutil.which("gh", path=env.get("PATH")):
        raise Refused(
            "the trusted installer verifies attestations with the GitHub CLI: install gh (brew install gh) "
            "and authenticate it (gh auth login)"
        )
    loc.cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pinned-", dir=loc.cache) as tmp:
        tools = pinned_tools(
            pins, loc.cache, Path(tmp), opts["repo_url"], run, env, opts.get("assigned", False)
        )
        vp = pins["verifier_pins"]
        argv = [
            sys.executable,
            "-I",
            str(tools / "tools" / "install_release.py"),
            "--version",
            ver,
            "--store",
            str(loc.store),
            "--verifier-sha256",
            vp["verify_release.py_sha256"],
            "--policy",
            str(tools / "policy.json"),
            "--policy-sha256",
            vp["trust_policy_sha256"],
            "--archive-sha256",
            pins["archive_sha256"],
            "--tree-sha256",
            pin,
            "--source-revision",
            pins["source_revision"],
        ]
        argv += [
            flag
            for opt, flag in (
                ("allow_unaccepted", "--allow-unaccepted"),
                ("allow_prerelease", "--allow-prerelease"),
            )
            if opts[opt]
        ]
        r = run(argv, env={**env, **creds})  # the only process that receives the GitHub token
    if r.returncode:
        raise Refused(
            f"the trusted installer refused the pinned release: {tail(r)}",
            EXIT_PLATFORM if r.returncode == EXIT_PLATFORM else EXIT_UNSATISFIED,
        )
    m = re.search(r"^acceptance: (\S+)", r.stdout or "", re.M)
    state = m.group(1) if m else recorded_state(record_file, pins)
    if not dest.is_dir() or tree_digest(dest) != pin:
        raise Refused(
            f"the installer reported success but {dest} does not hold the pinned tree", EXIT_PLATFORM
        )
    return {
        **out,
        "action": "reverified" if existed else "installed",
        "state": state,
        "verified": "now, by the pinned trusted installer (provenance, SBOM and build "
        "environment attestations; archive, revision and tree digest pins)",
    }


def legacy_manifest(res) -> dict:
    """The toolchain manifest of a release that predates the bootstrap contract, as the verified snapshot
    holds it. It is read, not validated: the release validates it when it runs, and this launcher must not
    judge a format it may not know."""
    try:
        return json.loads((Path(res.root).parent / "release.json").read_text())["toolchains"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Refused(f"release {res.version}: release.json carries no toolchain manifest: {e}") from None


def ensure_toolchain(
    res, profile: str, project: Path, loc: Locations, cenv: dict, run: Run, *, contract: int | None = None
) -> dict:
    """Have the pinned release verify the profile's directory, or provision it and verify again.

    A release that declares a bootstrap contract (`dev_platform.bootstrap`) does all of it itself, validating
    its own manifest: this runs its `toolchain prepare`. A release from before the contract is driven by the
    frozen adapter, `prepare.prepare` over its manifest."""
    dest = loc.toolchain_dir(res.version, profile)
    try:
        if contract is None:
            manifest = res.release["toolchains"] if getattr(res, "release", None) else legacy_manifest(res)
            return prepare.prepare(manifest, res.version, profile, project, dest, cenv, run)
        argv = child("toolchain", "prepare", "--project", str(project), "--profile", profile,
                     "--dest", str(dest))  # fmt: skip
        r = run(argv, env=cenv, cwd=str(project))
    except prepare.PrepareError as e:
        raise Refused(str(e), e.exit_code) from None
    rec = first_json(r.stdout or "")
    if r.returncode or not rec.get("ok"):
        raise Refused(
            f"release {res.version} could not prepare {profile}: {rec.get('problem') or tail(r, 400)}",
            rec.get("exit") or EXIT_UNSATISFIED,
        )
    rec.pop("ok", None)
    return rec


def doctor(project: Path, dest: Path | None, cenv: dict, run: Run, python: str | None = None) -> dict:
    # A repository's `.dev-platform/infra-profile.json` is legacy (ADR 0027): never an implicit input.
    argv = child("doctor", "--project", str(project), "--json", python=python)
    r = run(argv, env=with_path(cenv, dest) if dest else cenv, cwd=str(project))
    findings = first_json(r.stdout or "").get("findings") or []
    return {
        "exit": r.returncode,
        "errors": [f["message"] for f in findings if f.get("level") == "error"],
        "warnings": [f["message"] for f in findings if f.get("level") == "warn"],
    }


@contextlib.contextmanager
def locked(cache: Path):
    """One setup at a time per cache (two shells setting up concurrently must not interleave provisioning)."""
    cache.mkdir(parents=True, exist_ok=True)
    with open(cache / "setup.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def setup(
    project: Path | None,
    loc: Locations,
    *,
    allow_unaccepted: bool = False,
    allow_prerelease: bool = False,
    reverify: bool = False,
    repo_url: str = DEFAULT_REPO,
    dry_run: bool = False,
    env=None,
    run: Run = run_process,
) -> tuple[dict, int]:
    """(setup record, exit status). Every refusal is in the record (`problem`) with its exit status."""
    base = dict(os.environ if env is None else env)
    creds = {k: base.pop(k) for k in TOKEN_VARS if k in base}  # handed to the installer alone
    base.pop(REEXEC_ENV, None)
    base.pop(PYTHON_ENV, None)  # children are given their interpreter explicitly
    base[STORE_ENV] = str(loc.store)
    rec: dict = {
        "cli": {
            "version": __version__,
            "path": str(PACKAGE_ROOT),
            "role": "launcher only: the project's pins select the release",
        },
        "locations": {
            "store": str(loc.store),
            "toolchains": str(loc.toolchains),
            "cache": str(loc.cache),
            "scope": loc.scope,
            "chosen_by": loc.chosen_by,
        },
        "ok": False,
    }
    res = None
    try:
        if base.get(OVERRIDE_ENV):
            raise Refused(
                f"{OVERRIDE_ENV} is set: setup prepares the pinned release only; unset it", EXIT_USAGE
            )
        root = find_project(project or Path.cwd(), explicit=project is not None)
        cfg, pins = read_pins(root)
        profile = cfg.platform.profile
        rec["project"] = {
            "path": str(root),
            "files": [CONFIG_FILENAME, *([PINS_FILE] if cfg.platform.source_revision is None else [])],
        }
        if legacy_files := legacy.integration_files(root):
            rec["legacy_integration"] = legacy_files  # reported, never changed or deleted
        rec["pinned"] = {
            "version": pins["version"],
            "tree_digest": pins["tree_digest_pin"],
            "archive_sha256": pins["archive_sha256"],
            "source_revision": pins["source_revision"],
            "profile": profile,
        }
        if dry_run:
            dest = loc.store / pins["version"]
            tdir = loc.toolchain_dir(pins["version"], profile) if profile else None
            rec["release"] = {
                "version": pins["version"],
                "path": str(dest),
                "action": "would check" if dest.exists() else "would install",
            }
            rec["toolchain"] = (
                {
                    "profile": profile,
                    "path": str(tdir),
                    "action": "would verify" if tdir.is_dir() else "would provision",
                }
                if profile
                else {"action": "none declared"}
            )
            rec["ok"] = True
            return rec, EXIT_OK
        opts = {
            "allow_unaccepted": allow_unaccepted,
            "allow_prerelease": allow_prerelease,
            "reverify": reverify,
            "repo_url": repo_url,
            "assigned": cfg.environment_source == "assigned",
        }
        with locked(loc.cache):
            rec["release"] = ensure_release(pins, loc, opts=opts, run=run, env=base, creds=creds)
            res = resolve(
                cfg, env=base
            )  # verify-then-execute: a private snapshot whose digest equals the pin
            cenv = reexec_env(res, base)
            try:
                contract = bootstrap.select(res.root, res.version)
            except bootstrap.ContractError as e:
                raise Refused(str(e), EXIT_PLATFORM) from None
            rec["release"]["contract"] = contract if contract is not None else "legacy"
            dest = None
            if profile:
                rec["toolchain"] = ensure_toolchain(res, profile, root, loc, cenv, run, contract=contract)
                dest = Path(rec["toolchain"]["path"])
            else:
                rec["toolchain"] = {"action": "none declared"}
            python = (rec["toolchain"].get("python") or None) if profile else None
            rec["doctor"] = doctor(root, dest, cenv, run, python)
        rec["env"] = {STORE_ENV: str(loc.store), "PATH": tool_dirs(dest) if dest else []}
        if python:
            rec["env"][PYTHON_ENV] = python  # the launcher runs the release on the verified interpreter
        if rec["doctor"]["exit"]:
            raise Refused(
                f"doctor (release {pins['version']}) reports: {'; '.join(rec['doctor']['errors'])}",
                rec["doctor"]["exit"],
            )
        rec["ok"] = True
        return rec, EXIT_OK
    except Refused as e:
        rec["problem"] = str(e)
        return rec, e.exit_code
    except DevPlatformError as e:  # configuration problems, and the launcher's own integrity refusals
        rec["problem"] = "; ".join(getattr(e, "problems", None) or [str(e)])
        return rec, e.exit_code
    finally:
        if res is not None:
            res.dispose()


def shell_env(rec: dict) -> str:
    env = rec.get("env") or {}
    lines = [f"export {STORE_ENV}={shlex.quote(env.get(STORE_ENV, ''))}"]
    if env.get(PYTHON_ENV):
        lines.append(f"export {PYTHON_ENV}={shlex.quote(env[PYTHON_ENV])}")
    else:
        lines.append(f"unset {PYTHON_ENV}")  # another project's interpreter must not carry over
    if env.get("PATH"):
        lines.append(f'export PATH={shlex.quote(os.pathsep.join(env["PATH"]))}:"$PATH"')
    return "\n".join(lines)


def render(rec: dict) -> str:
    out = [f"cli        dev-platform {rec['cli']['version']} ({rec['cli']['path']}): {rec['cli']['role']}"]
    loc = rec["locations"]
    out.append(
        f"locations  {loc['scope']}: store {loc['store']}; toolchains {loc['toolchains']}; "
        f"cache {loc['cache']}"
    )
    if "project" in rec:
        p = rec["pinned"]
        out.append(f"project    {rec['project']['path']}")
        out.append(
            f"executes   release {p['version']} (the pinned release runs; the CLI above only verifies "
            "and launches it)"
        )
        out.append(
            f"pinned     {p['version']} tree {p['tree_digest']} archive {p['archive_sha256']} "
            f"revision {p['source_revision']} profile {p['profile']}"
        )
    for f in rec.get("legacy_integration", []):
        out.append(f"legacy     {f['path']}: {f['note']} (reported; not changed or deleted)")
    if "release" in rec:
        r = rec["release"]
        state = f"; state {r['state']}" if r.get("state") else ""
        verified = f" (verified {r['verified']})" if r.get("verified") else ""
        out.append(f"release    {r['action']}: {r['path']}{state}{verified}")
    if "toolchain" in rec:
        t = rec["toolchain"]
        facts = (
            (
                f" ({'conformant' if t.get('conformant') else 'NOT conformant'}, {t.get('assurance')}, "
                f"identity {t.get('identity_digest')})"
            )
            if "assurance" in t
            else ""
        )
        out.append(f"toolchain  {t['action']}: {t.get('profile', '')} {t.get('path', '')}{facts}".rstrip())
    if "doctor" in rec:
        d = rec["doctor"]
        out.append(
            f"doctor     exit {d['exit']}"
            + "".join(f"\n  error: {m}" for m in d["errors"])
            + "".join(f"\n  warn: {m}" for m in d["warnings"])
        )
    if rec.get("problem"):
        out.append(f"refused    {rec['problem']}")
    elif rec.get("env"):
        out.append('ready      in this shell: eval "$(dev-platform setup --print-env)", which prints:')
        out += ["  " + ln for ln in shell_env(rec).splitlines()]
    return "\n".join(out)
