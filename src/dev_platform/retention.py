"""Release-controlled retention of upstream artifacts (docs/artifact-retention.md).

A pinned source whose URL is generated on request (a commit archive) has no publisher promise of identical
bytes: its digest pin can only fail closed. Such a source is retained: the release named by its `retain`
record carries a copy as a release asset, with the provenance record `dev-platform-<version>.retained.json`,
and Bazel tries that copy after the upstream URL, under the same digest. A copy is made only of a source whose
licence permits redistribution, checked against the licence file in the archive itself. Nothing else is
stored anywhere else: the release's own immutable assets are the storage.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile
from pathlib import Path

from dev_platform.errors import ConfigError

RELEASES = "https://github.com/syncom-systems/dev-platform/releases/download"
RECORD_SCHEMA = "dev-platform.retained/v1"

# URLs whose bytes the publisher generates on request rather than publishes once
UNSTABLE = (
    re.compile(r"^https://codeload\.github\.com/"),
    re.compile(r"^https://github\.com/[^/]+/[^/]+/archive/"),
)

# licences that permit redistributing the unmodified archive (its licence and notice files travel inside it),
# each with text its licence file must contain
LICENCES = {
    "Apache-2.0": ("Apache License", "Version 2.0"),
    "MIT": ("Permission is hereby granted, free of charge",),
    "BSD-2-Clause": ("Redistribution and use in source and binary forms",),
    "BSD-3-Clause": ("Redistribution and use in source and binary forms", "Neither the name"),
    "ISC": ("Permission to use, copy, modify, and",),
}
RETAIN_KEYS = {"license", "license_file", "release"}
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")


def unstable(url: str) -> bool:
    return any(p.match(url) for p in UNSTABLE)


def sources(manifest: dict) -> list[tuple[str, dict]]:
    """Every pinned source of the manifest (a dict with `url` and `sha256`), with where it is pinned."""
    out: list[tuple[str, dict]] = []

    def walk(o, where: str) -> None:
        if isinstance(o, dict):
            if isinstance(o.get("url"), str) and isinstance(o.get("sha256"), str):
                out.append((where, o))
            for k, v in o.items():
                walk(v, f"{where}.{k}" if where else str(k))
        elif isinstance(o, list):
            for i, v in enumerate(o):
                walk(v, f"{where}[{i}]")

    walk(manifest, "")
    return out


def asset_name(src: dict) -> str:
    """Content-addressed: one copy however many tools and hosts pin the same bytes."""
    return f"upstream-{src['sha256']}.tar.gz"


def retained_url(src: dict) -> str:
    return f"{RELEASES}/v{src['retain']['release']}/{asset_name(src)}"


def urls(src: dict) -> list[str]:
    """Where Bazel fetches a source: upstream first, then the release's retained copy (the same digest)."""
    return [src["url"], *([retained_url(src)] if "retain" in src else [])]


def problems(manifest: dict) -> list[str]:
    errs = []
    for where, src in sources(manifest):
        r = src.get("retain")
        if r is None:
            if unstable(src["url"]):
                errs.append(
                    f"{where}: {src['url']} is generated on request, not published: "
                    "the source must be retained "
                    "(a `retain` record; docs/artifact-retention.md)"
                )
            continue
        if not isinstance(r, dict) or set(r) != RETAIN_KEYS:
            errs.append(f"{where}: retain needs exactly {sorted(RETAIN_KEYS)}")
            continue
        if r["license"] not in LICENCES:
            errs.append(
                f"{where}: licence {r['license']!r} is not one the policy redistributes ({sorted(LICENCES)})"
            )
        if not _VERSION.match(str(r["release"])):
            errs.append(f"{where}: retain.release must be a release version, not {r['release']!r}")
        if not isinstance(r["license_file"], str) or not r["license_file"] or "/" in r["license_file"]:
            errs.append(f"{where}: retain.license_file must name a file at the archive's top level")
        if not src["url"].startswith("https://"):
            errs.append(f"{where}: a retained source is fetched over https")
    return errs


def retained(manifest: dict, release: str | None = None) -> dict[str, dict]:
    """sha256 -> one entry per retained artifact (of `release`, or of all), with every place that pins it."""
    out: dict[str, dict] = {}
    for where, src in sources(manifest):
        r = src.get("retain")
        if not r or (release is not None and r["release"] != release):
            continue
        e = out.setdefault(
            src["sha256"],
            {
                "asset": asset_name(src),
                "sha256": src["sha256"],
                "upstream_url": src["url"],
                "license": r["license"],
                "license_file": r["license_file"],
                "release": r["release"],
                "pinned_by": [],
            },
        )
        for k in ("url", "license", "license_file", "release"):
            if (src[k] if k == "url" else r[k]) != (e["upstream_url"] if k == "url" else e[k]):
                raise ConfigError(
                    [f"{where}: pins the same bytes as {e['pinned_by'][0]} with a different {k}"]
                )
        e["pinned_by"].append(where)
    return out


def licence_text(data: bytes, license_file: str) -> bytes:
    """The licence file at the archive's top level (in its single top directory, as commit archives have)."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar:
            parts = m.name.split("/")
            if m.isfile() and len(parts) == 2 and parts[1] == license_file:
                f = tar.extractfile(m)
                if f is not None:
                    return f.read()
    raise ConfigError([f"the archive has no top-level {license_file}"])


def check_licence(data: bytes, entry: dict) -> str:
    raw = licence_text(data, entry["license_file"])
    text = raw.decode("utf-8", "replace")
    missing = [s for s in LICENCES[entry["license"]] if s not in text]
    if missing:
        raise ConfigError(
            [
                f"{entry['upstream_url']}: {entry['license_file']} is not the {entry['license']} licence "
                f"({missing})"
            ]
        )
    return hashlib.sha256(raw).hexdigest()


def collect(manifest: dict, version: str, out: Path, fetch=None) -> dict:
    """Fetch, verify and write the artifacts this release retains, and their provenance record."""
    if fetch is None:
        from dev_platform.provision import fetch
    errs = problems(manifest)
    if errs:
        raise ConfigError(errs)
    out.mkdir(parents=True, exist_ok=True)
    entries = []
    for sha, e in sorted(retained(manifest, version).items()):
        dest = out / e["asset"]
        fetch(e["upstream_url"], sha, dest)  # refuses any other bytes
        e = dict(e, license_file_sha256=check_licence(dest.read_bytes(), e))
        entries.append(e)
    record = {"schema": RECORD_SCHEMA, "release": version, "artifacts": entries}
    (out / f"dev-platform-{version}.retained.json").write_text(
        json.dumps(record, indent=2, sort_keys=True) + "\n"
    )
    return record


def check_record(manifest: dict, version: str, record: dict, assets: dict[str, str]) -> list[str]:
    """A published release's record against the manifest, and its assets' digests (name -> sha256)."""
    errs = []
    want = retained(manifest, version)
    got = {a["sha256"]: a for a in record.get("artifacts", [])}
    if record.get("schema") != RECORD_SCHEMA or record.get("release") != version:
        errs.append("the retention record is not this release's")
    if set(got) != set(want):
        errs.append(f"retained artifacts {sorted(got)} are not the manifest's {sorted(want)}")
    for sha, e in want.items():
        if assets.get(e["asset"]) != sha:
            errs.append(f"asset {e['asset']} is missing or not {sha}")
        r = got.get(sha) or {}
        for k in ("asset", "upstream_url", "license", "license_file", "release"):
            if sha in got and r.get(k) != e[k]:
                errs.append(f"{e['asset']}: the record's {k} {r.get(k)!r} is not the manifest's {e[k]!r}")
        if sha in got and not re.fullmatch(r"[0-9a-f]{64}", str(r.get("license_file_sha256"))):
            errs.append(f"{e['asset']}: the record has no licence file digest")
    return errs
