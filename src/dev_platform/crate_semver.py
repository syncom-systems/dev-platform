"""Semantic versions and requirements as crates.io and Cargo define them (ADR 0029: no Cargo runs).

Requirements: comma-separated comparators, each `^`, `~`, `=`, `>`, `>=`, `<`, `<=` or none (caret), with a
partial version (`1`, `1.2`, `1.2.3`, optionally `-pre`), or wildcards (`*`, `1.*`, `1.2.*`). A pre-release
version satisfies a requirement only if some comparator names the same major.minor.patch with a pre-release.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from dev_platform.errors import ConfigError

_VERSION = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?(?:\+([0-9A-Za-z.-]+))?$"
)
_PARTIAL = re.compile(
    r"^(\d+|\*|x|X)(?:\.(\d+|\*|x|X))?(?:\.(\d+|\*|x|X))?(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)


def _pre_key(pre: tuple[str, ...]) -> tuple:
    # no pre-release sorts after any pre-release; numeric identifiers sort before alphanumeric ones
    if not pre:
        return (1,)
    return (0, *[(0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre])


@dataclass(frozen=True, order=False)
class Version:
    major: int
    minor: int
    patch: int
    pre: tuple[str, ...] = ()
    text: str = ""

    @staticmethod
    def parse(s: str) -> Version:
        m = _VERSION.match(s.strip())
        if not m:
            raise ConfigError([f"not a semantic version: {s!r}"])
        pre = tuple(m.group(4).split(".")) if m.group(4) else ()
        return Version(int(m.group(1)), int(m.group(2)), int(m.group(3)), pre, s.strip())

    def key(self) -> tuple:
        return (self.major, self.minor, self.patch, _pre_key(self.pre))

    def __lt__(self, other: Version) -> bool:
        return self.key() < other.key()

    def __le__(self, other: Version) -> bool:
        return self.key() <= other.key()

    def __gt__(self, other: Version) -> bool:
        return self.key() > other.key()

    def __ge__(self, other: Version) -> bool:
        return self.key() >= other.key()

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Version) and self.key() == other.key()

    def __hash__(self) -> int:
        return hash(self.key())

    def __str__(self) -> str:
        return self.text or f"{self.major}.{self.minor}.{self.patch}" + (
            f"-{'.'.join(self.pre)}" if self.pre else ""
        )

    def compat(self) -> str:
        """Cargo's semver-compatibility class: one version of a crate per class in a graph."""
        if self.major:
            return str(self.major)
        if self.minor:
            return f"0.{self.minor}"
        return f"0.0.{self.patch}"


@dataclass(frozen=True)
class _Comparator:
    op: str
    major: int
    minor: int | None
    patch: int | None
    pre: tuple[str, ...]

    def _lo(self) -> Version:
        return Version(self.major, self.minor or 0, self.patch or 0, self.pre)

    def matches(self, v: Version) -> bool:
        op, ma, mi, pa = self.op, self.major, self.minor, self.patch
        if op == "=":
            return (
                v.major == ma
                and (mi is None or v.minor == mi)
                and (pa is None or v.patch == pa)
                and (pa is None or v.pre == self.pre)
            )
        if op in (">", ">=", "<", "<="):
            lo = self._lo()
            if op == ">":
                if mi is None:
                    return v.major > ma
                if pa is None:
                    return (v.major, v.minor) > (ma, mi)
                return v > lo
            if op == ">=":
                return v >= lo
            if op == "<":
                return v < lo
            if mi is None:
                return v.major <= ma
            if pa is None:
                return (v.major, v.minor) <= (ma, mi)
            return v <= lo
        if op == "~":
            if v.major != ma:
                return False
            if mi is not None and v.minor != mi:
                return False
            return pa is None or v >= self._lo()
        # caret
        if v.major != ma:
            return False
        if mi is None:
            return True
        if pa is None:
            return v.minor == mi if ma == 0 else v.minor >= mi
        if ma > 0:
            return v >= self._lo()
        if mi > 0:
            return v.minor == mi and v >= self._lo()
        return v.minor == mi and v.patch == pa and v >= self._lo()

    def same_triple(self, v: Version) -> bool:
        return (self.major, self.minor, self.patch) == (v.major, v.minor, v.patch) and bool(self.pre)


@dataclass(frozen=True)
class Requirement:
    text: str
    comparators: tuple[_Comparator, ...]

    @staticmethod
    def parse(s: str) -> Requirement:
        text = s.strip()
        comps: list[_Comparator] = []
        for part in [p.strip() for p in text.split(",")] if text not in ("", "*") else []:
            m = re.match(r"^(\^|~|=|>=|<=|>|<)?\s*(.+)$", part)
            if not m:
                raise ConfigError([f"not a version requirement: {s!r}"])
            op, ver = m.group(1) or "^", m.group(2).strip()
            pm = _PARTIAL.match(ver)
            if not pm:
                raise ConfigError([f"not a version requirement: {s!r}"])
            fields = [pm.group(i) for i in (1, 2, 3)]
            wild = [f is not None and f in "*xX" for f in fields]
            if wild[0]:
                if op != "^" or any(f is not None and f not in "*xX" for f in fields[1:]):
                    raise ConfigError([f"not a version requirement: {s!r}"])
                continue  # `*`: any version
            nums: list[int | None] = []
            for f, w in zip(fields, wild, strict=True):
                nums.append(None if f is None or w else int(f))
            if any(wild):
                if op not in ("^", "="):
                    raise ConfigError([f"not a version requirement: {s!r}"])
                op = "="
            pre = tuple(pm.group(4).split(".")) if pm.group(4) else ()
            if pre and (nums[1] is None or nums[2] is None):
                raise ConfigError([f"not a version requirement: {s!r}"])
            comps.append(_Comparator(op, nums[0], nums[1], nums[2], pre))  # type: ignore[arg-type]
        return Requirement(text or "*", tuple(comps))

    def matches(self, v: Version) -> bool:
        if not all(c.matches(v) for c in self.comparators):
            return False
        if v.pre:
            return any(c.same_triple(v) for c in self.comparators)
        return True

    def __str__(self) -> str:
        return self.text
