"""Evaluate Cargo platform specifications (`cfg(...)` expressions and bare target triples) for the
platform's approved target triples, without rustc or Cargo (ADR 0029). A cfg the table does not set
evaluates false, as it does in Cargo for a configuration the compiler does not report."""

from __future__ import annotations

import re

from dev_platform.errors import ConfigError

_ATOMIC64 = ("8", "16", "32", "64", "ptr")


def _cfg(arch, os_, family, env, vendor, width, *, abi="", atomics=_ATOMIC64, panic="unwind", features=()):
    names = {family} if family else set()
    values = {
        "target_arch": {arch},
        "target_os": {os_},
        "target_family": {family} if family else set(),
        "target_env": {env},
        "target_vendor": {vendor},
        "target_pointer_width": {width},
        "target_endian": {"little"},
        "target_abi": {abi},
        "target_has_atomic": set(atomics),
        "panic": {panic},
        "target_feature": set(features),
    }
    return names, values


# The platform's approved triples (bazelconf.PLATFORMS and TARGETS, and the mobile targets of ADR 0029).
TARGETS: dict[str, tuple[set[str], dict[str, set[str]]]] = {
    "aarch64-apple-darwin": _cfg(
        "aarch64",
        "macos",
        "unix",
        "",
        "apple",
        "64",
        atomics=(*_ATOMIC64, "128"),
        features=("neon", "aes", "sha2", "crc", "lse", "fp16"),
    ),
    "x86_64-unknown-linux-gnu": _cfg(
        "x86_64", "linux", "unix", "gnu", "unknown", "64", features=("fxsr", "sse", "sse2")
    ),
    "aarch64-unknown-linux-gnu": _cfg(
        "aarch64", "linux", "unix", "gnu", "unknown", "64", atomics=(*_ATOMIC64, "128"), features=("neon",)
    ),
    "aarch64-unknown-none-softfloat": _cfg(
        "aarch64",
        "none",
        "",
        "",
        "unknown",
        "64",
        abi="softfloat",
        atomics=(*_ATOMIC64, "128"),
        panic="abort",
    ),
    "aarch64-apple-ios": _cfg(
        "aarch64",
        "ios",
        "unix",
        "",
        "apple",
        "64",
        atomics=(*_ATOMIC64, "128"),
        features=("neon", "aes", "sha2", "crc"),
    ),
    "aarch64-apple-ios-sim": _cfg(
        "aarch64",
        "ios",
        "unix",
        "sim",
        "apple",
        "64",
        abi="sim",
        atomics=(*_ATOMIC64, "128"),
        features=("neon", "aes", "sha2", "crc"),
    ),
    "x86_64-apple-ios": _cfg(
        "x86_64",
        "ios",
        "unix",
        "sim",
        "apple",
        "64",
        abi="sim",
        features=("fxsr", "sse", "sse2", "sse3", "ssse3", "sse4.1"),
    ),
    "aarch64-linux-android": _cfg(
        "aarch64", "android", "unix", "", "unknown", "64", atomics=(*_ATOMIC64, "128"), features=("neon",)
    ),
    "armv7-linux-androideabi": _cfg(
        "arm",
        "android",
        "unix",
        "",
        "unknown",
        "32",
        abi="eabi",
        atomics=("8", "16", "32", "64", "ptr"),
        features=("v7", "neon", "thumb2"),
    ),
    "x86_64-linux-android": _cfg(
        "x86_64",
        "android",
        "unix",
        "",
        "unknown",
        "64",
        features=("fxsr", "sse", "sse2", "sse3", "ssse3", "sse4.1", "sse4.2", "popcnt"),
    ),
    "i686-linux-android": _cfg(
        "x86", "android", "unix", "", "unknown", "32", features=("fxsr", "sse", "sse2", "sse3", "ssse3")
    ),
}

_TOKEN = re.compile(r'\s*(?:(\()|(\))|(,)|(=)|"((?:[^"\\]|\\.)*)"|([A-Za-z_][A-Za-z0-9_]*))')


def _tokens(s: str) -> list[tuple[str, str]]:
    out, pos = [], 0
    s = s.rstrip()
    while pos < len(s):
        m = _TOKEN.match(s, pos)
        if not m or m.end() == pos:
            raise ConfigError([f"unreadable platform specification {s!r}"])
        pos = m.end()
        kind = next(i for i in range(1, 7) if m.group(i) is not None)
        out.append((("(", ")", ",", "=", "str", "id")[kind - 1], m.group(kind)))
    return out


def _eval(toks: list[tuple[str, str]], i: int, triple: str) -> tuple[bool, int]:
    names, values = TARGETS[triple]
    kind, val = toks[i]
    if kind != "id":
        raise ConfigError(["unreadable cfg expression"])
    if val in ("all", "any", "not") and i + 1 < len(toks) and toks[i + 1][0] == "(":
        i += 2
        results = []
        while toks[i][0] != ")":
            r, i = _eval(toks, i, triple)
            results.append(r)
            if toks[i][0] == ",":
                i += 1
        i += 1
        if val == "not":
            if len(results) != 1:
                raise ConfigError(["not() takes one cfg expression"])
            return not results[0], i
        return (all(results) if val == "all" else any(results)), i
    if i + 2 < len(toks) and toks[i + 1][0] == "=":
        if toks[i + 2][0] != "str":
            raise ConfigError(["unreadable cfg expression"])
        return toks[i + 2][1] in values.get(val, set()), i + 3
    return val in names, i + 1


def matches(spec: str | None, triple: str) -> bool:
    """Whether a dependency's platform specification (None: every platform) applies to `triple`."""
    if triple not in TARGETS:
        raise ConfigError([f"{triple} is not an approved target triple (have {sorted(TARGETS)})"])
    if spec is None:
        return True
    spec = spec.strip()
    if not spec.startswith("cfg("):
        return spec == triple
    toks = _tokens(spec[3:])
    if not toks or toks[0][0] != "(" or toks[-1][0] != ")":
        raise ConfigError([f"unreadable platform specification {spec!r}"])
    r, i = _eval(toks, 1, triple)
    if i != len(toks) - 1:
        raise ConfigError([f"unreadable platform specification {spec!r}"])
    return r
