"""npm's versions and ranges (node-semver semantics), for the platform's npm resolver (ADR 0035).

Only what the registry's packages use is implemented: versions with prerelease and build parts, comparator
sets joined by `||`, the `^` and `~` operators, x-ranges, hyphen ranges. A prerelease version satisfies a set
only when a comparator of that set names a prerelease of the same `major.minor.patch`, as in node-semver.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import total_ordering

from dev_platform.errors import ConfigError

_NUM = r"0|[1-9]\d*"
_VERSION = re.compile(
    rf"^[v=\s]*({_NUM})\.({_NUM})\.({_NUM})(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$",
)
_PART = r"[xX*]|\d+"
_PARTIAL = re.compile(
    rf"^[v=\s]*({_PART})(?:\.({_PART})(?:\.({_PART})(?:-?([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?)?)?$",
)
_OPERATOR = re.compile(r"^(>=|<=|>|<|=|~>|~|\^)?(.*)$")
_HYPHEN = re.compile(r"^\s*(\S+)\s+-\s+(\S+)\s*$")
_GLUE = re.compile(r"(>=|<=|>|<|=|~>|~|\^)\s+")


def _pre_key(pre: tuple) -> tuple:
    """Sort key of a prerelease: none sorts after any; numeric identifiers before alphanumeric ones."""
    if not pre:
        return (1,)
    return (0, tuple((0, p, "") if isinstance(p, int) else (1, 0, p) for p in pre))


@total_ordering
@dataclass(frozen=True, eq=False)
class Version:
    major: int
    minor: int
    patch: int
    pre: tuple = ()

    @staticmethod
    def parse(text: str) -> Version:
        m = _VERSION.match(text.strip()) if isinstance(text, str) else None
        if not m:
            raise ConfigError([f"{text!r} is not an npm version"])
        pre = tuple(int(p) if p.isdigit() else p for p in m.group(4).split(".")) if m.group(4) else ()
        return Version(int(m.group(1)), int(m.group(2)), int(m.group(3)), pre)

    def key(self) -> tuple:
        return (self.major, self.minor, self.patch, _pre_key(self.pre))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Version) and self.key() == other.key()

    def __lt__(self, other: Version) -> bool:
        return self.key() < other.key()

    def __hash__(self) -> int:
        return hash(self.key())

    def __str__(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        return base + ("-" + ".".join(str(p) for p in self.pre) if self.pre else "")


@dataclass(frozen=True)
class Comparator:
    op: str  # one of >= <= > < =
    version: Version

    def test(self, v: Version) -> bool:
        if self.op == ">=":
            return v >= self.version
        if self.op == "<=":
            return v <= self.version
        if self.op == ">":
            return v > self.version
        if self.op == "<":
            return v < self.version
        return v == self.version


def _x(part: str | None) -> int | None:
    return None if part is None or part in "xX*" else int(part)


def _partial(text: str) -> tuple[int | None, int | None, int | None, tuple]:
    m = _PARTIAL.match(text)
    if not m:
        raise ConfigError([f"{text!r} is not an npm version or range"])
    major, minor, patch = _x(m.group(1)), _x(m.group(2)), _x(m.group(3))
    if major is None:
        minor = None
    if minor is None:
        patch = None
    pre = ()
    if patch is not None and m.group(4):
        pre = tuple(int(p) if p.isdigit() else p for p in m.group(4).split("."))
    return major, minor, patch, pre


def _floor(major: int | None, minor: int | None, patch: int | None, pre: tuple = ()) -> Version:
    return Version(major or 0, minor or 0, patch or 0, pre)


def _below(major: int, minor: int | None = None, patch: int | None = None) -> Comparator:
    """`< major.minor.patch-0`: below the version and all of its prereleases."""
    return Comparator("<", Version(major, minor or 0, patch or 0, (0,)))


def _one(text: str) -> list[Comparator]:
    """The comparators of one operator-and-partial token."""
    op, rest = _OPERATOR.match(text).groups()
    major, minor, patch, pre = _partial(rest)
    if op in ("^",):
        if major is None:
            return [Comparator(">=", Version(0, 0, 0))]
        low = Comparator(">=", _floor(major, minor, patch, pre))
        if major > 0 or minor is None:
            return [low, _below(major + 1)]
        if minor > 0 or patch is None:
            return [low, _below(0, minor + 1)]
        return [low, _below(0, 0, patch + 1)]
    if op in ("~", "~>"):
        if major is None:
            return [Comparator(">=", Version(0, 0, 0))]
        low = Comparator(">=", _floor(major, minor, patch, pre))
        return [low, _below(major + 1)] if minor is None else [low, _below(major, minor + 1)]
    full = patch is not None
    if op in (None, "", "="):
        if major is None:
            return [Comparator(">=", Version(0, 0, 0))]
        if full:
            return [Comparator("=", Version(major, minor, patch, pre))]
        low = Comparator(">=", _floor(major, minor, patch))
        return [low, _below(major + 1)] if minor is None else [low, _below(major, minor + 1)]
    if major is None:
        # `>*` and `<*` match nothing; `>=*` and `<=*` match everything
        return (
            [Comparator("<", Version(0, 0, 0, (0,)))]
            if op in (">", "<")
            else [Comparator(">=", Version(0, 0, 0))]
        )
    if full:
        return [Comparator(op, Version(major, minor, patch, pre))]
    if op == ">":
        return [Comparator(">=", Version(major + 1, 0, 0) if minor is None else Version(major, minor + 1, 0))]
    if op == "<=":
        return [_below(major + 1) if minor is None else _below(major, minor + 1)]
    if op == "<":
        return [_below(major, minor or 0, 0)]
    return [Comparator(">=", _floor(major, minor, patch))]


def _set(text: str) -> list[Comparator]:
    m = _HYPHEN.match(text)
    if m:
        lo = _partial(m.group(1))
        hi = _partial(m.group(2))
        out = [] if lo[0] is None else [Comparator(">=", _floor(*lo))]
        if hi[0] is None:
            return out or [Comparator(">=", Version(0, 0, 0))]
        if hi[1] is None:
            out.append(_below(hi[0] + 1))
        elif hi[2] is None:
            out.append(_below(hi[0], hi[1] + 1))
        else:
            out.append(Comparator("<=", Version(hi[0], hi[1], hi[2], hi[3])))
        return out
    tokens = _GLUE.sub(r"\1", text.strip()).split()
    if not tokens:
        return [Comparator(">=", Version(0, 0, 0))]
    return [c for t in tokens for c in _one(t)]


@dataclass(frozen=True)
class Range:
    text: str
    sets: tuple[tuple[Comparator, ...], ...]

    @staticmethod
    def parse(text: str) -> Range:
        if not isinstance(text, str):
            raise ConfigError([f"{text!r} is not an npm range"])
        return Range(text, tuple(tuple(_set(part)) for part in text.split("||")))

    def matches(self, v: Version) -> bool:
        for comparators in self.sets:
            if not all(c.test(v) for c in comparators):
                continue
            if not v.pre:
                return True
            # a prerelease satisfies only a set that names a prerelease of the same version
            for c in comparators:
                w = c.version
                if w.pre and (w.major, w.minor, w.patch) == (v.major, v.minor, v.patch):
                    return True
        return False

    def __str__(self) -> str:
        return self.text


def is_range(text: str) -> bool:
    try:
        Range.parse(text)
    except ConfigError:
        return False
    return True


__all__ = ["Comparator", "Range", "Version", "is_range"]
