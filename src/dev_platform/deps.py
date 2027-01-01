"""The project's dependency lifecycle without Cargo (ADR 0029 decision 4; #190).

`dependencies.toml` (project-owned) declares direct dependencies once. `dev-platform deps lock` resolves the
full transitive crate graph from the crates.io sparse index, Cargo-compatibly (one version per semver-
compatibility class, features unified, optional dependencies activated by features, platform-specific
dependencies by the approved target triples, the toolchain's Rust version respected), downloads every selected
archive by the index's sha256, reads what Bazel needs from its manifest, and writes `dependencies.lock`. `deps
update [names]` re-resolves without the lock's preference (for the named crates, or all). `deps verify` proves
offline that the lock is the declarations' lock and is complete and consistent. Cargo never runs; nothing here
executes a crate's code.

dependencies.toml:

    [crates]
    serde = { version = "1.0", features = ["derive"] }
    libc = "0.2"
    cc = { version = "1", kind = "build" }               # for the project's own build scripts (host)
    nix = { version = "0.29", target = "cfg(unix)" }
    my_rand = { package = "rand", version = "0.8", default-features = false }

    [platforms]
    targets = ["aarch64-apple-ios"]                     # beyond the profile's hosts and targets
    python = "3.14"                                     # one of the profile's CPythons (ADR 0035)
    node = "22"                                         # one of the profile's Node.js lines
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile
import tomllib
import urllib.request
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path

from dev_platform import rustcfg
from dev_platform.crate_semver import Requirement, Version
from dev_platform.errors import ConfigError

DECLARATIONS = "dependencies.toml"
LOCK = "dependencies.lock"
SCHEMA = "dev-platform.dependencies-lock/v1"
INDEX = "https://index.crates.io/"
DOWNLOAD = "https://static.crates.io/crates/{name}/{name}-{version}.crate"
_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_CRATE_KEYS = {"version", "features", "default-features", "package", "kind", "target", "optional"}
KINDS = ("normal", "build")
# crates whose purpose is to run Cargo: never in a lock
REFUSED_CRATES = {
    "cargo_metadata": "it runs `cargo metadata`",
    "escargot": "it runs `cargo build`",
    "cargo": "it is Cargo",
}
MAX_PASSES = 64


# ----------------------------------------------------------------------------------------------- declarations


@dataclass(frozen=True)
class Declared:
    name: str  # the name the project's code uses
    package: str  # the crate on crates.io
    req: Requirement
    features: tuple[str, ...]
    default_features: bool
    kind: str
    target: str | None

    def canonical(self) -> dict:
        return {
            "name": self.name,
            "package": self.package,
            "version": str(self.req),
            "features": sorted(self.features),
            "default_features": self.default_features,
            "kind": self.kind,
            "target": self.target,
        }


@dataclass(frozen=True)
class Declarations:
    crates: tuple[Declared, ...]
    extra_targets: tuple[str, ...]
    python: tuple = ()  # pydeps.DeclaredDist
    python_version: str | None = None  # [platforms].python: the CPython line the project builds on
    node_version: str | None = None  # [platforms].node: the Node.js line the project builds on
    npm_directories: tuple[str, ...] = ()  # [npm].directories: where a package.json declares npm packages
    npm_built: tuple[str, ...] = ()  # [npm].built: the packages whose install scripts run
    npm: object = None  # npmdeps.NpmDeclarations, once the directories' package.json files are read

    def digest(self) -> str:
        body = {"crates": [c.canonical() for c in self.crates], "targets": sorted(self.extra_targets)}
        if self.python:
            body["python"] = [d.canonical() for d in self.python]
        # a lock is resolved for one CPython: another selection is another lock
        if self.python_version:
            body["python_version"] = self.python_version
        if self.npm_directories:
            if self.npm is None:
                raise ConfigError([f"{DECLARATIONS}: the npm directories' package.json files were not read"])
            body["npm"] = self.npm.canonical()
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def parse_declarations(text: str, where: str = DECLARATIONS) -> Declarations:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError([f"{where}: {e}"]) from e
    errs: list[str] = []
    for key in sorted(set(data) - {"crates", "npm", "platforms", "python"}):
        errs.append(f"{where}: unknown table or key {key!r}")
    from dev_platform import pydeps

    python, perrs = pydeps.parse_table(data.get("python") or {}, where)
    errs += perrs
    from dev_platform import npmdeps

    npm_dirs, npm_built, nerrs = npmdeps.parse_table(data.get("npm"), where)
    errs += nerrs
    crates: list[Declared] = []
    for name, spec in sorted((data.get("crates") or {}).items()):
        w = f"{where}: crates.{name}"
        if not _NAME.match(name):
            errs.append(f"{w}: not a crate name")
            continue
        if isinstance(spec, str):
            spec = {"version": spec}
        if not isinstance(spec, dict):
            errs.append(f"{w}: a version string or a table is required")
            continue
        unknown = sorted(set(spec) - _CRATE_KEYS)
        if unknown:
            errs.append(f"{w}: unknown keys {unknown} (allowed: {sorted(_CRATE_KEYS - {'optional'})})")
            continue
        if "optional" in spec:
            errs.append(f"{w}: optional is not meaningful for a project's declaration")
            continue
        if "version" not in spec or not isinstance(spec["version"], str):
            errs.append(
                f'{w}: version (a requirement such as "1.0") is required: git and path sources are not'
            )
            continue
        try:
            req = Requirement.parse(spec["version"])
        except ConfigError as e:
            errs += [f"{w}: {p}" for p in e.problems]
            continue
        feats = spec.get("features", [])
        if not (isinstance(feats, list) and all(isinstance(f, str) for f in feats)):
            errs.append(f"{w}: features must be a list of strings")
            continue
        kind = spec.get("kind", "normal")
        if kind not in KINDS:
            errs.append(f"{w}: kind must be one of {list(KINDS)}")
            continue
        target = spec.get("target")
        if target is not None:
            try:
                rustcfg.matches(target, next(iter(rustcfg.TARGETS)))
            except ConfigError as e:
                errs += [f"{w}: {p}" for p in e.problems]
                continue
        package = spec.get("package", name)
        if not (isinstance(package, str) and _NAME.match(package)):
            errs.append(f"{w}: package must be a crate name")
            continue
        df = spec.get("default-features", True)
        if not isinstance(df, bool):
            errs.append(f"{w}: default-features must be true or false")
            continue
        crates.append(Declared(name, package, req, tuple(feats), df, kind, target))
    plat = data.get("platforms") or {}
    if set(plat) - {"targets", "python", "node"}:
        errs.append(f"{where}: platforms: only `targets`, `python` and `node` are allowed")
    selected = {}
    for key, pattern in (("python", r"3\.\d+"), ("node", r"\d+")):
        value = plat.get(key)
        if value is not None and not (isinstance(value, str) and re.fullmatch(pattern, value)):
            errs.append(
                f"{where}: platforms.{key} must be a version line the profile pins, such as "
                + ('"3.14"' if key == "python" else '"22"')
            )
            value = None
        selected[key] = value
    extra = plat.get("targets", [])
    if not (isinstance(extra, list) and all(isinstance(t, str) for t in extra)):
        errs.append(f"{where}: platforms.targets must be a list of target triples")
        extra = []
    for t in extra:
        if t not in rustcfg.TARGETS:
            errs.append(f"{where}: platforms.targets: {t} is not an approved target triple")
    if errs:
        raise ConfigError(errs)
    return Declarations(
        tuple(crates),
        tuple(sorted(set(extra))),
        tuple(python),
        selected["python"],
        selected["node"],
        npm_dirs,
        npm_built,
    )


# ------------------------------------------------------------------------------------------------------ index


def index_path(name: str) -> str:
    n = name.lower()
    if len(n) <= 2:
        return f"{len(n)}/{n}"
    if len(n) == 3:
        return f"3/{n[0]}/{n}"
    return f"{n[:2]}/{n[2:4]}/{n}"


def _http_get(url: str) -> bytes:
    if not url.startswith("https://"):
        raise ConfigError([f"refusing non-https source {url}"])
    req = urllib.request.Request(url, headers={"User-Agent": "dev-platform-deps"})  # noqa: S310
    with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310
        return r.read()


@dataclass
class Release:
    name: str
    version: Version
    deps: list[dict]
    features: dict[str, list[str]]
    cksum: str
    yanked: bool
    rust_version: str | None
    links: str | None


class SparseIndex:
    """The crates.io sparse index, read once per crate per run."""

    def __init__(self, get: Callable[[str], bytes] = _http_get, base: str = INDEX):
        self.get, self.base = get, base
        self._cache: dict[str, list[Release]] = {}

    def releases(self, name: str) -> list[Release]:
        key = name.lower()
        if key not in self._cache:
            try:
                body = self.get(self.base + index_path(name)).decode()
            except ConfigError:
                raise
            except Exception as e:  # network errors become a refusal
                raise ConfigError([f"crate index: {name}: {e}"]) from e
            out = []
            for line in body.splitlines():
                if not line.strip():
                    continue
                e = json.loads(line)
                try:
                    v = Version.parse(e["vers"])
                except ConfigError:
                    continue
                feats = dict(e.get("features") or {})
                feats.update(e.get("features2") or {})
                out.append(
                    Release(
                        e["name"],
                        v,
                        e.get("deps") or [],
                        feats,
                        e["cksum"],
                        bool(e.get("yanked")),
                        e.get("rust_version"),
                        e.get("links"),
                    )
                )
            self._cache[key] = out
        return self._cache[key]


# --------------------------------------------------------------------------------------------------- features


def _rv_ok(rel: Release, rust_version: Version | None) -> bool:
    if rust_version is None or not rel.rust_version:
        return True
    parts = [*rel.rust_version.split("-")[0].split("."), "0", "0"][:3]
    try:
        need = Version(int(parts[0]), int(parts[1]), int(parts[2]))
    except ValueError:
        return True
    return need <= rust_version


def dep_key(d: dict) -> str:
    """The name a dependency is known by in its dependent's code and feature table."""
    return d["name"]


def dep_package(d: dict) -> str:
    return d.get("package") or d["name"]


def expand(rel: Release, requested: Iterable[str]) -> tuple[set[str], set[str], dict[str, set[str]]]:
    """Cargo's feature expansion within one package: (enabled features, activated optional dependency names,
    features requested of each dependency)."""
    optional = {dep_key(d) for d in rel.deps if d.get("optional")}
    explicit = {v[4:] for vals in rel.features.values() for v in vals if v.startswith("dep:")}
    implicit = optional - explicit - set(rel.features)
    enabled: set[str] = set()
    active: set[str] = set()
    dep_feats: dict[str, set[str]] = defaultdict(set)
    weak: dict[str, set[str]] = defaultdict(set)
    stack = list(requested)
    while stack:
        f = stack.pop()
        if "/" in f:
            d, sub = f.split("/", 1)
            if d.endswith("?"):
                weak[d[:-1]].add(sub)
                continue
            dep_feats[d].add(sub)
            if d in optional:
                active.add(d)
                if d in implicit or d in rel.features:
                    stack.append(d)
            continue
        if f.startswith("dep:"):
            active.add(f[4:])
            continue
        if f in enabled:
            continue
        if f in rel.features:
            enabled.add(f)
            stack.extend(rel.features[f])
        elif f in implicit:
            enabled.add(f)
            active.add(f)
        elif f == "default":
            continue  # a package without a default feature
        else:
            raise ConfigError([f"{rel.name} {rel.version}: no feature {f!r} (have {sorted(rel.features)})"])
    for d, subs in weak.items():
        if d in active or d not in optional:
            dep_feats[d] |= subs
    return enabled, active, dep_feats


# ------------------------------------------------------------------------------------------------- resolution


@dataclass(frozen=True)
class Request:
    package: str
    req: Requirement
    features: frozenset[str]
    default_features: bool
    origin: str


@dataclass
class Resolution:
    selected: dict[tuple[str, str], Release]  # (package, compat class) -> release
    edges: dict[str, list[dict]]  # package id -> activated dependency edges (union over platforms)
    roots: list[dict]
    notes: list[str] = field(default_factory=list)


def pkg_id(rel: Release) -> str:
    return f"{rel.name} {rel.version}"


def _applies(target: str | None, triples: Iterable[str]) -> bool:
    return any(rustcfg.matches(target, t) for t in triples)


class Resolver:
    def __init__(
        self,
        index: SparseIndex,
        *,
        rust_version: str | None,
        triples: Iterable[str],
        prefer: dict[str, set[str]] | None = None,
    ):
        self.index = index
        self.rust_version = Version.parse(rust_version) if rust_version else None
        self.triples = sorted(set(triples))
        self.prefer = prefer or {}

    def _candidates(self, package: str, req: Requirement) -> list[Release]:
        rels = [r for r in self.index.releases(package) if not r.yanked and req.matches(r.version)]
        if not rels:
            raise ConfigError([f"no release of {package} satisfies {req} (yanked releases are not used)"])
        ok = [r for r in rels if _rv_ok(r, self.rust_version)]
        if not ok:
            raise ConfigError(
                [
                    f"every release of {package} matching {req} needs a newer Rust than the platform's "
                    f"{self.rust_version} (rust-version)"
                ]
            )
        return sorted(ok, key=lambda r: r.version.key(), reverse=True)

    def _choose(self, package: str, req: Requirement, selected: dict) -> Release:
        here = [rel for (p, _), rel in selected.items() if p == package and req.matches(rel.version)]
        if here:
            return max(here, key=lambda r: r.version.key())
        cands = self._candidates(package, req)
        preferred = [r for r in cands if str(r.version) in self.prefer.get(package, set())]
        return preferred[0] if preferred else cands[0]

    def resolve(self, decl: Declarations) -> Resolution:
        for d in decl.crates:
            if d.target is not None and not _applies(d.target, self.triples):
                raise ConfigError(
                    [f"{DECLARATIONS}: {d.name}: target {d.target!r} applies to none of {self.triples}"]
                )
        selected: dict[tuple[str, str], Release] = {}
        for _ in range(MAX_PASSES):
            reached, edges, reqs = self._pass(decl, selected)
            changed = False
            for key, rs in sorted(reqs.items()):
                rel = reached[key]
                bad = [r for r in rs if not r.req.matches(rel.version)]
                if not bad:
                    continue
                cands = [
                    c
                    for c in self._candidates(key[0], rs[0].req)
                    if c.version.compat() == key[1] and all(r.req.matches(c.version) for r in rs)
                ]
                if not cands:
                    lines = [f"  {r.req} (from {r.origin})" for r in rs]
                    raise ConfigError(
                        [f"no single {key[0]} {key[1]}.x release satisfies every requirement:", *lines]
                    )
                selected[key] = cands[0]
                changed = True
            if not changed:
                roots = [self._root(d, reached) for d in decl.crates]
                return Resolution(dict(sorted(reached.items())), edges, roots)
            # keep only what the last pass reached, with the re-selections
            selected = {k: selected.get(k, v) for k, v in reached.items()}
        raise ConfigError([f"resolution did not settle after {MAX_PASSES} passes"])

    def _root(self, d: Declared, reached: dict) -> dict:
        rel = max(
            (r for (p, _), r in reached.items() if p == d.package and d.req.matches(r.version)),
            key=lambda r: r.version.key(),
        )
        return {**d.canonical(), "id": pkg_id(rel)}

    def _pass(self, decl: Declarations, selected: dict):
        sel = dict(selected)
        reached: dict[tuple[str, str], Release] = {}
        reqs: dict[tuple[str, str], list[Request]] = defaultdict(list)
        feats: dict[tuple[str, str], set[str]] = defaultdict(set)
        active: dict[tuple[str, str], set[str]] = defaultdict(set)
        dep_feats: dict[tuple[str, str], dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        edges: dict[str, list[dict]] = {}
        queue: list[Request] = [
            Request(d.package, d.req, frozenset(d.features), d.default_features, f"{DECLARATIONS}: {d.name}")
            for d in decl.crates
            if d.target is None or _applies(d.target, self.triples)
        ]
        while queue:
            r = queue.pop(0)
            rel = self._choose(r.package, r.req, sel)
            key = (rel.name, rel.version.compat())
            sel[key] = rel
            reached[key] = rel
            reqs[key].append(r)
            want = set(r.features) | ({"default"} if r.default_features else set())
            before = (set(feats[key]), set(active[key]), {k: set(v) for k, v in dep_feats[key].items()})
            enabled, act, dfe = expand(rel, feats[key] | want)
            feats[key] |= enabled
            active[key] |= act
            for k, v in dfe.items():
                dep_feats[key][k] |= v
            after = (set(feats[key]), set(active[key]), {k: set(v) for k, v in dep_feats[key].items()})
            if before == after and pkg_id(rel) in edges:
                continue
            out = []
            for d in rel.deps:
                if d.get("kind") == "dev":
                    continue
                if d.get("optional") and dep_key(d) not in active[key]:
                    continue
                if not _applies(d.get("target"), self.triples):
                    continue
                f = set(d.get("features") or []) | dep_feats[key].get(dep_key(d), set())
                queue.append(
                    Request(
                        dep_package(d),
                        Requirement.parse(d["req"]),
                        frozenset(f),
                        d.get("default_features", True),
                        pkg_id(rel),
                    )
                )
                out.append(d)
            edges[pkg_id(rel)] = out
        live = {pkg_id(r) for r in reached.values()}
        return reached, {k: v for k, v in edges.items() if k in live}, reqs


# ------------------------------------------------------------------------------------------- archive metadata


def crate_metadata(archive: bytes, name: str, version: str) -> dict:
    """What Bazel needs from a crate's own manifest, read without executing anything: the library's name and
    whether it is a proc-macro, the build script, the edition, `links`."""
    prefix = f"{name}-{version}/"
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        names = set()
        manifest = None
        for m in tar:
            if not m.name.startswith(prefix) or ".." in Path(m.name).parts:
                raise ConfigError([f"{name} {version}: unexpected archive member {m.name!r}"])
            names.add(m.name[len(prefix) :])
            if m.name == prefix + "Cargo.toml" and m.isfile():
                f = tar.extractfile(m)
                manifest = f.read().decode() if f else None
    if manifest is None:
        raise ConfigError([f"{name} {version}: the archive has no Cargo.toml"])
    data = tomllib.loads(manifest)
    pkg = data.get("package") or {}
    lib = data.get("lib") or {}
    build = pkg.get("build")
    if build is None:
        build = "build.rs" if "build.rs" in names else None
    elif build is False:
        build = None
    return {
        "lib_name": lib.get("name", name.replace("-", "_")),
        "proc_macro": bool(lib.get("proc-macro", lib.get("proc_macro", False))),
        "build_script": build,
        "edition": str(pkg.get("edition", "2015")),
        "links": pkg.get("links"),
        "lib_path": lib.get("path", "src/lib.rs"),
    }


def fetch_archive(rel: Release, cache: Path, get: Callable[[str], bytes] = _http_get) -> bytes:
    cache.mkdir(parents=True, exist_ok=True)
    dest = cache / f"{rel.name}-{rel.version}-{rel.cksum[:16]}.crate"
    if dest.is_file():
        data = dest.read_bytes()
        if hashlib.sha256(data).hexdigest() == rel.cksum:
            return data
    data = get(DOWNLOAD.format(name=rel.name, version=rel.version))
    if hashlib.sha256(data).hexdigest() != rel.cksum:
        raise ConfigError([f"{pkg_id(rel)}: the archive's sha256 is not the index's"])
    dest.write_bytes(data)
    return data


# ----------------------------------------------------------------------------------------------- per platform


def contexts(targets: Iterable[str], hosts: Iterable[str]) -> list[tuple[str, str]]:
    """(target, host) pairs a build can be: native builds on each host, and cross builds from every host
    for each of `targets` (the triples a build can be for beyond its own host). A host that is also a target
    (Linux x86_64, which macOS builds for too) has both: its host-context crates differ by host."""
    targets, hosts = set(targets), sorted(set(hosts))
    out = []
    for t in sorted(targets | set(hosts)):
        if t in hosts:
            out.append((t, t))
        if t in targets:
            out += [(t, h) for h in hosts if h != t]
    return out


def platform_view(
    res: Resolution, meta: dict[str, dict], target: str, host: str
) -> dict[str, dict[str, dict]]:
    """For a build for `target` on `host`: per build context (`target`: built for the target, `host`: build
    scripts, their dependencies, proc-macros and theirs) and package, the enabled features and
    dependencies."""
    by_id = {pkg_id(r): r for r in res.selected.values()}
    feats: dict[tuple[str, str], set[str]] = defaultdict(set)
    deps: dict[tuple[str, str], set[tuple[str, str, str]]] = defaultdict(set)
    seen: dict[tuple[str, str], tuple] = {}

    def triple(ctx: str) -> str:
        return target if ctx == "target" else host

    queue: list[tuple[str, str, frozenset[str]]] = []
    for root in res.roots:
        ctx = "host" if root["kind"] == "build" else "target"
        if root["target"] is not None and not rustcfg.matches(root["target"], triple(ctx)):
            continue
        if meta[root["id"]]["proc_macro"]:
            ctx = "host"
        f = set(root["features"]) | ({"default"} if root["default_features"] else set())
        queue.append((ctx, root["id"], frozenset(f)))
    while queue:
        ctx, pid, want = queue.pop(0)
        rel = by_id[pid]
        k = (ctx, pid)
        enabled, act, dfe = expand(rel, feats[k] | want)
        feats[k] |= enabled
        state = (frozenset(feats[k]), frozenset(act), frozenset((a, frozenset(b)) for a, b in dfe.items()))
        if seen.get(k) == state:
            continue
        seen[k] = state
        for d in res.edges.get(pid, []):
            if d.get("optional") and dep_key(d) not in act:
                continue
            kind = d.get("kind") or "normal"
            dctx = "host" if kind == "build" or ctx == "host" else "target"
            if not rustcfg.matches(d.get("target"), triple(ctx)):
                continue
            child = _edge_target(res, d)
            if meta[child]["proc_macro"]:
                dctx = "host"
            deps[k].add((dep_key(d), child, kind))
            f = set(d.get("features") or []) | dfe.get(dep_key(d), set())
            if d.get("default_features", True):
                f.add("default")
            queue.append((dctx, child, frozenset(f)))
    out: dict[str, dict[str, dict]] = {"target": {}, "host": {}}
    for ctx, pid in sorted(seen):
        out[ctx][pid] = {
            "features": sorted(feats[(ctx, pid)]),
            "deps": [list(x) for x in sorted(deps[(ctx, pid)])],
        }
    return out


def _edge_target(res: Resolution, d: dict) -> str:
    req = Requirement.parse(d["req"])
    rels = [r for (p, _), r in res.selected.items() if p == dep_package(d) and req.matches(r.version)]
    if not rels:
        raise ConfigError([f"internal: no selected {dep_package(d)} for {d['req']}"])
    return pkg_id(max(rels, key=lambda r: r.version.key()))


# --------------------------------------------------------------------------------------------------- the lock


def build_lock(
    decl: Declarations,
    res: Resolution,
    meta: dict[str, dict],
    *,
    rust_version: str | None,
    targets: Iterable[str],
    hosts: Iterable[str],
) -> dict:
    links: dict[str, list[str]] = defaultdict(list)
    for pid, m in meta.items():
        if m.get("links"):
            links[m["links"]].append(pid)
    clash = {k: v for k, v in links.items() if len(v) > 1}
    if clash:
        raise ConfigError(
            [f"links = {k!r} is claimed by {', '.join(sorted(v))}" for k, v in sorted(clash.items())]
        )
    crates = []
    for rel in sorted(res.selected.values(), key=lambda r: (r.name, r.version.key())):
        pid = pkg_id(rel)
        crates.append(
            {
                "id": pid,
                "name": rel.name,
                "version": str(rel.version),
                "source": DOWNLOAD.format(name=rel.name, version=rel.version),
                "sha256": rel.cksum,
                **{k: meta[pid][k] for k in sorted(meta[pid])},
                "dependencies": [
                    {
                        "name": dep_key(d),
                        "id": _edge_target(res, d),
                        "req": d["req"],
                        "kind": d.get("kind") or "normal",
                        "target": d.get("target"),
                        "optional": bool(d.get("optional")),
                    }
                    for d in sorted(
                        res.edges.get(pid, []),
                        key=lambda d: (dep_key(d), d.get("kind") or "", str(d.get("target"))),
                    )
                ],
            }
        )
    platforms = {}
    for t, h in contexts(targets, hosts):
        platforms[t if t == h else f"{t} on {h}"] = {
            "target_triple": t,
            "host_triple": h,
            **platform_view(res, meta, t, h),
        }
    return {
        "schema": SCHEMA,
        "declarations_sha256": decl.digest(),
        "index": INDEX,
        "rust_version": rust_version,
        "roots": res.roots,
        "crates": crates,
        "platforms": platforms,
    }


def render(lock: dict) -> str:
    return json.dumps(lock, indent=1, sort_keys=True) + "\n"


def lock_preferences(lock: dict | None, unlock: set[str] | None) -> dict[str, set[str]]:
    """The versions an earlier lock chose, kept while they satisfy (all, or all but `unlock`; empty: none)."""
    out: dict[str, set[str]] = defaultdict(set)
    if not lock or unlock == set():
        return out
    for c in lock.get("crates", []):
        if unlock is None or c["name"] not in unlock:
            out[c["name"]].add(c["version"])
    return out


def lock(
    decl: Declarations,
    *,
    rust_version: str | None,
    targets: Iterable[str],
    hosts: Iterable[str],
    cache: Path,
    previous: dict | None = None,
    unlock: set[str] | None = None,
    index: SparseIndex | None = None,
    get: Callable[[str], bytes] = _http_get,
    python: str | None = None,
    py_get: Callable[..., bytes] | None = None,
    npm_get: Callable[..., bytes] | None = None,
) -> dict:
    out = _lock_crates(
        decl,
        rust_version=rust_version,
        targets=targets,
        hosts=hosts,
        cache=cache,
        previous=previous,
        unlock=unlock,
        index=index,
        get=get,
    )
    if decl.python:
        from dev_platform import pydeps

        if not python:
            raise ConfigError(["Python distributions are declared but the profile has no Python runtime"])
        prefer: dict[str, set[str]] = defaultdict(set)
        if previous and unlock != set():
            for dist in (previous.get("python") or {}).get("distributions", []):
                if unlock is None or dist["name"] not in unlock:
                    prefer[dist["name"]].add(dist["version"])
        idx = pydeps.Index(py_get) if py_get else pydeps.Index()
        out["python"] = pydeps.Resolver(idx, python, prefer=prefer).resolve(list(decl.python))
    if decl.npm_directories:
        from dev_platform import npmdeps

        out["npm"] = npmdeps.lock(decl.npm, previous=(previous or {}).get("npm"), unlock=unlock, get=npm_get)
    return out


def _lock_crates(
    decl: Declarations,
    *,
    rust_version: str | None,
    targets: Iterable[str],
    hosts: Iterable[str],
    cache: Path,
    previous: dict | None,
    unlock: set[str] | None,
    index: SparseIndex | None,
    get: Callable[[str], bytes],
) -> dict:
    targets, hosts = sorted(set(targets) | set(decl.extra_targets)), sorted(set(hosts))
    idx = index or SparseIndex(get)
    resolver = Resolver(
        idx,
        rust_version=rust_version,
        triples=sorted(set(targets) | set(hosts)),
        prefer=lock_preferences(previous, unlock),
    )
    res = resolver.resolve(decl)
    refused = sorted(pkg_id(r) for r in res.selected.values() if r.name in REFUSED_CRATES)
    if refused:
        raise ConfigError(
            [
                f"refused: {', '.join(refused)}: {REFUSED_CRATES[refused[0].split()[0]]}"
                " (ADR 0029: Cargo never runs)",
                "find which declaration enables it (often a default feature, e.g. uniffi's `cargo-metadata`) "
                "and declare that crate with default-features = false",
            ]
        )
    meta = {}
    for rel in res.selected.values():
        meta[pkg_id(rel)] = crate_metadata(fetch_archive(rel, cache, get), rel.name, str(rel.version))
    return build_lock(decl, res, meta, rust_version=rust_version, targets=targets, hosts=hosts)


# ----------------------------------------------------------------------------------------------------- verify


def verify(
    decl: Declarations, lock: dict, *, rust_version: str | None = None, python: str | None = None
) -> list[str]:
    """Offline: is `lock` this declaration's lock, complete and consistent? Problems, empty when it is."""
    from dev_platform import npmdeps, pydeps

    problems: list[str] = (
        pydeps.verify(list(decl.python), lock.get("python"), python) if isinstance(lock, dict) else []
    )
    if isinstance(lock, dict) and (decl.npm_directories or lock.get("npm")):
        problems += npmdeps.verify(decl.npm or npmdeps.NpmDeclarations(), lock.get("npm"))
    if lock.get("schema") != SCHEMA:
        return [f"{LOCK}: schema {lock.get('schema')!r} is not {SCHEMA}"]
    if lock.get("declarations_sha256") != decl.digest():
        problems.append(
            f"{LOCK} was not resolved from this {DECLARATIONS}: run `dev-platform deps lock --write`"
        )
    if rust_version and lock.get("rust_version") != rust_version:
        problems.append(
            f"{LOCK} was resolved for Rust {lock.get('rust_version')}, the platform's is {rust_version}"
        )
    crates = {c["id"]: c for c in lock.get("crates", [])}
    classes: dict[tuple[str, str], list[str]] = defaultdict(list)
    for pid, c in crates.items():
        try:
            v = Version.parse(c["version"])
        except ConfigError as e:
            problems += e.problems
            continue
        classes[(c["name"], v.compat())].append(pid)
        if pid != f"{c['name']} {c['version']}":
            problems.append(f"{pid}: id does not match name and version")
        if not re.fullmatch(r"[0-9a-f]{64}", c.get("sha256", "")):
            problems.append(f"{pid}: no sha256")
        if c.get("source") != DOWNLOAD.format(name=c["name"], version=c["version"]):
            problems.append(f"{pid}: source is not crates.io's archive")
        for d in c.get("dependencies", []):
            t = crates.get(d["id"])
            if t is None:
                problems.append(f"{pid}: depends on {d['id']}, which the lock does not contain")
            elif not Requirement.parse(d["req"]).matches(Version.parse(t["version"])):
                problems.append(f"{pid}: {d['id']} does not satisfy {d['name']} {d['req']}")
    for (name, compat), ids in sorted(classes.items()):
        if len(ids) > 1:
            problems.append(f"{name} {compat}: more than one version ({', '.join(sorted(ids))})")
    roots = {r["name"]: r for r in lock.get("roots", [])}
    for d in decl.crates:
        r = roots.get(d.name)
        if r is None:
            problems.append(f"{DECLARATIONS}: {d.name} has no locked root")
            continue
        c = crates.get(r["id"])
        if c is None or c["name"] != d.package or not d.req.matches(Version.parse(c["version"])):
            problems.append(f"{DECLARATIONS}: {d.name} {d.req} is not satisfied by {r['id']}")
    reach, stack = set(), [r["id"] for r in roots.values()]
    while stack:
        pid = stack.pop()
        if pid in reach or pid not in crates:
            continue
        reach.add(pid)
        stack += [d["id"] for d in crates[pid].get("dependencies", [])]
    for pid in sorted(set(crates) - reach):
        problems.append(f"{pid}: not reachable from a declared dependency")
    for key, p in sorted((lock.get("platforms") or {}).items()):
        if not isinstance(p.get("target_triple"), str) or not isinstance(p.get("host_triple"), str):
            problems.append(f"platforms.{key}: no target_triple and host_triple")
        for ctx in ("target", "host"):
            for pid in p.get(ctx, {}):
                if pid not in crates:
                    problems.append(f"platforms.{key}.{ctx}: {pid} is not a locked crate")
    if not lock.get("platforms") and decl.crates:
        problems.append(f"{LOCK}: no platforms")
    return problems


def read_lock(project: Path) -> dict | None:
    f = Path(project) / LOCK
    if not f.is_file():
        return None
    try:
        return json.loads(f.read_text())
    except json.JSONDecodeError as e:
        raise ConfigError([f"{f}: not JSON: {e}"]) from e


def read_declarations(project: Path) -> Declarations:
    f = Path(project) / DECLARATIONS
    if not f.is_file():
        raise ConfigError([f"{project} has no {DECLARATIONS}"])
    decl = parse_declarations(f.read_text(), str(f))
    if decl.npm_directories:
        from dev_platform import npmdeps

        decl = replace(
            decl, npm=npmdeps.read_declarations(Path(project), decl.npm_directories, decl.npm_built)
        )
    return decl


def diff(old: dict | None, new: dict) -> list[str]:
    """Human-readable changes in the selected crates and Python distributions."""
    a: dict[str, set[str]] = defaultdict(set)
    for c in (old or {}).get("crates", []):
        a[c["name"]].add(c["version"])
    for d in ((old or {}).get("python") or {}).get("distributions", []):
        a["python:" + d["name"]].add(d["version"])
    b: dict[str, set[str]] = defaultdict(set)
    for c in new["crates"]:
        b[c["name"]].add(c["version"])
    for d in (new.get("python") or {}).get("distributions", []):
        b["python:" + d["name"]].add(d["version"])
    from dev_platform import npmdeps

    for side, lk in ((a, old or {}), (b, new)):
        for n, vs in npmdeps.versions(lk.get("npm")).items():
            side[n] |= vs
    out = []
    for n in sorted(set(a) | set(b)):
        if a.get(n, set()) != b.get(n, set()):
            out.append(
                f"{n}: {', '.join(sorted(a.get(n, set()))) or '-'} -> "
                f"{', '.join(sorted(b.get(n, set()))) or '-'}"
            )
    return out


__all__ = [
    "DECLARATIONS",
    "LOCK",
    "SparseIndex",
    "crate_metadata",
    "diff",
    "lock",
    "parse_declarations",
    "read_declarations",
    "read_lock",
    "render",
    "verify",
]
