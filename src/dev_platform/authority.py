"""Static authority check (ADR 0029 decision 1): build-system extensions, toolchains and provisioning that a
project defines for itself.

Dev Platform is the sole development environment authority. A project writes `BUILD` targets and macros that
compose platform and native rules; it does not define rules, aspects, transitions, repository rules, module
extensions or toolchains, does not fetch repositories itself (`use_repo_rule`), does not use module extensions
the platform does not supply, and does not override a module the platform supplies. This check reads the
project's Starlark files (`.bzl`, `BUILD`, `MODULE.bazel` and the files it includes) and reports each such
definition or use. `dev-platform bazel` records the findings, and a run with any is not verified.

The files are read as Starlark, which Python's parser accepts for the constructs checked here; a file it
cannot parse is a finding, never a pass.
"""

from __future__ import annotations

import ast
import os
import subprocess
from pathlib import Path

SCHEMA = "dev-platform.authority/v1"

#: Modules the platform supplies (as a verified override): a project may depend on them, never override them.
PLATFORM_MODULES = frozenset(
    {"rules_rust", "rules_python", "hermetic_cc_toolchain", "aspect_rules_js", "rules_nodejs", "rules_oci"}
)
#: Module extensions of platform modules whose root tags the platform's derived tree polices.
PLATFORM_EXTENSIONS = frozenset(
    {
        ("@rules_rust//rust:extensions.bzl", "rust"),
        ("@rules_python//python/extensions:python.bzl", "python"),
        ("@rules_rust//dev_platform:crates.bzl", "crates"),
        ("@rules_python//dev_platform:pypi.bzl", "pypi"),
        # a project imports the release's Lean toolchains and packages (use_repo); declaring them is refused
        ("@rules_rust//dev_platform:verify.bzl", "verify"),
        # npm packages come from dependencies.lock; rules_js's own npm/pnpm extensions are not supplied
        ("@aspect_rules_js//dev_platform:npm.bzl", "npm"),
        # base images by digest (`oci.pull`): the derived tree refuses a tag and `oci.toolchains`
        ("@rules_oci//oci:extensions.bzl", "oci"),
    }
)

#: Definitions in `.bzl` files: name -> (kind, why)
DEFINITIONS = {
    "rule": ("rule", "a project-defined rule is a build-system extension"),
    "aspect": ("aspect", "a project-defined aspect is a build-system extension"),
    "transition": ("transition", "a project-defined configuration transition is a build-system extension"),
    "repository_rule": (
        "repository-rule",
        "a project-defined repository rule provisions outside the platform",
    ),
    "module_extension": (
        "module-extension",
        "a project-defined module extension resolves outside the platform",
    ),
}
TOOLCHAIN_CALLS = {
    "toolchain": "a project-defined toolchain",
    "toolchain_type": "a project-defined toolchain type",
    "dp_lean_toolchain": "a project-defined Lean",
    "dp_lean_lake": "a project-defined Lake library",
}
OVERRIDES = (
    "single_version_override",
    "multiple_version_override",
    "archive_override",
    "git_override",
    "local_path_override",
)


def _files(root: Path) -> list[str]:
    try:
        r = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )
        return sorted({f for f in r.stdout.split("\0") if f and (root / f).is_file()})
    except (OSError, subprocess.CalledProcessError):
        out = []
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if x != ".git" and not x.startswith("bazel-")]
            out += [os.path.relpath(os.path.join(d, f), root) for f in files]
        return sorted(out)


def _kind(path: str) -> str | None:
    name = path.rsplit("/", 1)[-1]
    if name == "MODULE.bazel" or name.endswith(".MODULE.bazel"):
        return "module"
    if name in ("BUILD", "BUILD.bazel"):
        return "build"
    if path.endswith(".bzl"):
        return "bzl"
    if name.startswith("WORKSPACE"):
        return "workspace"
    return None


def _name(call: ast.Call) -> str:
    f = call.func
    return f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")


def _const(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _arg(call: ast.Call, pos: int, kw: str) -> str | None:
    for k in call.keywords:
        if k.arg == kw:
            return _const(k.value)
    return _const(call.args[pos]) if len(call.args) > pos else None


def file_findings(path: str, text: str) -> list[dict]:
    kind = _kind(path)
    if kind is None:
        return []

    def finding(line: int, what: str, why: str, text_: str) -> dict:
        return {"path": path, "line": line, "kind": what, "reason": why, "text": text_}

    if kind == "workspace":
        return [finding(0, "workspace", "WORKSPACE repositories bypass the module graph", path)]
    try:
        tree = ast.parse(text)
    except SyntaxError as e:
        return [finding(e.lineno or 0, "unparsed", "the file could not be read as Starlark", str(e.msg))]
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name, line = _name(node), node.lineno
        src = ast.unparse(node)[:120]
        if kind == "bzl" and isinstance(node.func, ast.Name) and name in DEFINITIONS:
            what, why = DEFINITIONS[name]
            out.append(finding(line, what, why, src))
        elif kind in ("build", "bzl") and isinstance(node.func, ast.Name) and name in TOOLCHAIN_CALLS:
            out.append(
                finding(line, "toolchain", TOOLCHAIN_CALLS[name] + " competes with the platform's", src)
            )
        elif kind == "module":
            if name == "use_repo_rule":
                out.append(
                    finding(
                        line, "repository-fetch", "a repository fetched by the project, not the platform", src
                    )
                )
            elif name == "use_extension":
                ext = (_arg(node, 0, "extension_bzl_file"), _arg(node, 1, "extension_name"))
                if ext not in PLATFORM_EXTENSIONS:
                    out.append(
                        finding(line, "extension-use", "a module extension the platform does not supply", src)
                    )
            elif name == "register_toolchains":
                out.append(
                    finding(
                        line,
                        "toolchain",
                        "toolchains registered by the project compete with the platform's",
                        src,
                    )
                )
            elif name in OVERRIDES and _arg(node, 0, "module_name") in PLATFORM_MODULES:
                out.append(finding(line, "override", "a module the platform supplies is overridden", src))
    return out


def check(project: Path) -> dict:
    project = Path(project).resolve()
    findings: list[dict] = []
    read = 0
    for path in _files(project):
        if _kind(path) is None:
            continue
        try:
            text = (project / path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            findings.append({"path": path, "line": 0, "kind": "unread", "reason": "unreadable", "text": ""})
            continue
        read += 1
        findings += file_findings(path, text)
    return {"schema": SCHEMA, "project": str(project), "files_read": read, "findings": findings}
