"""`dev-platform deps import`: a project's existing dependency declarations as `dependencies.toml` (ADR 0035
decision 10). The migration path from rules_rust's `crate.spec`/`crate.from_specs`, npm's `package.json` and
`package-lock.json`, and Python's requirement files, `pyproject.toml` and `uv.lock`.

What is read, and what becomes of it:

- every `crate.spec(...)` of MODULE.bazel (and the files it includes): one `[crates]` entry with the same
  requirement, features and `default_features`. Nothing of a spec is dropped silently: an attribute the
  platform has no equivalent for, a `crate.annotation`, a git or path source is listed under `attention`;
- every directory with a `package.json` that declares dependencies: listed under `[npm] directories` (the
  `package.json` stays the declaration);
- `requirements*.txt`, and `dependencies`, `optional-dependencies` and `dependency-groups` of
  `pyproject.toml`: one `[python]` table;
- `--npm-directory` (repeatable) limits the npm directories to the ones named, for a repository that also
  holds vendored or unrelated packages;
- the versions the old locks hold (a Cargo-format lock, `package-lock.json`, `uv.lock`, pinned requirements):
  preferences for the first `deps lock`, so that the migration itself moves no version that still satisfies
  its declaration. Every version that does differ is reported.

The importer writes `dependencies.toml` and `dependencies.lock` only with `--write`, and never removes or
edits the files it read: the project removes them when its build no longer uses them.
"""

from __future__ import annotations

import ast
import json
import re
import tomllib
from pathlib import Path

from dev_platform import deps, nocargo
from dev_platform.errors import ConfigError

_SPEC_KEYS = {"package", "version", "features", "default_features", "repositories"}
_REQ = re.compile(
    r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*([^;#]*?)\s*(?:;\s*([^#]*?))?\s*(?:#.*)?$"
)
_SKIP_DIRS = ("node_modules/", "bazel-", ".git/", "target/", "dist/", ".venv/")


def _module_files(project: Path) -> list[Path]:
    out, todo = [], [project / "MODULE.bazel"]
    while todo:
        f = todo.pop()
        if f in out or not f.is_file():
            continue
        out.append(f)
        for pkg, name in re.findall(r"""^\s*include\(\s*["']//([^"':]*):([^"']+)["']""", f.read_text(), re.M):
            todo.append(project / pkg / name)
    return out


def _literal(node: ast.AST) -> object:
    try:
        return ast.literal_eval(node)
    except ValueError:
        return None


def read_crate_specs(project: Path) -> tuple[list[dict], list[str], str | None]:
    """(specs, attention, the Cargo-format lock the extension names)."""
    specs: list[dict] = []
    attention: list[str] = []
    lockfile = None
    for f in _module_files(project):
        rel = f.relative_to(project).as_posix()
        try:
            tree = ast.parse(f.read_text())
        except SyntaxError as e:
            raise ConfigError([f"{rel}: not readable as Starlark: {e}"]) from e
        universe = set()
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and getattr(node.value.func, "id", "") == "use_extension"
                and node.value.args
                and "crate_universe" in str(_literal(node.value.args[0]))
            ):
                universe |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            if getattr(node.func.value, "id", None) not in universe:
                continue
            kw = {k.arg: _literal(k.value) for k in node.keywords if k.arg}
            where = f"{rel}:{node.lineno}"
            if node.func.attr == "spec":
                extra = sorted(set(kw) - _SPEC_KEYS)
                if extra:
                    attention.append(
                        f"{where}: crate.spec({kw.get('package')}): {', '.join(extra)} has no equivalent in "
                        "dependencies.toml (git and path sources are not supported)"
                    )
                if not isinstance(kw.get("package"), str) or not isinstance(kw.get("version"), str):
                    attention.append(
                        f"{where}: crate.spec without a literal package and version: not imported"
                    )
                    continue
                specs.append({**kw, "where": where})
            elif node.func.attr == "annotation":
                keys = sorted(k for k in kw if k not in ("crate", "package", "repositories"))
                attention.append(
                    f"{where}: crate.annotation({kw.get('crate') or kw.get('package') or '?'}): "
                    f"{', '.join(keys) or 'no attributes'}: the "
                    "platform builds crates (build scripts, links, features) from the lock and has no "
                    "annotations; build the crate and see whether the annotation was still needed"
                )
            elif node.func.attr in ("from_specs", "from_cargo"):
                lock = kw.get("cargo_lockfile") or kw.get("lockfile")
                if isinstance(lock, str) and lock.startswith("//"):
                    pkg, _, name = lock[2:].partition(":")
                    lockfile = f"{pkg}/{name}" if pkg else name
                if node.func.attr == "from_cargo":
                    attention.append(
                        f"{where}: crate.from_cargo: declare the crates of its Cargo.toml manifests in "
                        "dependencies.toml (the importer reads crate.spec only)"
                    )
    return specs, attention, lockfile


def crates_table(specs: list[dict]) -> tuple[dict[str, dict], list[str]]:
    """`[crates]` entries by name. Two specs of one package (two major versions) get the second under
    `<package>-<major>` with `package =`; the BUILD files then name that crate by its key."""
    out: dict[str, dict] = {}
    attention: list[str] = []
    repos = sorted({r for s in specs for r in (s.get("repositories") or [])})
    if repos:
        attention.append(
            f"the crates of {', '.join('@' + r for r in repos)} are all in the one repository the lock-only "
            "extension defines: `@crates//:<name>` (change the labels in BUILD files)"
        )
    for s in sorted(specs, key=lambda s: (s["package"], s["version"])):
        entry: dict = {"version": s["version"]}
        if s.get("features"):
            entry["features"] = sorted(s["features"])
        if s.get("default_features") is False:
            entry["default-features"] = False
        key = s["package"]
        if key in out:
            if out[key] == entry:
                continue
            key = f"{s['package']}-{s['version'].lstrip('=^~<> ').split('.')[0]}"
            entry["package"] = s["package"]
            attention.append(
                f"{s['where']}: a second requirement on {s['package']}: declared as {key} (`@crates//:{key}`)"
            )
        out[key] = entry
    return out, attention


def cargo_lock_versions(path: Path) -> list[dict]:
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError([f"{path}: not a Cargo-format lock: {e}"]) from e
    return [{"name": p["name"], "version": p["version"]} for p in data.get("package", [])]


def _tracked(project: Path) -> list[str]:
    return [f for f in nocargo.project_files(project) if not any(s in f for s in _SKIP_DIRS)]


def read_npm(
    project: Path, files: list[str], only: list[str] | None = None
) -> tuple[list[str], dict, list[str]]:
    """(directories, {directory: {"packages": [name/version of its package-lock.json]}}, attention)."""
    dirs, previous, attention = [], {}, []
    for f in files:
        if f.rsplit("/", 1)[-1] != "package.json":
            continue
        d = f.rsplit("/", 1)[0] if "/" in f else "."
        if only and d not in only:
            continue
        try:
            data = json.loads((project / f).read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if not any(data.get(k) for k in ("dependencies", "devDependencies", "optionalDependencies")):
            continue
        dirs.append(d)
        if data.get("scripts"):
            attention.append(
                f"{f}: scripts ({', '.join(sorted(data['scripts']))}): npm does not run them; what they did "
                "becomes Bazel targets (dp_ts_project, dp_vitest_test, dp_napi_addon, dp_npm_run)"
            )
        lock = project / d / "package-lock.json"
        if lock.is_file():
            pkgs = json.loads(lock.read_text()).get("packages", {})
            previous[d] = {
                "packages": [
                    {"name": k.split("node_modules/")[-1], "version": v["version"]}
                    for k, v in pkgs.items()
                    if k and "version" in v and not v.get("link")
                ]
            }
        else:
            attention.append(f"{d}: no package-lock.json: every npm package resolves to its newest version")
    return sorted(dirs), previous, attention


def _requirement(line: str) -> tuple[str, dict] | None:
    line = line.split(" --hash")[0].strip().rstrip("\\").strip()
    if not line or line.startswith(("#", "-")):
        return None
    m = _REQ.match(line)
    if not m:
        return None
    name, extras, spec, marker = m.groups()
    entry: dict = {"version": re.sub(r"\s+", "", spec or "") or ">=0"}
    if extras and extras.strip("[] "):
        entry["extras"] = sorted(e.strip() for e in extras.strip("[]").split(",") if e.strip())
    if marker and marker.strip():
        entry["marker"] = marker.strip()
    return re.sub(r"[-_.]+", "-", name).lower(), entry


def read_python(project: Path, files: list[str]) -> tuple[dict[str, dict], list[dict], list[str]]:
    """(the [python] table, the versions old pins and uv.lock hold, attention)."""
    table: dict[str, dict] = {}
    pinned: list[dict] = []
    attention: list[str] = []
    seen: dict[str, str] = {}

    def add(req: str, where: str) -> None:
        parsed = _requirement(req)
        if parsed is None:
            return
        name, entry = parsed
        m = re.fullmatch(r"==([^,*]+)", entry["version"])
        if m:
            pinned.append({"name": name, "version": m.group(1)})
        if name in table and table[name] != entry:
            old, new = table[name]["version"], entry["version"]
            if old != new:
                entry["version"] = ",".join(x for x in (old, new) if x)
                attention.append(
                    f"{where}: {name} is also required in {seen[name]} ({old or 'any'}): one graph has one "
                    f"version, so both apply ({entry['version']}); reconcile them if nothing satisfies both"
                )
            for key in ("extras", "marker"):
                if table[name].get(key) and not entry.get(key):
                    entry[key] = table[name][key]
        table[name] = entry
        seen[name] = where

    for f in files:
        name = f.rsplit("/", 1)[-1]
        if re.fullmatch(r"requirements.*\.(txt|in)", name):
            for line in (project / f).read_text().splitlines():
                add(line, f)
        elif name == "pyproject.toml":
            try:
                data = tomllib.loads((project / f).read_text())
            except tomllib.TOMLDecodeError:
                continue
            proj = data.get("project") or {}
            groups = [proj.get("dependencies") or []]
            groups += list((proj.get("optional-dependencies") or {}).values())
            groups += [g for g in (data.get("dependency-groups") or {}).values() if isinstance(g, list)]
            for group in groups:
                for req in group:
                    if isinstance(req, str):
                        add(req, f)
            if (data.get("build-system") or {}).get("requires"):
                attention.append(
                    f"{f}: build-system ({', '.join(data['build-system']['requires'])}): the platform builds "
                    "wheels with dp_py_wheel and extension modules with dp_pyo3_module; no build backend runs"
                )
        elif name == "uv.lock":
            try:
                data = tomllib.loads((project / f).read_text())
            except tomllib.TOMLDecodeError:
                continue
            pinned += [
                {"name": re.sub(r"[-_.]+", "-", p["name"]).lower(), "version": p["version"]}
                for p in data.get("package", [])
                if "version" in p
            ]
    return table, pinned, attention


def _toml_value(v: object) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, list):
        return "[" + ", ".join(json.dumps(x) for x in v) + "]"
    return json.dumps(v)


def _toml_key(k: str) -> str:
    return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else json.dumps(k)


def _toml_table(name: str, entries: dict[str, dict]) -> str:
    lines = [f"[{name}]"]
    for key, entry in sorted(entries.items()):
        if set(entry) == {"version"}:
            lines.append(f"{_toml_key(key)} = {json.dumps(entry['version'])}")
        else:
            body = ", ".join(f"{k} = {_toml_value(v)}" for k, v in entry.items())
            lines.append(f"{_toml_key(key)} = {{ {body} }}")
    return "\n".join(lines) + "\n"


def plan(project: Path, npm_directories: list[str] | None = None) -> dict:
    """What an import would declare: {"text": dependencies.toml, "previous": the old locks' versions in the
    lock's shape, "attention": [...], "sources": {...}}."""
    project = Path(project)
    files = _tracked(project)
    specs, attention, lockfile = read_crate_specs(project)
    crates, more = crates_table(specs)
    attention += more
    previous: dict = {"crates": [], "python": {"distributions": []}, "npm": {"directories": {}}}
    cargo_lock = next(
        (project / c for c in (lockfile, "Cargo.lock", "bazel/crates.lock") if c and (project / c).is_file()),
        None,
    )
    if cargo_lock is not None:
        previous["crates"] = cargo_lock_versions(cargo_lock)
    elif crates:
        attention.append("no Cargo-format lock found: every crate resolves to its newest version")
    npm_dirs, npm_previous, more = read_npm(project, files, npm_directories)
    missing = sorted(set(npm_directories or []) - set(npm_dirs))
    if missing:
        raise ConfigError([f"{d}: no package.json that declares dependencies" for d in missing])
    attention += more
    previous["npm"]["directories"] = npm_previous
    python, pinned, more = read_python(project, files)
    attention += more
    previous["python"]["distributions"] = pinned
    text = (
        "# Written by `dev-platform deps import` from this project's earlier declarations; kept by hand\n"
        "# from here on. `dev-platform deps lock --write` resolves it into dependencies.lock.\n"
    )
    if crates:
        text += "\n" + _toml_table("crates", crates)
    if python:
        text += "\n" + _toml_table("python", python)
    if npm_dirs:
        text += (
            "\n# npm packages are declared in each directory's package.json\n[npm]\ndirectories = "
            + _toml_value(npm_dirs)
            + "\n"
        )
    deps.parse_declarations(text, "the imported declarations")
    return {
        "text": text,
        "previous": previous,
        "attention": attention,
        "sources": {
            "crate_specs": len(specs),
            "cargo_lock": str(cargo_lock.relative_to(project)) if cargo_lock else None,
            "npm_directories": npm_dirs,
            "python_requirements": len(python),
        },
    }


__all__ = ["plan", "read_crate_specs", "read_npm", "read_python"]
