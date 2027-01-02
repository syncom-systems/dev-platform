"""A repository's environment, and its assignment outside the repository (ADR 0036).

An environment is the exact platform release a repository is built with (its whole identity: version, tree
digest, source revision, archive digest, the digests of the trusted verifier tools) and, when the project's
own file does not choose one, the toolchain profile. Its identity is the sha256 of that, in canonical form:
two repositories on the same release and profile have the same environment.

Until ADR 0036 the only place an environment could come from was `[platform]` of the repository's
dev-platform.toml (ADR 0027). An *assignment* holds the same keys outside the repository, under the data
root:

    <data root>/environments/<key>/history.jsonl

one line per assignment, appended and never rewritten; each line names the sha256 of the line before it, so
a removed, reordered or edited line is detected. The last line is the environment. Rolling back appends the
earlier environment again. The key is the repository's identity (its `origin`, as host/owner/name), else its
path: every clone of a repository on a machine has the same environment.

An assignment selects; it does not authenticate. The release it names is verified by the trusted installer
against these pins and the release's attestations exactly as a pin in the repository is. It holds no
credential and no private configuration, and a repository's identity grants nothing: naming another
repository's key yields the release that repository is built with, which is public.

A file that cannot be read as this, or whose chain is broken, is refused: there is no fallback to a default.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from dev_platform.errors import ConfigError

SCHEMA = "dev-platform.environment/v1"
HISTORY = "history.jsonl"
DIR = "environments"
IDENTITY_KEYS = ("version", "sha256", "source_revision", "archive_sha256", "verifier_pins")
VERIFIER_PINS = ("verify_release", "trust_policy", "install_release")
# the first release whose code reads an assignment: an older release, run as the repository's release, would
# look for the pin in dev-platform.toml and find none
FIRST_RELEASE = (0, 26, 0)
_SHA = re.compile(r"^[0-9a-f]{64}$")
_REV = re.compile(r"^[0-9a-f]{40}$")
_VER = re.compile(r"^(\d+)\.(\d+)\.(\d+)(-[0-9A-Za-z.]+)?$")
_REMOTE = re.compile(
    r"^(?:(?:https?|ssh|git)://(?:[^@/]+@)?(?P<h1>[^/:]+)(?::\d+)?/|(?:[^@/]+@)?(?P<h2>[^/:]+):)(?P<path>.+?)/?$"
)


def _canonical(doc: object) -> bytes:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def identity(platform: dict, profile: str | None) -> str:
    """`sha256:<hex>` of an environment: the release identity and the profile, nothing else."""
    return "sha256:" + _sha(_canonical({"platform": platform, "profile": profile, "schema": SCHEMA}))


def check_platform(platform: object) -> list[str]:
    """Problems with a release identity (the five keys of `[platform]`, all required)."""
    if not isinstance(platform, dict) or set(platform) != set(IDENTITY_KEYS):
        return [f"platform: exactly the keys {list(IDENTITY_KEYS)}"]
    errs = []
    if not (isinstance(platform["version"], str) and _VER.match(platform["version"])):
        errs.append("platform.version: an exact version like 1.2.3")
    for key in ("sha256", "archive_sha256"):
        if not (isinstance(platform[key], str) and _SHA.match(platform[key])):
            errs.append(f"platform.{key}: 64 lowercase hex characters")
    if not (isinstance(platform["source_revision"], str) and _REV.match(platform["source_revision"])):
        errs.append("platform.source_revision: 40 lowercase hex characters")
    vp = platform["verifier_pins"]
    if not isinstance(vp, dict) or set(vp) != set(VERIFIER_PINS):
        errs.append(f"platform.verifier_pins: exactly {list(VERIFIER_PINS)}")
    elif not all(isinstance(v, str) and _SHA.match(v) for v in vp.values()):
        errs.append("platform.verifier_pins: 64 lowercase hex characters each")
    return errs


def from_pins(pins: dict) -> dict:
    """The release identity, in the keys of `[platform]`, from `pinning.platform_identity`'s record."""
    return {
        "version": pins["version"],
        "sha256": pins["tree_digest_pin"],
        "source_revision": pins["source_revision"],
        "archive_sha256": pins["archive_sha256"],
        "verifier_pins": {k: pins["verifier_pins"][k] for k in VERIFIER_PINS},
    }


# ------------------------------------------------------------------------------------------- the repository


def repository_key(root: Path, run=subprocess.run) -> str:
    """The project's identity: `host/owner/name` of its repository's `origin`, lower case, without `.git`,
    and `//<directory>` for a project below the repository's root; a directory in no repository with an
    origin is `path:<its real path>`. Reading it writes nothing (no optional locks)."""
    root = Path(os.path.realpath(root))

    def git(*args: str) -> str:
        try:
            p = run(
                ["git", "--no-optional-locks", "-C", str(root), *args],
                capture_output=True,
                text=True,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ""
        return p.stdout.strip() if p.returncode == 0 else ""

    top = git("rev-parse", "--show-toplevel")
    m = _REMOTE.match(git("config", "--get", "remote.origin.url")) if top else None
    if m:
        host = (m.group("h1") or m.group("h2")).lower()
        path = m.group("path").removesuffix(".git").strip("/").lower()
        rel = os.path.relpath(root, os.path.realpath(top))
        if host and path and ".." not in path.split("/") and not rel.startswith(".."):
            return f"{host}/{path}" + ("" if rel == "." else f"//{rel}")
    return f"path:{root}"


def store(env=os.environ, project: Path | None = None, *, home: Path | None = None) -> Path:
    """`<data root>/environments`. Never inside a project or its Git metadata (ADR 0027)."""
    from dev_platform import pathguard
    from dev_platform.locations import data_root

    root, _scope, why = data_root(env, home)
    path = (root / DIR).absolute()
    pathguard.guard(path, f"environment store (from {why})", project)
    return path


def _dir(store_dir: Path, key: str) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", key.lower()).strip("-")[-48:] or "repository"
    return Path(store_dir) / f"{slug}-{_sha(key.encode())[:16]}"


def assigned_root(start: Path, env=os.environ, run=subprocess.run) -> Path | None:
    """The project `start` belongs to when it has an assignment and no dev-platform.toml of its own: `start`
    itself or the root of its Git repository, whichever is assigned; else None. It asks nothing of Git on a
    machine without an environment store, and guards nothing (the output-path guard calls it)."""
    from dev_platform.locations import data_root

    try:
        store_dir = data_root(env)[0] / DIR
    except ConfigError:
        return None
    if not store_dir.is_dir():
        return None
    start = Path(os.path.realpath(start))
    candidates = [start]
    try:
        p = run(
            ["git", "--no-optional-locks", "-C", str(start), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if p.returncode == 0 and p.stdout.strip():
            candidates.append(Path(os.path.realpath(p.stdout.strip())))
    except (OSError, subprocess.TimeoutExpired):
        pass
    for d in candidates:
        if (_dir(store_dir, repository_key(d, run)) / HISTORY).is_file():
            return d
    return None


# ---------------------------------------------------------------------------------------------- the history


@dataclass(frozen=True)
class Assignment:
    sequence: int
    repository: str
    platform: dict
    profile: str | None
    identity: str
    assigned_at: str
    reason: str
    line_sha256: str
    published: dict | None = None  # the published assignment it came from (published.py), if one

    def record(self) -> dict:
        return {
            "schema": SCHEMA,
            "repository": self.repository,
            "sequence": self.sequence,
            "identity": self.identity,
            "platform": self.platform,
            "profile": self.profile,
            "assigned_at": self.assigned_at,
            "reason": self.reason,
        } | ({"published": self.published} if self.published else {})


def history(store_dir: Path, key: str) -> list[Assignment]:
    """Every assignment of the repository, oldest first, after checking the whole chain. [] when it has
    none. ConfigError for a file that is not an intact history of this repository."""
    path = _dir(store_dir, key) / HISTORY
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return []
    except OSError as e:
        raise ConfigError([f"{path}: {e}"]) from None
    out: list[Assignment] = []
    previous = None
    lines = raw.split(b"\n")
    if lines[-1] != b"":
        raise ConfigError([f"{path}: the last line is incomplete; the environment is not used"])
    for n, line in enumerate(lines[:-1], 1):
        where = f"{path}:{n}"
        try:
            doc = json.loads(line)
        except ValueError as e:
            raise ConfigError([f"{where}: not JSON ({e})"]) from None
        if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
            raise ConfigError([f"{where}: not a {SCHEMA} record"])
        if line != _canonical(doc):
            raise ConfigError([f"{where}: not in canonical form (edited by hand?)"])
        problems = check_platform(doc.get("platform"))
        profile = doc.get("profile")
        if profile is not None and not (isinstance(profile, str) and profile):
            problems.append("profile: a profile name or null")
        pub = doc.get("published")
        if pub is not None and not (isinstance(pub, dict) and _VER.match(str(pub.get("release")))):
            problems.append("published: the release whose published assignment this came from")
        if doc.get("repository") != key:
            problems.append(f"repository: {doc.get('repository')!r}, not {key!r}")
        if doc.get("sequence") != n:
            problems.append(f"sequence: {doc.get('sequence')!r}, not {n}")
        if doc.get("previous_sha256") != previous:
            problems.append("previous_sha256: does not name the line before (a line removed or changed)")
        if not problems and doc.get("identity") != identity(doc["platform"], profile):
            problems.append("identity: not the identity of this platform and profile")
        if problems:
            raise ConfigError([f"{where}: {p}" for p in problems])
        previous = _sha(line)
        out.append(
            Assignment(
                n,
                key,
                doc["platform"],
                profile,
                doc["identity"],
                str(doc.get("assigned_at")),
                str(doc.get("reason") or ""),
                previous,
                pub,
            )
        )
    return out


def current(store_dir: Path, key: str) -> Assignment | None:
    h = history(store_dir, key)
    return h[-1] if h else None


def assign(
    store_dir: Path,
    key: str,
    platform: dict,
    profile: str | None,
    reason: str,
    *,
    now: str | None = None,
    published: dict | None = None,
) -> Assignment:
    """Append an assignment (the environment from now on) and return it. The history before it is checked
    first: nothing is appended to a broken one."""
    problems = check_platform(platform)
    if profile is not None and not (isinstance(profile, str) and profile):
        problems.append("profile: a profile name or none")
    if problems:
        raise ConfigError(problems)
    before = history(store_dir, key)
    doc = {
        "schema": SCHEMA,
        "repository": key,
        "sequence": len(before) + 1,
        "previous_sha256": before[-1].line_sha256 if before else None,
        "identity": identity(platform, profile),
        "platform": platform,
        "profile": profile,
        "assigned_at": now or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "reason": reason,
    } | ({"published": published} if published else {})
    line = _canonical(doc)
    d = _dir(store_dir, key)
    d.mkdir(parents=True, exist_ok=True)
    path = d / HISTORY
    if path.is_symlink():
        raise ConfigError([f"{path}: a symbolic link is never written through"])
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, line + b"\n")
        os.fsync(fd)
    finally:
        os.close(fd)
    return history(store_dir, key)[-1]


def rollback(store_dir: Path, key: str, to: int | None = None) -> Assignment:
    """Assign again the environment of entry `to` (default: the one before the current). An append: the
    history keeps what was rolled back from."""
    h = history(store_dir, key)
    if not h:
        raise ConfigError([f"{key}: no environment is assigned"])
    if to is None:
        earlier = [a for a in h if a.identity != h[-1].identity]
        if not earlier:
            raise ConfigError([f"{key}: no earlier environment to roll back to"])
        target = earlier[-1]
    else:
        if not 1 <= to <= len(h):
            raise ConfigError([f"{key}: no entry {to} (the history has {len(h)})"])
        target = h[to - 1]
    if target.identity == h[-1].identity:
        raise ConfigError([f"{key}: entry {target.sequence} is the current environment"])
    return assign(store_dir, key, target.platform, target.profile, f"rollback to entry {target.sequence}")


# ------------------------------------------------------------------------------------------- the resolution


def repository_pin(platform_table: dict) -> dict | None:
    """The release identity a repository's own `[platform]` table holds (ADR 0027), or None when it holds
    none of the keys. A table with some of them is returned as it is: the pin parser reports what is
    missing."""
    held = {k: platform_table[k] for k in IDENTITY_KEYS if k in platform_table}
    return held or None


def resolve_table(platform_table: dict, assigned: Assignment | None, where: str) -> tuple[dict, str]:
    """The `[platform]` table a run uses, and where the environment came from: "repository" (the keys are
    in dev-platform.toml) or "assigned". One source only: a repository that pins a release and has a
    different assignment is refused, never resolved by precedence."""
    pin = repository_pin(platform_table)
    if pin is not None:
        if assigned is not None and pin != assigned.platform:
            raise ConfigError(
                [
                    f"{where}: [platform] pins release {pin.get('version')} and the repository is assigned "
                    f"{assigned.platform['version']} ({assigned.identity}): one source only. Remove the "
                    "release identity from [platform] (`dev-platform env adopt --write` keeps the pinned "
                    "release as the assignment) or assign the pinned release (`dev-platform env use`)"
                ]
            )
        return platform_table, "repository"
    if assigned is None:
        raise ConfigError(
            [
                f"{where}: no environment: [platform] names no release and none is assigned to this "
                "repository. `dev-platform env sync` assigns the published one, `dev-platform env use "
                "--version V` an exact release (docs/environments.md)"
            ]
        )
    table = dict(platform_table) | assigned.platform
    if not table.get("profile") and assigned.profile:
        table["profile"] = assigned.profile
    return table, "assigned"


def of_project(root: Path, env=os.environ, run=subprocess.run) -> tuple[dict, str] | None:
    """The project's resolved `[platform]` table and its source, or None for a project with no environment
    (no release in its dev-platform.toml, or no such file, and no assignment) and for the platform's own
    repository: such a project is built with the release that is running. Refusals as `resolve_table`."""
    import tomllib

    path = Path(root) / "dev-platform.toml"
    table: dict = {}
    if path.is_file():
        try:
            table = tomllib.loads(path.read_text()).get("platform", {})
        except (OSError, tomllib.TOMLDecodeError) as e:
            raise ConfigError([f"{path}: {e}"]) from None
        if not isinstance(table, dict):
            raise ConfigError([f"{path}: platform: must be a table"])
        if table.get("self_hosted") is True:
            return None
    pin = repository_pin(table)
    try:
        store_dir = store(env, Path(root))
    except ConfigError:
        if pin is None:
            return None
        store_dir = None
    assigned = (
        current(store_dir, repository_key(Path(root), run))
        if store_dir is not None and store_dir.is_dir()
        else None
    )
    if pin is None and assigned is None:
        return None
    return resolve_table(table, assigned, str(path))


# ------------------------------------------------------------------------------------------ the operations

CONFIG = "dev-platform.toml"
_IDENTITY_LINE = re.compile(r"^\s*(version|sha256|source_revision|archive_sha256)\s*=")
_TABLE = re.compile(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(#.*)?$")


def project_root(start: Path | None, run=subprocess.run) -> Path:
    """The project an `env` command is about: `start` when given, else the nearest directory holding a
    dev-platform.toml, else the root of the Git repository, else the working directory. A repository needs
    no dev-platform.toml to be assigned an environment."""
    if start is not None:
        return Path(start).resolve()
    here = Path.cwd().resolve()
    for d in [here, *here.parents]:
        if (d / CONFIG).is_file():
            return d
    try:
        p = run(
            ["git", "--no-optional-locks", "-C", str(here), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if p.returncode == 0 and p.stdout.strip():
            return Path(p.stdout.strip()).resolve()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return here


def _platform_table(root: Path) -> dict | None:
    """`[platform]` of the project's dev-platform.toml; {} when the file has none; None without a file."""
    import tomllib

    path = root / CONFIG
    try:
        data = tomllib.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError([f"{path}: {e}"]) from None
    table = data.get("platform", {})
    if not isinstance(table, dict):
        raise ConfigError([f"{path}: platform: must be a table"])
    if table.get("self_hosted") is True:
        raise ConfigError([f"{path} is self-hosted (the platform repository): it has no environment"])
    return table


def _version(v: str) -> tuple[int, int, int]:
    m = _VER.match(v or "")
    if not m:
        raise ConfigError([f"version {v!r}: an exact version like 1.2.3 (no ranges, no latest)"])
    return tuple(int(x) for x in m.groups()[:3])


def _knows_assignments(version: str) -> None:
    if _version(version) < FIRST_RELEASE:
        first = ".".join(map(str, FIRST_RELEASE))
        raise ConfigError(
            [
                f"release {version} reads its pin from dev-platform.toml only: an environment outside the "
                f"repository needs {first} or later (pin older releases in the repository, ADR 0027)"
            ]
        )


def describe(root: Path, store_dir: Path, run=subprocess.run) -> dict:
    """What the project's environment is and where it comes from. Reads only."""
    key = repository_key(root, run)
    table = _platform_table(root)
    assigned = current(store_dir, key)
    out: dict = {
        "schema": SCHEMA,
        "project": str(root),
        "repository": key,
        "store": str(_dir(store_dir, key)),
        "assignment": assigned.record() if assigned else None,
    }
    try:
        resolved, source = resolve_table(table or {}, assigned, str(root / CONFIG))
    except ConfigError as e:
        return out | {"source": None, "problem": "; ".join(e.problems)}
    pin = repository_pin(resolved) or {}
    complete = not check_platform(pin)
    return out | {
        "source": source,
        "platform": pin,
        "profile": resolved.get("profile"),
        "identity": identity(pin, resolved.get("profile")) if complete else None,
    }


# -------------------------------------------------------------------- what a repository holds of the platform
_GLUE_DIRS = ("tools", "scripts", "ci", ".github")
_GLUE_MAX = 256 * 1024
_LAUNCHER = re.compile(r"-m\s+dev_platform\b|dev-platform-launcher|DEV_PLATFORM_REEXEC")
_SETUP_ENV = re.compile(r"\bsetup\s+--print-env\b")
# a line that takes a release identity key out of dev-platform.toml with a text tool
_READS_PIN = re.compile(
    r"^(?!\s*#)(?=.*\b(?:version|sha256|source_revision|archive_sha256)\b)(?=.*\b(?:sed|grep|awk)\b)"
    r".*\bdev-platform\.toml\b",
    re.M,
)
_NAMES_RELEASE = re.compile(
    r"\bDP_(?:VERSION|REVISION|SHA256)\b|source_revision\s*=|repository:\s*[\w.-]+/dev-platform\s*$", re.M
)


def _glue(root: Path) -> list[tuple[Path, str]]:
    """The text files where a repository keeps its scripts and workflows, with their text."""
    files: list[Path] = []
    for d in _GLUE_DIRS:
        for dirpath, dirs, names in os.walk(Path(root) / d):
            dirs[:] = sorted(x for x in dirs if x not in {".git", "node_modules"})
            files += [Path(dirpath) / n for n in sorted(names)]
    out = []
    for f in files:
        try:
            if f.is_symlink() or not f.is_file() or f.stat().st_size > _GLUE_MAX:
                continue
            out.append((f, f.read_text()))
        except (OSError, UnicodeDecodeError):
            continue
    return out


def pin_readers(root: Path) -> list[str]:
    """The scripts that parse the release identity out of dev-platform.toml: they find none once it is
    moved out (`env adopt`)."""
    return [f.relative_to(root).as_posix() for f, text in _glue(root) if _READS_PIN.search(text)]


def _platform_settings(path: Path) -> bool:
    """Whether a formatter or linter file says exactly what the platform's own does. The platform's names the
    release's Rust version and edition by a marker: any value stands for it."""
    import tomllib

    ours = Path(__file__).parent / "bazel" / path.name.removeprefix(".")
    try:
        mine, theirs = tomllib.loads(ours.read_text()), tomllib.loads(path.read_text())
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return False
    return set(mine) == set(theirs) and all(
        theirs[k] == v or (isinstance(v, str) and v.startswith("@@")) for k, v in mine.items()
    )


def platform_content(root: Path) -> list[dict]:
    """What the repository at `root` holds that the platform owns or selects, one entry per finding: `path`,
    `kind` and `what`. Reads only; it judges nothing and changes nothing. `kind` is one of

    - `release-pin`: the exact release, in dev-platform.toml (ADR 0027; `env adopt` moves it out)
    - `infra-pin`: the infrastructure pin, in dev-platform.toml (ADR 0036, open decision O-5)
    - `bazel-version`: `.bazelversion` (the launcher runs the release's Bazel whatever it says)
    - `module-version`: a version of a module the launcher replaces (`env strip` takes both out)
    - `settings-copy`: a formatter or linter file that only repeats the platform's (`bazel lint` uses its own)
    - `launcher`: a script or local action that starts the platform itself (`.github/actions/setup` does),
      or that loads its environment into a shell (`dev-platform bazel` needs none)
    - `reads-pin`: a script that parses the release out of dev-platform.toml (`env adopt` breaks it)
    - `names-release`: a workflow or script that names the platform's release or revision"""
    import tomllib

    from dev_platform.bazel_launch import PLATFORM_MODULES, module_files

    root = Path(root)
    found: list[dict] = []

    def add(path: Path, kind: str, what: str) -> None:
        found.append({"path": path.relative_to(root).as_posix(), "kind": kind, "what": what})

    toml = root / CONFIG
    if toml.is_file():
        try:
            data = tomllib.loads(toml.read_text())
        except (tomllib.TOMLDecodeError, UnicodeDecodeError):
            data = {}
        plat = data.get("platform") if isinstance(data.get("platform"), dict) else {}
        pinned = [k for k in IDENTITY_KEYS if k in plat]
        if pinned:
            add(toml, "release-pin", "[platform] " + ", ".join(pinned))
        if "infra" in data:
            add(toml, "infra-pin", "[infra]")
    if (root / ".bazelversion").is_file():
        add(
            root / ".bazelversion",
            "bazel-version",
            (root / ".bazelversion").read_text(errors="replace").strip(),
        )
    for module in module_files(root):
        for line in module.read_text(errors="replace").splitlines():
            m = None if line.lstrip().startswith("#") else _PLATFORM_DEP.search(line)
            if m and m.group("name") in PLATFORM_MODULES:
                add(module, "module-version", f"{m.group('name')} {m.group('version')}")
    for name in ("rustfmt.toml", "clippy.toml", "ruff.toml"):
        for f in (root / name, root / f".{name}"):
            if f.is_file() and _platform_settings(f):
                add(f, "settings-copy", "the platform's own settings")
    for f, text in _glue(root):
        if _READS_PIN.search(text):
            add(f, "reads-pin", "parses the release out of dev-platform.toml")
        if _LAUNCHER.search(text):
            add(f, "launcher", "starts the platform itself")
        elif _SETUP_ENV.search(text):
            add(f, "launcher", "loads the platform's environment into a shell")
        elif _NAMES_RELEASE.search(text):
            add(f, "names-release", "names the platform's release or revision")
    return found


_PLATFORM_DEP = re.compile(
    r"""(?P<head>\bbazel_dep\(\s*name\s*=\s*["'](?P<name>[A-Za-z0-9_.-]+)["'])"""
    r"""\s*,\s*version\s*=\s*["'](?P<version>[^"']*)["']"""
)


def strip_bazel(root: Path, manifest: dict, *, write: bool, env=os.environ, run=subprocess.run) -> dict:
    """Take the platform's Bazel selections out of the repository (ADR 0036, O-4): the versions of the modules
    the launcher replaces, in MODULE.bazel and the files it includes, and `.bazelversion`. The `bazel_dep`
    itself, every other module and all other configuration are the project's and stay. Only for a project
    with an environment: in any other, plain Bazel still reads these. A profile whose Bazel is declared by
    the project's own `.bazelversion` keeps that file."""
    import difflib

    from dev_platform.bazel_launch import PLATFORM_MODULES, module_files

    root = Path(root)
    found = of_project(root, env, run)
    if found is None:
        raise ConfigError(
            [f"{root}: no environment: without the launcher Bazel reads these versions, so they stay"]
        )
    profile = found[0].get("profile")
    if profile not in manifest["profiles"]:
        raise ConfigError([f"{root}: profile {profile!r} is not in this release: nothing was changed"])
    diff, changes = "", []

    def unversioned(m: re.Match) -> str:
        return m.group("head") if m.group("name") in PLATFORM_MODULES else m.group(0)

    for f in module_files(root):
        before = f.read_text()
        after = "".join(
            line if line.lstrip().startswith("#") else _PLATFORM_DEP.sub(unversioned, line)
            for line in before.splitlines(keepends=True)
        )
        if after != before:
            rel = f.relative_to(root).as_posix()
            changes.append((f, after))
            diff += "".join(
                difflib.unified_diff(
                    before.splitlines(keepends=True), after.splitlines(keepends=True), f"a/{rel}", f"b/{rel}"
                )
            )
    bv = root / ".bazelversion"
    declared = (manifest["profiles"][profile]["tools"].get("bazel") or {}).get("declared_in") or {}
    remove = bv.is_file() and declared.get("file") != ".bazelversion"
    if remove:
        old = bv.read_text().splitlines(keepends=True)
        diff += "".join(difflib.unified_diff(old, [], "a/.bazelversion", "/dev/null"))
    rec = {
        "files": [f.relative_to(root).as_posix() for f, _ in changes] + ([".bazelversion"] if remove else []),
        "diff": diff,
        "written": False,
    }
    if not write:
        return rec
    for f, _after in changes:
        if f.is_symlink():
            raise ConfigError([f"{f}: a symbolic link is never written through"])
    for f, after in changes:
        f.write_text(after)
    if remove:
        bv.unlink()
    return rec | {"written": bool(rec["files"])}


def use(
    root: Path,
    store_dir: Path,
    version: str,
    profile: str | None,
    *,
    identity_of,
    run=subprocess.run,
) -> Assignment:
    """Assign release `version` to the project's repository. `identity_of(version)` gives its published
    identity (`pinning.platform_identity`): the assignment records it, the trusted installer verifies it."""
    _knows_assignments(version)
    table = _platform_table(root)
    if table and repository_pin(table) is not None:
        raise ConfigError(
            [
                f"{root / CONFIG}: [platform] pins release {table.get('version')}: the repository has one "
                "source of its environment. `dev-platform env adopt --write` moves that pin out of the "
                "repository; then `env use` changes it"
            ]
        )
    if table is not None and table.get("profile") and profile and profile != table["profile"]:
        raise ConfigError(
            [
                f"{root / CONFIG}: the project chooses profile {table['profile']!r}; "
                f"--profile {profile!r} differs"
            ]
        )
    if table is None or not table.get("profile"):
        if not profile:
            raise ConfigError(["--profile is needed: the project's dev-platform.toml chooses none"])
    else:
        profile = None  # the project's own file chooses it
    platform = from_pins(identity_of(version))
    key = repository_key(root, run)
    now = current(store_dir, key)
    if now is not None and now.platform == platform and now.profile == profile:
        return now
    return assign(store_dir, key, platform, profile, f"env use --version {version}")


def strip_pin(text: str) -> str:
    """dev-platform.toml without the release identity: the identity keys of `[platform]` and the whole
    `[platform.verifier_pins]` table removed, every other line kept."""
    out: list[str] = []
    table = None
    for line in text.splitlines(keepends=True):
        m = _TABLE.match(line)
        if m:
            table = m.group(1).replace(" ", "")
            if table == "platform.verifier_pins":
                continue
        elif table == "platform.verifier_pins":
            if line.strip() and not line.lstrip().startswith("#"):
                continue
            if not line.strip():
                continue
        elif table == "platform" and _IDENTITY_LINE.match(line):
            continue
        out.append(line)
    return re.sub(r"\n{3,}", "\n\n", "".join(out))


def adopt(root: Path, store_dir: Path, *, write: bool, run=subprocess.run) -> dict:
    """Make the release the repository pins its assignment, and with `write` take the pin out of
    dev-platform.toml (the project's profile and every other table stay). Without `write` the file is not
    touched and the proposal is returned."""
    import difflib
    import tomllib

    path = root / CONFIG
    table = _platform_table(root)
    if table is None:
        raise ConfigError([f"{path}: not found: nothing to adopt (`dev-platform env use` assigns a release)"])
    pin = repository_pin(table)
    if pin is None:
        raise ConfigError([f"{path}: [platform] pins no release: nothing to adopt"])
    problems = check_platform(pin)
    if problems:
        raise ConfigError(
            [f"{path}: {p}" for p in problems]
            + ["a pin from before 0.17.0 is migrated first: `dev-platform update --to VERSION --write`"]
        )
    _knows_assignments(pin["version"])
    before = path.read_text()
    after = strip_pin(before)
    try:
        old, new = tomllib.loads(before), tomllib.loads(after)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError([f"{path}: cannot take the pin out of this file ({e}): edit it by hand"]) from None
    kept = {k: v for k, v in old.get("platform", {}).items() if k not in IDENTITY_KEYS}
    rest_same = {k: v for k, v in old.items() if k != "platform"} == {
        k: v for k, v in new.items() if k != "platform"
    }
    if new.get("platform", {}) != kept or not rest_same:
        raise ConfigError(
            [f"{path}: the pin cannot be taken out of this file without another change: edit it by hand"]
        )
    key = repository_key(root, run)
    now = current(store_dir, key)
    if now is not None and now.platform != pin:
        raise ConfigError(
            [
                f"{path}: pins {pin['version']}, and the repository is assigned {now.platform['version']}: "
                "decide which (`env rollback`, or edit the pin) before adopting"
            ]
        )
    diff = "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True), after.splitlines(keepends=True), f"a/{CONFIG}", f"b/{CONFIG}"
        )
    )
    rec = {
        "file": str(path),
        "repository": key,
        "diff": diff,
        "written": False,
        "environment": identity(pin, table.get("profile")),
        "pin_readers": pin_readers(root),
    }
    if not write:
        return rec | {"would_assign": rec["environment"]}
    assigned = now if now is not None and now.profile is None else None
    if assigned is None:
        assigned = assign(store_dir, key, pin, None, f"adopted from {CONFIG}")
    if path.is_symlink():
        raise ConfigError([f"{path}: a symbolic link is never written through"])
    path.write_text(after)
    return rec | {"written": True, "assignment": assigned.record()}
