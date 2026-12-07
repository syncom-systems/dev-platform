"""Python distributions without pip or uv (ADR 0029 decision 4): one version of each distribution for all
platform environments, chosen from the package index's JSON API (PEP 691) with each release's metadata
(PEP 658, else read from the wheel), and only wheels: nothing is built from source and nothing is executed.

Declared in dependencies.toml:

    [python]
    requests = ">=2.31,<3"
    httpx = { version = ">=0.27", extras = ["http2"] }
    uvloop = { version = ">=0.19", marker = "sys_platform != 'win32'" }
"""

from __future__ import annotations

import hashlib
import io
import json
import urllib.request
import zipfile
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from email.parser import HeaderParser

from dev_platform.errors import ConfigError
from dev_platform.pep import (
    Environment,
    PyVersion,
    Requirement,
    Specifier,
    canonical,
    environment,
    evaluate_marker,
    parse_wheel,
)

INDEX = "https://pypi.org/simple/"
ENVIRONMENTS = ("darwin-arm64", "linux-x86_64")
MAX_PASSES = 64
_KEYS = {"version", "extras", "marker"}


@dataclass(frozen=True)
class DeclaredDist:
    name: str
    requirement: Requirement

    def canonical(self) -> dict:
        r = self.requirement
        return {"name": r.name, "version": str(r.specifier), "extras": list(r.extras), "marker": r.marker}


def parse_table(table: dict, where: str) -> tuple[list[DeclaredDist], list[str]]:
    out, errs = [], []
    for key, spec in sorted(table.items()):
        w = f"{where}: python.{key}"
        if isinstance(spec, str):
            spec = {"version": spec}
        if not isinstance(spec, dict) or set(spec) - _KEYS:
            errs.append(f"{w}: a specifier string or a table with {sorted(_KEYS)} is required")
            continue
        extras = spec.get("extras", [])
        if not (isinstance(extras, list) and all(isinstance(e, str) for e in extras)):
            errs.append(f"{w}: extras must be a list of strings")
            continue
        version = spec.get("version", "")
        try:
            Specifier.parse(version)  # an operator is required: `>=2`, `==2.1`, `~=2.31`
        except ConfigError as e:
            errs += [f"{w}: {p}" for p in e.problems]
            continue
        text = key + (f"[{','.join(extras)}]" if extras else "") + " " + version
        if spec.get("marker"):
            text += f"; {spec['marker']}"
        try:
            req = Requirement.parse(text)
            evaluate_marker(req.marker, environment("linux-x86_64", "3.15.1").markers)
        except ConfigError as e:
            errs += [f"{w}: {p}" for p in e.problems]
            continue
        out.append(DeclaredDist(canonical(key), req))
    return out, errs


# ---------------------------------------------------------------------------------------------------- index


def _http_get(url: str, accept: str | None = None) -> bytes:
    if not url.startswith("https://"):
        raise ConfigError([f"refusing non-https source {url}"])
    headers = {"User-Agent": "dev-platform-deps"}
    if accept:
        headers["Accept"] = accept
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120) as r:  # noqa: S310
        return r.read()


@dataclass
class WheelFile:
    filename: str
    url: str
    sha256: str
    version: PyVersion
    tags: set
    requires_python: str | None
    metadata_sha256: str | None


class Index:
    def __init__(self, get: Callable[..., bytes] = _http_get, base: str = INDEX):
        self.get, self.base = get, base
        self._files: dict[str, list[WheelFile]] = {}
        self._meta: dict[tuple[str, str], tuple[list[str], str | None]] = {}

    def wheels(self, name: str) -> list[WheelFile]:
        if name not in self._files:
            try:
                body = json.loads(self.get(f"{self.base}{name}/", "application/vnd.pypi.simple.v1+json"))
            except ConfigError:
                raise
            except Exception as e:  # network errors become a refusal
                raise ConfigError([f"package index: {name}: {e}"]) from e
            out = []
            for f in body.get("files", []):
                w = parse_wheel(f["filename"])
                sha = (f.get("hashes") or {}).get("sha256")
                if w is None or not sha or f.get("yanked"):
                    continue
                meta = f.get("core-metadata", f.get("data-dist-info-metadata"))
                msha = meta.get("sha256") if isinstance(meta, dict) else None
                out.append(
                    WheelFile(f["filename"], f["url"], sha, w[1], w[2], f.get("requires-python"), msha)
                )
            self._files[name] = out
        return self._files[name]

    def metadata(self, name: str, w: WheelFile) -> tuple[list[str], str | None]:
        """(Requires-Dist, Requires-Python) of a release, from its wheel's metadata."""
        key = (name, str(w.version))
        if key not in self._meta:
            if w.metadata_sha256:
                data = self.get(w.url.split("#")[0] + ".metadata")
                if hashlib.sha256(data).hexdigest() != w.metadata_sha256:
                    raise ConfigError([f"{w.filename}: metadata does not match the index's sha256"])
                text = data.decode()
            else:
                data = self.get(w.url.split("#")[0])
                if hashlib.sha256(data).hexdigest() != w.sha256:
                    raise ConfigError([f"{w.filename}: archive does not match the index's sha256"])
                with zipfile.ZipFile(io.BytesIO(data)) as z:
                    names = [
                        n for n in z.namelist() if n.endswith(".dist-info/METADATA") and n.count("/") == 1
                    ]
                    if len(names) != 1:
                        raise ConfigError([f"{w.filename}: no single .dist-info/METADATA"])
                    text = z.read(names[0]).decode()
            msg = HeaderParser().parsestr(text)
            self._meta[key] = (msg.get_all("Requires-Dist") or [], msg.get("Requires-Python"))
        return self._meta[key]


# ----------------------------------------------------------------------------------------------- resolution


@dataclass(frozen=True)
class _Need:
    name: str
    specifier: Specifier
    extras: frozenset[str]
    envs: frozenset[str]
    origin: str


class Resolver:
    def __init__(self, index: Index, python: str, envs: Iterable[str] = ENVIRONMENTS, prefer=None):
        self.index = index
        self.python = PyVersion.parse(python)
        self.envs = {e: environment(e, python) for e in sorted(envs)}
        self.prefer = prefer or {}

    def _best_wheel(self, env: Environment, files: list[WheelFile]) -> WheelFile | None:
        ranked = [(env.rank(f.tags), f.filename, f) for f in files]
        ranked = [r for r in ranked if r[0] is not None]
        return min(ranked, key=lambda r: (r[0], r[1]))[2] if ranked else None

    def _ok_python(self, w: WheelFile) -> bool:
        return not w.requires_python or Specifier.parse(w.requires_python).contains(
            self.python, prereleases=True
        )

    def _candidates(self, name: str, specs: list[Specifier], envs: Iterable[str]) -> list[PyVersion]:
        by_version: dict[PyVersion, list[WheelFile]] = defaultdict(list)
        for w in self.index.wheels(name):
            if self._ok_python(w):
                by_version[w.version].append(w)
        ok = []
        for v, files in by_version.items():
            if all(s.contains(v) for s in specs) and all(self._best_wheel(self.envs[e], files) for e in envs):
                ok.append(v)
        if not ok:
            # allow pre-releases only when nothing else satisfies (PEP 440)
            for v, files in by_version.items():
                if all(s.contains(v, prereleases=True) for s in specs) and all(
                    self._best_wheel(self.envs[e], files) for e in envs
                ):
                    ok.append(v)
        return sorted(ok, reverse=True)

    def files(self, name: str, v: PyVersion) -> list[WheelFile]:
        return [w for w in self.index.wheels(name) if w.version == v and self._ok_python(w)]

    def resolve(self, decl: list[DeclaredDist]) -> dict:
        selected: dict[str, PyVersion] = {}
        for _ in range(MAX_PASSES):
            reached, needs, edges = self._pass(decl, selected)
            changed = False
            for name in sorted(reached):
                specs = [n.specifier for n in needs[name]]
                envs = set().union(*(n.envs for n in needs[name]))
                v = reached[name]
                if all(s.contains(v, prereleases=True) for s in specs) and all(
                    self._best_wheel(self.envs[e], self.files(name, v)) for e in envs
                ):
                    continue
                cands = self._candidates(name, specs, envs)
                if not cands:
                    lines = [
                        f"  {n.specifier or '(any)'} for {sorted(n.envs)} (from {n.origin})"
                        for n in needs[name]
                    ]
                    raise ConfigError([f"no release of {name} has wheels for every requirement:", *lines])
                selected[name] = cands[0]
                changed = True
            if not changed:
                return self._result(decl, reached, needs, edges)
            selected = {k: selected.get(k, v) for k, v in reached.items()}
        raise ConfigError([f"Python resolution did not settle after {MAX_PASSES} passes"])

    def _choose(self, n: _Need, selected: dict) -> PyVersion:
        cur = selected.get(n.name)
        if cur is not None and n.specifier.contains(cur, prereleases=True):
            return cur
        cands = self._candidates(n.name, [n.specifier], n.envs)
        if not cands:
            raise ConfigError(
                [f"no release of {n.name} {n.specifier} has wheels for {sorted(n.envs)} (from {n.origin})"]
            )
        pref = [c for c in cands if str(c) in self.prefer.get(n.name, set())]
        return pref[0] if pref else cands[0]

    def _pass(self, decl: list[DeclaredDist], selected: dict):
        sel = dict(selected)
        reached: dict[str, PyVersion] = {}
        needs: dict[str, list[_Need]] = defaultdict(list)
        seen: dict[str, tuple] = {}
        extras_by_env: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        envs_of: dict[str, set[str]] = defaultdict(set)
        edges: dict[str, dict[str, list[tuple[str, str]]]] = defaultdict(lambda: defaultdict(list))
        queue: list[_Need] = []
        for d in decl:
            envs = frozenset(
                e for e, env in self.envs.items() if evaluate_marker(d.requirement.marker, env.markers)
            )
            if envs:
                queue.append(
                    _Need(
                        d.name,
                        d.requirement.specifier,
                        frozenset(d.requirement.extras),
                        envs,
                        "dependencies.toml",
                    )
                )
        while queue:
            n = queue.pop(0)
            v = self._choose(n, sel)
            sel[n.name] = v
            reached[n.name] = v
            needs[n.name].append(n)
            envs_of[n.name] |= n.envs
            for e in n.envs:
                extras_by_env[n.name][e] |= n.extras
            state = (
                v,
                frozenset(envs_of[n.name]),
                frozenset((e, frozenset(x)) for e, x in extras_by_env[n.name].items()),
            )
            if seen.get(n.name) == state:
                continue
            seen[n.name] = state
            files = self.files(n.name, v)
            requires, _ = self.index.metadata(n.name, files[0])
            edges[n.name] = defaultdict(list)
            for line in requires:
                r = Requirement.parse(line)
                envs = frozenset(
                    e
                    for e in envs_of[n.name]
                    if evaluate_marker(
                        r.marker, self.envs[e].markers, tuple(sorted(extras_by_env[n.name][e]))
                    )
                )
                if not envs:
                    continue
                queue.append(_Need(r.name, r.specifier, frozenset(r.extras), envs, f"{n.name} {v}"))
                for e in envs:
                    edges[n.name][e].append((r.name, str(r.specifier)))
        return reached, needs, edges

    def _result(self, decl, reached, needs, edges) -> dict:
        dists = []
        for name in sorted(reached):
            v = reached[name]
            envs = sorted(set().union(*(n.envs for n in needs[name])))
            files = self.files(name, v)
            wheels = {}
            for e in envs:
                w = self._best_wheel(self.envs[e], files)
                if w is None:
                    raise ConfigError([f"internal: {name} {v} lost its wheel for {e}"])
                wheels[e] = {"filename": w.filename, "url": w.url.split("#")[0], "sha256": w.sha256}
            deps = {
                e: sorted({(d, s) for d, s in edges[name].get(e, [])}) for e in envs if edges[name].get(e)
            }
            dists.append(
                {
                    "id": f"{name} {v}",
                    "name": name,
                    "version": str(v),
                    "wheels": wheels,
                    "dependencies": {
                        e: [{"id": f"{d} {reached[d]}", "specifier": s} for d, s in lst]
                        for e, lst in deps.items()
                    },
                }
            )
        roots = []
        for d in decl:
            if d.name in reached:
                roots.append({**d.canonical(), "id": f"{d.name} {reached[d.name]}"})
        return {
            "python_version": str(self.python),
            "index": self.index.base,
            "environments": list(self.envs),
            "roots": roots,
            "distributions": dists,
        }


def verify(decl: list[DeclaredDist], section: dict | None, python: str | None) -> list[str]:
    """Offline check of the lock's python section against the declarations."""
    if not decl and not section:
        return []
    if not section:
        return ["dependencies.lock has no python section for the declared distributions"]
    problems = []
    if python and section.get("python_version") != python:
        problems.append(
            f"python: resolved for CPython {section.get('python_version')}, the platform's is {python}"
        )
    dists = {d["id"]: d for d in section.get("distributions", [])}
    names = defaultdict(list)
    for pid, d in dists.items():
        names[d["name"]].append(pid)
        if pid != f"{d['name']} {d['version']}":
            problems.append(f"python: {pid}: id does not match name and version")
        for e, w in d.get("wheels", {}).items():
            pw = parse_wheel(w.get("filename", ""))
            if pw is None or pw[0] != d["name"] or pw[1] != PyVersion.parse(d["version"]):
                problems.append(f"python: {pid}: {e} wheel {w.get('filename')!r} is not this release")
            if not (isinstance(w.get("sha256"), str) and len(w["sha256"]) == 64):
                problems.append(f"python: {pid}: {e} wheel has no sha256")
            if not str(w.get("url", "")).startswith("https://"):
                problems.append(f"python: {pid}: {e} wheel is not fetched over https")
        for e, lst in d.get("dependencies", {}).items():
            for dep in lst:
                t = dists.get(dep["id"])
                if t is None:
                    problems.append(f"python: {pid}: depends on {dep['id']}, not in the lock")
                elif not Specifier.parse(dep["specifier"]).contains(
                    PyVersion.parse(t["version"]), prereleases=True
                ):
                    problems.append(f"python: {pid}: {dep['id']} does not satisfy {dep['specifier']}")
                elif e not in t.get("wheels", {}):
                    problems.append(f"python: {dep['id']} has no wheel for {e}, which {pid} needs")
    for n, ids in names.items():
        if len(ids) > 1:
            problems.append(f"python: {n}: more than one version ({', '.join(sorted(ids))})")
    roots = {r["name"]: r for r in section.get("roots", [])}
    for d in decl:
        r = roots.get(d.name)
        pyv = section.get("python_version", "3.15.1")
        envs = [
            e
            for e in section.get("environments", [])
            if evaluate_marker(d.requirement.marker, environment(e, pyv).markers)
        ]
        if not envs:
            continue
        t = dists.get(r["id"]) if r else None
        if t is None or not d.requirement.specifier.contains(PyVersion.parse(t["version"]), prereleases=True):
            problems.append(f"python: {d.name} {d.requirement.specifier} is not satisfied by the lock")
            continue
        for e in envs:
            if e not in t.get("wheels", {}):
                problems.append(f"python: {d.name} has no wheel for {e}")
    return problems
