"""Python packaging standards the pip-free resolver needs (ADR 0029 decision 4): PEP 440 versions and
specifiers, PEP 508 requirements and environment markers, and wheel tags (PEP 425 and the platform's
compatibility policy). Standard library only."""

from __future__ import annotations

import re
from dataclasses import dataclass

from dev_platform.errors import ConfigError

# ------------------------------------------------------------------------------------------------- versions

_VERSION = re.compile(
    r"""^\s*v?(?:(?P<epoch>\d+)!)?(?P<release>\d+(?:\.\d+)*)
    (?:[-_.]?(?P<pre_l>a|b|c|rc|alpha|beta|pre|preview)[-_.]?(?P<pre_n>\d+)?)?
    (?:(?:-(?P<post_n1>\d+))|(?:[-_.]?(?P<post_l>post|rev|r)[-_.]?(?P<post_n2>\d+)?))?
    (?:[-_.]?(?P<dev_l>dev)[-_.]?(?P<dev_n>\d+)?)?
    (?:\+(?P<local>[a-z0-9]+(?:[-_.][a-z0-9]+)*))?\s*$""",
    re.X | re.I,
)
_PRE = {"a": "a", "alpha": "a", "b": "b", "beta": "b", "c": "rc", "rc": "rc", "pre": "rc", "preview": "rc"}


@dataclass(frozen=True)
class PyVersion:
    epoch: int
    release: tuple[int, ...]
    pre: tuple[str, int] | None
    post: int | None
    dev: int | None
    local: tuple
    text: str

    @staticmethod
    def parse(s: str) -> PyVersion:
        m = _VERSION.match(s)
        if not m:
            raise ConfigError([f"not a PEP 440 version: {s!r}"])
        pre = (_PRE[m["pre_l"].lower()], int(m["pre_n"] or 0)) if m["pre_l"] else None
        post = None
        if m["post_n1"] is not None:
            post = int(m["post_n1"])
        elif m["post_l"]:
            post = int(m["post_n2"] or 0)
        dev = int(m["dev_n"] or 0) if m["dev_l"] else None
        local = (
            tuple((0, int(p)) if p.isdigit() else (-1, p) for p in re.split(r"[-_.]", m["local"].lower()))
            if m["local"]
            else ()
        )
        return PyVersion(
            int(m["epoch"] or 0), tuple(int(x) for x in m["release"].split(".")), pre, post, dev, local, s
        )

    def _release(self, n: int) -> tuple[int, ...]:
        r = list(self.release)
        while len(r) > 1 and r[-1] == 0:
            r.pop()
        return tuple(r) + (0,) * max(0, n - len(r))

    def key(self) -> tuple:
        rel = self._release(0)
        if self.pre is None and self.post is None and self.dev is not None:
            pre: tuple = (-1,)  # X.devN sorts before X.aN
        elif self.pre is None:
            pre = (2,)
        else:
            pre = (1, "abrc".index(self.pre[0][0]) if self.pre[0] != "rc" else 2, self.pre[1])
        post = (-1,) if self.post is None else (0, self.post)
        dev = (1,) if self.dev is None else (0, self.dev)
        return (self.epoch, rel, pre, post, dev, self.local)

    @property
    def is_prerelease(self) -> bool:
        return self.pre is not None or self.dev is not None

    def public(self) -> PyVersion:
        return PyVersion(self.epoch, self.release, self.pre, self.post, self.dev, (), self.text.split("+")[0])

    def __lt__(self, o: PyVersion) -> bool:
        return self.key() < o.key()

    def __eq__(self, o: object) -> bool:
        return isinstance(o, PyVersion) and self.key() == o.key()

    def __hash__(self) -> int:
        return hash(self.key())

    def __str__(self) -> str:
        return self.text.strip()


@dataclass(frozen=True)
class _Spec:
    op: str
    version: str

    def contains(self, v: PyVersion) -> bool:
        op, s = self.op, self.version
        if op == "===":
            return str(v) == s
        if s.endswith(".*"):
            if op not in ("==", "!="):
                raise ConfigError([f"wildcard only with == or != ({op}{s})"])
            prefix = PyVersion.parse(s[:-2])
            n = len(prefix.release)
            match = v.epoch == prefix.epoch and v._release(n)[:n] == prefix._release(n)[:n]
            if prefix.pre or prefix.post is not None or prefix.dev is not None:
                match = match and (v.pre, v.post, v.dev) == (prefix.pre, prefix.post, prefix.dev)
            return match if op == "==" else not match
        w = PyVersion.parse(s)
        vk = v.key() if w.local else v.public().key()
        wk = w.key()
        if op == "==":
            return vk == wk
        if op == "!=":
            return vk != wk
        if op == "~=":
            if len(w.release) < 2:
                raise ConfigError([f"~= needs at least two release segments ({s})"])
            prefix = ".".join(str(x) for x in w.release[:-1]) + ".*"
            return v.public().key() >= w.key() and _Spec(
                "==", f"{w.epoch}!{prefix}" if w.epoch else prefix
            ).contains(v)
        pub = v.public()
        if op == ">=":
            return pub.key() >= wk
        if op == "<=":
            return pub.key() <= wk
        if op == ">":
            if pub.key() <= wk:
                return False
            # >V excludes post-releases of V unless V is one, and local versions of V
            return not (
                w.post is None and pub.post is not None and pub.release == w.release and pub.pre == w.pre
            )
        if op == "<":
            if pub.key() >= wk:
                return False
            # <V excludes pre-releases of V unless V is one
            return not (
                not w.is_prerelease
                and pub.is_prerelease
                and pub._release(len(w.release)) == w._release(len(w.release))
            )
        raise ConfigError([f"unknown operator {op}"])


_SPEC = re.compile(r"^\s*(===|==|!=|~=|<=|>=|<|>)\s*([^\s,;]+)\s*$")


@dataclass(frozen=True)
class Specifier:
    text: str
    specs: tuple[_Spec, ...]

    @staticmethod
    def parse(s: str) -> Specifier:
        specs = []
        for part in [p for p in (s or "").split(",") if p.strip()]:
            m = _SPEC.match(part)
            if not m:
                raise ConfigError([f"not a PEP 440 specifier: {s!r}"])
            if m.group(1) not in ("===",) and not m.group(2).endswith(".*"):
                PyVersion.parse(m.group(2))
            specs.append(_Spec(m.group(1), m.group(2)))
        return Specifier(",".join(f"{x.op}{x.version}" for x in specs), tuple(specs))

    def contains(self, v: PyVersion, prereleases: bool | None = None) -> bool:
        allow = (
            prereleases
            if prereleases is not None
            else any(
                x.version[-1:] != "*" and x.op != "===" and PyVersion.parse(x.version).is_prerelease
                for x in self.specs
            )
        )
        if v.is_prerelease and not allow:
            return False
        return all(x.contains(v) for x in self.specs)

    def __str__(self) -> str:
        return self.text


# --------------------------------------------------------------------------------------------- requirements


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


_REQ = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*(\(?[^;@]*?\)?)?\s*(?:;\s*(.*))?$")


@dataclass(frozen=True)
class Requirement:
    name: str
    extras: tuple[str, ...]
    specifier: Specifier
    marker: str | None

    @staticmethod
    def parse(s: str) -> Requirement:
        if "@" in s.split(";")[0]:
            raise ConfigError([f"{s!r}: direct URL requirements are not supported (index releases only)"])
        m = _REQ.match(s)
        if not m:
            raise ConfigError([f"not a PEP 508 requirement: {s!r}"])
        extras = tuple(
            sorted(canonical(e.strip()) for e in (m.group(2) or "[]")[1:-1].split(",") if e.strip())
        )
        spec = (m.group(3) or "").strip()
        if spec.startswith("(") and spec.endswith(")"):
            spec = spec[1:-1]
        return Requirement(
            canonical(m.group(1)), extras, Specifier.parse(spec), (m.group(4) or "").strip() or None
        )


# ----------------------------------------------------------------------------------------------- markers

_MTOKEN = re.compile(
    r"\s*(?:(\()|(\))|(===|==|!=|~=|<=|>=|<|>|not\s+in\b|in\b)|(and\b)|(or\b)|'([^']*)'|\"([^\"]*)\"|([A-Za-z_][A-Za-z0-9_.]*))"
)


def _mtokens(s: str) -> list[tuple[str, str]]:
    out, pos, s = [], 0, s.strip()
    while pos < len(s):
        m = _MTOKEN.match(s, pos)
        if not m or m.end() == pos:
            raise ConfigError([f"unreadable marker {s!r}"])
        pos = m.end()
        if m.group(1):
            out.append(("(", "("))
        elif m.group(2):
            out.append((")", ")"))
        elif m.group(3):
            out.append(("op", re.sub(r"\s+", " ", m.group(3))))
        elif m.group(4):
            out.append(("and", "and"))
        elif m.group(5):
            out.append(("or", "or"))
        elif m.group(6) is not None or m.group(7) is not None:
            out.append(("str", m.group(6) if m.group(6) is not None else m.group(7)))
        else:
            out.append(("var", m.group(8)))
    return out


_VERSION_VARS = {"python_version", "python_full_version", "implementation_version"}


def _compare(lhs: str, op: str, rhs: str, version_like: bool) -> bool:
    if op in ("in", "not in"):
        r = lhs in rhs
        return r if op == "in" else not r
    if version_like:
        try:
            return Specifier.parse(f"{op}{rhs}").contains(PyVersion.parse(lhs), prereleases=True)
        except ConfigError:
            pass
    if op == "==":
        return lhs == rhs
    if op == "!=":
        return lhs != rhs
    if op == "===":
        return lhs == rhs
    raise ConfigError([f"marker comparison {lhs!r} {op} {rhs!r} is not defined"])


def evaluate_marker(marker: str | None, env: dict[str, str], extras: tuple[str, ...] = ()) -> bool:
    """PEP 508 marker evaluation; `extra` is true when any of `extras` makes it true."""
    if not marker:
        return True
    toks = _mtokens(marker)

    def atom(i: int, extra: str) -> tuple[bool, int]:
        if toks[i][0] == "(":
            r, i = expr(i + 1, extra)
            if toks[i][0] != ")":
                raise ConfigError([f"unbalanced marker {marker!r}"])
            return r, i + 1
        (lk, lv), (ok, ov), (rk, rv) = toks[i], toks[i + 1], toks[i + 2]
        if ok != "op":
            raise ConfigError([f"unreadable marker {marker!r}"])

        def val(k: str, v: str) -> str:
            if k == "str":
                return v
            if v == "extra":
                return extra
            if v not in env:
                raise ConfigError([f"unknown marker variable {v!r}"])
            return env[v]

        left, right = val(lk, lv), val(rk, rv)
        if "extra" in (lv, rv) and "var" in (lk, rk):
            left, right = canonical(left), canonical(right)
        version_like = (lk == "var" and lv in _VERSION_VARS) or (rk == "var" and rv in _VERSION_VARS)
        return _compare(left, ov, right, version_like), i + 3

    def conj(i: int, extra: str) -> tuple[bool, int]:
        r, i = atom(i, extra)
        while i < len(toks) and toks[i][0] == "and":
            r2, i = atom(i + 1, extra)
            r = r and r2
        return r, i

    def expr(i: int, extra: str) -> tuple[bool, int]:
        r, i = conj(i, extra)
        while i < len(toks) and toks[i][0] == "or":
            r2, i = conj(i + 1, extra)
            r = r or r2
        return r, i

    for extra in extras or ("",):
        r, i = expr(0, extra)
        if i != len(toks):
            raise ConfigError([f"unreadable marker {marker!r}"])
        if r:
            return True
    return False


# -------------------------------------------------------------------------------------------------- wheels


def parse_wheel(filename: str) -> tuple[str, PyVersion, set[tuple[str, str, str]]] | None:
    """(name, version, {(python, abi, platform)}) of a wheel file name, or None if it is not one."""
    if not filename.endswith(".whl"):
        return None
    parts = filename[:-4].split("-")
    if len(parts) not in (5, 6):
        return None
    name, ver, py, abi, plat = parts[0], parts[1], parts[-3], parts[-2], parts[-1]
    try:
        version = PyVersion.parse(ver)
    except ConfigError:
        return None
    tags = {(p, a, pl) for p in py.split(".") for a in abi.split(".") for pl in plat.split(".")}
    return canonical(name), version, tags


@dataclass(frozen=True)
class Environment:
    """A target environment: the platform's CPython on one host platform."""

    key: str
    markers: dict
    tags: tuple[tuple[str, str, str], ...]  # supported tags, most preferred first

    def rank(self, wheel_tags: set[tuple[str, str, str]]) -> int | None:
        best = None
        for i, t in enumerate(self.tags):
            if t in wheel_tags:
                best = i
                break
        return best


def environment(key: str, python: str) -> Environment:
    """The platform's environments: `darwin-arm64` (wheels for macOS 11 to 15) and `linux-x86_64` (manylinux
    wheels needing glibc 2.28 or older, so they run on every Linux the platform supports)."""
    major, minor = (int(x) for x in python.split(".")[:2])
    cp = f"cp{major}{minor}"
    if key == "darwin-arm64":
        plats = [f"macosx_{v}_0_{arch}" for v in range(15, 10, -1) for arch in ("arm64", "universal2")]
        plats += [f"macosx_10_{m}_universal2" for m in range(16, 8, -1)]  # universal2 includes arm64
        markers = {"sys_platform": "darwin", "platform_system": "Darwin", "platform_machine": "arm64"}
    elif key == "linux-x86_64":
        plats = [f"manylinux_2_{g}_x86_64" for g in range(28, 4, -1)]
        plats += ["manylinux2014_x86_64", "manylinux2010_x86_64", "manylinux1_x86_64"]
        markers = {"sys_platform": "linux", "platform_system": "Linux", "platform_machine": "x86_64"}
    else:
        raise ConfigError([f"{key} is not a platform environment"])
    markers.update(
        {
            "os_name": "posix",
            "python_version": f"{major}.{minor}",
            "python_full_version": python,
            "implementation_name": "cpython",
            "implementation_version": python,
            "platform_python_implementation": "CPython",
            "platform_release": "",
            "platform_version": "",
        }
    )
    tags: list[tuple[str, str, str]] = []
    for p in plats:
        tags.append((cp, cp, p))
    for p in plats:
        for m in range(minor, 1, -1):
            tags.append((f"cp{major}{m}", "abi3", p))
    for p in plats:
        tags.append((cp, "none", p))
    for p in plats:
        tags += [(f"py{major}{m}", "none", p) for m in range(minor, -1, -1)] + [(f"py{major}", "none", p)]
    tags.append((cp, "none", "any"))
    tags += [(f"py{major}{m}", "none", "any") for m in range(minor, -1, -1)]
    tags.append((f"py{major}", "none", "any"))
    return Environment(key, markers, tuple(tags))
