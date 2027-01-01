"""npm packages in the dependency lifecycle, without npm (ADR 0035).

A project names the directories whose `package.json` declares npm packages (`dependencies.toml`, `[npm]`).
This module resolves each directory's graph from the npm registry's metadata and writes it into
`dependencies.lock`; the platform's lock-only extension hands that graph to rules_js, which fetches each
archive by the sha512 the registry publishes and lays out `node_modules` in Bazel's output tree. npm, npx,
pnpm, yarn and corepack never execute.

What is resolved, and how it differs from `npm install`:

- every directory is one graph of its own: `dependencies`, `devDependencies`, `optionalDependencies` and the
  directory's own non-optional `peerDependencies` are its roots;
- a requirement takes a version the graph already holds when one satisfies it, else the version an earlier
  lock chose, else the registry's `latest` when it satisfies, else the highest that satisfies;
- `overrides` (the flat form: a package name to a requirement) replace the requirement of every dependency on
  that package below the roots;
- a peer dependency is linked to the root's version of the peer when that satisfies it, else to the highest
  version in the graph that does; a peer that is not optional and has no such version is added to the graph;
- optional dependencies are locked for every platform (rules_js selects by os and cpu at build time);
- only registry packages: a git, URL, file, link or workspace source is refused, as is a bundled dependency;
- a package's install scripts never run unless `[npm] built` names the package.
"""

from __future__ import annotations

import json
import re
import urllib.request
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from dev_platform.errors import ConfigError
from dev_platform.npm_semver import Range, Version, is_range

REGISTRY = "https://registry.npmjs.org/"
ACCEPT = "application/vnd.npm.install-v1+json"  # the registry's abbreviated metadata: what an installer needs
MANIFEST = "package.json"
ROOT_KINDS = (
    ("dependencies", "prod"),
    ("devDependencies", "dev"),
    ("optionalDependencies", "optional"),
)
EDGE_KINDS = ("normal", "optional", "peer")
_NAME = re.compile(r"^(?:@[A-Za-z0-9][A-Za-z0-9._~-]*/)?[A-Za-z0-9._~-]{1,214}$")
_TAG = re.compile(r"^[A-Za-z][A-Za-z0-9._-]*$")
_NOT_REGISTRY = re.compile(
    r"^(git[+:]|https?:|file:|link:|workspace:|github:|gitlab:|bitbucket:|[\w.-]+/[\w.-]+$)"
)
_INTEGRITY = re.compile(r"^sha512-[A-Za-z0-9+/]{86}==$")
_DIRECTORY = re.compile(r"^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$")


# ---------------------------------------------------------------------------------------------- declarations


@dataclass(frozen=True)
class Spec:
    """One requirement: the registry package and either a range or a distribution tag."""

    package: str
    text: str  # as written, less an `npm:<package>@` prefix
    tag: bool

    def range(self) -> Range:
        return Range.parse(self.text)


def parse_spec(name: str, spec: object, where: str) -> Spec:
    if not isinstance(spec, str):
        raise ConfigError([f"{where}: {name}: a requirement string is required"])
    package, text = name, spec.strip()
    if text.startswith("npm:"):
        package, at, text = text[4:].rpartition("@")
        if not package:  # `npm:name` or `npm:@scope/name`: no requirement
            package, text = at + text, "*"
    if not _NAME.match(package):
        raise ConfigError([f"{where}: {package!r} is not an npm package name"])
    if _NOT_REGISTRY.match(text):
        raise ConfigError(
            [
                f"{where}: {name}: {spec!r} is not a registry requirement (git, URL, file, link, workspace "
                "sources are not supported: the platform locks registry packages by their published sha512)"
            ]
        )
    if is_range(text):
        return Spec(package, text, False)
    if _TAG.match(text):
        return Spec(package, text, True)
    raise ConfigError([f"{where}: {name}: {spec!r} is neither a version range nor a distribution tag"])


@dataclass(frozen=True)
class NpmDirectory:
    """The npm declarations of one directory: its `package.json`, less everything but dependencies."""

    path: str
    roots: tuple[tuple[str, str, str], ...]  # (kind, name, requirement), sorted
    overrides: tuple[tuple[str, str], ...]

    def canonical(self) -> dict:
        return {
            "path": self.path,
            "roots": [list(r) for r in self.roots],
            "overrides": [list(o) for o in self.overrides],
        }


@dataclass(frozen=True)
class NpmDeclarations:
    directories: tuple[NpmDirectory, ...] = ()
    built: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.directories)

    def canonical(self) -> dict:
        return {"directories": [d.canonical() for d in self.directories], "built": sorted(self.built)}


def parse_table(table: object, where: str) -> tuple[tuple[str, ...], tuple[str, ...], list[str]]:
    """`[npm]` of dependencies.toml: (directories, built, problems)."""
    if table in (None, {}):
        return (), (), []
    if not isinstance(table, dict):
        return (), (), [f"{where}: npm must be a table"]
    errs = [f"{where}: npm: unknown key {k!r}" for k in sorted(set(table) - {"directories", "built"})]
    dirs = table.get("directories", [])
    if not (isinstance(dirs, list) and dirs and all(isinstance(d, str) for d in dirs)):
        errs.append(f"{where}: npm.directories must list the directories whose {MANIFEST} declares packages")
        dirs = []
    for d in dirs:
        if d != "." and (not _DIRECTORY.match(d) or ".." in d.split("/")):
            errs.append(f"{where}: npm.directories: {d!r} is not a directory of the project")
    if len(set(dirs)) != len(dirs):
        errs.append(f"{where}: npm.directories: a directory is listed twice")
    built = table.get("built", [])
    if not (isinstance(built, list) and all(isinstance(b, str) and _NAME.match(b) for b in built)):
        errs.append(f"{where}: npm.built must list package names")
        built = []
    return tuple(sorted(dirs)), tuple(sorted(set(built))), errs


def read_directory(project: Path, path: str) -> NpmDirectory:
    f = Path(project) / path / MANIFEST
    if not f.is_file():
        raise ConfigError([f"{f}: not found (dependencies.toml lists {path!r} under [npm] directories)"])
    try:
        data = json.loads(f.read_text())
    except json.JSONDecodeError as e:
        raise ConfigError([f"{f}: not JSON: {e}"]) from e
    return parse_manifest(data, path, str(f))


def parse_manifest(data: object, path: str, where: str) -> NpmDirectory:
    if not isinstance(data, dict):
        raise ConfigError([f"{where}: a JSON object is required"])
    errs: list[str] = []
    if data.get("workspaces"):
        errs.append(f"{where}: workspaces are not supported: list each directory under [npm] directories")
    if data.get("bundleDependencies") or data.get("bundledDependencies"):
        errs.append(f"{where}: bundled dependencies are not supported")
    roots: dict[str, tuple[str, str, str]] = {}
    meta = data.get("peerDependenciesMeta") or {}
    sections = [*ROOT_KINDS, ("peerDependencies", "peer")]
    for key, kind in sections:
        table = data.get(key) or {}
        if not isinstance(table, dict):
            errs.append(f"{where}: {key} must be an object")
            continue
        for name, spec in sorted(table.items()):
            if kind == "peer" and (name in roots or (meta.get(name) or {}).get("optional")):
                continue  # an optional peer is the consumer's to supply; one declared above is a root already
            try:
                parse_spec(name, spec, f"{where}: {key}")
            except ConfigError as e:
                errs += e.problems
                continue
            roots[name] = (kind, name, spec.strip())  # a later section wins, as in npm (optional over prod)
    overrides = []
    table = data.get("overrides") or {}
    if not isinstance(table, dict):
        errs.append(f"{where}: overrides must be an object")
        table = {}
    for name, spec in sorted(table.items()):
        if not isinstance(spec, str):
            errs.append(
                f"{where}: overrides: {name}: only the flat form (package name to requirement) is supported"
            )
            continue
        if spec.startswith("$"):  # npm: the requirement of the root's own dependency of that name
            ref = roots.get(spec[1:])
            if ref is None:
                errs.append(f"{where}: overrides: {name}: {spec} names no dependency of this package")
                continue
            spec = ref[2]
        try:
            parse_spec(name, spec, f"{where}: overrides")
        except ConfigError as e:
            errs += e.problems
            continue
        overrides.append((name, spec.strip()))
    if errs:
        raise ConfigError(errs)
    return NpmDirectory(path, tuple(sorted(roots.values())), tuple(overrides))


def read_declarations(project: Path, directories: tuple[str, ...], built: tuple[str, ...]) -> NpmDeclarations:
    return NpmDeclarations(tuple(read_directory(project, d) for d in directories), built)


# -------------------------------------------------------------------------------------------------- registry


def _http_get(url: str, accept: str | None = None) -> bytes:
    if not url.startswith("https://"):
        raise ConfigError([f"refusing non-https source {url}"])
    headers = {"User-Agent": "dev-platform-deps"}
    if accept:
        headers["Accept"] = accept
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120) as r:  # noqa: S310
        return r.read()


def package_url(name: str, base: str = REGISTRY) -> str:
    return base + name.replace("/", "%2f")


class Registry:
    def __init__(self, get: Callable[..., bytes] = _http_get, base: str = REGISTRY):
        self.get, self.base = get, base
        self._docs: dict[str, dict] = {}

    def packument(self, name: str) -> dict:
        if name not in self._docs:
            try:
                doc = json.loads(self.get(package_url(name, self.base), ACCEPT))
            except ConfigError:
                raise
            except Exception as e:  # network errors become a refusal
                raise ConfigError([f"npm registry: {name}: {e}"]) from e
            if not isinstance(doc, dict) or not isinstance(doc.get("versions"), dict):
                raise ConfigError([f"npm registry: {name}: no versions"])
            self._docs[name] = doc
        return self._docs[name]


# ------------------------------------------------------------------------------------------------ resolution


def pkg_id(name: str, version: str) -> str:
    return f"{name}@{version}"


class Resolver:
    """Resolves one directory. `prefer`: package name -> versions an earlier lock chose."""

    def __init__(self, registry: Registry, prefer: dict[str, set[str]] | None = None):
        self.registry = registry
        self.prefer = prefer or {}

    def _choose(self, spec: Spec, held: dict[str, dict], first: str | None = None) -> str | None:
        """The version for `spec`: `first` if it satisfies, else as the module's description orders them."""
        doc = self.registry.packument(spec.package)
        versions = doc["versions"]
        if spec.tag:
            v = (doc.get("dist-tags") or {}).get(spec.text)
            return v if v in versions else None
        rng = spec.range()
        matching = {}
        for text in versions:
            try:
                v = Version.parse(text)
            except ConfigError:
                continue
            if rng.matches(v):
                matching[text] = v
        if not matching:
            return None
        if first in matching:
            return first
        for pool in (held, self.prefer.get(spec.package, ())):
            known = [t for t in matching if t in pool]
            if known:
                return max(known, key=matching.get)
        latest = (doc.get("dist-tags") or {}).get("latest")
        return latest if latest in matching else max(matching, key=matching.get)

    def resolve(self, d: NpmDirectory, built: tuple[str, ...] = ()) -> dict:
        where = f"{d.path}/{MANIFEST}"
        overrides = {n: parse_spec(n, s, where) for n, s in d.overrides}
        held: dict[str, dict[str, dict]] = {}  # package -> version -> the registry's manifest of it
        edges: dict[str, list[dict]] = {}
        queue: deque[tuple[str, str]] = deque()
        problems: list[str] = []

        def take(spec: Spec, first: str | None = None) -> str | None:
            v = self._choose(spec, held.get(spec.package, {}), first)
            if v is None:
                return None
            if v not in held.setdefault(spec.package, {}):
                held[spec.package][v] = self.registry.packument(spec.package)["versions"][v]
                queue.append((spec.package, v))
            return pkg_id(spec.package, v)

        roots = []
        for kind, name, text in d.roots:
            spec = parse_spec(name, text, where)
            pid = take(spec)
            if pid is None:
                if kind != "optional":
                    problems.append(f"{where}: {name}: no version of {spec.package} satisfies {text!r}")
                continue
            roots.append({"name": name, "id": pid, "req": text, "kind": kind})
        root_version = {r["id"].rpartition("@")[0]: r["id"].rpartition("@")[2] for r in roots}

        def drain() -> None:
            while queue:
                package, version = queue.popleft()
                m = held[package][version]
                pid = pkg_id(package, version)
                out = edges.setdefault(pid, [])
                optional = m.get("optionalDependencies") or {}
                normal = {n: s for n, s in (m.get("dependencies") or {}).items() if n not in optional}
                for kind, table in (("normal", normal), ("optional", optional)):
                    for name, text in sorted(table.items()):
                        try:
                            spec = parse_spec(name, text, pid)
                            spec = overrides.get(spec.package, spec)
                            target = take(spec)
                        except ConfigError as e:
                            if kind == "optional":
                                continue  # npm: an optional dependency that cannot be had is left out
                            problems.extend(e.problems)
                            continue
                        if target is None:
                            if kind != "optional":
                                problems.append(
                                    f"{pid}: {name}: no version of {spec.package} satisfies {spec.text!r}"
                                )
                            continue
                        out.append({"name": name, "id": target, "req": spec.text, "kind": kind})

        def link_peers(pid: str, optional_pass: bool) -> None:
            """The peer edges of one package: the required ones (which may add packages), or, once the graph
            is complete, the optional ones, which link to what the graph holds and add nothing."""
            package, _, version = pid.rpartition("@")
            m = held[package][version]
            meta = m.get("peerDependenciesMeta") or {}
            own = {e["name"] for e in edges.get(pid, [])}
            for name, text in sorted((m.get("peerDependencies") or {}).items()):
                optional = bool((meta.get(name) or {}).get("optional"))
                if name in own or optional != optional_pass:
                    continue  # the package depends on it as well (that edge stands), or the other pass
                try:
                    spec = parse_spec(name, text, pid)
                except ConfigError as e:
                    problems.extend(e.problems)
                    continue
                spec = overrides.get(spec.package, spec)
                have = held.get(spec.package, {})
                if optional and not have:
                    continue  # an optional peer nobody brought in stays out
                # the root's version when it satisfies, else one the graph holds, else (required) a new one
                v = self._choose(spec, have, root_version.get(spec.package))
                target = take(spec, v) if v is not None and (v in have or not optional) else None
                if target is None:
                    if not optional:
                        problems.append(
                            f"{pid}: peer {name}: no version of {spec.package} satisfies {spec.text!r}"
                        )
                    continue
                edges.setdefault(pid, []).append(
                    {"name": name, "id": target, "req": spec.text, "kind": "peer"}
                )

        peered: set[str] = set()
        while True:
            drain()
            todo = sorted(pkg_id(p, v) for p, vs in held.items() for v in vs if pkg_id(p, v) not in peered)
            if not todo:
                break
            for pid in todo:
                peered.add(pid)
                link_peers(pid, optional_pass=False)
        for pid in sorted(peered):
            link_peers(pid, optional_pass=True)
        if problems:
            raise ConfigError(sorted(set(problems)))

        packages = []
        scripted = set()
        for package in sorted(held):
            for version in sorted(held[package], key=Version.parse):
                m = held[package][version]
                pid = pkg_id(package, version)
                dist = m.get("dist") or {}
                integrity, tarball = dist.get("integrity", ""), dist.get("tarball", "")
                if not _INTEGRITY.match(integrity):
                    problems.append(f"{pid}: the registry publishes no sha512 for it")
                if not tarball.startswith(self.registry.base):
                    problems.append(f"{pid}: its archive ({tarball}) is not the registry's")
                entry = {
                    "id": pid,
                    "name": package,
                    "version": version,
                    "tarball": tarball,
                    "integrity": integrity,
                    "bin": bool(m.get("bin")),
                    "dependencies": sorted(edges.get(pid, []), key=lambda e: (e["name"], e["kind"])),
                }
                for key in ("os", "cpu", "libc"):
                    if m.get(key):
                        entry[key] = sorted(m[key]) if isinstance(m[key], list) else [m[key]]
                if m.get("hasInstallScript"):
                    entry["scripts"] = True
                    scripted.add(package)
                if m.get("deprecated"):
                    entry["deprecated"] = str(m["deprecated"])
                packages.append(entry)
        if problems:
            raise ConfigError(sorted(set(problems)))
        return {
            "roots": sorted(roots, key=lambda r: r["name"]),
            "packages": packages,
            "built": sorted(set(built) & scripted),
        }


def lock(
    decl: NpmDeclarations,
    *,
    previous: dict | None = None,
    unlock: set[str] | None = None,
    get: Callable[..., bytes] | None = None,
) -> dict:
    """The lock's `npm` section. `unlock` as in `deps.lock`: None keeps every earlier choice that still
    satisfies, a set re-resolves those packages, the empty set re-resolves all."""
    registry = Registry(get) if get else Registry()
    out: dict = {"registry": registry.base, "directories": {}}
    used: set[str] = set()
    for d in decl.directories:
        prefer: dict[str, set[str]] = {}
        before = ((previous or {}).get("directories") or {}).get(d.path) or {}
        if unlock != set():
            for p in before.get("packages", []):
                if unlock is None or p["name"] not in unlock:
                    prefer.setdefault(p["name"], set()).add(p["version"])
        section = Resolver(registry, prefer).resolve(d, decl.built)
        used |= set(section["built"])
        out["directories"][d.path] = section
    idle = sorted(set(decl.built) - used)
    if idle:
        raise ConfigError(
            [
                f"dependencies.toml: npm.built: {', '.join(idle)}: no locked package of that name has "
                "install scripts"
            ]
        )
    return out


# ---------------------------------------------------------------------------------------------------- verify


def verify(decl: NpmDeclarations, section: dict | None) -> list[str]:
    """Offline check of the lock's npm section against the declarations."""
    if not decl and not section:
        return []
    if not section:
        return ["dependencies.lock has no npm section for the declared directories"]
    problems: list[str] = []
    registry = section.get("registry")
    if registry != REGISTRY:
        problems.append(f"npm: registry {registry!r} is not {REGISTRY}")
    locked = section.get("directories") or {}
    declared = {d.path: d for d in decl.directories}
    for path in sorted(set(locked) - set(declared)):
        problems.append(f"npm: {path}: locked but not listed under [npm] directories")
    for path, d in sorted(declared.items()):
        sec = locked.get(path)
        if sec is None:
            problems.append(f"npm: {path}: not locked: run `dev-platform deps lock --write`")
            continue
        w = f"npm: {path}"
        pkgs = {p["id"]: p for p in sec.get("packages", [])}
        for pid, p in pkgs.items():
            if pid != pkg_id(p.get("name", ""), p.get("version", "")):
                problems.append(f"{w}: {pid}: id does not match name and version")
            if not _INTEGRITY.match(p.get("integrity", "")):
                problems.append(f"{w}: {pid}: no sha512")
            if not str(p.get("tarball", "")).startswith(REGISTRY):
                problems.append(f"{w}: {pid}: its archive is not the registry's")
            for e in p.get("dependencies", []):
                problems += _edge_problems(w, pid, e, pkgs)
        roots = {r["name"]: r for r in sec.get("roots", [])}
        for kind, name, text in d.roots:
            r = roots.get(name)
            if r is None:
                if kind != "optional":
                    problems.append(f"{w}: {name} has no locked root")
                continue
            if r.get("req") != text or r.get("kind") != kind:
                problems.append(f"{w}: {name}: locked for {r.get('req')!r}, {MANIFEST} declares {text!r}")
            problems += _edge_problems(w, MANIFEST, r, pkgs, kinds=("prod", "dev", "optional", "peer"))
        for name in sorted(set(roots) - {n for _, n, _ in d.roots}):
            problems.append(f"{w}: {name}: a locked root that {MANIFEST} does not declare")
        reach, stack = set(), [r["id"] for r in roots.values()]
        while stack:
            pid = stack.pop()
            if pid in reach or pid not in pkgs:
                continue
            reach.add(pid)
            stack += [e["id"] for e in pkgs[pid].get("dependencies", [])]
        for pid in sorted(set(pkgs) - reach):
            problems.append(f"{w}: {pid}: not reachable from a declared dependency")
        scripted = {p["name"] for p in pkgs.values() if p.get("scripts")}
        if sorted(sec.get("built", [])) != sorted(set(decl.built) & scripted):
            problems.append(f"{w}: the packages whose install scripts run are not those [npm] built lists")
    return problems


def _edge_problems(w: str, frm: str, e: dict, pkgs: dict, kinds: tuple[str, ...] = EDGE_KINDS) -> list[str]:
    t = pkgs.get(e.get("id"))
    if e.get("kind") not in kinds:
        return [f"{w}: {frm}: {e.get('name')}: unknown kind {e.get('kind')!r}"]
    if t is None:
        return [f"{w}: {frm}: depends on {e.get('id')}, which the lock does not contain"]
    try:
        spec = parse_spec(e["name"], e["req"], w)
    except ConfigError as err:
        return err.problems
    if not spec.tag and not spec.range().matches(Version.parse(t["version"])):
        return [f"{w}: {frm}: {e['id']} does not satisfy {e['name']} {e['req']}"]
    return []


def versions(section: dict | None) -> dict[str, set[str]]:
    """`npm:<name>` -> the locked versions, over all directories (for `deps` change reports)."""
    out: dict[str, set[str]] = {}
    for sec in ((section or {}).get("directories") or {}).values():
        for p in sec.get("packages", []):
            out.setdefault("npm:" + p["name"], set()).add(p["version"])
    return out


__all__ = [
    "NpmDeclarations",
    "NpmDirectory",
    "Registry",
    "Resolver",
    "lock",
    "parse_manifest",
    "parse_table",
    "read_declarations",
    "verify",
    "versions",
]
