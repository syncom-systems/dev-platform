"""Known vulnerabilities and withdrawn releases in a project's `dependencies.lock` (ADR 0035 decision 7).

`dev-platform deps audit` reads every crate, Python distribution and npm package the lock records, in every
directory and for every platform, and asks:

- OSV (https://osv.dev, which aggregates RustSec, the PyPA and GitHub advisory databases and others) for the
  advisories that name that exact version;
- crates.io's index and PyPI's index whether the locked release was yanked;
- the lock itself which npm packages their publisher deprecated.

A finding is the fact that a locked version is named by an advisory or was withdrawn. There is no ignore list,
no expiry date and no "not reachable" verdict: a finding leaves the report when the lock no longer holds the
version, and the command fails while there is one. Advisories a database marks as informational (an
unmaintained crate, a notice) and npm deprecations are reported as notices, which do not fail the command
unless `--strict` is given: they say a dependency should be replaced, not that it is exploitable.

`inventory` lists the same components with their package URLs and hashes, for a project's own supply-chain
gates (license policy, bans) and for GitHub's dependency graph.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from urllib.parse import quote

from dev_platform.errors import ConfigError

SCHEMA = "dev-platform.deps-audit/v1"
INVENTORY_SCHEMA = "dev-platform.deps-inventory/v1"
OSV_BATCH = "https://api.osv.dev/v1/querybatch"
OSV_VULN = "https://api.osv.dev/v1/vulns/"
BATCH = 500
ECOSYSTEMS = ("crates.io", "PyPI", "npm")
_PURL = {"crates.io": "cargo", "PyPI": "pypi", "npm": "npm"}
Fetch = Callable[..., bytes]


def _fetch(url: str, data: bytes | None = None, accept: str | None = None) -> bytes:
    if not url.startswith("https://"):
        raise ConfigError([f"refusing non-https source {url}"])
    headers = {"User-Agent": "dev-platform-deps"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if accept:
        headers["Accept"] = accept
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=120) as r:  # noqa: S310
        return r.read()


def purl(ecosystem: str, name: str, version: str) -> str:
    if ecosystem == "npm" and name.startswith("@"):
        scope, _, rest = name.partition("/")
        return f"pkg:npm/{quote(scope, safe='')}/{rest}@{version}"
    if ecosystem == "PyPI":
        name = name.lower().replace("_", "-").replace(".", "-")
    return f"pkg:{_PURL[ecosystem]}/{name}@{quote(version, safe='.-_~')}"


def components(lock: dict) -> list[dict]:
    """Every locked component once: {ecosystem, name, version, purl, hashes, sources, where, direct}."""
    out: dict[tuple[str, str, str], dict] = {}

    def add(
        eco: str, name: str, version: str, where: str, direct: bool, hashes: list[str], sources: list[str]
    ):
        c = out.setdefault(
            (eco, name, version),
            {
                "ecosystem": eco,
                "name": name,
                "version": version,
                "purl": purl(eco, name, version),
                "hashes": [],
                "sources": [],
                "where": [],
                "direct": False,
            },
        )
        c["direct"] = c["direct"] or direct
        for key, values in (("hashes", hashes), ("sources", sources), ("where", [where])):
            c[key] = sorted(set(c[key]) | set(values))

    roots = {r["id"] for r in lock.get("roots", [])}
    for c in lock.get("crates", []):
        add(
            "crates.io",
            c["name"],
            c["version"],
            "crates",
            c["id"] in roots,
            [f"sha256:{c['sha256']}"],
            [c["source"]],
        )
    py = lock.get("python") or {}
    roots = {r["id"] for r in py.get("roots", [])}
    for d in py.get("distributions", []):
        wheels = list((d.get("wheels") or {}).values())
        add(
            "PyPI",
            d["name"],
            d["version"],
            "python",
            d["id"] in roots,
            [f"sha256:{w['sha256']}" for w in wheels],
            [w["url"] for w in wheels],
        )
    for path, sec in sorted(((lock.get("npm") or {}).get("directories") or {}).items()):
        roots = {r["id"] for r in sec.get("roots", [])}
        for p in sec.get("packages", []):
            add(
                "npm",
                p["name"],
                p["version"],
                f"npm:{path}",
                p["id"] in roots,
                [p["integrity"]],
                [p["tarball"]],
            )
    return [out[k] for k in sorted(out)]


# ------------------------------------------------------------------------------------------------ advisories


def _osv_ids(comps: list[dict], fetch: Fetch) -> dict[int, list[str]]:
    """component index -> advisory ids, from OSV's batch query (paged)."""
    found: dict[int, list[str]] = {}
    pending = [(i, None) for i in range(len(comps))]
    while pending:
        chunk, pending = pending[:BATCH], pending[BATCH:]
        queries = []
        for i, token in chunk:
            c = comps[i]
            q: dict = {"package": {"ecosystem": c["ecosystem"], "name": c["name"]}, "version": c["version"]}
            if token:
                q["page_token"] = token
            queries.append(q)
        try:
            body = json.loads(fetch(OSV_BATCH, json.dumps({"queries": queries}).encode()))
        except ConfigError:
            raise
        except Exception as e:  # the audit cannot say "no findings" without an answer
            raise ConfigError([f"OSV: {e}"]) from e
        results = body.get("results")
        if not isinstance(results, list) or len(results) != len(chunk):
            raise ConfigError(["OSV: the answer does not match the query"])
        for (i, _), res in zip(chunk, results, strict=True):
            found.setdefault(i, []).extend(v["id"] for v in (res or {}).get("vulns", []))
            if (res or {}).get("next_page_token"):
                pending.append((i, res["next_page_token"]))
    return found


def _fixed(vuln: dict, comp: dict) -> list[str]:
    out = set()
    for a in vuln.get("affected", []):
        pkg = a.get("package") or {}
        if pkg.get("ecosystem") != comp["ecosystem"] or pkg.get("name", "").lower() != comp["name"].lower():
            continue
        for r in a.get("ranges", []):
            out |= {e["fixed"] for e in r.get("events", []) if "fixed" in e}
    return sorted(out)


def _informational(vuln: dict, comp: dict) -> str | None:
    """RustSec marks advisories that are not vulnerabilities (`unmaintained`, `notice`; `unsound` is one)."""
    for a in vuln.get("affected", []):
        kind = (a.get("database_specific") or {}).get("informational")
        if kind and (a.get("package") or {}).get("name", "").lower() == comp["name"].lower():
            return None if kind == "unsound" else str(kind)
    return None


def _severity(vuln: dict) -> str | None:
    label = (vuln.get("database_specific") or {}).get("severity")
    if isinstance(label, str):
        return label.lower()
    for s in vuln.get("severity", []):
        if s.get("score"):
            return f"{s.get('type', 'CVSS')} {s['score']}"
    return None


def _yanked_crate(name: str, version: str, fetch: Fetch) -> bool:
    from dev_platform import deps

    text = fetch(deps.INDEX + deps.index_path(name)).decode()
    for line in text.splitlines():
        e = json.loads(line)
        if e.get("vers") == version:
            return bool(e.get("yanked"))
    raise ConfigError([f"crates.io: {name} {version} is not in the index"])


def _yanked_wheels(name: str, files: set[str], fetch: Fetch) -> list[str]:
    from dev_platform import pydeps

    body = json.loads(fetch(f"{pydeps.INDEX}{name}/", None, "application/vnd.pypi.simple.v1+json"))
    return sorted(f["filename"] for f in body.get("files", []) if f["filename"] in files and f.get("yanked"))


def audit(lock: dict, *, fetch: Fetch = _fetch, when: str | None = None) -> dict:
    """The audit record of a lock. Raises ConfigError when a source cannot be asked: no answer is not
    "nothing found"."""
    comps = components(lock)
    findings: list[dict] = []
    notices: list[dict] = []
    details: dict[str, dict] = {}
    for i, ids in sorted(_osv_ids(comps, fetch).items()):
        c = comps[i]
        for vid in sorted(set(ids)):
            if vid not in details:
                try:
                    details[vid] = json.loads(fetch(OSV_VULN + quote(vid, safe="")))
                except ConfigError:
                    raise
                except Exception as e:
                    raise ConfigError([f"OSV: {vid}: {e}"]) from e
            v = details[vid]
            row = {
                "kind": "advisory",
                "id": vid,
                "aliases": sorted(v.get("aliases", [])),
                "ecosystem": c["ecosystem"],
                "name": c["name"],
                "version": c["version"],
                "where": c["where"],
                "direct": c["direct"],
                "summary": (v.get("summary") or (v.get("details") or "").split("\n", 1)[0])[:300],
                "severity": _severity(v),
                "fixed": _fixed(v, c),
                "url": f"https://osv.dev/vulnerability/{vid}",
            }
            info = _informational(v, c)
            if v.get("withdrawn"):
                continue  # the database took the advisory back
            if info:
                notices.append({**row, "kind": "informational advisory", "informational": info})
            else:
                findings.append(row)
    try:
        for c in comps:
            if c["ecosystem"] == "crates.io" and _yanked_crate(c["name"], c["version"], fetch):
                findings.append(_withdrawn(c, "yanked", "crates.io lists the release as yanked"))
        py = lock.get("python") or {}
        for d in py.get("distributions", []):
            files = {w["filename"] for w in (d.get("wheels") or {}).values()}
            gone = _yanked_wheels(d["name"], files, fetch)
            if gone:
                c = next(
                    x
                    for x in comps
                    if (x["ecosystem"], x["name"], x["version"]) == ("PyPI", d["name"], d["version"])
                )
                findings.append(_withdrawn(c, "yanked", f"PyPI lists {', '.join(gone)} as yanked"))
    except ConfigError:
        raise
    except (OSError, ValueError, urllib.error.URLError) as e:
        raise ConfigError([f"package index: {e}"]) from e
    for sec in ((lock.get("npm") or {}).get("directories") or {}).values():
        for p in sec.get("packages", []):
            if p.get("deprecated"):
                c = next(
                    x
                    for x in comps
                    if (x["ecosystem"], x["name"], x["version"]) == ("npm", p["name"], p["version"])
                )
                row = _withdrawn(c, "deprecated", p["deprecated"][:300])
                if row not in notices:
                    notices.append(row)
    findings, notices = _merge_aliases(findings), _merge_aliases(notices)
    counts = {e: sum(1 for c in comps if c["ecosystem"] == e) for e in ECOSYSTEMS}
    return {
        "schema": SCHEMA,
        "audited_at": when,
        "sources": {
            "advisories": OSV_BATCH,
            "crates": "https://index.crates.io/",
            "python": "https://pypi.org/simple/",
        },
        "components": counts,
        "findings": sorted(findings, key=_order),
        "notices": sorted(notices, key=_order),
        "policy": "a finding stays until the lock no longer holds the version: no ignore list, no expiry, "
        "no reachability verdict (ADR 0035)",
    }


def _merge_aliases(rows: list[dict]) -> list[dict]:
    """One row per vulnerability of a component: databases publish the same one under their own ids (a GHSA,
    a RUSTSEC or PYSEC id, a CVE), each naming the others as aliases. Rows whose ids and aliases meet are one
    row, under the first id in order, with every other id as an alias and every fixed version."""
    out: list[dict] = []
    for row in rows:
        names = {row["id"], *row["aliases"]} - {None}
        same = [
            o
            for o in out
            if names
            and (o["ecosystem"], o["name"], o["version"], o["kind"])
            == (row["ecosystem"], row["name"], row["version"], row["kind"])
            and names & {o["id"], *o["aliases"]}
        ]
        if not same:
            out.append(dict(row))
            continue
        keep = same[0]
        for other in [*same[1:], row]:
            ids = {keep["id"], *keep["aliases"], other["id"], *other["aliases"]} - {None}
            first = min(keep["id"], other["id"])
            if other["id"] == first and other is not keep:
                keep.update({k: other[k] for k in ("summary", "url") if other.get(k)})
            keep["id"] = first
            keep["aliases"] = sorted(ids - {first})
            keep["fixed"] = sorted({*keep["fixed"], *other["fixed"]})
            keep["severity"] = keep["severity"] or other["severity"]
            if other is not row:
                out.remove(other)
    return out


def _withdrawn(c: dict, kind: str, summary: str) -> dict:
    return {
        "kind": kind,
        "id": None,
        "aliases": [],
        "ecosystem": c["ecosystem"],
        "name": c["name"],
        "version": c["version"],
        "where": c["where"],
        "direct": c["direct"],
        "summary": summary,
        "severity": None,
        "fixed": [],
        "url": None,
    }


def _order(row: dict) -> tuple:
    return (row["ecosystem"], row["name"], row["version"], row["kind"], row["id"] or "")


def render(record: dict, strict: bool = False) -> list[str]:
    lines = []
    for label, rows in (("FINDING", record["findings"]), ("notice", record["notices"])):
        for r in rows:
            ident = f" {r['id']}" if r["id"] else ""
            alias = f" ({', '.join(r['aliases'][:2])})" if r["aliases"] else ""
            fixed = f"; fixed in {', '.join(r['fixed'])}" if r["fixed"] else ""
            sev = f" [{r['severity']}]" if r["severity"] else ""
            lines.append(
                f"  {label}: {r['ecosystem']} {r['name']} {r['version']} "
                f"({'direct' if r['direct'] else 'transitive'}, "
                f"{', '.join(r['where'])}): {r['kind']}{ident}{alias}{sev}: {r['summary']}{fixed}"
            )
    return lines


def failed(record: dict, strict: bool = False) -> bool:
    return bool(record["findings"] or (strict and record["notices"]))


# ------------------------------------------------------------------------------------------------- inventory


def _license(c: dict, fetch: Fetch) -> str | None:
    """The license the registry states for the release (an SPDX expression where the publisher gave one)."""
    name, version = c["name"], c["version"]
    if c["ecosystem"] == "crates.io":
        doc = json.loads(fetch(f"https://crates.io/api/v1/crates/{name}/{version}"))
        return (doc.get("version") or {}).get("license")
    if c["ecosystem"] == "PyPI":
        info = json.loads(fetch(f"https://pypi.org/pypi/{name}/{version}/json")).get("info") or {}
        if info.get("license_expression"):
            return info["license_expression"]
        named = [x.rsplit(" :: ", 1)[1] for x in info.get("classifiers", []) if x.startswith("License :: ")]
        text = (info.get("license") or "").strip()
        return " / ".join(named) or (text if text and len(text) < 100 else None)
    doc = json.loads(fetch(f"https://registry.npmjs.org/{name.replace('/', '%2f')}/{version}"))
    lic = doc.get("license")
    return lic.get("type") if isinstance(lic, dict) else lic


def inventory(lock: dict, *, licenses: bool = False, fetch: Fetch = _fetch) -> dict:
    comps = components(lock)
    if licenses:
        for c in comps:
            try:
                c["license"] = _license(c, fetch)
            except ConfigError:
                raise
            except Exception as e:
                raise ConfigError([f"{c['ecosystem']}: {c['name']} {c['version']}: license: {e}"]) from e
    return {"schema": INVENTORY_SCHEMA, "licenses": licenses, "components": comps}


def submission_manifests(lock: dict, lock_file: str = "dependencies.lock") -> dict:
    """GitHub dependency-submission manifests, one per ecosystem, so that the repository's dependency graph
    (and Dependabot alerts) sees what the lock holds."""
    out: dict[str, dict] = {}
    for c in components(lock):
        key = f"{lock_file} ({c['ecosystem']})"
        m = out.setdefault(key, {"name": key, "file": {"source_location": lock_file}, "resolved": {}})
        m["resolved"][c["purl"]] = {
            "package_url": c["purl"],
            "relationship": "direct" if c["direct"] else "indirect",
            "scope": "runtime",
        }
    return out


__all__ = ["audit", "components", "failed", "inventory", "purl", "render", "submission_manifests"]
