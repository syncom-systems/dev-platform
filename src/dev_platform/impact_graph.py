"""Which changed paths reach a Bazel check, answered by the build graph (ADR 0032).

A check with `impact = "bazel"` is asked what its own targets depend on. `//...` is never loaded for it: the
cost follows the check's targets, not the repository. What the graph cannot see is never read as "not
reached": files Bazel or a module extension reads outside it are global inputs, targets named only by
MODULE.bazel or an rc file (toolchains, platforms, flags) count for every check, and a project module
extension or a failed query makes the graph unusable, which leaves the check with its declared `inputs`.
"""

from __future__ import annotations

import ast
import os
import posixpath
import re
import shlex
import signal
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from dev_platform import bazel_launch, deps
from dev_platform.adapters import PYTHON, Command, launcher
from dev_platform.config import Check

REACHED, UNREACHED = "reached", "unreached"
UNDECLARED = "undeclared"  # no target reads it as far as the graph knows: only `impact.ignore` may excuse it
UNKNOWN = "unknown"  # the graph gave no answer: the check's `inputs` decide
QUERY_TIMEOUT = 300.0
BUILD_FILES = ("BUILD.bazel", "BUILD")
# read by Bazel, Bazelisk or the platform outside the build graph
GLOBAL_FILES = frozenset(
    {
        "MODULE.bazel", "MODULE.bazel.lock", "WORKSPACE", "WORKSPACE.bazel", "WORKSPACE.bzlmod", "REPO.bazel",
        "VENDOR.bazel", ".bazelignore", ".bazelrc", ".bazelversion", ".bazeliskrc", "tools/bazel",
        deps.DECLARATIONS, deps.LOCK,
    }
)  # fmt: skip
_LABEL = re.compile(r"^(@@?[A-Za-z0-9._+~-]*)?//|^:")
_RC_LABEL = re.compile(r"(?<![A-Za-z0-9:/@])(@@?[A-Za-z0-9._+~-]*)?//[^\s=,]*")
_NAMES = {"name", "repo_name", "version", "module_name"}  # keywords whose value is a name, never a path

Runner = Callable[[Command], str]


class GraphError(Exception):
    """The graph cannot answer; the message is the reason a check reports."""


def make_runner(root: Path, base_env: dict[str, str] | None = None, timeout: float = QUERY_TIMEOUT) -> Runner:
    """Run a launcher command and return its standard output; anything but a verified exit 0 is an error."""

    def run(cmd: Command) -> str:
        argv = [sys.executable if a == PYTHON else a for a in cmd.argv]
        env = {**(os.environ if base_env is None else base_env), **dict(cmd.env)}
        with subprocess.Popen(
            argv, cwd=root, env=env, text=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, start_new_session=True,
        ) as p:  # fmt: skip
            try:
                out, err = p.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                # the whole group: the Bazel client must cancel its command in the server
                os.killpg(p.pid, signal.SIGTERM)
                try:
                    p.communicate(timeout=15)
                except subprocess.TimeoutExpired:
                    os.killpg(p.pid, signal.SIGKILL)
                raise GraphError(f"the query took longer than {timeout:.0f} s") from None
        if p.returncode != 0:
            why = [x for x in err.splitlines() if "ERROR" in x or "refused" in x] or err.splitlines()[-1:]
            raise GraphError(f"the query failed (exit {p.returncode}): {'; '.join(why[:2])[:300]}")
        return out

    return run


def _path(label: str) -> str | None:
    """Project-relative path of a main-repository label as `--consistent_labels` prints it."""
    if not label.startswith("@@//"):
        return None
    pkg, _, name = label[4:].partition(":")
    return posixpath.join(pkg, name) if pkg else name


def _set(words) -> str:
    return "set(" + " ".join(f'"{w}"' for w in words) + ")"


class Graph:
    """The build graph of the working tree. Every answer is computed once."""

    def __init__(self, root: Path, run: Runner, env: tuple[tuple[str, str], ...] = ()):
        self.root, self.run, self.env = Path(root).resolve(), run, env
        self._shared: tuple[frozenset[str], tuple[str, ...]] | GraphError | None = None
        self._closures: dict[str, tuple[frozenset[str], frozenset[str]] | GraphError] = {}
        self._known: dict[str, frozenset[str] | GraphError] = {}

    # --- what the graph does not contain ---

    def _label(self, text: str, own: set[str], files: set[str], seeds: set[str]) -> None:
        repo, sep, rest = text.partition("//")
        if not sep:
            repo, rest = "", text  # `:name`, in the root package
        if repo.lstrip("@") and repo.lstrip("@") not in own:
            return  # an external repository: pinned by MODULE.bazel and its lock, both global
        pkg, colon, name = rest.partition(":")
        name = name.partition("%")[0]
        if name.endswith(".bzl"):
            raise GraphError(f"{text} is project code Bazel runs outside the graph; what it reads is unknown")
        if '"' in rest or "\\" in rest:
            raise GraphError(f"label {text!r} is not understood")
        path = posixpath.join(pkg, name)
        if colon and (self.root / path).is_file():
            files.add(path)
        else:
            seeds.add(f"//{rest}")

    def _module(self, rel: str, own: set[str], files: set[str], seeds: set[str], seen: set[str]) -> None:
        if rel in seen:
            return
        seen.add(rel)
        files.add(rel)
        try:
            tree = ast.parse((self.root / rel).read_text())
        except (OSError, SyntaxError, ValueError):
            raise GraphError(f"{rel} is not understood") from None
        names: set[int] = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for kw in node.keywords:
                if kw.arg in _NAMES and isinstance(kw.value, ast.Constant):
                    names.add(id(kw.value))
                    if isinstance(node.func, ast.Name) and node.func.id == "module":
                        own.add(str(kw.value.value))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "include":
                arg = node.args[0].value if node.args and isinstance(node.args[0], ast.Constant) else None
                if not isinstance(arg, str) or not arg.startswith(("//", ":")):
                    raise GraphError(f"{rel}: include() of something other than a project label")
                self._module(posixpath.join(*arg.lstrip("/").split(":", 1)), own, files, seeds, seen)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)) or id(node) in names:
                continue
            if _LABEL.match(node.value):
                self._label(node.value, own, files, seeds)
            else:
                self._existing(node.value, files)

    def _existing(self, value: str, files: set[str]) -> None:
        """A string that names something in the project (a `path =`, a `%workspace%/...` tool) is an input."""
        rel = posixpath.normpath(value.replace("%workspace%/", ""))
        if value and rel != "." and not rel.startswith(("..", "/")) and "\0" not in rel and len(rel) < 1024:
            if os.path.lexists(self.root / rel):
                files.add(rel)
        elif value and rel == ".":
            raise GraphError("the project itself is used as an external repository")

    def _tokens(self, tokens: list[str], own: set[str], files: set[str], seeds: set[str]) -> None:
        for tok in tokens:
            for m in _RC_LABEL.finditer(tok):
                self._label(m.group(0), own, files, seeds)
            self._existing(tok.partition("=")[2] if tok.startswith("-") else tok, files)

    def shared(self) -> tuple[frozenset[str], tuple[str, ...]]:
        """(files outside the graph, target patterns named outside it): both count for every check."""
        if self._shared is None:
            own: set[str] = set()
            files, seeds = set(GLOBAL_FILES), set()
            try:
                self._module("MODULE.bazel", own, files, seeds, set())
                for rc in bazel_launch.scan_rc(self.root)[0]:
                    if Path(rc).is_relative_to(self.root):
                        files.add(Path(rc).relative_to(self.root).as_posix())
                    for _, line in bazel_launch._logical_lines(Path(rc).read_text(errors="replace")):
                        self._tokens(shlex.split(line, comments=True)[1:], own, files, seeds)
                self._shared = (frozenset(files), tuple(sorted(seeds)))
            except (GraphError, OSError, ValueError) as e:
                self._shared = e if isinstance(e, GraphError) else GraphError(str(e))
        if isinstance(self._shared, GraphError):
            raise self._shared
        return self._shared

    # --- the graph ---

    def _query(self, expression: str) -> frozenset[str]:
        # Each option is stated because a project's rc file may set another value for `query`.
        cmd = launcher("query", "--output=label", "--consistent_labels", "--order_output=no", "--tool_deps",
                       "--implicit_deps", "--include_aspects", "--nokeep_going", "--noshow_progress",
                       expression)  # fmt: skip
        out = self.run(Command(cmd.argv, (*cmd.env, *self.env)))
        return frozenset(p for p in map(_path, out.split("\n")) if p)

    def _closure(self, check: Check) -> tuple[frozenset[str], frozenset[str]]:
        """(source, BUILD and .bzl files the check's targets depend on, packages among them)."""
        got = self._closures.get(check.id)
        if got is None:
            try:
                files, seeds = set(), set(self.shared()[1])
                options = [t for t in check.targets if t.startswith("--")]
                self._tokens(options, set(), files, seeds)
                # A subtracted pattern (`-//x/...`) is not subtracted here: more files, never fewer.
                targets = [t for t in check.targets if not t.startswith("-")]
                if not targets or any('"' in t or "\\" in t for t in targets):
                    raise GraphError("its targets are not understood")
                # `deps` does not follow a toolchain() rule to its implementation: that label is an attribute
                # Bazel resolves later
                extra = '$s + labels("toolchain", kind("^toolchain rule", deps($s)))'
                found = self._query(
                    f"let t = {_set(targets)} in let s = {_set(sorted(seeds))} in "
                    f"let d = deps($t + tests($t) + {extra}) in "
                    'kind("source file", $d) + buildfiles($d)'
                )
                packages = frozenset(
                    posixpath.dirname(p) for p in found if posixpath.basename(p) in BUILD_FILES
                )
                got = (found | self._links(found) | files, packages)
            except GraphError as e:
                got = e
            self._closures[check.id] = got
        if isinstance(got, GraphError):
            raise got
        return got

    def _links(self, found: frozenset[str]) -> set[str]:
        """The project paths `found` is read through: symbolic links on the way, and what they lead to."""
        out: set[str] = set()
        dirs: dict[str, bool] = {"": False}

        def linked(p: str) -> bool:
            if p not in dirs:
                here = (self.root / p).is_symlink()
                if here:
                    out.add(p)
                dirs[p] = linked(posixpath.dirname(p)) or here
            return dirs[p]

        for p in found:
            if linked(p):
                real = Path(os.path.realpath(self.root / p))
                if real.is_relative_to(self.root):
                    out.add(real.relative_to(self.root).as_posix())
        return out

    def _is_node(self, package: str, path: str) -> bool:
        got = self._known.get(package)
        if got is None:
            try:
                got = self._query(f'kind("source file", "//{package}:*")')
            except GraphError as e:
                got = e
            self._known[package] = got
        if isinstance(got, GraphError):
            raise got
        return path in got

    def _owner(self, directory: str) -> str | None:
        """The package `directory` belongs to: itself or its nearest ancestor with a BUILD file."""
        while True:
            if any((self.root / directory / b).is_file() for b in BUILD_FILES):
                return directory
            if not directory:
                return None
            directory = posixpath.dirname(directory)

    def decide(self, check: Check, path: str) -> tuple[str, str]:
        """(REACHED | UNREACHED | UNDECLARED | UNKNOWN, why) for one changed path."""
        path = posixpath.normpath(path)
        try:
            return self._decide(check, path)
        except GraphError as e:
            return UNKNOWN, f"build graph unavailable: {e}"

    def _decide(self, check: Check, path: str) -> tuple[str, str]:
        outside = self.shared()[0]
        lineage = [path]
        while parent := posixpath.dirname(lineage[-1]):
            lineage.append(parent)
        if any(p in outside for p in lineage) or path.endswith(".MODULE.bazel"):
            return REACHED, f"{path} is read outside the build graph: it counts for every target"
        files, packages = self._closure(check)
        if any(p in files for p in lineage):
            return REACHED, f"{path} is in the build graph of its targets"
        directory, base = posixpath.split(path)
        exists = os.path.lexists(self.root / path)
        if (self.root / path).is_dir():
            return REACHED, f"{path} changed as a whole (a submodule or directory): fail closed"
        if base in BUILD_FILES:
            # A BUILD file also takes files from, or gives them back to, the package around it.
            around = self._owner(posixpath.dirname(directory)) if directory else None
            if not exists or directory in packages or (around is not None and around in packages):
                return REACHED, f"{path} changes the packages its targets are built from"
            return UNREACHED, f"{path} is not in the build graph of its targets"
        package = self._owner(directory)
        if package is None:
            return UNDECLARED, f"no package owns {path}: impact unknown, fail closed"
        if package not in packages:
            return UNREACHED, f"package //{package} is not in the build graph of its targets"
        if not exists:
            return REACHED, f"{path} was removed from package //{package}, which its targets use"
        if self._is_node(package, path):
            return UNREACHED, f"{path} is not in the build graph of its targets"
        return (
            UNDECLARED,
            f"{path} is declared by no target of //{package}, which its targets use: fail closed",
        )
