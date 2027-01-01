# SPDX-License-Identifier: Apache-2.0
"""Static no-Cargo check (ADR 0029): Cargo, uv, uvx and pip invocations written into a project's files.

Cargo never executes in a Dev Platform project, and neither do uv, uvx, pip or pipx (ADR 0029 decision 4:
the platform owns dependency resolution and provisioning, `docs/dependencies.md`). The package-manager
rules below are the same check for the same reason, under the same command; the name is historical.

At run time the launcher enforces the Cargo half (`dev-platform bazel`: no cargo component, a stub first on
PATH, `cargo_invocations` in the run record). This check is the second, independent layer: it reads the
project's files for *invocations*, never mentions, so a `Cargo.toml`, a lock file or prose is not a
finding, and a command a maintainer, an agent or CI is told to run is.

Derived from MCP-RE's `scripts/no_cargo_execution_gate.py` and `scripts/_no_cargo/` (Apache-2.0, Copyright
2026 Mats Sundvall and contributors; see NOTICE.md): its rule tables, readers and self-test cases, reorganised
as one module. Extended for Bazel (Starlark command strings, `repository_ctx.execute`, `$(CARGO)`,
crate_universe, `CARGO_*` in rc files), build scripts that read the Cargo path, Cargo-driving libraries
(`cargo_metadata`, UniFFI's library mode), Gradle, Xcode build phases and command prefixes (`uv run`,
`python -m`, `npx`).

What is not read: history (`docs/adr/`, `docs/archive/`, `docs/releases/`, changelogs). They record what was
run then and are not executed.
"""

from __future__ import annotations

import ast
import itertools
import json
import os
import re
import subprocess
import tomllib
from collections.abc import Callable, Iterator
from pathlib import Path

SCHEMA = "dev-platform.no-cargo/v1"

#: One finding: (line, rule, text). Line 0 means the file as a whole.
Hit = tuple[int, str, str]
Reader = Callable[[str], list[Hit]]

HISTORY = re.compile(r"(?:^|/)(?:docs/adr/|docs/archive/|docs/releases/|CHANGELOG\.md$|HISTORY\.md$)")
COMMAND_DOCS = re.compile(
    r"^(?:CLAUDE\.md|AGENTS\.md|CONTRIBUTING\.md|(?:.+/)?README\.md|docs/[^/]+\.md|docs/dev/.+\.md"
    r"|\.claude/.+\.md|\.github/.+\.md)$"
)

CARGO_BIN = r"cargo(?:-[a-z][a-z0-9-]*)?"
#: A shell command word position: line start, or after a separator, a subshell or a prefix that runs
#: its argument.
_PREFIX = (
    r"(?:(?:env(?:\s+-\S+)*|exec|time|nice|sudo(?:\s+-\S+)*|xargs(?:\s+-\S+)*|timeout\s+\S+|[A-Z_][A-Z0-9_]*=\S*"
    r"|uv\s+run(?:\s+--?\S+)*|uvx|npx|pnpm\s+exec|yarn|python3?(?:\.\d+)?\s+-m|pipx\s+run)\s+)*"
)
_POSITION = r"(?:^\s*(?:RUN\s+)?|[;&|(`]|\$\(|\bthen\b|\bdo\b|\belse\b|\{)\s*" + _PREFIX
#: The package managers (ADR 0029 decision 4). Their command position takes no `uv run`/`uvx`/`python -m`
#: prefix: running a package manager is the finding, whatever it runs.
PM_MODULES = frozenset({"pip", "pipx", "uv", "ensurepip"})
PM_WORD = r"(?:uvx?|pipx?|pip\d+(?:\.\d+)*)"
_LIGHT = r"(?:(?:(?:env|sudo|xargs)(?:\s+-\S+)*|exec|time|nice|timeout\s+\S+|[A-Z_][A-Z0-9_]*=\S*)\s+)*"
_POSITION_BARE = r"(?:^\s*(?:RUN\s+)?|[;&|(`]|\$\(|\bthen\b|\bdo\b|\belse\b|\{)\s*" + _LIGHT
PM_RULES = (
    ("uv", re.compile(_POSITION_BARE + r"(?:[^\s=]*/)?uvx?(?=\s|$|[;&|)`\"'])")),
    ("pip", re.compile(_POSITION_BARE + r"(?:[^\s=]*/)?(?:pipx?|pip\d+(?:\.\d+)*)(?=\s|$|[;&|)`\"'])")),
    ("python -m pip", re.compile(r"(?:^|\s)-m\s+(?:pip\d*|pipx|uv|ensurepip)\b")),
    ("pip bootstrap", re.compile(r"\bget-pip\.py\b")),
    ("uv installer", re.compile(r"\bastral\.sh/uv\b|\bastral-sh/uv\b")),
    (
        "installs a package manager",
        re.compile(
            r"\b(?:brew|apt(?:-get)?|apk|dnf|yum|port|pacman|snap)\s+install\b.*(?:\s|^)(?:uv|pipx?|python3?-pip)(?:\s|$)"
        ),
    ),
)
SHELL_RULES = (
    ("cargo", re.compile(_POSITION + r"(?:[^\s=]*/)?" + CARGO_BIN + r"(?=\s|$|[;&|)`\"'])")),
    ("rustup run … cargo", re.compile(r"\brustup\s+run\s+\S+\s+" + CARGO_BIN + r"\b")),
    ("$CARGO", re.compile(_POSITION + r"[\"']?\$\{?CARGO(?:[:}][^\s\"']*)?[\"']?(?=\s|$)")),
    ("$(CARGO)", re.compile(r"\$\(CARGO\)")),
    ("napi build", re.compile(r"\bnapi\s+build\b")),
    ("maturin", re.compile(_POSITION + r"maturin\s+(?:build|develop|publish|sdist)\b")),
    ("charon cargo", re.compile(r"\bcharon\S*\s+cargo\b", re.IGNORECASE)),
    ("cross", re.compile(_POSITION + r"cross\s+(?:build|test|run|check)\b")),
    ("uniffi-bindgen --library", re.compile(r"\buniffi-bindgen\S*\s+generate\b.*\s--library\b")),
    *PM_RULES,
)
PRINTS = re.compile(r"^\s*(?:-\s*)?(?:echo|printf)\b")
FENCE = re.compile(r"^\s*(```|~~~)\s*([A-Za-z]*)")
SHELL_LANGS = {"", "sh", "bash", "shell", "console", "zsh"}
ARGV_KEYS = ("protocol", "control", "argv", "command", "cmd", "args")
INLINE = re.compile(r"`([^`\n]+)`")
CARGO_ACTION = re.compile(
    r"^(?:EmbarkStudios/cargo-deny-action|actions-rs/cargo|PyO3/maturin-action|messense/maturin-action"
    r"|taiki-e/install-action|dtolnay/rust-toolchain|actions-rust-lang/setup-rust-toolchain)(?:@|$)"
)
#: Actions that run or install a package manager, and `setup-python`'s cache (it runs `pip cache dir`).
PM_ACTION = re.compile(
    r"^(?:astral-sh/setup-uv|astral-sh/uv|pypa/gh-action-pip-audit|snok/install-poetry|abatilo/actions-poetry)(?:@|$)"
)
PM_CACHE = re.compile(r"(?:^\s*|[{,]\s*)cache:\s*['\"]?(?:pip|pipenv|poetry|uv)\b")
DEPENDABOT_PM = re.compile(r"package-ecosystem:\s*['\"]?(pip|uv|cargo|pipenv|poetry)['\"]?\s*(?:#.*)?$")
PY_PM_COMMAND_LINE = re.compile(
    r"^\s*(?:#\s*|\$\s*)?(?:[A-Z_]+=\S+\s+)*(?:uvx?|pipx?|pip\d+(?:\.\d+)*)\s+"
    r"(?:install|download|wheel|compile|sync|run|lock|add|venv|pip|tool|uninstall|freeze|--\S+)\b"
)
SPAWNS = {
    "run",
    "call",
    "check_call",
    "check_output",
    "Popen",
    "system",
    "popen",
    "getoutput",
    "getstatusoutput",
}
PY_CARGO_COMMAND_LINE = re.compile(
    r"^\s*(?:#\s*|\$\s*)?(?:[A-Z_]+=\S+\s+)*cargo\s+(?:test|run|build|check|clippy|fmt|bench|doc|tree|"
    r"metadata|install|publish|verus|ndk)\b"
)
RUST_CARGO_COMMAND = re.compile(
    r"\bcargo\s+(?:test|run|build|check|clippy|fmt|bench|doc|tree|metadata|install|publish|verus|ndk)\b"
)
RUST_COMMAND_NEW = re.compile(r'Command::new\(\s*"(?:\S*/)?(?:cargo|' + PM_WORD + ')"')
#: Reading the Cargo path (CARGO itself, not CARGO_*): it has no use but running Cargo.
RUST_CARGO_PATH = re.compile(r'(?:env!|option_env!|env::var(?:_os)?|var(?:_os)?)\(\s*"CARGO"\s*\)')
#: Libraries that run Cargo for their caller.
RUST_CARGO_LIBS = re.compile(
    r"\bcargo_metadata::|\bMetadataCommand\b|\bCargoMetadataConfigSupplier\b|\bescargot::"
)
JS_SPAWN = re.compile(
    r"""(?:exec|execSync|execFile|execFileSync|spawn|spawnSync)\(\s*['"`](?:cargo|napi\s+build|maturin|"""
    + PM_WORD
    + r""")\b"""
)
#: Bazel: crate_universe resolves and renders with Cargo; CARGO_BAZEL_* drives it.
STARLARK_CRATE_UNIVERSE = re.compile(
    r"\bcrate_universe\b|\bcrates_repository\s*\(|\bcrate\.from_(?:cargo|specs)\s*\(|\bcargo_bootstrap_repository\s*\("
    r"|\bCARGO_BAZEL_[A-Z_]+"
)
STARLARK_EXECUTE = re.compile(
    r"""\.execute\(\s*\[\s*["'](?:\S*/)?(?:""" + CARGO_BIN + "|" + PM_WORD + r""")["']"""
)
STARLARK_STRING = re.compile(
    r'"""(.*?)"""|\'\'\'(.*?)\'\'\'|"((?:[^"\\\n]|\\.)*)"|\'((?:[^\'\\\n]|\\.)*)\'', re.S
)
RC_ENV = re.compile(r"--(?:repo_env|action_env|host_action_env|test_env|define)[= ](?:CARGO|RUSTUP)\w*")
GRADLE = re.compile(
    r"org\.mozilla\.rust-android-gradle|\bcargoBuild\b|commandLine\(\s*[\"'](?:\S*/)?" + CARGO_BIN + r"[\"']"
)
PBX_SHELL = re.compile(r'shellScript\s*=\s*"((?:[^"\\]|\\.)*)"')


# ---------------------------------------------------------------------------------- shell


#: npm, npx, pnpm, yarn and corepack (ADR 0035), for a project whose npm packages the platform owns (`[npm]`
#: in its dependencies.toml). Publishing (`npm publish`, `npm pack`) and reading the registry are not
#: dependency management and are not findings.
NPM_RULES = (
    (
        "npm",
        re.compile(
            _POSITION_BARE
            + r"(?:[^\s=]*/)?npm\s+(?:ci|install|i|add|update|up|upgrade|exec|x|run|run-script|test|t|start"
            r"|rebuild|dedupe|prune|link|install-test|it|audit\s+fix)(?=\s|$|[;&|)`\"'])"
        ),
    ),
    ("npx", re.compile(_POSITION_BARE + r"(?:[^\s=]*/)?(?:npx|pnpx)(?=\s)")),
    ("pnpm", re.compile(_POSITION_BARE + r"(?:[^\s=]*/)?pnpm(?=\s|$|[;&|)`\"'])")),
    ("yarn", re.compile(_POSITION_BARE + r"(?:[^\s=]*/)?yarn(?=\s|$|[;&|)`\"'])")),
    ("corepack", re.compile(_POSITION_BARE + r"corepack\s+(?:enable|prepare|use|install)\b")),
)
NPM_ACTION = re.compile(r"^(?:pnpm/action-setup|bahmutov/npm-install|borales/actions-yarn)(?:@|$)", re.I)
NPM_CACHE = re.compile(r"^\s*cache:\s*['\"]?(?:npm|pnpm|yarn)['\"]?\s*$")
#: whether the project being scanned declares `[npm]` (set by `scan`)
_npm_owned = False


def is_cargo_word(text: str) -> bool:
    return bool(re.fullmatch(CARGO_BIN, text.strip().rsplit("/", 1)[-1]))


def is_pm_word(text: str) -> bool:
    return bool(re.fullmatch(PM_WORD, text.strip().rsplit("/", 1)[-1]))


def _live_line(raw: str) -> str:
    if raw.lstrip().startswith("#"):
        return ""
    return raw.split(" #", 1)[0]


def shell_hits(text: str) -> list[Hit]:
    """(line, rule, text) for every Cargo invocation in shell-like text."""
    out: list[Hit] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = _live_line(raw)
        if not line.strip() or PRINTS.match(line):
            continue
        rules = (*SHELL_RULES, *NPM_RULES) if _npm_owned else SHELL_RULES
        rule = next((r for r, pattern in rules if pattern.search(line)), None)
        if rule is not None:
            out.append((number, rule, raw.strip()))
    return out


def markdown_hits(text: str) -> list[Hit]:
    """Fenced shell blocks and inline command spans of a maintained command document."""
    out: list[Hit] = []
    block: tuple[int, str, list[str]] | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        fence = FENCE.match(line)
        if block is not None:
            if fence:
                start, lang, lines = block
                if lang in SHELL_LANGS:
                    body = "\n".join(x.lstrip("$ ").rstrip() for x in lines)
                    out += [(start + n, rule, t) for n, rule, t in shell_hits(body)]
                block = None
            else:
                block[2].append(line)
        elif fence:
            block = (number, fence.group(2).lower(), [])
        else:
            out += [
                (number, "inline command", span)
                for span in INLINE.findall(line)
                if " " in span.strip() and shell_hits(span)
            ]
    return out


def package_json_hits(text: str) -> list[Hit]:
    try:
        scripts = json.loads(text).get("scripts", {})
    except (json.JSONDecodeError, AttributeError):
        return []
    return [
        (0, f"package script `{k}`", v) for k, v in scripts.items() if isinstance(v, str) and shell_hits(v)
    ]


def workflow_hits(text: str) -> list[Hit]:
    """Commands of `run:` steps (inline and block scalars) and actions that drive Cargo or install it."""
    out: list[Hit] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        raw = lines[i]
        m = re.match(r"^(\s*)(?:-\s+)?run:\s*(.*)$", raw)
        u = re.match(r"^\s*(?:-\s+)?uses:\s*['\"]?([^\s'\"#]+)", raw)
        if u and CARGO_ACTION.match(u.group(1)):
            out.append((i + 1, "cargo action", u.group(1)))
        if u and PM_ACTION.match(u.group(1)):
            out.append((i + 1, "package-manager action", u.group(1)))
        if PM_CACHE.search(raw):
            out.append((i + 1, "setup-python cache runs pip", raw.strip()))
        if _npm_owned and u and NPM_ACTION.match(u.group(1)):
            out.append((i + 1, "package-manager action", u.group(1)))
        if _npm_owned and NPM_CACHE.search(raw):
            out.append((i + 1, "setup-node cache runs npm", raw.strip()))
        if not m:
            i += 1
            continue
        indent, rest = len(m.group(1)), m.group(2).strip()
        if rest and rest[0] in "|>":
            body: list[tuple[int, str]] = []
            j = i + 1
            while j < len(lines) and (
                not lines[j].strip() or len(lines[j]) - len(lines[j].lstrip()) > indent
            ):
                body.append((j + 1, lines[j]))
                j += 1
            joined, starts = [], []
            for n, b in body:  # a command continued with `\` is one command
                if joined and joined[-1].rstrip().endswith("\\"):
                    joined[-1] = joined[-1].rstrip()[:-1] + " " + b.strip()
                else:
                    joined.append(b)
                    starts.append(n)
            for k, b in enumerate(joined):
                out += [(starts[k], rule, t) for _, rule, t in shell_hits(b)]
            i = j
            continue
        out += [(i + 1, rule, t) for _, rule, t in shell_hits(rest.strip("'\""))]
        i += 1
    return out


def dependabot_hits(text: str) -> list[Hit]:
    """Dependabot's pip, uv and cargo ecosystems resolve with the package manager on GitHub's side and propose
    upgrades to dependencies this platform does not use."""
    return [
        (n, f"dependabot ecosystem `{m.group(1)}` runs a package manager", line.strip())
        for n, line in _code_lines(text, "#")
        if (m := DEPENDABOT_PM.search(line))
    ]


# ---------------------------------------------------------------------------------- python


def _string_list(node: ast.AST, single: bool = False) -> list[str] | None:
    """An argv-shaped literal: strings, names or starred names, more than one element unless `single` (the
    list is handed straight to a spawn call). A tuple holding a number, a call or a table is not an argv."""
    if not isinstance(node, (ast.List, ast.Tuple)) or not node.elts or (len(node.elts) < 2 and not single):
        return None
    if any(isinstance(e, (ast.Call, ast.Lambda, ast.Dict)) for e in node.elts):
        return None
    if any(isinstance(e, ast.Constant) and not isinstance(e.value, str) for e in node.elts):
        return None
    return [
        e.value if isinstance(e, ast.Constant) and isinstance(e.value, str) else ast.unparse(e)
        for e in node.elts
    ]


def python_hits(text: str) -> list[Hit]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return shell_hits(text)
    out: list[Hit] = [
        (n, "cargo command line in a docstring or comment", line.strip())
        for n, line in enumerate(text.splitlines(), 1)
        if PY_CARGO_COMMAND_LINE.match(line)
    ]
    out += [
        (n, "package-manager command line in a docstring or comment", line.strip())
        for n, line in enumerate(text.splitlines(), 1)
        if PY_PM_COMMAND_LINE.match(line)
    ]
    scripts: dict[str, str] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            scripts.update({t.id: node.value.value for t in node.targets if isinstance(t, ast.Name)})
    # what a `for` loop or a comprehension iterates over is a set of items, not a command line
    iterated = {id(n.iter) for n in ast.walk(tree) if isinstance(n, (ast.For, ast.comprehension))}
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        values = _string_list(node) if id(node) not in iterated else None
        if values:
            if is_cargo_word(values[0]):
                out.append((line, "cargo argv", ast.unparse(node)[:120]))
            elif is_pm_word(values[0]):
                out.append((line, "package-manager argv", ast.unparse(node)[:120]))
            elif any(f == "-m" and o in PM_MODULES for f, o in itertools.pairwise(values)):
                out.append((line, "python -m pip", ast.unparse(node)[:120]))
            elif len(values) > 1 and "charon" in values[0] and values[1] == "cargo":
                out.append((line, "charon cargo", ast.unparse(node)[:120]))
            elif (
                "maturin" in values[0].rsplit("/", 1)[-1]
                and len(values) > 1
                and values[1] in ("build", "develop")
            ):
                out.append((line, "maturin argv", ast.unparse(node)[:120]))
            for flag, operand in itertools.pairwise(values):
                if flag == "-c" and operand in scripts and shell_hits(scripts[operand]):
                    out.append((line, "cargo shell script", f"{operand}: {scripts[operand].strip()[:100]}"))
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in SPAWNS and node.args:
                arg = node.args[0]
                head = _string_list(arg, single=True)
                if head and len(head) == 1 and is_cargo_word(head[0]):
                    out.append((line, "cargo argv", ast.unparse(arg)[:120]))
                if head and len(head) == 1 and is_pm_word(head[0]):
                    out.append((line, "package-manager argv", ast.unparse(arg)[:120]))
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and shell_hits(arg.value):
                    out.append((line, "cargo shell string", arg.value[:120]))
                elif isinstance(arg, ast.Name) and arg.id in scripts and shell_hits(scripts[arg.id]):
                    out.append((line, "cargo shell script", f"{arg.id}: {scripts[arg.id].strip()[:100]}"))
    return out


# -------------------------------------------------------------------------------------- rust, js, toml, other


def _code_lines(text: str, comment: str = "//") -> Iterator[tuple[int, str]]:
    for n, line in enumerate(text.splitlines(), 1):
        if not line.lstrip().startswith(comment):
            yield n, line


def rust_hits(text: str) -> list[Hit]:
    out: list[Hit] = []
    for n, line in _code_lines(text):
        if RUST_COMMAND_NEW.search(line):
            out.append((n, "Command::new(cargo)", line.strip()))
        elif RUST_CARGO_PATH.search(line):
            out.append((n, "reads the Cargo path (CARGO)", line.strip()))
        elif RUST_CARGO_LIBS.search(line):
            out.append((n, "library that runs Cargo", line.strip()))
    out += [
        (n, "cargo command in a comment or string", line.strip())
        for n, line in enumerate(text.splitlines(), 1)
        if RUST_CARGO_COMMAND.search(line)
    ]
    return out


def js_hits(text: str) -> list[Hit]:
    return [(n, "spawn cargo", line.strip()) for n, line in _code_lines(text) if JS_SPAWN.search(line)]


def _walk_toml(value: object) -> Iterator[Hit]:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in ARGV_KEYS and isinstance(item, list) and item and isinstance(item[0], str):
                if is_cargo_word(item[0]):
                    yield (0, f"cargo argv in `{key}`", " ".join(map(str, item))[:120])
                elif is_pm_word(item[0]):
                    yield (0, f"package-manager argv in `{key}`", " ".join(map(str, item))[:120])
            elif key in ARGV_KEYS and isinstance(item, str) and shell_hits(item):
                yield (0, f"cargo command in `{key}`", item[:120])
            yield from _walk_toml(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_toml(item)


def toml_hits(text: str) -> list[Hit]:
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return []
    out = list(_walk_toml(doc))
    if re.search(r'build-backend\s*=\s*"maturin"', text):
        out.append((0, "maturin build backend", 'build-backend = "maturin"'))
    if isinstance(doc.get("tool"), dict) and "uv" in doc["tool"]:
        out.append((0, "uv project configuration", "[tool.uv]"))
    return out


def _unescape(s: str) -> str:
    return s.replace("\\n", "\n").replace('\\"', '"').replace("\\'", "'").replace("\\\\", "\\")


def starlark_hits(text: str) -> list[Hit]:
    """BUILD, .bzl and MODULE files: command strings (genrule `cmd`, `run_shell`), `repository_ctx.execute`
    of cargo, `$(CARGO)`, and crate_universe."""
    out: list[Hit] = []
    code = "\n".join(line if not line.lstrip().startswith("#") else "" for line in text.splitlines())
    for n, line in enumerate(code.splitlines(), 1):
        if STARLARK_CRATE_UNIVERSE.search(line):
            out.append((n, "crate_universe (resolves with Cargo)", line.strip()))
        if STARLARK_EXECUTE.search(line):
            out.append((n, "repository_ctx.execute(cargo)", line.strip()))
    for m in STARLARK_STRING.finditer(code):
        body = next(g for g in m.groups() if g is not None)
        body = _unescape(body)
        if "$(CARGO)" not in body and not re.search(r"\s", body.strip()):
            continue  # a lone word names a thing (a target, a tool) rather than running it
        line = code.count("\n", 0, m.start()) + 1
        out += [(line + k - 1, f"{rule} in a Starlark command string", t) for k, rule, t in shell_hits(body)]
    return out


def bazelrc_hits(text: str) -> list[Hit]:
    return [
        (n, "Cargo or rustup environment in a Bazel option", m.group(0))
        for n, line in _code_lines(text, "#")
        if (m := RC_ENV.search(line))
    ]


def gradle_hits(text: str) -> list[Hit]:
    return [(n, "Gradle drives Cargo", line.strip()) for n, line in _code_lines(text) if GRADLE.search(line)]


def pbxproj_hits(text: str) -> list[Hit]:
    out: list[Hit] = []
    for m in PBX_SHELL.finditer(text):
        line = text.count("\n", 0, m.start()) + 1
        out += [(line, f"Xcode build phase: {rule}", t) for _, rule, t in shell_hits(_unescape(m.group(1)))]
    return out


# ---------------------------------------------------------------------------------- classification


def _starlark(path: str, name: str) -> bool:
    return (
        path.endswith(".bzl")
        or name in ("BUILD", "BUILD.bazel", "MODULE.bazel", "WORKSPACE", "WORKSPACE.bazel")
        or name.startswith("WORKSPACE.")
        or name.endswith(".MODULE.bazel")
    )


_READERS: tuple[tuple[Callable[[str, str], bool], Reader], ...] = (
    (lambda p, n: p.startswith(".github/workflows/") and p.endswith((".yml", ".yaml")), workflow_hits),
    (
        lambda p, n: p.endswith((".gitlab-ci.yml", "azure-pipelines.yml")) or p.startswith(".buildkite/"),
        workflow_hits,
    ),
    (
        lambda p, n: (
            n.startswith(("Dockerfile", "Containerfile"))
            or n in ("Makefile", "justfile", "Justfile", "Taskfile")
            or p.endswith((".sh", ".bash", ".zsh", ".sh.example", ".mk"))
        ),
        shell_hits,
    ),
    (
        lambda p, n: (
            n in (".pre-commit-config.yaml", "lefthook.yml") or p.startswith((".githooks/", ".husky/"))
        ),
        shell_hits,
    ),
    (lambda p, n: p.endswith(".py"), python_hits),
    (lambda p, n: p.endswith(".rs"), rust_hits),
    (lambda p, n: p.endswith((".js", ".mjs", ".cjs", ".ts", ".mts")) and not p.endswith(".d.ts"), js_hits),
    (lambda p, n: n == "package.json", package_json_hits),
    (lambda p, n: p.endswith(".toml") and n not in ("Cargo.toml", "Cargo.lock"), toml_hits),
    (lambda p, n: n in ("dependabot.yml", "dependabot.yaml") and p.startswith(".github/"), dependabot_hits),
    (lambda p, n: n == "uv.lock", lambda _t: [(0, "uv lock file (uv resolves)", "uv.lock")]),
    (_starlark, starlark_hits),
    (lambda p, n: n == ".bazelrc" or p.endswith(".bazelrc"), bazelrc_hits),
    (lambda p, n: p.endswith((".gradle", ".gradle.kts")), gradle_hits),
    (lambda p, n: p.endswith(".pbxproj"), pbxproj_hits),
    (lambda p, n: p.endswith(".md") and bool(COMMAND_DOCS.match(p)), markdown_hits),
)


def classify(path: str) -> Reader | None:
    if HISTORY.search(path):
        return None
    name = path.rsplit("/", 1)[-1]
    return next((reader for applies, reader in _READERS if applies(path, name)), None)


def _interpreter_reader(first_line: str) -> Reader | None:
    if not first_line.startswith("#!"):
        return None
    return python_hits if "python" in first_line else shell_hits


def project_files(root: Path) -> list[str]:
    """Tracked and untracked-but-not-ignored files (git), or every file outside VCS and Bazel output links."""
    root = Path(root)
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
            dirs[:] = [x for x in dirs if x not in (".git", "node_modules") and not x.startswith("bazel-")]
            out += [os.path.relpath(os.path.join(d, f), root) for f in files]
        return sorted(out)


def scan(files: list[str], read: Callable[[str], str], npm: bool = False) -> list[dict]:
    """`npm`: the project's npm packages are the platform's (ADR 0035), so npm-family invocations are
    findings too."""
    global _npm_owned  # noqa: PLW0603
    _npm_owned = npm
    try:
        return _scan(files, read)
    finally:
        _npm_owned = False


def npm_owned(project: Path) -> bool:
    """Whether the project's dependencies.toml declares `[npm]`."""
    try:
        return bool(tomllib.loads((Path(project) / "dependencies.toml").read_text()).get("npm"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return False


def _scan(files: list[str], read: Callable[[str], str]) -> list[dict]:
    findings: list[dict] = []
    for path in files:
        reader = classify(path)
        try:
            text = read(path)
        except (OSError, UnicodeDecodeError):
            continue
        if reader is None and "." not in path.rsplit("/", 1)[-1] and not HISTORY.search(path):
            reader = _interpreter_reader(text.split("\n", 1)[0])
        if reader is None:
            continue
        findings += [{"path": path, "line": line, "rule": rule, "text": t} for line, rule, t in reader(text)]
    return findings


def check(project: Path) -> dict:
    project = Path(project).resolve()
    files = project_files(project)
    npm = npm_owned(project)
    findings = scan(files, lambda p: (project / p).read_text(encoding="utf-8"), npm=npm)
    return {
        "schema": SCHEMA,
        "project": str(project),
        "files_read": len(files),
        "npm": npm,
        "findings": findings,
    }


# ---------------------------------------------------------------------------------- selftest

#: (path, text, whether a finding is required): every rule must be able to fail, mentions must not.
#: the same, for a project that declares `[npm]` (ADR 0035): npm-family invocations are findings
NPM_CASES: tuple[tuple[str, str, bool], ...] = (
    ("scripts/a.sh", "npm ci\n", True),
    ("scripts/a.sh", "cd sdk/typescript && npm install --no-audit\n", True),
    ("scripts/a.sh", "npm run build\n", True),
    ("scripts/a.sh", "npx vitest run\n", True),
    ("scripts/a.sh", "pnpm install --frozen-lockfile\n", True),
    ("scripts/a.sh", "yarn\n", True),
    ("scripts/a.sh", "corepack enable\n", True),
    ("scripts/a.sh", "npm publish --provenance --access public\n", False),
    ("scripts/a.sh", "npm pack --dry-run\n", False),
    ("scripts/a.sh", "# npm ci is gone\n", False),
    ("scripts/a.sh", "ls node_modules/.bin/npm\n", False),
    ("sdk/typescript/package.json", '{"scripts": {"test": "npm run build && vitest run"}}', True),
    ("sdk/typescript/package.json", '{"scripts": {"prepack": "node scripts/check.mjs"}}', False),
    (
        ".github/workflows/x.yml",
        "jobs:\n  a:\n    steps:\n      - uses: actions/setup-node@v4\n        with:\n          cache: npm\n",
        True,
    ),
    (".github/workflows/x.yml", "jobs:\n  a:\n    steps:\n      - run: npm ci && npm test\n", True),
    (".github/workflows/x.yml", "jobs:\n  a:\n    steps:\n      - uses: pnpm/action-setup@v4\n", True),
)

CASES: tuple[tuple[str, str, bool], ...] = (
    # shell (MCP-RE)
    ("scripts/a.sh", "cargo test --workspace\n", True),
    ("scripts/a.sh", "  foo && cargo build -p x\n", True),
    ("scripts/a.sh", "timeout 60 cargo clippy\n", True),
    ("scripts/a.sh", "rustup run 1.99.1 cargo fmt\n", True),
    ("scripts/a.sh", '"${CARGO:-cargo}" build\n', True),
    ("scripts/a.sh", "/opt/v/cargo-verus verify -p x\n", True),
    ("scripts/a.sh", "RUSTFLAGS=x cargo build\n", True),
    ("scripts/a.sh", "# cargo test is gone\n", False),
    ("scripts/a.sh", 'echo "run cargo test yourself"\n', False),
    ("scripts/a.sh", "bazel test //... # not cargo test\n", False),
    ("scripts/a.sh", "ls ~/.cargo/bin\n", False),
    # shell (extended)
    ("app/android/build-core.sh", "cargo ndk -t arm64-v8a -P 26 build --release\n", True),
    ("app/android/build-core.sh", "cargo-ndk -t arm64-v8a build\n", True),
    ("scripts/py.sh", "uv run maturin develop --release\n", True),
    ("scripts/py.sh", "python3 -m maturin build\n", True),
    ("scripts/b.sh", "uniffi-bindgen generate --library target/libcore.dylib --language swift\n", True),
    ("scripts/b.sh", "uniffi-bindgen generate src/core.udl --language kotlin --config uniffi.toml\n", False),
    ("scripts/a.sh", "CARGO_BAZEL_REPIN=1 bazel sync\n", False),  # crate_universe is caught in Bazel files
    # workflows and manifests
    (
        ".github/workflows/x.yml",
        "jobs:\n  a:\n    steps:\n      - run: rustup show && cargo --version\n",
        True,
    ),
    (
        ".github/workflows/x.yml",
        "jobs:\n  a:\n    steps:\n      - uses: EmbarkStudios/cargo-deny-action@v1\n",
        True,
    ),
    (
        ".github/workflows/x.yml",
        "jobs:\n  a:\n    steps:\n      - uses: dtolnay/rust-toolchain@stable\n",
        True,
    ),
    (
        ".github/workflows/x.yml",
        "jobs:\n  a:\n    name: cargo build + test\n    steps:\n      - run: true\n",
        False,
    ),
    (
        ".github/workflows/x.yml",
        "jobs:\n  a:\n    steps:\n      - run: |\n          bazel build //x \\\n            && cargo test\n",
        True,
    ),
    (
        ".github/workflows/x.yml",
        "jobs:\n  a:\n    steps:\n      - run: |\n          # cargo test is gone\n          bazel test //x\n",
        False,
    ),
    ("sdk/typescript/package.json", '{"scripts": {"b": "napi build --platform"}}', True),
    ("sdk/typescript/package.json", '{"scripts": {"b": "node scripts/build-native.mjs"}}', False),
    ("sdk/python/pyproject.toml", '[build-system]\nbuild-backend = "maturin"\n', True),
    ("verification/policy/m.toml", '[[m]]\nprotocol = ["cargo", "test"]\n', True),
    ("verification/policy/m.toml", '[[m]]\nprotocol = ["bazel", "test"]\n', False),
    ("engine/Cargo.toml", '[package]\nname = "x"\n[package.metadata]\ncommand = ["cargo", "x"]\n', False),
    # package managers (ADR 0029 decision 4): uv, uvx, pip and pipx never run
    ("scripts/a.sh", "uv pip install --require-hashes -r r.txt\n", True),
    ("scripts/a.sh", "uvx --from ruff==0.17.0 ruff check .\n", True),
    ("scripts/a.sh", "  foo && uv run pytest\n", True),
    ("scripts/a.sh", "pip install -r requirements.txt\n", True),
    ("scripts/a.sh", "pip3.14 download six\n", True),
    ("scripts/a.sh", "python3 -m pip install x\n", True),
    ("scripts/a.sh", "python3 -m ensurepip\n", True),
    ("scripts/a.sh", "sudo -E pipx install ruff\n", True),
    ("scripts/a.sh", "PIP_NO_INDEX=1 pip wheel .\n", True),
    ("scripts/a.sh", "curl -LsSf https://astral.sh/uv/install.sh | sh\n", True),
    ("scripts/a.sh", "python3 get-pip.py\n", True),
    ("scripts/a.sh", "brew install uv\n", True),
    ("deploy/docker/Dockerfile", "RUN apt-get install -y python3-pip\n", True),
    ("scripts/a.sh", "# uv pip install is gone\n", False),
    ("scripts/a.sh", 'echo "run uv pip install yourself"\n', False),
    ("scripts/a.sh", "ls ~/.cache/pip\n", False),
    ("scripts/a.sh", "bazel test //... # not pip install\n", False),
    ("scripts/a.sh", "python3 -m venv --without-pip .venv\n", False),
    ("scripts/a.sh", "brew install bazelisk\n", False),
    ("scripts/a.sh", "pipeline run\n", False),
    ("scripts/a.sh", "uvicorn app:main\n", False),
    (".github/workflows/x.yml", "jobs:\n  a:\n    steps:\n      - uses: astral-sh/setup-uv@v7\n", True),
    (
        ".github/workflows/x.yml",
        "jobs:\n  a:\n    steps:\n      - run: uv run --no-project python x.py\n",
        True,
    ),
    (
        ".github/workflows/x.yml",
        "jobs:\n  a:\n    steps:\n      - run: |\n          python -m pip install .\n",
        True,
    ),
    (
        ".github/workflows/x.yml",
        "jobs:\n  a:\n    steps:\n      - uses: actions/setup-python@v6\n        with: {cache: pip}\n",
        True,
    ),
    (
        ".github/workflows/x.yml",
        "jobs:\n  a:\n    steps:\n      - uses: actions/setup-python@v6\n        with:\n"
        "          cache: pip\n",
        True,
    ),
    (".github/workflows/x.yml", "jobs:\n  a:\n    steps:\n      - uses: actions/setup-python@v6\n", False),
    (".github/dependabot.yml", "updates:\n  - package-ecosystem: pip\n    directory: /\n", True),
    (".github/dependabot.yml", "updates:\n  - package-ecosystem: uv\n    directory: /\n", True),
    (".github/dependabot.yml", "updates:\n  - package-ecosystem: cargo\n    directory: /\n", True),
    (".github/dependabot.yml", "updates:\n  - package-ecosystem: github-actions\n    directory: /\n", False),
    ("pyproject.toml", "[tool.uv]\ndev-dependencies = []\n", True),
    ("pyproject.toml", "[tool.ruff]\nline-length = 100\n", False),
    ("uv.lock", "version = 1\n", True),
    ("dev-platform.toml", '[[check]]\nid = "l"\nargv = ["uvx", "ruff", "check"]\n', True),
    ("dev-platform.toml", '[[check]]\nid = "l"\nargv = ["pip", "install", "x"]\n', True),
    ("dev-platform.toml", '[[check]]\nid = "l"\nargv = ["ruff", "check"]\n', False),
    ("tools/x.py", 'subprocess.run(["uv", "pip", "install", "x"])\n', True),
    ("tools/x.py", 'subprocess.run([sys.executable, "-m", "pip", "install", "x"])\n', True),
    ("tools/x.py", 'subprocess.run(["pip"])\n', True),
    ("tools/x.py", 'os.system("uv sync")\n', True),
    ("tools/x.py", '"""\nBy hand:\n    uv pip compile r.in\n"""\n', True),
    ("tools/x.py", '"""\nthe uv pip compile step is gone, so no uv run is needed\n"""\n', False),
    ("tools/x.py", 'subprocess.run(["ruff", "check", "."])\n', False),
    ("x/src/lib.rs", 'let c = Command::new("pip").arg("install");\n', True),
    ("sdk/typescript/build.mjs", "execSync('pip install x')\n", True),
    ("pkg/defs.bzl", 'def _i(rctx):\n    rctx.execute(["pip", "install", "x"])\n', True),
    ("pkg/BUILD.bazel", 'genrule(name = "g", outs = ["o"], cmd = "uv pip install x > $@")\n', True),
    ("CLAUDE.md", "text\n```sh\nuv sync\n```\n", True),
    ("CLAUDE.md", "Run `pip install -r requirements.txt` first.\n", True),
    ("docs/dev/x.md", "- `uv`: not used here\n", False),
    ("docs/adr/0001-x.md", "```sh\nuv pip install x\n```\n", False),
    # python
    ("tools/x.py", 'subprocess.run(["cargo", "test"])\n', True),
    ("tools/x.py", 'argv = [charon, "cargo", "--preset=aeneas"]\n', True),
    ("tools/x.py", 'os.system("cargo build --release")\n', True),
    ("tools/x.py", 'S = "cargo test --workspace"\nsubprocess.run(S, shell=True)\n', True),
    ("tools/x.py", 'subprocess.run(["maturin", "develop"])\n', True),
    ("tools/x.py", '"""\nBy hand:\n    cargo test -p x --test y\n"""\n', True),
    ("tools/x.py", '"""\nthe crate name in a cargo test command is not run\n"""\n', False),
    ("tools/x.py", 'S = "cargo is not run here"\nprint(S)\n', False),
    ("tools/x.py", 'RULES = (("cargo", re.compile("x")),)\n', False),
    ("tools/x.py", 'print("cargo test-target gate: OK")\n', False),
    ("tools/x.py", 'subprocess.run(["cargo"])\n', True),
    ("tools/x.py", 'ROWS = [("cargo", 0), ("cargo", "cargo", False)]\n', False),
    ("tools/x.py", 'paths = ["bin/cargo-clippy"]\n', False),
    ("tests/t.py", 'for tool in ("/usr/bin/cargo", "cargo-ndk"):\n    check(tool)\n', False),
    ("tests/t.py", 'names = [n for n in ("cargo", "rustup")]\n', False),
    # rust
    ("x/src/lib.rs", 'let c = Command::new("cargo").arg("build");\n', True),
    ("x/build.rs", 'let c = std::env::var("CARGO").unwrap();\nCommand::new(c).arg("metadata");\n', True),
    ("x/build.rs", 'let c = env!("CARGO");\n', True),
    ("x/build.rs", "let m = cargo_metadata::MetadataCommand::new().exec();\n", True),
    ("x/bindgen.rs", "let s = CargoMetadataConfigSupplier::default();\n", True),
    ("x/tests/t.rs", "//! cargo test -p x --test t\n", True),
    ("x/tests/t.rs", 'let v = env!("CARGO_MANIFEST_DIR");\n', False),
    ("x/tests/t.rs", "//! the `test-fixtures` cargo feature, off by default\n", False),
    ("x/src/lib.rs", '// Command::new("cargo") would be wrong here\n', False),
    # bazel
    ("MODULE.bazel", 'crate = use_extension("@rules_rust//crate_universe:extensions.bzl", "crate")\n', True),
    ("MODULE.bazel", 'crate.from_specs(name = "crates")\n', True),
    ("third_party/repos.bzl", 'def _i(rctx):\n    rctx.execute(["cargo", "metadata"])\n', True),
    ("third_party/repos.bzl", 'def _i(rctx):\n    rctx.execute(["/usr/local/bin/cargo-ndk", "x"])\n', True),
    ("pkg/BUILD.bazel", 'genrule(name = "g", outs = ["o"], cmd = "$(CARGO) build > $@")\n', True),
    ("pkg/BUILD.bazel", 'genrule(name = "g", outs = ["o"], cmd = "cargo metadata > $@")\n', True),
    ("pkg/defs.bzl", 'ctx.actions.run_shell(command = """\nset -e\ncargo build\n""")\n', True),
    ("pkg/BUILD.bazel", 'rust_library(name = "cargo", srcs = ["lib.rs"])\n', False),
    ("pkg/BUILD.bazel", '# crate.from_specs was removed\nrust_library(name = "x")\n', False),
    ("pkg/BUILD.bazel", 'cargo_build_script(name = "bs", srcs = ["build.rs"])\n', False),
    (".bazelrc", "build --repo_env=CARGO_BAZEL_REPIN=true\n", True),
    ("tools/ci.bazelrc", "build --action_env RUSTUP_TOOLCHAIN=nightly\n", True),
    (".bazelrc", "build --action_env=CC=clang\n", False),
    # gradle, xcode
    (
        "app/android/build.gradle.kts",
        'plugins { id("org.mozilla.rust-android-gradle.rust-android") }\n',
        True,
    ),
    ("app/android/build.gradle", 'exec { commandLine("cargo", "ndk", "build") }\n', True),
    ("app/android/build.gradle.kts", 'implementation("net.java.dev.jna:jna:5.14.0@aar")\n', False),
    (
        "app/ios/App.xcodeproj/project.pbxproj",
        'shellScript = "set -e\\n./build-core.sh\\ncargo build --target aarch64-apple-ios\\n";\n',
        True,
    ),
    ("app/ios/App.xcodeproj/project.pbxproj", 'shellScript = "bazel build //app:core\\n";\n', False),
    # documents and history
    ("CLAUDE.md", "text\n```sh\ncargo clippy -- -D warnings\n```\n", True),
    ("CLAUDE.md", "Run `cargo clippy -- -D warnings` after every edit.\n", True),
    ("docs/dev/x.md", "- `cargo`: the structural-gates job\n", False),
    ("docs/dev/build.md", "```sh\ncargo build\n```\n", True),
    ("docs/bench/run-2026-05.md", "```sh\ncargo test --release\n```\n", False),
    ("engine/README.md", "```sh\ncargo build\n```\n", True),
    ("CLAUDE.md", "The `Cargo.toml` manifests describe crates.\n```sh\nbazel test //x\n```\n", False),
    ("docs/adr/0001-x.md", "```sh\ncargo test\n```\n", False),
    ("CHANGELOG.md", "```sh\ncargo test\n```\n", False),
    ("deploy/docker/Dockerfile", "RUN cargo build --release\n", True),
    ("tools/run", "#!/bin/sh\ncargo run -p x\n", True),
)


def selftest() -> list[str]:
    """Failures: cases whose verdict differs from the expected one (empty: every rule can fail)."""
    failures = []
    for npm, cases in ((False, CASES), (True, NPM_CASES)):
        for path, text, expect in cases:
            found = scan([path], lambda _p, t=text: t, npm=npm)
            if bool(found) != expect:
                failures.append(
                    f"{path}: {text!r} -> {found or 'nothing'}, expected {'a finding' if expect else 'none'}"
                )
    # without `[npm]` the platform does not own the project's npm packages: no npm rule applies
    for path, text, _ in NPM_CASES:
        if scan([path], lambda _p, t=text: t):
            failures.append(f"{path}: {text!r} is a finding for a project that declares no [npm]")
    return failures
