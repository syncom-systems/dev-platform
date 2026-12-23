"""Change impact and check selection. Fails closed.

Unknown impact selects every owed check; it is never read as "nothing to do". A change to the project's
`dev-platform.toml` is unknown impact too: it would otherwise be judged by the selection rules it rewrites.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from functools import cache
from typing import Protocol

from dev_platform.config import CONFIG_FILENAME, Check, Config
from dev_platform.model import Obligation, Stage


@cache
def _glob_re(pattern: str) -> re.Pattern:
    out, i = [], 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
            continue
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        out.append("[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$")


def matches(path: str, patterns) -> str | None:
    for p in patterns:
        if _glob_re(p).match(path) or _glob_re(p.rstrip("/") + "/**").match(path):
            return p
    return None


@dataclass(frozen=True)
class Selected:
    check: Check
    selected: bool
    reasons: tuple[str, ...]


def is_config(path: str) -> bool:
    """The project's root configuration, also when written `./dev-platform.toml`; never a nested namesake."""
    return posixpath.normpath(path) == CONFIG_FILENAME


class ImpactGraph(Protocol):
    """`impact_graph.Graph`: (reached | unreached | undeclared | unknown, why)."""

    def decide(self, check: Check, path: str) -> tuple[str, str]: ...


def select(
    cfg: Config, stage: Stage, changed: tuple[str, ...] | None, graph: ImpactGraph | None = None
) -> list[Selected]:
    """Decide, for every check defined at `stage`, whether it is owed and why. `graph` answers for the checks
    with `impact = "bazel"`; without one, or where it has no answer, their `inputs` do."""
    candidates = [c for c in cfg.checks if stage in c.stages]
    reasons: dict[str, list[str]] = {c.id: [] for c in candidates}

    def owed_by_change(c: Check) -> bool:
        return c.obligation is not Obligation.PERIODIC

    if stage is Stage.FULL:
        for c in candidates:
            reasons[c.id].append("full validation runs every check")
    else:
        for c in candidates:
            if c.obligation is Obligation.ALWAYS:
                reasons[c.id].append("always-obligation")
        if changed is None:
            for c in candidates:
                if owed_by_change(c):
                    reasons[c.id].append("change set unknown: fail closed, owed")
        else:
            # Ahead of impact.global, impact.ignore and inputs: the changed configuration declares all three.
            for path in (p for p in changed if is_config(p)):
                for c in candidates:
                    if owed_by_change(c):
                        reasons[c.id].append(
                            f"selection configuration {path} changed: its own impact rules cannot narrow "
                            "this change, fail closed, owed"
                        )
            for path in changed:
                g = matches(path, cfg.impact_global)
                if g:
                    for c in candidates:
                        if owed_by_change(c):
                            reasons[c.id].append(f"global input {g} changed ({path})")
                    continue
                hit = False
                ignored = matches(path, cfg.impact_ignore)
                for c in candidates:
                    p = matches(path, c.inputs)
                    if c.impact == "bazel":
                        if graph is None:
                            verdict, why = "unknown", "build graph not queried"
                        elif reasons[c.id]:
                            hit = hit or bool(p)
                            continue  # already owed: no query can change that
                        else:
                            verdict, why = graph.decide(c, path)
                        if verdict == "reached" or (verdict == "undeclared" and not ignored):
                            hit = True
                            reasons[c.id].append(why)
                            continue
                        if verdict != "unknown":
                            hit = hit or bool(p)  # the graph accounts for it: not an unmapped path
                            continue
                        if p:
                            hit = True
                            reasons[c.id].append(f"{path} matches input {p} ({why})")
                        continue
                    if p:
                        hit = True
                        reasons[c.id].append(f"{path} matches input {p}")
                if not hit and not ignored:
                    for c in candidates:
                        if owed_by_change(c):
                            reasons[c.id].append(f"unmapped path {path}: impact unknown, fail closed")
    out = []
    for c in candidates:
        r = tuple(dict.fromkeys(reasons[c.id]))
        out.append(Selected(c, bool(r), r or ("no changed input reaches this check",)))
    return out
