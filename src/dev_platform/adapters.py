"""Adapters turn a check definition into a deterministic command.

An adapter is a pure function from (check, project facts) to a Command. There is
deliberately no plugin registry yet: four built-in adapters, one dict.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from dev_platform.config import Check
from dev_platform.errors import ConfigError

PYTHON = "{python}"  # substituted with the running interpreter at execution time
PACKAGE_ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Command:
    argv: tuple[str, ...]
    env: tuple[tuple[str, str], ...] = ()


def _python(check: Check, root: Path) -> Command:
    start = check.targets[0] if check.targets else "tests"
    paths = ".:src" if (root / "src").is_dir() else "."
    return Command((PYTHON, "-m", "unittest", "discover", "-s", start), (("PYTHONPATH", paths),))


def _bazel(check: Check, root: Path) -> Command:
    # --lockfile_mode=error: a module graph that differs from MODULE.bazel.lock fails the build instead
    # of silently re-resolving, so the lock file the platform reconciled is the graph that executes.
    return Command(("bazel", "test", "--lockfile_mode=error", "--test_output=errors", *check.targets))


def launcher(*args: str) -> Command:
    """The running release's own `dev-platform bazel` (ADR 0028), which exits 0 only for a verified run. `-P`
    keeps the project (the working directory) off the interpreter's module path and `-B` leaves the release's
    tree unwritten."""
    return Command(
        (PYTHON, "-P", "-B", "-m", "dev_platform", "bazel", "--project", ".", *args),
        (("PYTHONPATH", str(PACKAGE_ROOT)),),
    )


def _bazel_launcher(check: Check, root: Path) -> Command:
    """A profile the launcher delivers. `--symlink_prefix=/` leaves no `bazel-*` links in the project."""
    return launcher("test", "--symlink_prefix=/", "--test_output=errors", *check.targets)


def _exec(check: Check, root: Path) -> Command:
    return Command(check.argv)


_ADAPTERS = {"python": _python, "bazel": _bazel, "exec": _exec}


def command_for(check: Check, root: Path, *, bazel_delivery: str = "project") -> Command:
    """`bazel_delivery` is the profile's (`toolchain.bazel_delivery`): plain `bazel` runs only for the older
    profiles, whose tools a project declares in its own files."""
    if check.adapter == "bazel" and bazel_delivery == "launcher":
        return _bazel_launcher(check, root)
    try:
        return _ADAPTERS[check.adapter](check, root)
    except KeyError:
        raise ConfigError([f"check {check.id}: no adapter {check.adapter!r}"]) from None
