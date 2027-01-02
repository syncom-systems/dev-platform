"""The published assignment: which release each repository is built with, said by the platform (ADR 0036).

`environments/assignments.json` in the platform repository names one exact release per listed public
repository and one default. The release workflow turns it into `dev-platform-<V>.environments.json`: the
same choices with the whole identity of every release they name. The document is an asset of release V and
a subject of the provenance statement that release V's archive is a subject of.

The document selects; it cannot vouch for itself. Before a byte of it is interpreted, its attestation is
verified against `assignment-trust.json`, which is part of the release tree of the CLI that is running: the
exact repository, the release workflow at the version's tag, the issuer, a GitHub-hosted runner, the
document's name and digest. Any other valid attestation, another workflow of the same repository included,
is refused. Then the document must be about the release that published it: the signed statement must also
name the archive whose digest the document gives as its publisher's. No option, environment variable or
document names another policy; a different one arrives only with another verified release of the CLI.

Nothing here follows "latest" into a build: the newest release is only where the document is read from, and
it names exact releases. A document older than this CLI, or than one already used for the repository, is
refused unless its release is asked for by name.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from dev_platform import __version__, environment
from dev_platform.errors import ConfigError

TRUST_FILE = Path(__file__).with_name("assignment-trust.json")
TRUST_SCHEMA = "dev-platform.assignment-trust/v1"
SOURCE_SCHEMA = "dev-platform.assignments/v1"
MAX_BYTES = 1 << 20
_KEY = re.compile(r"^[a-z0-9.-]+(/[a-z0-9._-]+){2,}(//[A-Za-z0-9._/-]+)?$")
_STABLE = re.compile(r"^\d+\.\d+\.\d+$")
Run = Callable[..., subprocess.CompletedProcess]


def trust() -> dict:
    """The policy this CLI carries."""
    doc = json.loads(TRUST_FILE.read_text())
    if doc.get("schema") != TRUST_SCHEMA:
        raise ConfigError([f"{TRUST_FILE}: schema must be {TRUST_SCHEMA}"])
    return doc


def release_policy_problems(data: bytes) -> list[str]:
    """Why the trust policy of an assigned release (trust/policy.json at its revision, which the trusted
    installer uses) is not the policy this CLI carries. An assignment pins that file by digest, so without
    this check an assignment could choose who may sign the release it assigns."""
    t = trust()
    try:
        pol = json.loads(data)
        signers = pol["signers"]
        want = {"repo": t["repository"], "workflow": t["workflow"], "ref_pattern": t["release_ref_pattern"]}
        out = []
        if pol["oidc_issuer"] != t["oidc_issuer"]:
            out.append("another token issuer")
        if not signers or any(s != want for s in signers):
            out.append("another signer than the release workflow")
        if t["require_github_hosted_runner"] and pol.get("require_github_hosted_runner") is not True:
            out.append("self-hosted runners")
    except (ValueError, KeyError, TypeError) as e:
        return [f"unreadable ({e})"]
    return out


# --------------------------------------------------------------------------------------- the document


def _choice(where: str, c: object) -> tuple[str, str | None]:
    if not isinstance(c, dict) or set(c) != {"release", "profile"}:
        raise ConfigError([f"{where}: exactly release and profile"])
    release, profile = c["release"], c["profile"]
    if not (isinstance(release, str) and _STABLE.match(release)):
        raise ConfigError([f"{where}: release: an exact stable version (no ranges, no latest)"])
    environment._knows_assignments(release)
    if profile is not None and not (isinstance(profile, str) and profile):
        raise ConfigError([f"{where}: profile: a profile name or null"])
    return release, profile


def build(source: dict, publisher: dict, identity_of: Callable[[str], dict], repository: str) -> dict:
    """The document that release `publisher` (its five identity keys) publishes for `source`.
    `identity_of(version)` gives the identity of an earlier release."""
    if source.get("schema") != SOURCE_SCHEMA or set(source) != {"schema", "default", "repositories"}:
        raise ConfigError([f"assignments: a {SOURCE_SCHEMA} document"])
    problems = environment.check_platform(publisher)
    if problems:
        raise ConfigError(problems)
    releases: dict[str, dict] = {}

    def entry(where: str, c: object) -> dict:
        release, profile = _choice(where, c)
        if release not in releases:
            releases[release] = publisher if release == publisher["version"] else identity_of(release)
        return {
            "release": release,
            "profile": profile,
            "environment": environment.identity(releases[release], profile),
        }

    doc = {
        "schema": trust()["document_schema"],
        "publisher": {"repository": repository, "platform": publisher},
        "default": entry("default", source["default"]),
        "repositories": {k: entry(k, v) for k, v in sorted(source["repositories"].items())},
        "releases": releases,
    }
    _check(doc, publisher["version"], publisher["source_revision"], repository)
    return doc


def of_checkout(checkout: Path, version: str, archive_sha: str, tree_sha: str, revision: str) -> dict:
    """The document of release `version`, built from the platform repository at its revision."""
    import hashlib

    from dev_platform import pinning

    root = Path(checkout)
    source = json.loads((root / "environments" / "assignments.json").read_text())
    files = {
        "verify_release": "tools/verify_release.py",
        "trust_policy": "trust/policy.json",
        "install_release": "tools/install_release.py",
    }
    why = release_policy_problems((root / files["trust_policy"]).read_bytes())
    if why:
        raise ConfigError([f"trust/policy.json and assignment-trust.json disagree: {'; '.join(why)}"])
    publisher = {
        "version": version,
        "sha256": tree_sha,
        "source_revision": revision,
        "archive_sha256": archive_sha,
        "verifier_pins": {k: hashlib.sha256((root / f).read_bytes()).hexdigest() for k, f in files.items()},
    }

    def recorded(v: str) -> dict:
        f = root / "releases" / v / "identity.json"
        if not f.is_file():
            raise ConfigError([f"assignments name {v}: neither this release ({version}) nor a recorded one"])
        return environment.from_pins(pinning.identity_pins(f.read_bytes(), v))

    doc = build(source, publisher, recorded, trust()["repository"])
    if any(e["release"] == version for e in [doc["default"], *doc["repositories"].values()]):
        known = json.loads((root / "toolchains" / "manifest.json").read_text())["profiles"]
        for where, e in [("default", doc["default"]), *doc["repositories"].items()]:
            if e["release"] == version and e["profile"] is not None and e["profile"] not in known:
                raise ConfigError([f"{where}: {version} has no profile {e['profile']!r}"])
    return doc


def dump(doc: dict) -> bytes:
    return json.dumps(doc, indent=2, sort_keys=True).encode() + b"\n"


def _check(doc: dict, version: str, revision: str, repository: str) -> None:
    """ConfigError unless `doc` is a document of release `version` at `revision`, consistent in itself."""
    errs: list[str] = []
    if doc.get("schema") != trust()["document_schema"]:
        raise ConfigError([f"published assignment: schema must be {trust()['document_schema']}"])
    if set(doc) != {"schema", "publisher", "default", "repositories", "releases"}:
        raise ConfigError(["published assignment: unknown or missing keys"])
    pub = doc["publisher"].get("platform") or {}
    if doc["publisher"].get("repository") != repository:
        errs.append("publisher.repository is not the trusted repository")
    errs += [f"publisher.{p}" for p in environment.check_platform(pub)]
    if pub.get("version") != version:
        errs.append(f"published by {pub.get('version')}, not by {version}")
    if pub.get("source_revision") != revision:
        errs.append("publisher.source_revision is not the commit of the release's tag")
    for v, ident in doc["releases"].items():
        errs += [f"releases.{v}.{p}" for p in environment.check_platform(ident)]
        if isinstance(ident, dict) and ident.get("version") != v:
            errs.append(f"releases.{v}: names {ident.get('version')}")
        if v == version and ident != pub:
            errs.append(f"releases.{v}: not the publisher's identity")
        if environment._version(v) > environment._version(version):
            errs.append(f"releases.{v}: newer than the release that publishes this")
    for where, e in [("default", doc["default"]), *doc["repositories"].items()]:
        if where != "default" and not _KEY.match(where):
            errs.append(f"{where}: not a repository (host/owner/name, lower case)")
        if set(e) != {"release", "profile", "environment"} or e["release"] not in doc["releases"]:
            errs.append(f"{where}: release, profile and environment of a release in `releases`")
            continue
        _choice(where, {k: e[k] for k in ("release", "profile")})
        if not errs and e["environment"] != environment.identity(doc["releases"][e["release"]], e["profile"]):
            errs.append(f"{where}: environment is not the identity of its release and profile")
    if errs:
        raise ConfigError([f"published assignment: {e}" for e in errs])


# ----------------------------------------------------------------------------------- its authentication


def attested_subjects(path: Path, version: str, revision: str, run: Run = subprocess.run) -> dict[str, str]:
    """{name: sha256} of the signed statement that vouches for the document at `path`, after verifying the
    signature (`gh attestation verify`) and every claim of the certificate against the carried policy."""
    import hashlib

    t = trust()
    ref = t["ref"].format(version=version)
    repo_uri = f"https://github.com/{t['repository']}"
    argv = [
        "gh", "attestation", "verify", str(path),
        "--repo", t["repository"],
        "--signer-workflow", f"{t['repository']}/{t['workflow']}",
        "--source-digest", revision,
        "--source-ref", ref,
        "--cert-oidc-issuer", t["oidc_issuer"],
        "--predicate-type", t["predicate_type"],
        "--format", "json",
    ]  # fmt: skip
    if t["require_github_hosted_runner"]:
        argv.append("--deny-self-hosted-runners")
    try:
        p = run(argv, capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ConfigError([f"gh is needed to verify the published assignment: {e}"]) from None
    if p.returncode:
        why = (p.stderr or "").strip()[:300] or f"gh exit {p.returncode}"
        raise ConfigError([f"{path.name}: no attestation by the trusted release workflow: {why}"])
    try:
        results = json.loads(p.stdout)
    except ValueError:
        raise ConfigError(["gh attestation verify did not answer in JSON"]) from None
    name, digest = t["document"].format(version=version), hashlib.sha256(path.read_bytes()).hexdigest()
    want = {
        "issuer": t["oidc_issuer"],
        "sourceRepositoryURI": repo_uri,
        "sourceRepositoryDigest": revision,
        "sourceRepositoryRef": ref,
        "buildSignerURI": f"{repo_uri}/{t['workflow']}@{ref}",
        "buildSignerDigest": revision,
    }
    if t["require_github_hosted_runner"]:
        want["runnerEnvironment"] = "github-hosted"
    problems: list[str] = []
    for r in results if isinstance(results, list) else []:
        vr = r.get("verificationResult") or {}
        cert = (vr.get("signature") or {}).get("certificate") or {}
        stmt = vr.get("statement") or {}
        subjects = {s.get("name"): (s.get("digest") or {}).get("sha256") for s in stmt.get("subject") or []}
        bad = [k for k, v in want.items() if cert.get(k) != v]
        if stmt.get("predicateType") != t["predicate_type"]:
            bad.append("predicateType")
        if subjects.get(name) != digest:
            bad.append(f"subject {name}")
        if not bad:
            return subjects
        problems.append(", ".join(bad))
    raise ConfigError(
        [f"{path.name}: attested, but not as the policy requires: {'; '.join(problems) or 'none'}"]
    )


@dataclass(frozen=True)
class Published:
    version: str
    sha256: str
    doc: dict


def verify(path: Path, version: str, revision: str, run: Run = subprocess.run) -> Published:
    """The document at `path`, authenticated as release `version`'s and checked. Nothing in it is read before
    its attestation is verified."""
    import hashlib

    path = Path(path)
    if path.stat().st_size > MAX_BYTES:
        raise ConfigError([f"{path.name}: larger than {MAX_BYTES} bytes"])
    t = trust()
    subjects = attested_subjects(path, version, revision, run)
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != subjects[t["document"].format(version=version)]:
        raise ConfigError([f"{path.name}: changed while it was verified"])
    try:
        doc = json.loads(data)
        _check(doc, version, revision, t["repository"])
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise ConfigError([f"{path.name}: not a published assignment ({e})"]) from None
    archive = t["archive"].format(version=version)
    if subjects.get(archive) != doc["publisher"]["platform"]["archive_sha256"]:
        raise ConfigError(
            [f"{path.name}: the statement vouching for it does not name {archive} with the digest it gives"]
        )
    return Published(version, digest, doc)


def fetch(version: str | None = None, run: Run = subprocess.run) -> Published:
    """The assignment published by release `version`, or by the newest release."""
    from dev_platform.pinning import _gh

    t = trust()
    repo = t["repository"]
    named = version is not None
    if version is None:
        tag = _gh(["api", "--method", "GET", f"repos/{repo}/releases/latest", "--jq", ".tag_name"], run)
        version = tag.decode().strip().removeprefix("v")
    if not _STABLE.match(version):
        raise ConfigError([f"release {version!r}: an exact stable version like 1.2.3"])
    environment._knows_assignments(version)
    if not named and environment._version(version) < environment._version(__version__):
        raise ConfigError(
            [
                f"the newest release GitHub names is {version}, older than this CLI ({__version__}): its "
                f"assignment is not used. `--from {version}` asks for it by name"
            ]
        )
    rev = _gh(["api", "--method", "GET", f"repos/{repo}/commits/v{version}", "--jq", ".sha"], run)
    name = t["document"].format(version=version)
    with tempfile.TemporaryDirectory(prefix="dev-platform-assignment-") as td:
        _gh(["release", "download", f"v{version}", "--repo", repo, "--pattern", name, "--dir", td], run)
        path = Path(td) / name
        if not path.is_file():
            raise ConfigError([f"release {version} published no {name}"])
        return verify(path, version, rev.decode().strip(), run)


# ------------------------------------------------------------------------------------------ its use


def choice(pub: Published, key: str) -> tuple[dict, str]:
    """The entry for a repository and where it came from: its own (or, for a directory below the root, its
    repository's), else the public default."""
    repos = pub.doc["repositories"]
    for k in (key, key.split("//")[0]):
        if k in repos:
            return repos[k], "repository"
    return pub.doc["default"], "default"


def sync(
    root: Path,
    store_dir: Path,
    pub: Published,
    *,
    profile: str | None = None,
    update: bool = False,
    named: bool = False,
    run: Run = subprocess.run,
) -> dict:
    """Make the published environment of the project's repository its assignment. A repository that has an
    assignment keeps it unless `update`: what is published changes no build by itself."""
    table = environment._platform_table(root)
    if table and environment.repository_pin(table) is not None:
        raise ConfigError(
            [
                f"{root / environment.CONFIG}: [platform] pins release {table.get('version')}: the "
                "repository has one source of its environment (`env adopt --write` moves the pin out)"
            ]
        )
    key = environment.repository_key(root, run)
    entry, source = choice(pub, key)
    own = (table or {}).get("profile")
    past = environment.history(store_dir, key)
    now = past[-1] if past else None
    # a profile chosen with --profile before is still the repository's choice
    chosen = own or entry["profile"] or profile or (now.profile if now else None)
    if not chosen:
        raise ConfigError(
            [f"{key}: the published {source} names no profile and the project chooses none: pass --profile"]
        )
    if profile and profile != chosen:
        raise ConfigError([f"--profile {profile!r}: the {'project' if own else 'platform'} chose {chosen!r}"])
    platform, recorded = pub.doc["releases"][entry["release"]], None if own else chosen
    rec = {
        "repository": key,
        "source": source,
        "published_by": pub.version,
        "document_sha256": pub.sha256,
        "release": entry["release"],
        "profile": chosen,
        "environment": environment.identity(platform, chosen),
        "changed": False,
        "was": now.platform["version"] if now else None,
    }
    if now is not None and (now.platform, now.profile) == (platform, recorded):
        return rec | {"assignment": now.record()}
    newest = max(
        (a.published["release"] for a in past if a.published), key=environment._version, default=None
    )
    if newest and environment._version(pub.version) < environment._version(newest) and not named:
        raise ConfigError(
            [f"{key}: release {newest}'s assignment was used before; {pub.version}'s is older and not used"]
        )
    if now is not None and not update:
        return rec | {"assignment": now.record(), "would_assign": rec["environment"]}
    a = environment.assign(
        store_dir,
        key,
        platform,
        recorded,
        f"published by {pub.version} ({source})",
        published={"release": pub.version, "document_sha256": pub.sha256, "entry": source},
    )
    return rec | {"changed": True, "assignment": a.record()}
