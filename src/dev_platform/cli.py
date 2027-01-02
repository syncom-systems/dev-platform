"""Command line interface: init, setup, detect, doctor, check, explain, digest, workflow, infra."""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from dev_platform import (
    __version__,
    appverify,
    assurance,
    bundle,
    depsubmit,
    engine,
    evidence,
    infra_cli,
    isolation,
    pack,
    pathguard,
    provenance,
    records,
    release,
    toolchain,
)
from dev_platform import (
    infra as infra_mod,
)
from dev_platform.config import CONFIG_FILENAME, SCHEMA_VERSION, load, parse_pin
from dev_platform.detect import detect, is_bazel_workspace
from dev_platform.digest import tree_digest
from dev_platform.errors import (
    EXIT_OK,
    EXIT_UNSATISFIED,
    EXIT_USAGE,
    ConfigError,
    DevPlatformError,
)
from dev_platform.model import Stage
from dev_platform.resolve import (
    default_store,
    needs_reexec,
    protected_context,
    reexec_env,
    reexec_python,
    resolve,
)


def _common() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--project", type=Path, default=Path("."), help="consumer repository root")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    return p


def _plan_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--stage", choices=[s.value for s in Stage], default=Stage.PRE_MERGE.value)
    g = p.add_mutually_exclusive_group()
    g.add_argument(
        "--changed",
        nargs="+",
        metavar="PATH",
        help="explicit changed paths, project-relative (absolute or outside the project: impact unknown)",
    )
    g.add_argument("--base", metavar="REF", help="diff against merge-base with REF")
    g.add_argument("--staged", action="store_true", help="use the staged change")
    p.add_argument("--previous", type=Path, help="previous result record to carry evidence from")
    p.add_argument(
        "--infra-profile",
        type=Path,
        help="dev-platform.infra/v1 runner profile (with an [infra] pin: vendored, sha256 equals the pin)",
    )
    p.add_argument(
        "--infra-resolver",
        help="operator-supplied provider command (trusted events only; env DEV_PLATFORM_INFRA_RESOLVER)",
    )
    p.add_argument("--repository", help="owner/name sent to the resolver (default: $GITHUB_REPOSITORY)")
    p.add_argument("--event-trust", choices=["trusted", "untrusted"], default="untrusted")
    p.add_argument("--protected", action="store_true", help="treat as a protected run")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="dev-platform", description=__doc__)
    ap.add_argument("--version", action="version", version=f"dev-platform {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = _common()
    ip = sub.add_parser("init", parents=[c], help="write a starter dev-platform.toml")
    ip.add_argument("--platform-version", default=__version__)
    ip.add_argument("--sha256", help="digest of the release tree (default: computed from the store)")
    ip.add_argument("--profile", required=True, help="toolchain profile of the pinned release")
    ip.add_argument("--force", action="store_true")
    sub.add_parser("detect", parents=[c], help="report discovered facts")
    dc = sub.add_parser("doctor", parents=[c], help="diagnose configuration, pin and environment")
    dc.add_argument(
        "--infra-profile", type=Path, help="vendored infra profile to check against the [infra] pin"
    )
    ex = sub.add_parser("explain", parents=[c], help="show which checks are owed and why")
    _plan_args(ex)
    ck = sub.add_parser("check", parents=[c], help="run owed checks and record evidence")
    _plan_args(ck)
    ck.add_argument("--dry-run", action="store_true")
    ck.add_argument("--result", type=Path, help="write the result record here")
    ck.add_argument(
        "--isolate-env",
        action="store_true",
        help="run checks with a scrubbed environment (allowlist, verified-tool PATH, private HOME/TMPDIR)",
    )
    ck.add_argument("--isolate-keep", action="append", default=[], metavar="NAME", help="also pass NAME")
    rl = sub.add_parser("release", help="build or verify an immutable platform release")
    rsub = rl.add_subparsers(dest="rcmd", required=True)
    rb = rsub.add_parser("build", help="create <out>/<version>/ with toolchain manifest and SBOM")
    rb.add_argument("--version", dest="rversion", required=True)
    rb.add_argument("--out", type=Path, required=True)
    rb.add_argument("--toolchains", type=Path, default=Path("toolchains/manifest.json"))
    rb.add_argument("--src", type=Path, default=None)
    rb.add_argument("--source-uri")
    rb.add_argument("--source-revision")
    rr = rsub.add_parser(
        "retain",
        help="fetch and check the upstream artifacts this release retains, with their provenance record",
    )
    rr.add_argument("--version", dest="rversion", required=True)
    rr.add_argument("--out", type=Path, required=True)
    rr.add_argument("--toolchains", type=Path, default=Path("toolchains/manifest.json"))
    re_ = rsub.add_parser(
        "environments",
        help="the published assignment of a release (ADR 0036): the choices of environments/assignments.json "
        "with the whole identity of every release they name",
    )
    re_.add_argument("--version", dest="rversion", required=True)
    re_.add_argument("--archive-sha256", required=True)
    re_.add_argument("--tree-sha256", required=True)
    re_.add_argument("--source-revision", required=True)
    re_.add_argument(
        "--checkout", type=Path, default=Path("."), help="the platform repository at the revision"
    )
    re_.add_argument("--out", type=Path, required=True)
    rec_ = rsub.add_parser(
        "verify-environments", help="verify a release's published assignment as `env sync` does"
    )
    rec_.add_argument("path", type=Path)
    rec_.add_argument("--version", dest="rversion", required=True)
    rec_.add_argument("--source-revision", required=True)
    rp = rsub.add_parser("pack", help="write a deterministic .tar.gz of a release directory")
    rp.add_argument("path", type=Path)
    rp.add_argument("--out", type=Path, required=True)
    ri = rsub.add_parser("install", help="verify an archive and install it write-once into the store")
    ri.add_argument("archive", type=Path)
    ri.add_argument("--archive-sha256", required=True)
    ri.add_argument("--tree-sha256", help="expected pin digest (recommended: your consumer's pin)")
    ri.add_argument("--store", type=Path, default=None)
    rv = rsub.add_parser("verify", help="verify a release directory and print its pin digest")
    rv.add_argument("path", type=Path)
    va = sub.add_parser("validate", help="validate an app-release, authorization or advisory record")
    va.add_argument("file", type=Path, nargs="+")
    af = sub.add_parser("affected", help="which releases and consumers does an advisory affect")
    af.add_argument("--advisory", type=Path, required=True)
    af.add_argument("--store", type=Path, default=None)
    af.add_argument("--json", action="store_true")
    af.add_argument(
        "--impact", action="store_true", help="full impact analysis incl. fixes and patch proposals"
    )
    af.add_argument("--github", metavar="REPO", help="with --impact: analyse the GitHub releases of REPO")
    af.add_argument("--policy", type=Path, default=Path("planning/release-policy.json"))
    af.add_argument(
        "--github-draft", action="store_true", help="with --impact: print a draft repository advisory"
    )
    af.add_argument("consumers", type=Path, nargs="*", help="dev-platform.toml, result or app-release files")
    tc = sub.add_parser("toolchain", help="inspect toolchain closures")
    tsub = tc.add_subparsers(dest="tcmd", required=True)
    tm = tsub.add_parser("measure", help="measure installed tool closures (to author manifest pins)")
    tm.add_argument("--manifest", type=Path, default=Path("toolchains/manifest.json"))
    tm.add_argument("--profile", required=True)
    tv = tsub.add_parser("verify", help="verify the installed environment against a manifest profile")
    tv.add_argument("--manifest", type=Path, default=Path("toolchains/manifest.json"))
    tv.add_argument("--profile", required=True)
    tv.add_argument("--require-certifiable", action="store_true", help="exit 1 unless every tool is strong")
    tp = tsub.add_parser(
        "provision", help="realize a profile's pinned tools into a version-keyed local store"
    )
    tp.add_argument("--manifest", type=Path, default=Path("toolchains/manifest.json"))
    tp.add_argument("--pinned", action="store_true", help="use the manifest of the project's pinned release")
    tp.add_argument("--project", type=Path, default=Path("."))
    tp.add_argument("--profile", required=True)
    tp.add_argument(
        "--dest",
        type=Path,
        default=Path(".devenv"),
        help="directory of the provisioned tools (refused inside a consuming project: ADR 0027)",
    )
    tp.add_argument(
        "--verify",
        action="store_true",
        help="also verify the provisioned tools (exit 1 unless conformant and certifiable)",
    )
    tr = tsub.add_parser(
        "prepare",
        help="verify or provision the project's profile with the pinned release (bootstrap contract 1)",
    )
    tr.add_argument("--project", type=Path, default=Path("."))
    tr.add_argument("--profile", help="default: the project's profile")
    tr.add_argument("--dest", type=Path, required=True)
    tb = tsub.add_parser(
        "prove-bazel-rust",
        help="prove Bazel uses the declared Rust toolchain, not a host rustc (runs bazel, never cargo)",
    )
    tb.add_argument("--project", type=Path, default=Path("."))
    tb.add_argument(
        "--target",
        action="append",
        help="Bazel target pattern whose Rustc actions are examined (repeatable; default //...)",
    )
    tb.add_argument("--out", type=Path, help="write the proof record here")
    pv = sub.add_parser("provenance", help="assemble an application-release record from a certified result")
    psub = pv.add_subparsers(dest="pcmd", required=True)
    pa = psub.add_parser("assemble")
    pa.add_argument("--result", type=Path, required=True)
    pa.add_argument("--name", required=True)
    pa.add_argument("--app-version", required=True)
    pa.add_argument("--source-uri", required=True)
    pa.add_argument("--artifact", action="append", default=[], metavar="NAME=SHA256")
    pa.add_argument("--lock", type=Path, action="append", default=[], help="dependency resolution file")
    pa.add_argument("--root", type=Path, default=Path("."))
    pa.add_argument("--out", type=Path)
    rb = sub.add_parser("rollback", help="select a previously approved application release")
    rsub2 = rb.add_subparsers(dest="rbcmd", required=True)
    rs = rsub2.add_parser("select")
    rs.add_argument("--application", required=True)
    rs.add_argument("--current", required=True)
    rs.add_argument("--release", type=Path, action="append", default=[], help="app-release records")
    rs.add_argument("--result", type=Path, action="append", default=[], help="result records (evidence)")
    rs.add_argument("--authorization", type=Path, action="append", default=[])
    rs.add_argument(
        "--audit-state",
        type=Path,
        help="directory keeping already-audited evidence-history facts between candidates and runs",
    )
    rs.add_argument("--advisory", type=Path, action="append", default=[])
    rs.add_argument("--store", type=Path, default=None, help="platform release store (for advisories)")
    rs.add_argument("--evidence-store", type=Path, help="content-addressed evidence store (results)")
    rs.add_argument(
        "--bundle",
        action="append",
        default=[],
        metavar="DIR=MANIFEST_SHA256",
        help="pinned evidence bundle (immutable release, results, approvals, advisories)",
    )
    rs.add_argument(
        "--allow-unbundled",
        action="store_true",
        help="also consider --release records that are not from a pinned bundle",
    )
    rs.add_argument("--app-policy", type=Path, help="application policy (dev-platform.app-trust/v1)")
    rs.add_argument("--verifier", type=Path, help="tools/verify_app_release.py")
    rs.add_argument("--verifier-sha256", help="operator pin of --verifier")
    rs.add_argument("--platform-verifier", type=Path, help="tools/verify_release.py (provider registry)")
    rs.add_argument("--platform-verifier-sha256", help="operator pin of --platform-verifier")
    rs.add_argument("--platform-sbom", type=Path, help="SBOM of the platform release (component advisories)")
    platform_flags = {"archive": "ARCHIVE", "policy": "POLICY", "bundle": "BUNDLE", "sbom-bundle": "BUNDLE",
                      "environment": "RECORD", "continuity": "RECORD"}  # fmt: skip
    for flag, meta in platform_flags.items():
        rs.add_argument(
            f"--platform-{flag}",
            type=Path,
            metavar=meta,
            help="only for policies that require an accepted Dev Platform release",
        )
    rs.add_argument("--platform-policy-sha256", help="operator pin of --platform-policy")
    rs.add_argument("--platform-authorization", type=Path, action="append", default=[])
    rs.add_argument(
        "--unauthenticated",
        action="store_true",
        help="diagnostic only: shape-check approvals without authenticating them (never an approval)",
    )
    ev = sub.add_parser("evidence", help="write-once content-addressed evidence store")
    esub = ev.add_subparsers(dest="ecmd", required=True)
    ep = esub.add_parser("put")
    ep.add_argument("--store", type=Path, required=True)
    ep.add_argument("record", type=Path, nargs="+")
    ev2 = esub.add_parser("verify", help="re-derive every stored digest; exit 1 on any mismatch")
    ev2.add_argument("--store", type=Path, required=True)
    eb = esub.add_parser("bundle", help="write a write-once evidence bundle for one application release")
    eb.add_argument("--out", type=Path, required=True)
    eb.add_argument("--release", type=Path, required=True)
    eb.add_argument("--result", type=Path, action="append", default=[])
    eb.add_argument("--authorization", type=Path, action="append", default=[])
    eb.add_argument("--advisory", type=Path, action="append", default=[])
    eb.add_argument("--sbom", type=Path)
    eb.add_argument("--previous", help="manifest sha256 of the bundle this one follows")
    ebv = esub.add_parser("bundle-verify", help="check a bundle against the pinned manifest digest")
    ebv.add_argument("bundle", type=Path)
    ebv.add_argument("--manifest-sha256", required=True)
    asr = sub.add_parser(
        "assurance", help="evaluate claims and evidence (read-only, informational prototype)"
    )
    asub = asr.add_subparsers(dest="acmd", required=True)
    aev = asub.add_parser(
        "evaluate", help="recompute claim states and closure from an assurance projection; runs nothing"
    )
    aev.add_argument("--projection", type=Path, required=True, help=f"a {assurance.PROJECTION} document")
    aev.add_argument("--json", action="store_true")
    ds = sub.add_parser(
        "dependency-snapshot",
        help="GitHub dependency-submission snapshot of the toolchain manifest's tool components",
    )
    ds.add_argument("--manifest", type=Path, default=Path("toolchains/manifest.json"))
    ds.add_argument("--profile", action="append", default=[], help="limit to these profiles")
    ds.add_argument("--platform-version", required=True)
    ds.add_argument("--sha", required=True, help="commit the snapshot describes")
    ds.add_argument("--ref", required=True, help="e.g. refs/heads/main")
    ds.add_argument("--job-id", required=True)
    ds.add_argument("--scanned", required=True, help="RFC 3339 UTC timestamp")
    ds.add_argument("--out", type=Path)
    ds.add_argument(
        "--lock",
        type=Path,
        action="append",
        default=[],
        help="a project's dependencies.lock: submit what it holds instead of the platform's own tools",
    )
    pc = sub.add_parser(
        "pr-check",
        help="static workflow check against the infra profile (violations, incomplete, indicators)",
    )
    pc.add_argument("--workflows", type=Path, default=Path(".github/workflows"))
    pc.add_argument("--infra-profile", type=Path, default=None, help="dev-platform.infra/v1 incl. admission")
    pc.add_argument(
        "--facts",
        action="store_true",
        help="also print the parsed per-file triggers and per-job runner facts",
    )
    pc.add_argument(
        "--same-repo-pr-opt-in",
        action="store_true",
        help="pull requests from the same repository are trusted (the operator's statement, as for `infra "
        "event-trust`): lets a guarded runs-on select a trusted runner for them",
    )
    ic = sub.add_parser(
        "infra",
        help="optional infrastructure configuration: profiles, releases, resolution, authorization "
        "(nothing is activated)",
    )
    isub = ic.add_subparsers(dest="icmd", required=True)
    icc = isub.add_parser(
        "check", help="validate a profile; optionally check workflows and repository visibility"
    )
    icc.add_argument("profile", type=Path)
    icc.add_argument("--workflows", type=Path, help="directory of workflow files to run pr-check on")
    icc.add_argument(
        "--same-repo-pr-opt-in",
        action="store_true",
        help="pull requests from the same repository are trusted (the operator's statement, as for `infra "
        "event-trust`): lets a guarded runs-on select a trusted runner for them",
    )
    icc.add_argument(
        "--repo-visibility", choices=["public", "private"], help="warn on persistent runners if public"
    )
    idg = isub.add_parser(
        "digest",
        help="print the sha256: identity a consumer pins: of a profile file, or the release-tree digest of a "
        "configuration release directory",
    )
    idg.add_argument("profile", type=Path, help="a profile file, or a release directory releases/<version>")
    irl = isub.add_parser("release", help="immutable configuration releases of a configuration repository")
    irls = irl.add_subparsers(dest="ircmd", required=True)
    infra_cli.add_release_build(irls)
    irv = irls.add_parser(
        "verify", help="every indexed release matches its digest; no unindexed release; the index only grew"
    )
    irv.add_argument("--root", type=Path, default=Path("."), help="configuration repository (default: .)")
    irv.add_argument("--base-index", type=Path, help="releases/index.v1.json of the protected branch")
    irs = isub.add_parser(
        "resolve",
        help="generic provider: dev-platform.infra-resolve-request/v1 on stdin, result on stdout, the "
        "effective profile to the request's profile_out (trusted callers only; a denial still exits 0)",
    )
    irs.add_argument("--root", type=Path, required=True, help="configuration repository or store")
    irs.add_argument("--request", type=Path, help="read the request from this file instead of stdin")
    irs.add_argument(
        "--policy", type=Path, help="current authorization policy (default: <root>/authorization)"
    )
    irs.add_argument(
        "--evidence-out", type=Path, help="write the audit record (denial codes, narrowing) here"
    )
    infra_cli.add_parsers(isub)
    infra_cli.add_operator_parsers(isub)
    iau = isub.add_parser("authorization", help="current authorization policy (narrows, never grants)")
    iaus = iau.add_subparsers(dest="iacmd", required=True)
    iac = iaus.add_parser("check", help="validate a policy and print its identity")
    iac.add_argument("policy", type=Path)
    icr = isub.add_parser(
        "check-resolution",
        help="provider CI: judge a resolver result against a consumer pin exactly as the engine does",
    )
    icr.add_argument("--config-release", required=True)
    icr.add_argument("--config-digest", required=True)
    icr.add_argument("--provider", default="provider")
    icr.add_argument("--result", type=Path, required=True)
    icr.add_argument("--profile", type=Path)
    icr.add_argument("--event-trust", choices=["trusted", "untrusted"], default="trusted")
    ie = isub.add_parser("event-trust", help="normative event trust for a CI context")
    ie.add_argument("--event", required=True)
    ie.add_argument("--head-repo")
    ie.add_argument("--base-repo")
    ie.add_argument("--protected-ref", action="store_true")
    ie.add_argument("--same-repo-pr-opt-in", action="store_true")
    ie.add_argument("--triggering-event-trust", choices=["trusted", "untrusted"])
    pl = sub.add_parser("plan", help="release planning: readiness, versions, notes (never grants acceptance)")
    psub = pl.add_subparsers(dest="pcmd", required=True)
    for name, hlp in (
        ("readiness", "is the milestone's scope complete (=> implementation-complete only)"),
        ("notes", "generate descriptive release notes from merged work"),
        ("manifest", "index linking scope, artifact and evidence"),
    ):
        pp = psub.add_parser(name, help=hlp)
        pp.add_argument("--milestone", required=True)
        pp.add_argument("--repo", default="syncom-systems/dev-platform")
        pp.add_argument("--snapshot", type=Path, help="offline snapshot JSON instead of the GitHub API")
        pp.add_argument("--policy", type=Path, default=Path("planning/release-policy.json"))
        pp.add_argument("--version", help="release version (notes, manifest)")
        pp.add_argument("--verification", type=Path, help="verification record (notes, manifest)")
        pp.add_argument("--identity", type=Path, help="release identity.json (manifest)")
        pp.add_argument("--qualification", type=Path, action="append", default=[], help="qualify result JSON")
    pa = psub.add_parser(
        "assign", help="assign PRs to the milestone of the issue they close (dry run unless --apply)"
    )
    pa.add_argument("--repo", default="syncom-systems/dev-platform")
    pa.add_argument("--snapshot", type=Path)
    pa.add_argument("--apply", action="store_true")
    pv = psub.add_parser(
        "version-check", help="does this version follow the versioning policy for these changes"
    )
    pv.add_argument("--previous", required=True)
    pv.add_argument("--new", required=True)
    pv.add_argument("--kind", action="append", default=[], help="declared change kind (repeatable)")
    pv.add_argument("--old-manifest", type=Path)
    pv.add_argument("--new-manifest", type=Path, default=Path("toolchains/manifest.json"))
    pv.add_argument("--old-schemas", type=Path)
    pv.add_argument("--new-schemas", type=Path, default=Path("schemas"))
    pv.add_argument("--criteria-met", action="append", default=[])
    pv.add_argument("--policy", type=Path, default=Path("planning/release-policy.json"))
    pt = psub.add_parser(
        "patches", help="propose security patch releases for an advisory's affected versions"
    )
    pt.add_argument("--affected", action="append", required=True)
    pt.add_argument("--existing", action="append", required=True, help="existing stable versions")
    pt.add_argument("--policy", type=Path, default=Path("planning/release-policy.json"))
    ps = psub.add_parser(
        "state", help="derive the lifecycle state from evidence (accepted only via the pinned verifier)"
    )
    ps.add_argument("--milestone", required=True)
    ps.add_argument("--repo", default="syncom-systems/dev-platform")
    ps.add_argument("--snapshot", type=Path)
    ps.add_argument("--policy", type=Path, default=Path("planning/release-policy.json"))
    ps.add_argument("--archive-sha256", required=True)
    ps.add_argument("--ci-verification", type=Path)
    ps.add_argument("--independent-verification", type=Path)
    ps.add_argument(
        "--immutable", action="store_true", help="the GitHub release is immutable (checked by the caller)"
    )
    ps.add_argument("--notice", type=Path, action="append", default=[], help="superseded/revoked notice JSON")
    ps.add_argument("--verifier", type=Path, help="tools/verify_release.py (run to observe `accepted`)")
    ps.add_argument("--verifier-sha256")
    ps.add_argument(
        "--verifier-arg", action="append", default=[], help="argument for the verifier (repeatable)"
    )
    su = sub.add_parser(
        "setup",
        help="make this project ready: its pinned release (verified), toolchains and environment checked",
    )
    su.add_argument(
        "--project",
        type=Path,
        help="project root (default: nearest directory upwards with dev-platform.toml)",
    )
    su.add_argument(
        "--home",
        type=Path,
        help="data root (env DEV_PLATFORM_HOME; default ~/.local/share/dev-platform, $RUNNER_TEMP in CI)",
    )
    su.add_argument(
        "--store", type=Path, help="release store (env DEV_PLATFORM_STORE; default <home>/versions)"
    )
    su.add_argument(
        "--toolchains",
        type=Path,
        help="toolchain root (env DEV_PLATFORM_TOOLCHAINS; default <home>/toolchains)",
    )
    su.add_argument(
        "--cache", type=Path, help="cache (env DEV_PLATFORM_CACHE; default ~/.cache/dev-platform)"
    )
    su.add_argument(
        "--allow-unaccepted",
        action="store_true",
        help="use a pinned release published before 0.12.0 as verified-unaccepted",
    )
    su.add_argument("--allow-prerelease", action="store_true", help="use a pinned pre-release")
    su.add_argument(
        "--reverify", action="store_true", help="verify an installed release again with the trusted installer"
    )
    su.add_argument(
        "--platform-repo",
        default="https://github.com/syncom-systems/dev-platform",
        help="public repository the pinned installer, verifier and policy are read from",
    )
    su.add_argument("--dry-run", action="store_true", help="report what would be done; no network, no writes")
    so = su.add_mutually_exclusive_group()
    so.add_argument("--json", action="store_true", help="machine-readable record")
    so.add_argument(
        "--print-env",
        action="store_true",
        help='print only shell exports, for eval "$(dev-platform setup --print-env)"; report on stderr',
    )
    ins = sub.add_parser(
        "install",
        help="first installation: write the project's pin file (dev-platform.toml) and install what it pins",
    )
    ins.add_argument(
        "--project",
        type=Path,
        help="project root (default: nearest directory upwards with dev-platform.toml, else here)",
    )
    ins.add_argument(
        "--version",
        help="platform release to pin: exact, required on first installation (never defaults to this CLI's "
        "version: the CLI only verifies and launches the release that runs)",
    )
    ins.add_argument("--profile", help="toolchain profile to pin on first installation")
    ins.add_argument("--infra-source", metavar="OWNER/NAME", help="configuration repository (no default)")
    ins.add_argument("--infra-release", help="configuration release to pin on first installation (YYYY.MM.N)")
    ins.add_argument("--infra-provider", help="provider name written to the [infra] pin")
    ins.add_argument(
        "--infra-digest",
        metavar="sha256:HEX",
        help="the configuration release-tree digest, supplied independently of --infra-source (required "
        "with --infra-release; the source is where to obtain the release, not who vouches for it)",
    )
    ins.add_argument(
        "--infra-store", type=Path, help="infrastructure store (default <data root>/infra, as `infra store`)"
    )
    ins.add_argument("--home", type=Path, help="data root (env DEV_PLATFORM_HOME)")
    ins.add_argument("--store", type=Path)
    ins.add_argument("--toolchains", type=Path)
    ins.add_argument("--cache", type=Path)
    ins.add_argument("--allow-prerelease", action="store_true", help="use a pinned pre-release")
    ins.add_argument("--reverify", action="store_true", help="verify an installed release again")
    ins.add_argument("--platform-repo", default="https://github.com/syncom-systems/dev-platform")
    ins.add_argument("--dry-run", action="store_true", help="report what would be done; writes nothing")
    ins.add_argument("--json", action="store_true", help="machine-readable record")
    upd = sub.add_parser(
        "update",
        help="propose a change to the pins in dev-platform.toml (a diff; nothing is written without --write)",
    )
    upd.add_argument("--project", type=Path)
    upd.add_argument(
        "--to", metavar="VERSION", help="the platform release to pin (exact; there is no 'latest')"
    )
    upd.add_argument("--profile", help="change the toolchain profile")
    upd.add_argument("--infra-source", metavar="OWNER/NAME")
    upd.add_argument("--infra-release", help="the configuration release to pin (exact)")
    upd.add_argument("--infra-provider")
    upd.add_argument(
        "--infra-digest", metavar="sha256:HEX", help="the configuration release-tree digest (independent)"
    )
    upd.add_argument("--platform-repo", default="https://github.com/syncom-systems/dev-platform")
    upd.add_argument("--write", action="store_true", help="apply the proposal to dev-platform.toml")
    upd.add_argument("--json", action="store_true")
    en = sub.add_parser(
        "env",
        help="the repository's environment (its exact platform release) and its assignment outside the "
        "repository (ADR 0036)",
    )
    en.add_argument(
        "action", choices=["show", "sync", "use", "adopt", "strip", "history", "rollback", "content"]
    )
    en.add_argument(
        "--project", type=Path, help="default: the nearest dev-platform.toml, else the repository"
    )
    en.add_argument("--version", help="use: the platform release to assign (exact; there is no 'latest')")
    en.add_argument("--profile", help="use: the toolchain profile, when the project's own file chooses none")
    en.add_argument(
        "--from",
        dest="from_release",
        metavar="V",
        help="sync: the assignment release V published (default: the newest release's)",
    )
    en.add_argument(
        "--update", action="store_true", help="sync: replace the repository's assignment by the published one"
    )
    en.add_argument(
        "--write",
        action="store_true",
        help="adopt: take the pin out of dev-platform.toml; strip: take the platform's Bazel selections out",
    )
    en.add_argument("--to", type=int, metavar="N", help="rollback: the history entry to assign again")
    en.add_argument("--home", type=Path, help="the data root (default: DEV_PLATFORM_HOME, else the user's)")
    en.add_argument("--platform-repo", default="https://github.com/syncom-systems/dev-platform")
    en.add_argument("--json", action="store_true")
    dg = sub.add_parser("digest", help="print the release tree digest of a directory")
    dg.add_argument("path", type=Path)
    wf = sub.add_parser(
        "workflow",
        help="print the GitHub Actions workflow this project would add (a proposal: nothing is committed or "
        "enabled)",
    )
    wf.add_argument("--project", type=Path, default=Path("."))
    wf.add_argument("--runs-on", default="ubuntu-24.04", help="a GitHub-hosted image label")
    wf.add_argument("--branch", default="main", help="the protected branch pushes run on")
    wf.add_argument(
        "--allow-unaccepted",
        action="store_true",
        help="the pinned release is a pre-0.12.0 verified-unaccepted one",
    )
    wf.add_argument("--output", type=Path, help="write a new file instead of stdout (never replaces one)")
    bz = sub.add_parser(
        "bazel",
        help="run Bazel in the project with the platform's verified rules_rust and toolchains (ADR 0028, "
        "experimental); options go before the Bazel command",
    )
    bz.add_argument("--project", type=Path, default=Path("."), help="the project (its own Bazel root module)")
    bz.add_argument(
        "--manifest",
        type=Path,
        help="toolchain manifest (default: the manifest of the running release)",
    )
    bz.add_argument("--profile", help="default: [platform].profile of the project's dev-platform.toml")
    bz.add_argument("--bazel", default="bazel", help="the Bazelisk launcher to run (default: bazel on PATH)")
    bz.add_argument(
        "--cache", type=Path, help="platform cache directory (default: the user's or job's cache)"
    )
    bz.add_argument(
        "--audit",
        action="store_true",
        help="also check the version of every rustc the actions name (build, test, coverage, run, lint)",
    )
    bz.add_argument("--record", type=Path, help="write the run record (refused inside the project)")
    bz.add_argument("--output-user-root", type=Path, help="Bazel's output user root (default: Bazel's)")
    bz.add_argument("--repository-cache", type=Path, help="Bazel's repository cache (default: Bazel's)")
    bz.add_argument(
        "--no-wait",
        action="store_true",
        help="fail with exit code 9 when another Bazel command is running here, instead of waiting",
    )
    bz.add_argument(
        "command",
        choices=["build", "test", "coverage", "run", "cquery", "aquery", "info", "query", "lint", "lock"],
    )
    bz.add_argument("args", nargs=argparse.REMAINDER, help="Bazel arguments and target patterns")
    dp = sub.add_parser(
        "deps",
        help="the project's dependencies without Cargo, pip or npm: lock, update, verify, audit, inventory "
        "or import dependencies.lock (ADR 0029, ADR 0035)",
    )
    dp.add_argument("action", choices=["lock", "update", "verify", "audit", "inventory", "import"])
    dp.add_argument("crates", nargs="*", help="update: the packages to re-resolve (default: all)")
    dp.add_argument("--record", type=Path, help="audit: write the audit record (refused inside the project)")
    dp.add_argument(
        "--strict", action="store_true", help="audit: notices (deprecated, unmaintained) fail too"
    )
    dp.add_argument("--licenses", action="store_true", help="inventory: ask the registries for each license")
    dp.add_argument("--out", type=Path, help="inventory: write the inventory here instead of printing it")
    dp.add_argument(
        "--npm-directory", action="append", default=[], help="import: only these package.json directories"
    )
    dp.add_argument("--project", type=Path, default=Path("."), help="the project (default: .)")
    dp.add_argument("--manifest", type=Path, help="toolchain manifest (default: this release's)")
    dp.add_argument("--profile", help="toolchain profile (default: [platform].profile in dev-platform.toml)")
    dp.add_argument("--cache", type=Path, help="where crate archives are kept (default: the platform cache)")
    dp.add_argument("--write", action="store_true", help="lock, update: write dependencies.lock")
    au = sub.add_parser(
        "authority",
        help="report build-system extensions, toolchains and provisioning the project defines (ADR 0029)",
    )
    au.add_argument("--project", type=Path, default=Path("."), help="the project to read")
    au.add_argument("--record", type=Path, help="write the findings record (refused inside the project)")
    nc = sub.add_parser(
        "no-cargo",
        help="report Cargo, uv, uvx and pip invocations written into the project's files (ADR 0029; static)",
    )
    nc.add_argument("--project", type=Path, default=Path("."), help="the project to read")
    nc.add_argument("--record", type=Path, help="write the findings record (refused inside the project)")
    nc.add_argument("--selftest", action="store_true", help="prove that every rule can fail, then exit")
    return ap


def _emit(args, doc: dict, text: str) -> None:
    print(json.dumps(doc, indent=2, sort_keys=True) if args.json else text)


def explicit_changed(paths: list[str]) -> tuple[str, ...] | None:
    """Explicit `--changed` paths are project-relative. `./` is harmless; an absolute path or one that leaves
    the project makes the whole set unknown rather than being dropped."""
    out = []
    for p in paths:
        n = posixpath.normpath(p)
        if posixpath.isabs(n) or n == ".." or n.startswith("../") or n == ".":
            return None
        out.append(n)
    return tuple(sorted(out))


def _changed(args, root: Path):
    if args.changed is not None:
        return explicit_changed(args.changed)
    if args.staged or args.base:
        return engine.git_changed(root, base=args.base, staged=args.staged)
    return None  # unknown: fail closed


class _Delegated(Exception):
    def __init__(self, code: int):
        self.code = code


def _resolve_and_delegate(cfg, args):
    """Resolve the pinned release; if we are not running it, run it (from its private snapshot)."""
    res = resolve(cfg, protected=protected_context(os.environ, getattr(args, "protected", False)))
    _delegate(res, args)
    return res


def _delegate(res, args) -> None:
    """Run the command in the resolved release when it is not the code running now."""
    if needs_reexec(res):
        try:
            child = subprocess.run([reexec_python(), "-m", "dev_platform", *args._argv], env=reexec_env(res))
        finally:
            res.dispose()
        raise _Delegated(child.returncode)


def environment_for(cfg, res, root: Path) -> dict | None:
    profile = cfg.platform.profile
    if not profile or not res.release:
        return None
    manifest = res.release["toolchains"]
    env = toolchain.verify_profile(manifest, profile, root)
    return toolchain.with_host_requirements(env, toolchain.host_requirements(cfg.host_tools))


def exec_env_for(cfg, res) -> dict[str, str]:
    if not cfg.platform.profile or not res.release:
        return {}
    return toolchain.runtime_env(res.release["toolchains"], cfg.platform.profile)


def cmd_detect(args) -> int:
    facts = detect(args.project)
    lines = [f"languages: {facts['languages'] or '(none)'}"] + [
        f"build system {k}: {', '.join(v)}" for k, v in facts["build_systems"].items()
    ]
    _emit(args, facts, "\n".join(lines))
    return EXIT_OK


def cmd_init(args) -> int:
    root = args.project
    target = root / CONFIG_FILENAME
    if target.exists() and not args.force:
        raise ConfigError([f"{target} exists (use --force)"])
    sha = args.sha256
    vrel = default_store() / args.platform_version
    if (vrel / "release.json").is_file():
        profiles = release.load(vrel, manifest=False)["toolchains"]["profiles"]
        if args.profile not in profiles:
            raise ConfigError([f"profile {args.profile!r} not in release (have {sorted(profiles)})"])
    if not sha:
        vdir = default_store() / args.platform_version
        if not vdir.is_dir():
            raise ConfigError(
                [f"no installed release {args.platform_version} in {vdir.parent}; pass --sha256 explicitly"]
            )
        sha = tree_digest(vdir)
    platform_lines = [
        "[platform]",
        f'version = "{args.platform_version}"',
        f'sha256 = "{sha}"',
        f'profile = "{args.profile}"',
    ]
    text, bazel = starter_config(root, platform_lines)
    target.write_text(text)
    _emit(args, {"written": str(target), "bazel_only": bazel}, f"wrote {target}")
    return EXIT_OK


def starter_config(root: Path, platform_lines: list[str]) -> tuple[str, bool]:
    """(dev-platform.toml text, bazel_only) for `root`: checks come from its build-system markers and real
    test layout. `platform_lines` is the [platform] table."""
    facts = detect(root)
    bazel = is_bazel_workspace(facts)
    # Checks come from build-system markers and real test layout, never from stray files with a language
    # extension (pilot finding: a Rust workspace with an incidental .py file got a python.unittest check).
    cargo = bool(facts["build_systems"].get("cargo")) and not bazel
    if cargo:
        raise ConfigError(
            [
                "a Rust project built with Cargo: Cargo never executes in a Dev Platform project (ADR 0029); "
                "the project needs a Bazel build (a Bazel profile) before it can be configured"
            ]
        )
    py_tests = (root / "tests").is_dir() and any((root / "tests").rglob("test_*.py"))
    python = "python" in facts["languages"] and py_tests and not bazel
    langs = sorted(
        ({"python"} if python or (bazel and "python" in facts["languages"]) else set())
        | ({"rust"} if bazel and "rust" in facts["languages"] else set())
    )
    lines = [
        f"schema_version = {SCHEMA_VERSION}",
        "",
        *platform_lines,
        "",
        "[project]",
        f'name = "{root.resolve().name}"',
        f"bazel_only = {str(bazel).lower()}",
        "# assurance is a declaration; it is never inferred from source files",
        'assurance = "standard"',
        "languages = [" + ", ".join(f'"{x}"' for x in langs) + "]",
        "",
    ]
    if bazel:
        lines += [
            "[[check]]",
            'id = "bazel.test"',
            'adapter = "bazel"',
            'targets = ["//..."]',
            'stages = ["pre-merge", "full"]',
            'obligation = "change"',
            'cost = "slow"',
            'inputs = ["**"]',
            "",
        ]
    if python:
        lines += [
            "[[check]]",
            'id = "python.unittest"',
            'adapter = "python"',
            'targets = ["tests"]',
            'stages = ["pre-commit", "pre-merge", "full"]',
            'obligation = "change"',
            'inputs = ["**/*.py"]',
            "",
        ]
    if not (bazel or python):
        raise ConfigError(
            ["no supported build system or test layout detected; write dev-platform.toml by hand"]
        )
    return "\n".join(lines), bazel


def cmd_doctor(args) -> int:
    findings: list[dict] = []

    def add(level: str, msg: str) -> None:
        findings.append({"level": level, "message": msg})

    add("ok" if sys.version_info >= (3, 11) else "error", f"python {sys.version.split()[0]}")
    code = EXIT_OK
    try:
        cfg = load(args.project)
        add("ok", f"{CONFIG_FILENAME} valid ({len(cfg.checks)} checks)")
        for c in cfg.checks:
            if Stage.FULL not in c.stages:
                add(
                    "warn",
                    f"check {c.id} ({c.obligation.value}) is not defined for stage full: "
                    "no run can certify while it cannot pass in the certifying run (ADR 0006 §6)",
                )
        try:
            res = resolve(cfg, protected=protected_context(os.environ, args.__dict__.get("protected", False)))
            _delegate(res, args)  # the pinned release diagnoses its own environment, with its own code
            add("ok", f"platform resolved: mode={res.mode} version={res.version}")
            env_rec = environment_for(cfg, res, args.project.resolve())
            res.dispose()
            if env_rec:
                for t in env_rec["tools"]:
                    add(
                        "ok" if t["status"] == "ok" else "error",
                        f"tool {t['name']}: expected {t['expected']} observed {t['observed']} "
                        f"[{t['identity']}] {t['status']}",
                    )
                for h in env_rec.get("host_requirements", []):
                    add(
                        "ok" if h["status"] == "ok" else "error",
                        f"host tool {h['name']}: expected {h['expected'] or 'any'} observed {h['observed']} "
                        f"[{h['identity']}] {h['status']}",
                    )
                code = code or (EXIT_UNSATISFIED if not env_rec["conformant"] else EXIT_OK)
            if res.mode == "override":
                add("warn", "override active: results are not certifiable")
            if cfg.infra:
                pin = cfg.infra
                add("ok", f"infra pinned: {pin.provider} {pin.config_release} {pin.config_digest}")
                if args.__dict__.get("infra_profile"):
                    r = infra_mod.from_vendored_file(cfg.infra, args.infra_profile)
                    add(
                        "ok" if r.status == infra_mod.RESOLVED else "error",
                        f"infra profile: {r.status} {'; '.join(r.reasons)}",
                    )
        except DevPlatformError as e:
            add("error", str(e))
            code = e.exit_code
        facts = detect(args.project)
        for lang in facts["languages"]:
            if lang in ("python", "rust") and lang not in cfg.declared_languages:
                add(
                    "warn",
                    f"detected {lang} is not declared in project.languages (facts do not create obligations)",
                )
    except ConfigError as e:
        for p in e.problems:
            add("error", p)
        code = EXIT_USAGE
    add("ok", "no private infrastructure required")
    text = "\n".join(f"[{f['level']}] {f['message']}" for f in findings)
    _emit(args, {"findings": findings}, text)
    return code


def _plan(args, execute: bool) -> tuple[dict, int]:
    cfg = load(args.project)
    res = _resolve_and_delegate(cfg, args)
    previous = json.loads(args.previous.read_text()) if args.previous else None
    infra_scratch = Path(tempfile.mkdtemp(prefix="dp-infra-"))
    infra_res = infra_mod.resolve(
        cfg.infra,
        event_trust=args.event_trust,
        repo=args.repository or os.environ.get("GITHUB_REPOSITORY"),
        profile_file=args.infra_profile,
        resolver_argv=shlex.split(args.infra_resolver or os.environ.get("DEV_PLATFORM_INFRA_RESOLVER", ""))
        or None,
        scratch=infra_scratch,
    )
    execution, executor, scratch, env = None, engine.subprocess_executor, None, None
    if getattr(args, "isolate_env", False):
        profile = (
            res.release["toolchains"]["profiles"].get(cfg.platform.profile or "", {}) if res.release else {}
        )
        scratch = Path(tempfile.mkdtemp(prefix="dp-exec-"))
        env, execution = isolation.scrub(
            dict(os.environ),
            path_dirs=isolation.tool_dirs(sorted(profile.get("tools", {}))),
            scratch=scratch,
            keep=tuple(args.isolate_keep),
        )
        executor = engine.make_executor(env)
    doc = engine.build(
        cfg,
        args.project.resolve(),
        res,
        Stage(args.stage),
        _changed(args, args.project),
        execute=execute,
        previous=previous,
        infra=infra_res,
        event_trust=args.event_trust,
        revision=engine.git_revision(args.project),
        dirty=engine.git_dirty(args.project),
        environment=environment_for(cfg, res, args.project.resolve()),
        exec_env=exec_env_for(cfg, res),
        executor=executor,
        execution=execution,
        base_env=env,
    )
    if scratch:
        shutil.rmtree(scratch, ignore_errors=True)
    shutil.rmtree(infra_scratch, ignore_errors=True)
    return doc, doc["exit"]


def render(doc: dict) -> str:
    cs = doc["change_set"]
    out = [
        f"stage {doc['stage']}  platform {doc['platform']['mode']}"
        f" {doc['platform']['pinned_version'] or ''}".rstrip(),
        "changes: "
        + (", ".join(cs["paths"]) if cs["known"] else "UNKNOWN (fail closed: all owed checks selected)"),
    ]
    for c in doc["checks"]:
        mark = {"passed": "PASS", "failed": "FAIL", "unavailable": "UNAVAIL"}.get(
            c["outcome"], "OWED" if c["selected"] else "skip"
        )
        out.append(f"  {mark:7} {c['id']} [{c['obligation']}, {c['cost']}] -> {c['state']}")
        for r in c["reasons"]:
            out.append(f"            why: {r}")
        if c.get("reuse"):
            u = c["reuse"]
            cause = f" ({u['cause']})" if u["cause"] else ""
            carried = f", carried on a {u['boundary']} boundary" if u["carried"] else ""
            out.append(f"            previous: {u['previous_state']} is {u['applicability']}{cause}{carried}")
        if "runner" in c:
            r = c["runner"]
            out.append(f"            runner: {r['id'] or 'UNROUTABLE'} ({r['reason']})")
    if doc["unsatisfied_obligations"]:
        out.append("unsatisfied obligations: " + ", ".join(doc["unsatisfied_obligations"]))
    if doc["regressions"]:
        out.append("regressions: " + ", ".join(doc["regressions"]))
    if doc["admission"]:
        out.append(f"admission: {doc['admission']}")
    cert = doc["certification"]
    out.append(
        "certified: " + ("yes" if cert["certified"] else "no (" + "; ".join(cert["blockers"][:3]) + ")")
    )
    return "\n".join(out)


def cmd_explain(args) -> int:
    doc, _ = _plan(args, execute=False)
    _emit(args, doc, render(doc))
    return EXIT_OK


def cmd_check(args) -> int:
    doc, code = _plan(args, execute=not args.dry_run)
    if args.result:
        args.result.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    _emit(args, doc, render(doc))
    return EXIT_UNSATISFIED if code else EXIT_OK


def cmd_release(args) -> int:
    if args.rcmd == "build":
        src = args.src or Path(__file__).resolve().parent.parent
        dest = release.build(
            src,
            args.toolchains,
            args.out,
            args.rversion,
            source_uri=args.source_uri,
            source_revision=args.source_revision,
        )
        print(f"built {dest}\npin sha256 = {tree_digest(dest)}")
        return EXIT_OK
    if args.rcmd == "pack":
        print(f"archive sha256 = {pack.pack(args.path, args.out)}")
        return EXIT_OK
    if args.rcmd == "retain":
        from dev_platform import retention

        record = retention.collect(json.loads(args.toolchains.read_text()), args.rversion, args.out)
        for e in record["artifacts"]:
            print(f"retained {e['asset']} ({e['license']}) from {e['upstream_url']}")
        return EXIT_OK
    if args.rcmd == "environments":
        from dev_platform import published

        doc = published.of_checkout(
            args.checkout, args.rversion, args.archive_sha256, args.tree_sha256, args.source_revision
        )
        args.out.write_bytes(published.dump(doc))
        print(f"{args.out}: {len(doc['repositories'])} repositories, default {doc['default']['release']}")
        return EXIT_OK
    if args.rcmd == "verify-environments":
        from dev_platform import published

        p = published.verify(args.path, args.rversion, args.source_revision)
        print(f"ok: {args.path.name} published by {p.version}, sha256 {p.sha256}")
        return EXIT_OK
    if args.rcmd == "install":
        dest = pack.install(
            args.archive,
            args.store or default_store(),
            expect_archive_sha256=args.archive_sha256,
            expect_tree_sha256=args.tree_sha256,
        )
        print(f"installed {dest}\npin sha256 = {tree_digest(dest)}")
        return EXIT_OK
    doc = release.load(args.path)
    print(
        f"ok: {doc['platform']['version']} source {doc['platform']['source_digest']}\n"
        f"pin sha256 = {tree_digest(args.path)}"
    )
    return EXIT_OK


def cmd_validate(args) -> int:
    bad = 0
    for f in args.file:
        problems = records.validate_file(f)
        bad += bool(problems)
        print(f"{f}: " + ("ok" if not problems else "INVALID"))
        for p in problems:
            print(f"  {p}")
    return EXIT_USAGE if bad else EXIT_OK


def cmd_assurance(args) -> int:
    """Read-only and informational: the verdict satisfies no admission, certification, release or
    acceptance obligation."""
    doc, problems = assurance.load(args.projection)
    if problems:
        print(f"{args.projection}: INVALID", file=sys.stderr)
        for p in problems:
            print(f"  {p}", file=sys.stderr)
        return EXIT_USAGE
    rec = assurance.evaluate(doc)
    _emit(args, rec, assurance.render(rec))
    return EXIT_OK if rec["closure"]["verdict"] == "PASS" else EXIT_UNSATISFIED


def cmd_affected(args) -> int:
    adv = json.loads(args.advisory.read_text())
    problems = records.validate_advisory(adv)
    if problems:
        raise ConfigError(problems)
    store = args.store or default_store()
    rels = {}
    if store.is_dir():
        for d in sorted(store.iterdir()):
            if (d / "release.json").is_file():
                doc = release.load(d, manifest=False)
                doc["sbom_doc"] = json.loads((d / doc["sbom"]["path"]).read_text())
                rels[d.name] = doc
    if args.impact:
        from . import advisories

        if args.github:
            rels = advisories.github_releases(args.github)
        pins = {str(c): records.consumer_release(c) for c in args.consumers}
        pol = json.loads(args.policy.read_text())
        out = advisories.impact(adv, rels, {k: v for k, v in pins.items() if v}, pol)
        if args.github_draft:
            out = {"impact": out, "github_advisory_draft": advisories.github_advisory_draft(adv, out)}
            print(json.dumps(out, indent=2, sort_keys=True))
            return EXIT_UNSATISFIED if out["impact"]["releases"] else EXIT_OK
        print(json.dumps(out, indent=2, sort_keys=True))
        return EXIT_UNSATISFIED if out["releases"] else EXIT_OK
    hit = records.releases_affected(adv, rels)
    consumers = sorted(str(c) for c in args.consumers if records.consumer_release(c) in hit)
    out = {"advisory": adv["id"], "affected_releases": hit, "affected_consumers": consumers}
    _emit(
        args, out, f"advisory {adv['id']}: affected releases {hit or 'none'}; consumers {consumers or 'none'}"
    )
    return EXIT_UNSATISFIED if hit else EXIT_OK


def _cmd_prepare(args) -> int:
    """Contract 1 of the bootstrap (`dev_platform.bootstrap`): this release validates its own manifest and
    prepares the profile directory; one JSON record on stdout."""
    from . import prepare

    project = args.project.resolve()
    cfg = load(project)
    profile = args.profile or cfg.platform.profile
    if not profile:
        raise ConfigError(["no profile: pass --profile or set [platform].profile in dev-platform.toml"])
    res = _resolve_and_delegate(cfg, args)  # a launcher runs the pinned release; the release runs on
    try:
        if not res.release:
            raise ConfigError(["no pinned release resolved (override or self-hosted mode has none)"])
        try:
            rec = prepare.prepare(
                res.release["toolchains"],
                res.version or __version__,
                profile,
                project,
                args.dest.resolve(),
                dict(os.environ),
                lambda argv, **kw: subprocess.run(argv, capture_output=True, text=True, check=False, **kw),
            )
        except prepare.PrepareError as e:
            print(json.dumps({"ok": False, "problem": str(e), "exit": e.exit_code}, sort_keys=True))
            return e.exit_code
    finally:
        res.dispose()
    print(json.dumps({"ok": True, **rec}, sort_keys=True))
    return EXIT_OK


def cmd_toolchain(args) -> int:
    if args.tcmd == "prepare":
        return _cmd_prepare(args)
    if args.tcmd == "provision" and args.pinned:
        from . import provision

        cfg = load(args.project)
        # the pinned release provisions its own profile: a launcher delegates to it (it never reads one)
        res = _resolve_and_delegate(cfg, args)
        try:
            if not res.release:
                raise ConfigError(["no pinned release resolved (override or self-hosted mode has none)"])
            if args.verify:
                done, rec = provision.provision_and_verify(
                    res.release["toolchains"], args.profile, args.dest, args.project.resolve()
                )
            else:
                done, rec = provision.provision(res.release["toolchains"], args.profile, args.dest), None
        finally:
            res.dispose()
        out = {"profile": args.profile, "dest": str(args.dest), "installed": done}
        if rec is not None:
            out["verification"] = {k: rec.get(k) for k in ("conformant", "assurance", "identity_digest")}
        print(json.dumps(out, sort_keys=True))
        if rec is not None:
            ok = bool(rec["conformant"]) and rec.get("assurance") == "certifiable"
            return EXIT_OK if ok else EXIT_UNSATISFIED
        print(f"then: export PATH={args.dest / 'bin'}:$PATH  and run: dev-platform toolchain verify")
        return EXIT_OK
    if args.tcmd == "prove-bazel-rust":
        from . import bazel_rust

        proof = bazel_rust.prove(args.project, target=args.target or "//...")
        text = json.dumps(proof, indent=2, sort_keys=True)
        if args.out:
            args.out.write_text(text + "\n")
        print(text)
        return EXIT_OK if proof["ok"] else EXIT_UNSATISFIED
    manifest = toolchain.validate(json.loads(args.manifest.read_text()))
    if args.tcmd == "provision":
        from . import provision

        done = provision.provision(manifest, args.profile, args.dest)
        print(
            json.dumps({"profile": args.profile, "dest": str(args.dest), "installed": done}, sort_keys=True)
        )
        return EXIT_OK
    if args.tcmd == "verify":
        rec = toolchain.verify_profile(manifest, args.profile, Path.cwd())
        print(json.dumps(rec, indent=2, sort_keys=True))
        strong = rec["assurance"] == "certifiable" or (
            toolchain.bazel_delivery(manifest, args.profile) == "launcher" and toolchain.host_certifiable(rec)
        )
        bad = not rec["conformant"] or (args.require_certifiable and not strong)
        return EXIT_UNSATISFIED if bad else EXIT_OK
    print(json.dumps(toolchain.measure(manifest, args.profile), indent=2, sort_keys=True))
    return EXIT_OK


def _load_json(paths):
    return [json.loads(Path(p).read_text()) for p in paths]


def cmd_provenance(args) -> int:
    result = json.loads(args.result.read_text())
    arts = []
    for a in args.artifact:
        name, _, sha = a.partition("=")
        arts.append({"name": name, "sha256": sha})
    if not args.lock:
        raise ConfigError(["at least one --lock (dependency resolution file) is required"])
    doc = provenance.assemble(
        result,
        name=args.name,
        version=args.app_version,
        source_uri=args.source_uri,
        artifacts=arts,
        resolution=provenance.resolution_digest(args.lock, args.root),
    )
    text = json.dumps(doc, indent=2, sort_keys=True) + "\n"
    if args.out:
        args.out.write_text(text)
    print(text, end="")
    return EXIT_OK


def cmd_dependency_snapshot(args) -> int:
    doc = depsubmit.snapshot(
        json.loads(args.manifest.read_text()),
        platform_version=args.platform_version,
        sha=args.sha,
        ref=args.ref,
        scanned=args.scanned,
        job_id=args.job_id,
        profiles=args.profile or None,
        manifest_file=str(args.manifest),
    )
    if args.lock:
        # a project's dependencies.lock instead of the platform's own tools (ADR 0035 decision 7): the
        # repository's dependency graph, and so Dependabot alerts, sees the crates, distributions and npm
        # packages the lock holds
        from dev_platform import depaudit

        doc["manifests"] = {}
        for f in args.lock:
            doc["manifests"].update(depaudit.submission_manifests(json.loads(f.read_text()), str(f)))
        doc["job"]["correlator"] = "dev-platform-dependencies-lock"
        doc["metadata"] = {"platform_version": args.platform_version}
    text = json.dumps(doc, indent=2, sort_keys=True) + "\n"
    if args.out:
        args.out.write_text(text)
    print(text, end="")
    return EXIT_OK


def cmd_evidence(args) -> int:
    if args.ecmd == "put":
        for f in args.record:
            print(f"{evidence.put(args.store, json.loads(f.read_text()))}  {f}")
        return EXIT_OK
    if args.ecmd == "bundle":
        pin = bundle.build(
            args.out,
            args.release,
            results=args.result,
            authorizations=args.authorization,
            advisories=args.advisory,
            sbom=args.sbom,
            previous=args.previous,
        )
        print(f"{pin}  manifest sha256 of {args.out} (pin this out of band)")
        return EXIT_OK
    if args.ecmd == "bundle-verify":
        problems = bundle.verify(args.bundle, args.manifest_sha256)
        print(json.dumps({"problems": problems}, indent=2))
        return EXIT_OK if not problems else EXIT_UNSATISFIED
    good, bad = evidence.scan(args.store)
    print(json.dumps({"records": len(good), "problems": bad}, indent=2))
    return EXIT_OK if not bad else EXIT_UNSATISFIED


def _bundle_inputs(specs: list[str]) -> tuple[list[Path], list[Path], list[Path], list[Path]]:
    """(releases, results, authorizations, advisories) from pinned bundles; a bad bundle aborts selection."""
    rel, res, auth, adv = [], [], [], []
    for spec in specs:
        d, sep, pin = spec.rpartition("=")
        if not sep:
            raise ConfigError([f"--bundle wants DIR=MANIFEST_SHA256, got {spec!r}"])
        problems = bundle.verify(Path(d), pin)
        if problems:
            raise ConfigError([f"bundle {d}: {p}" for p in problems])
        root = Path(d)
        rel.append(root / "release.json")
        res += sorted(root.glob("results/*.json"))
        auth += sorted(root.glob("authorizations/*.json"))
        adv += sorted(root.glob("advisories/*.json"))
    return rel, res, auth, adv


def _platform_args(args) -> list[str]:
    out: list[str] = []
    for flag in ("archive", "policy", "bundle", "sbom_bundle", "environment", "continuity"):
        v = getattr(args, f"platform_{flag}")
        if v:
            out += [f"--platform-{flag.replace('_', '-')}", str(v)]
    if args.platform_policy_sha256:
        out += ["--platform-policy-sha256", args.platform_policy_sha256]
    for a in args.platform_authorization:
        out += ["--platform-authorization", str(a)]
    return out


def cmd_rollback(args) -> int:
    b_rel, b_res, b_auth, b_adv = _bundle_inputs(args.bundle)
    args.authorization = [*args.authorization, *b_auth]
    args.advisory = [*args.advisory, *b_adv]
    args.release = [*args.release, *b_rel]
    results = {records.canonical_digest(r): r for r in _load_json([*args.result, *b_res])}
    immutable = None if args.allow_unbundled else {records.canonical_digest(r) for r in _load_json(b_rel)}
    if args.evidence_store:
        stored, bad = evidence.scan(args.evidence_store)
        if bad:
            raise ConfigError([f"evidence store: {b}" for b in bad])
        results |= {d: r for d, r in stored.items() if r.get("schema") == engine.RESULT_SCHEMA}
    plat = {}
    store = args.store or default_store()
    if args.advisory and store.is_dir():
        for d in sorted(store.iterdir()):
            if (d / "release.json").is_file():
                doc = release.load(d, manifest=False)
                doc["sbom_doc"] = json.loads((d / doc["sbom"]["path"]).read_text())
                plat[d.name] = doc
    authenticate = None
    if not args.unauthenticated:
        need = ("app_policy", "verifier", "verifier_sha256", "platform_verifier", "platform_verifier_sha256")
        missing = [f"--{n.replace('_', '-')}" for n in need if not getattr(args, n)]
        if missing:
            raise ConfigError(
                [
                    f"approvals are authenticated by the pinned independent verifier; missing {missing} "
                    "(or pass --unauthenticated for a diagnostic that is never an approval)"
                ]
            )
        authenticate = appverify.AppVerifier(
            args.verifier,
            args.verifier_sha256,
            args.platform_verifier,
            args.platform_verifier_sha256,
            args.app_policy,
            results=results,
            authorizations=args.authorization,
            advisories=args.advisory,
            platform_sbom=args.platform_sbom,
            platform_args=_platform_args(args),
            audit_state=args.audit_state,
        )
    out = provenance.select_rollback(
        args.application,
        args.current,
        _load_json(args.release),
        results,
        _load_json(args.authorization),
        advisories=_load_json(args.advisory),
        platform_releases=plat,
        authenticate=authenticate,
        immutable=immutable,
    )
    print(json.dumps(out, indent=2, sort_keys=True))
    return EXIT_OK if out["eligible"] else EXIT_UNSATISFIED


def _j(path):
    return json.loads(Path(path).read_text())


def _plan_snapshot(args) -> dict:
    from . import planning

    if args.snapshot:
        return _j(args.snapshot)
    return planning.fetch_snapshot(args.repo, args.milestone)


def cmd_plan(args) -> int:
    from . import lifecycle, planning

    if args.pcmd == "queue":
        snap = _j(args.snapshot) if args.snapshot else planning.fetch_unassigned(args.repo)
        print(json.dumps(planning.work_queue(snap["items"]), indent=2, sort_keys=True))
        return EXIT_OK
    if args.pcmd == "assign":
        snap = _j(args.snapshot) if args.snapshot else planning.fetch_unassigned(args.repo)
        plan = planning.plan_assignments(snap)
        n = planning.apply_assignments(args.repo, plan, snap.get("milestones", [])) if args.apply else 0
        print(json.dumps({"assignments": plan, "applied": n}, indent=2, sort_keys=True))
        return EXIT_OK
    policy = planning.load_policy(args.policy)
    if args.pcmd == "version-check":
        kinds = list(args.kind)
        if args.old_manifest:
            kinds += lifecycle.diff_manifests(_j(args.old_manifest), _j(args.new_manifest))
        if args.old_schemas:
            kinds += lifecycle.diff_schemas(args.old_schemas, args.new_schemas)
        problems = lifecycle.check_version(
            args.previous, args.new, kinds, policy, criteria_met=args.criteria_met
        )
        print(json.dumps({"kinds": sorted(set(kinds)), "problems": problems}, indent=2, sort_keys=True))
        return EXIT_UNSATISFIED if problems else EXIT_OK
    if args.pcmd == "patches":
        out = lifecycle.patch_plan(args.affected, args.existing, policy)
        print(json.dumps({"proposals": out}, indent=2, sort_keys=True))
        return EXIT_OK
    snap = _plan_snapshot(args)
    rd = planning.readiness(snap, policy)
    if args.pcmd == "readiness":
        print(json.dumps(rd, indent=2, sort_keys=True))
        return EXIT_OK if rd["ready"] else EXIT_UNSATISFIED
    verification = _j(args.verification) if getattr(args, "verification", None) else None
    if args.pcmd == "notes":
        print(planning.release_notes(snap, args.version or snap["milestone"]["title"], verification), end="")
        return EXIT_OK
    if args.pcmd == "manifest":
        identity = _j(args.identity) if args.identity else None
        qual = [_j(q) for q in args.qualification]
        lc = lifecycle.derive(
            {
                "planning": {"ready": rd["ready"]},
                "archive_sha256": (identity or {}).get("archive_sha256"),
                "ci_verification": None,
                "independent_verification": verification,
            }
        ).doc()
        doc = planning.release_manifest(
            args.version or snap["milestone"]["title"], snap, rd, lc, identity, verification, qual
        )
        print(json.dumps(doc, indent=2, sort_keys=True))
        return EXIT_OK
    facts = {
        "planning": {"ready": rd["ready"]},
        "archive_sha256": args.archive_sha256,
        "ci_verification": _j(args.ci_verification) if args.ci_verification else None,
        "independent_verification": _j(args.independent_verification)
        if args.independent_verification
        else None,
        "published": {"immutable": args.immutable},
        "notices": [_j(n) for n in args.notice],
    }
    if args.verifier:
        if not args.verifier_sha256:
            raise ConfigError(["--verifier requires --verifier-sha256 (an operator-supplied pin)"])
        facts["verifier"] = lifecycle.run_verifier(args.verifier, args.verifier_sha256, args.verifier_arg)
    d = lifecycle.derive(facts).doc()
    d["readiness"] = {"ready": rd["ready"], "blockers": rd["blockers"]}
    print(json.dumps(d, indent=2, sort_keys=True))
    return EXIT_OK


def cmd_infra(args) -> int:
    from . import prcheck, runners

    if (code := infra_cli.run(args)) is not None:
        return code
    if args.icmd == "event-trust":
        t = runners.event_trust(
            args.event,
            head_repo=args.head_repo,
            base_repo=args.base_repo,
            protected_ref=args.protected_ref,
            same_repo_pr_opt_in=args.same_repo_pr_opt_in,
            triggering_event_trust=args.triggering_event_trust,
        )
        print(json.dumps({"event": args.event, "event_trust": t}, sort_keys=True))
        return EXIT_OK
    if args.icmd == "digest":
        if args.profile.is_dir():
            from dev_platform import infra_release

            print(infra_release.wire(infra_release.digest_of(infra_release.read_tree(args.profile))))
        else:
            print(infra_mod.file_digest(args.profile))
        return EXIT_OK
    if args.icmd == "release":
        from dev_platform import infra_release

        base = infra_release.load_index(args.base_index) if args.base_index else None
        errs = infra_release.verify(args.root, base)
        print(
            json.dumps({"root": str(args.root), "ok": not errs, "problems": errs}, indent=2, sort_keys=True)
        )
        return EXIT_UNSATISFIED if errs else EXIT_OK
    if args.icmd == "resolve":
        from dev_platform import infra_provider

        try:
            req = json.loads(args.request.read_text() if args.request else sys.stdin.read())
        except (OSError, ValueError):
            req = None
        res = infra_provider.resolve(args.root, req, args.policy)
        if res["profile_bytes"] is not None:
            pathguard.guard(req["profile_out"], "profile_out of the request")
            infra_provider.write_private(req["profile_out"], res["profile_bytes"])
        if args.evidence_out:
            args.evidence_out.write_text(json.dumps(res["evidence"], indent=2, sort_keys=True) + "\n")
        print(json.dumps(res["result"], indent=2, sort_keys=True))
        return EXIT_OK  # a denial is a result; the engine treats any non-zero exit as unavailable
    if args.icmd == "authorization":
        from dev_platform import infra_authz

        doc = _j(args.policy)
        problems = infra_authz.problems(doc)
        out = {"policy": str(args.policy), "valid": not problems, "problems": problems}
        if not problems:
            out["identity"] = infra_authz.identity(doc)
        print(json.dumps(out, indent=2, sort_keys=True))
        return EXIT_UNSATISFIED if problems else EXIT_OK
    if args.icmd == "check-resolution":
        errs: list[str] = []
        pin = parse_pin(
            {
                "provider": args.provider,
                "config_release": args.config_release,
                "config_digest": args.config_digest,
            },
            errs,
        )
        if pin is None:
            raise ConfigError(errs)
        request = infra_mod.request_for(pin, repo=None, event_trust=args.event_trust)
        data = args.profile.read_bytes() if args.profile else None
        r = infra_mod.evaluate(pin, request, _j(args.result), data)
        print(json.dumps(r.evidence(), indent=2, sort_keys=True))
        return EXIT_OK if r.status in (infra_mod.RESOLVED, infra_mod.HOSTED_ONLY) else EXIT_UNSATISFIED
    doc = _j(args.profile)
    problems = runners.validate_profile(doc)
    out: dict = {"profile": str(args.profile), "valid": not problems, "problems": problems, "warnings": []}
    if not problems:
        persistent = [r["id"] for r in doc["runners"] if r["isolation"] == "persistent"]
        if args.repo_visibility == "public" and persistent:
            out["warnings"].append(
                f"public repository but the profile offers persistent runners {persistent}: select another "
                "profile for public repositories (persistent runners must never serve untrusted events)"
            )
        if args.workflows:
            files = {str(p): p.read_text() for p in sorted(args.workflows.glob("*.y*ml"))}
            out["pr_check"] = prcheck.check(files, doc, same_repo_pr_opt_in=args.same_repo_pr_opt_in)
    print(json.dumps(out, indent=2, sort_keys=True))
    bad = problems or (out.get("pr_check") or {}).get("admission") not in (None, "ok")
    return EXIT_UNSATISFIED if bad else EXIT_OK


def cmd_pr_check(args) -> int:
    from . import prcheck

    files = {str(p): p.read_text() for p in sorted(args.workflows.glob("*.y*ml"))}
    profile = _j(args.infra_profile) if args.infra_profile else None
    try:
        out = prcheck.check(files, profile, facts=args.facts, same_repo_pr_opt_in=args.same_repo_pr_opt_in)
    except ValueError as e:
        raise ConfigError([str(e)]) from None
    print(json.dumps(out, indent=2, sort_keys=True))
    return EXIT_OK if out["admission"] == "ok" else EXIT_UNSATISFIED


def cmd_setup(args) -> int:
    from dev_platform import locations, projectsetup

    loc = locations.locate(
        os.environ,
        home=args.home,
        store=args.store,
        toolchains=args.toolchains,
        cache=args.cache,
        project=args.project,
    )
    rec, code = projectsetup.setup(
        args.project,
        loc,
        allow_unaccepted=args.allow_unaccepted,
        allow_prerelease=args.allow_prerelease,
        reverify=args.reverify,
        repo_url=args.platform_repo,
        dry_run=args.dry_run,
    )
    if args.json:
        print(json.dumps(rec, indent=2, sort_keys=True))
    elif args.print_env:
        print(projectsetup.render(rec), file=sys.stderr)
        if code == EXIT_OK and rec.get("env"):
            print(projectsetup.shell_env(rec))
    else:
        print(projectsetup.render(rec))
    return code


def cmd_install(args) -> int:
    from dev_platform import infra_store, locations, project_install, projectsetup

    loc = locations.locate(
        os.environ,
        home=args.home,
        store=args.store,
        toolchains=args.toolchains,
        cache=args.cache,
        project=args.project,
    )
    infra_dir, _ = infra_store.location(
        os.environ, store=args.infra_store, project=args.project, home=args.home
    )
    rec, code = project_install.install(
        args.project,
        loc,
        version=args.version,
        profile=args.profile,
        infra_source=args.infra_source,
        infra_release=args.infra_release,
        infra_provider=args.infra_provider,
        infra_digest=args.infra_digest,
        repo=_repo_slug(args.platform_repo),
        dry_run=args.dry_run,
        infra_store_dir=infra_dir,
        allow_prerelease=args.allow_prerelease,
        reverify=args.reverify,
        repo_url=args.platform_repo,
    )
    if args.json:
        print(json.dumps(rec, indent=2, sort_keys=True))
    elif "would_create" in rec:
        print("\n".join(project_install._text_identity(rec)))
        print(f"would create {rec['would_create']}:\n{rec['text']}")
    else:
        if rec.get("created"):
            print(
                f"created   {rec.get('project', {}).get('path', args.project or '.')}/{CONFIG_FILENAME} "
                "(the only file written in the project)"
            )
        print(projectsetup.render(rec))
        if "infra" in rec:
            i = rec["infra"]
            print(f"infra      {i['action']}: {i['release']} {i['digest']} in {i['store']}")
    return code


def cmd_update(args) -> int:
    from dev_platform import project_install

    rec = project_install.propose(
        args.project,
        to=args.to,
        profile=args.profile,
        infra_source=args.infra_source,
        infra_release=args.infra_release,
        infra_provider=args.infra_provider,
        infra_digest=args.infra_digest,
        repo=_repo_slug(args.platform_repo),
        write=args.write,
    )
    if args.json:
        print(json.dumps(rec, indent=2, sort_keys=True))
    elif not rec["changed"]:
        print(f"{rec['file']}: already pins this; nothing to change")
    else:
        print(rec["diff"], end="")
        if "executes_release" in rec:
            print("\n".join(project_install_text(rec)))
        if "migration" in rec:
            m = rec["migration"]
            print(
                f"migration: {m['from']} -> {m['to']}; writes only {', '.join(m['writes'])}; "
                f"kept: {m['kept']}"
            )
        for f in rec.get("legacy_integration", []):
            print(f"legacy: {f['path']}: {f['note']} (reported; not changed or deleted)")
        note = (
            "written"
            if rec["written"]
            else "proposal only: apply with --write, then run `dev-platform install`"
        )
        print(f"{note}: {rec['file']}")
    return EXIT_OK


def project_install_text(rec: dict) -> list[str]:
    from dev_platform import project_install

    return project_install._text_identity(rec)


def cmd_env(args) -> int:
    """`dev-platform env`: nothing here installs or runs a release; `setup` does, from what is assigned."""
    from dev_platform import environment, pinning

    root = environment.project_root(args.project)
    store = environment.store(os.environ, root, home=args.home)
    key = environment.repository_key(root)

    own = (environment._platform_table(root) or {}).get("profile")

    def effective(a) -> str:
        """The environment an assignment gives this repository: with the profile its own file chooses."""
        return environment.identity(a.platform, own or a.profile)

    def line(a) -> str:
        profile = f"profile {a.profile}" if a.profile else "the project's profile"
        return (
            f"{a.sequence:>3}  {a.assigned_at}  {a.platform['version']}, {profile}  {effective(a)}  "
            f"({a.reason})"
        )

    if args.action == "show":
        rec = environment.describe(root, store)
        if args.json:
            print(json.dumps(rec, indent=2, sort_keys=True))
        else:
            print(f"repository   {rec['repository']}")
            if rec.get("problem"):
                print(f"environment  none: {rec['problem']}")
            else:
                where = "dev-platform.toml (ADR 0027)" if rec["source"] == "repository" else rec["store"]
                print(f"environment  {rec['identity'] or 'a pin without the release identity'}")
                print(f"release      {rec['platform'].get('version')} (tree {rec['platform'].get('sha256')})")
                print(f"profile      {rec['profile']}")
                print(f"source       {rec['source']}: {where}")
        return EXIT_UNSATISFIED if rec.get("problem") else EXIT_OK
    if args.action == "content":
        found = environment.platform_content(root)
        if args.json:
            print(json.dumps({"repository": key, "content": found}, indent=2, sort_keys=True))
        else:
            print(f"repository {key}: {len(found)} item(s) the platform owns or selects")
            for f in found:
                print(f"  {f['kind']:<15} {f['path']}: {f['what']}")
        return EXIT_OK
    if args.action == "history":
        entries = environment.history(store, key)
        if args.json:
            print(json.dumps([a.record() for a in entries], indent=2, sort_keys=True))
        else:
            print(f"repository {key}: {len(entries)} assignment(s)")
            for a in entries:
                print(line(a))
        return EXIT_OK
    if args.action == "sync":
        from dev_platform import published

        rec = published.sync(
            root,
            store,
            published.fetch(args.from_release),
            profile=args.profile,
            update=args.update,
            named=args.from_release is not None,
        )
        if args.json:
            print(json.dumps(rec, indent=2, sort_keys=True))
        else:
            what = f"release {rec['release']}, profile {rec['profile']}"
            print(f"published by {rec['published_by']} for {key} ({rec['source']}): {what}")
            if rec["changed"]:
                print(f"assigned {rec['environment']}; `dev-platform setup` installs and verifies it")
            elif "would_assign" in rec:
                print(f"kept: the repository is assigned {rec['was']}; --update replaces it")
            else:
                print("already assigned")
        return EXIT_UNSATISFIED if "would_assign" in rec else EXIT_OK
    if args.action == "strip":
        rec = environment.strip_bazel(root, running_manifest(None), write=args.write)
        if args.json:
            print(json.dumps(rec, indent=2, sort_keys=True))
        else:
            print(rec["diff"], end="")
            did = "written" if rec["written"] else "nothing written (pass --write)"
            print(f"{did}: {', '.join(rec['files'])}" if rec["files"] else "nothing to take out")
        return EXIT_OK
    if args.action == "use":
        if not args.version:
            raise ConfigError(["env use needs --version (exact; there is no 'latest')"])
        a = environment.use(
            root,
            store,
            args.version,
            args.profile,
            identity_of=lambda v: pinning.platform_identity(v, _repo_slug(args.platform_repo)),
        )
        if args.json:
            print(json.dumps(a.record() | {"environment": effective(a)}, indent=2, sort_keys=True))
        else:
            print(f"repository {key} is assigned:\n{line(a)}\n`dev-platform setup` installs and verifies it")
        return EXIT_OK
    if args.action == "adopt":
        rec = environment.adopt(root, store, write=args.write)
        if args.json:
            print(json.dumps(rec, indent=2, sort_keys=True))
        else:
            print(rec["diff"], end="")
            if rec["written"]:
                print(f"written: {rec['file']}; repository {key} is assigned {rec['environment']}")
            else:
                print(f"would assign {rec['would_assign']} to {key}; nothing written (pass --write)")
            for reader in rec["pin_readers"]:
                print(f"note: {reader} parses the release out of dev-platform.toml and finds none there")
        return EXIT_OK
    a = environment.rollback(store, key, args.to)
    if args.json:
        print(json.dumps(a.record() | {"environment": effective(a)}, indent=2, sort_keys=True))
    else:
        print(f"repository {key} is assigned again:\n{line(a)}")
    return EXIT_OK


def _repo_slug(url: str) -> str:
    return url.removeprefix("https://github.com/").removesuffix("/")


def cmd_digest(args) -> int:
    print(tree_digest(args.path))
    return EXIT_OK


def running_manifest(explicit: Path | None, root: Path | None = None) -> dict:
    """The toolchain manifest: `--manifest`, else the running release's. A checkout has it in
    toolchains/manifest.json; an installed release (store, Homebrew formula) only in its release.json."""
    if explicit is not None:
        if not explicit.is_file():
            raise ConfigError([f"no toolchain manifest at {explicit}"])
        return toolchain.validate(json.loads(explicit.read_text()))
    root = root or Path(__file__).resolve().parents[2]
    checkout = root / "toolchains" / "manifest.json"
    if checkout.is_file():
        return toolchain.validate(json.loads(checkout.read_text()))
    installed = root / "release.json"
    if installed.is_file():
        doc = json.loads(installed.read_text())
        if (doc.get("platform") or {}).get("version") != __version__:
            raise ConfigError([f"{installed} is not the release that is running ({__version__})"])
        return toolchain.validate(doc.get("toolchains") or {})
    raise ConfigError([f"no toolchain manifest in {root} (not a checkout or a release): pass --manifest"])


def _in_environment(args, project: Path) -> dict:
    """Run the command in the project's environment (ADR 0036): when the project has one (a release pinned
    in its dev-platform.toml, or assigned to its repository) and this is not that release's code, the
    command is run again in that release, verified, and this process ends with its status. Returns the
    resolved `[platform]` table ({} for a project without an environment, which is built with the release
    that is running). `--manifest` names the toolchains explicitly and takes no part in this."""
    import re
    from types import SimpleNamespace

    from dev_platform import environment
    from dev_platform.config import PlatformPin

    if getattr(args, "manifest", None):
        return {}
    found = environment.of_project(project)
    if found is None:
        return {}
    table, _source = found
    # the version and the tree digest select and verify the release that runs; the rest of the identity is
    # the installer's concern (`setup`), and a pin from before 0.17.0 has none
    version, sha = table.get("version"), table.get("sha256")
    if not (isinstance(version, str) and isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha)):
        raise ConfigError([f"{project}: [platform] needs an exact version and its tree sha256"])
    vpins = table.get("verifier_pins")
    pin = PlatformPin(
        version,
        sha,
        False,
        table.get("profile"),
        table.get("source_revision"),
        table.get("archive_sha256"),
        dict(vpins) if isinstance(vpins, dict) else None,
    )
    _resolve_and_delegate(SimpleNamespace(platform=pin), args)
    return table


def cmd_bazel(args) -> int:
    """Verified Bazel execution (ADR 0028). Only a run whose record says `verified: true` is one."""
    from dev_platform import bazel_launch, locations

    project = args.project.resolve()
    assigned = _in_environment(args, project)
    manifest = running_manifest(args.manifest)
    profile = args.profile or bazel_launch.project_profile(project) or assigned.get("profile")
    if not profile:
        raise ConfigError(["no profile: pass --profile or set [platform].profile in dev-platform.toml"])
    cache = pathguard.guard(args.cache, "--cache", project) or locations.locate(project=project).cache
    code, rec = bazel_launch.execute(
        project=project,
        command=args.command,
        args=list(args.args),
        manifest=manifest,
        profile=profile,
        release=__version__,
        cache=cache,
        bazel=args.bazel,
        audit=args.audit,
        places=bazel_launch.Places(args.output_user_root, args.repository_cache, wait=not args.no_wait),
    )
    if args.record:
        args.record.write_text(json.dumps(rec, indent=2, sort_keys=True) + "\n")
    verdict = "verified" if rec["verified"] else "NOT verified"
    print(f"dev-platform bazel {args.command}: {verdict} (exit {code})", file=sys.stderr)
    if "lint" in rec:
        print(f"  lint: {json.dumps(rec['lint']['summary'], sort_keys=True)}", file=sys.stderr)
    if "audit" in rec:
        seen = sorted({(r["repository"], r["version"]) for r in rec["audit"]["rustc"]}, key=str)
        print(f"  rustc: {seen}", file=sys.stderr)
    for p in rec["problems"]:
        print(f"  problem: {p}", file=sys.stderr)
    return code


def deps_context(manifest: dict, profile: str) -> tuple[str | None, list[str], list[str]]:
    """The profile's Rust version, the triples a build can be for beyond its own host, and the host triples,
    which a lock is resolved for."""
    from dev_platform import bazelconf

    prof = manifest["profiles"][profile]
    rust = (prof["tools"].get("rust-toolchain") or {}).get("version")
    hosts = sorted(p["triple"] for p in bazelconf.PLATFORMS.values())
    return rust, sorted(bazelconf.extra_targets(prof)), hosts


def cmd_deps(args) -> int:
    """`deps lock|update` resolve without Cargo and write only with --write; `deps verify` checks offline."""
    from dev_platform import bazel_launch, bazelconf, deps, locations

    project = args.project.resolve()
    if args.action in ("audit", "inventory"):
        return _deps_report(args, project)  # about the lock alone: no profile, no toolchain
    assigned = _in_environment(args, project)
    manifest = running_manifest(args.manifest)
    profile = args.profile or bazel_launch.project_profile(project) or assigned.get("profile")
    if not profile or profile not in manifest["profiles"]:
        raise ConfigError([f"no usable profile ({profile!r}): pass --profile or set [platform].profile"])
    if args.action == "import":
        return _deps_import(args, project, manifest, profile)
    rust, targets, hosts = deps_context(manifest, profile)
    decl = deps.read_declarations(project)
    python = (bazelconf.select_python(manifest["profiles"][profile], decl.python_version) or {}).get(
        "version"
    )
    if decl.crates and rust is None:
        raise ConfigError([f"profile {profile!r} has no Rust toolchain: crates cannot be declared"])
    previous = deps.read_lock(project)
    if args.action == "verify":
        if args.crates or args.write:
            raise ConfigError(["deps verify takes no crate names and no --write"])
        if previous is None:
            raise ConfigError([f"{project} has no {deps.LOCK}: run `dev-platform deps lock --write`"])
        problems = deps.verify(decl, previous, rust_version=rust, python=python)
        for p in problems:
            print(f"  {p}")
        print(f"dev-platform deps verify: {'FAIL' if problems else 'OK'}: {_lock_counts(previous)}")
        return EXIT_UNSATISFIED if problems else EXIT_OK
    if args.action == "lock" and args.crates:
        raise ConfigError(["deps lock takes no crate names (deps update does)"])
    cache = pathguard.guard(args.cache, "--cache", project) or locations.locate(project=project).cache
    unlock = None if args.action == "lock" else (set(args.crates) or set())
    new = deps.lock(
        decl,
        rust_version=rust,
        targets=targets,
        hosts=hosts,
        cache=Path(cache) / "deps" / "crates",
        previous=previous,
        unlock=unlock,
        python=python,
    )
    changes = deps.diff(previous, new)
    for c in changes:
        print(f"  {c}")
    text = deps.render(new)
    same = previous is not None and deps.render(previous) == text
    if args.write and not same:
        (project / deps.LOCK).write_text(text)
    state = "unchanged" if same else ("written" if args.write else "would change (pass --write)")
    print(f"dev-platform deps {args.action}: {_lock_counts(new)}, {deps.LOCK} {state}")
    return EXIT_OK


def _lock_counts(lock: dict) -> str:
    """ "27 crates, 3 Python distributions, 219 npm packages": what a lock holds, by ecosystem."""
    from dev_platform import depaudit

    n = {e: 0 for e in depaudit.ECOSYSTEMS}
    for c in depaudit.components(lock):
        n[c["ecosystem"]] += 1
    parts = [f"{n['crates.io']} crates"]
    if n["PyPI"]:
        parts.append(f"{n['PyPI']} Python distributions")
    if n["npm"]:
        parts.append(f"{n['npm']} npm packages")
    return ", ".join(parts)


def _deps_import(args, project: Path, manifest: dict, profile: str) -> int:
    """`deps import`: dependencies.toml from the project's earlier declarations (crate.spec, package.json,
    requirement files), and a first lock that keeps the versions the old locks hold where they still satisfy.
    Prints what needs a person's attention; writes only with --write and never over a dependencies.toml."""
    from dev_platform import bazelconf, depimport, deps, locations

    target = project / deps.DECLARATIONS
    edited = target.exists()
    if edited and (project / deps.LOCK).exists():
        raise ConfigError(
            [
                f"{target} and {deps.LOCK} exist: deps import writes a project's first declarations and "
                "lock only"
            ]
        )
    plan = depimport.plan(project, args.npm_directory or None)
    if edited:
        # an import whose first lock failed, and whose declarations were then reconciled by hand: they stand
        print(
            f"dev-platform deps import: using the existing {deps.DECLARATIONS} with the old locks' versions"
        )
    src = plan["sources"]
    print(
        f"dev-platform deps import: {src['crate_specs']} crate.spec, {src['python_requirements']} Python "
        f"requirement(s), npm directories: {', '.join(src['npm_directories']) or 'none'}; "
        f"old crate lock: {src['cargo_lock'] or 'none'}"
    )
    for line in plan["attention"]:
        print(f"  attention: {line}")
    if not args.write:
        print(plan["text"], end="")
        print("dev-platform deps import: nothing written (pass --write)")
        return EXIT_OK
    if not edited:
        target.write_text(plan["text"])
    try:
        decl = deps.read_declarations(project)
        rust, targets, hosts = deps_context(manifest, profile)
        python = (bazelconf.select_python(manifest["profiles"][profile], decl.python_version) or {}).get(
            "version"
        )
        cache = pathguard.guard(args.cache, "--cache", project) or locations.locate(project=project).cache
        new = deps.lock(
            decl,
            rust_version=rust,
            targets=targets,
            hosts=hosts,
            cache=Path(cache) / "deps" / "crates",
            previous=plan["previous"],
            python=python,
        )
    except ConfigError as e:
        raise ConfigError(
            [
                *e.problems,
                f"{deps.DECLARATIONS} is written and {deps.LOCK} is not: reconcile the declarations and run "
                "`dev-platform deps import --write` again (it keeps the old locks' versions; `deps lock` "
                "would not)",
            ]
        ) from e
    moved = deps.diff(plan["previous"], new)
    for c in moved:
        print(f"  differs from the old locks: {c}")
    (project / deps.LOCK).write_text(deps.render(new))
    print(
        f"dev-platform deps import: {deps.DECLARATIONS} and {deps.LOCK} written: {_lock_counts(new)}; "
        f"{len(moved)} package(s) differ from the old locks, {len(plan['attention'])} item(s) need attention"
    )
    return EXIT_OK


def _deps_report(args, project: Path) -> int:
    """`deps audit`: advisories and withdrawn releases for everything the lock holds (exit 1 with a finding).
    `deps inventory`: the lock's components with package URLs and hashes."""
    from datetime import UTC, datetime

    from dev_platform import depaudit, deps

    lock = deps.read_lock(project)
    if lock is None:
        raise ConfigError([f"{project} has no {deps.LOCK}: run `dev-platform deps lock --write`"])
    if args.action == "inventory":
        text = json.dumps(depaudit.inventory(lock, licenses=args.licenses), indent=2, sort_keys=True) + "\n"
        if args.out:
            args.out.write_text(text)
        else:
            print(text, end="")
        return EXIT_OK
    if args.record:
        record = args.record.resolve()
        if record == project or project in record.parents:
            raise ConfigError([f"--record {args.record}: refused inside the project read ({project})"])
    rec = depaudit.audit(lock, when=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
    if args.record:
        args.record.write_text(json.dumps(rec, indent=2, sort_keys=True) + "\n")
    for line in depaudit.render(rec):
        print(line)
    bad = depaudit.failed(rec, args.strict)
    print(
        f"dev-platform deps audit: {'FAIL' if bad else 'OK'}: {_lock_counts(lock)}; "
        f"{len(rec['findings'])} finding(s), {len(rec['notices'])} notice(s)"
    )
    return EXIT_UNSATISFIED if bad else EXIT_OK


def cmd_authority(args) -> int:
    """Static authority check (ADR 0029 decision 1): exit 0 with no finding, 1 with any."""
    from dev_platform import authority

    if args.record:
        project, record = args.project.resolve(), args.record.resolve()
        if record == project or project in record.parents:
            raise ConfigError([f"--record {args.record}: refused inside the project read ({project})"])
    rec = authority.check(args.project)
    if args.record:
        args.record.write_text(json.dumps(rec, indent=2, sort_keys=True) + "\n")
    for f in rec["findings"]:
        print(f"  {f['path']}:{f['line']}: {f['kind']}: {f['reason']}: {f['text']}")
    n = len(rec["findings"])
    print(
        f"dev-platform authority: {'FAIL' if n else 'OK'}: {rec['files_read']} Bazel files read, "
        f"{n} finding(s) (ADR 0029: the platform is the sole development environment authority)"
    )
    return EXIT_UNSATISFIED if n else EXIT_OK


def cmd_no_cargo(args) -> int:
    """Static no-Cargo, no-uv, no-pip check (ADR 0029): exit 0 with no finding, 1 with any."""
    from dev_platform import nocargo

    if args.selftest:
        failures = nocargo.selftest()
        for f in failures:
            print(f"  selftest: {f}", file=sys.stderr)
        print(
            f"dev-platform no-cargo selftest: {'FAIL' if failures else 'PASS'} "
            f"({len(nocargo.CASES) + len(nocargo.NPM_CASES)} cases)"
        )
        return EXIT_UNSATISFIED if failures else EXIT_OK
    if args.record:
        project, record = args.project.resolve(), args.record.resolve()
        if record == project or project in record.parents:
            raise ConfigError([f"--record {args.record}: refused inside the project read ({project})"])
    rec = nocargo.check(args.project)
    if args.record:
        args.record.write_text(json.dumps(rec, indent=2, sort_keys=True) + "\n")
    for f in rec["findings"]:
        where = f"{f['path']}:{f['line']}" if f["line"] else f["path"]
        print(f"  {where}: {f['rule']}: {f['text']}")
    n = len(rec["findings"])
    print(
        f"dev-platform no-cargo: {'FAIL' if n else 'OK'}: {rec['files_read']} files read, "
        f"{n} Cargo, uv, uvx or pip invocation(s) (ADR 0029: they never execute)"
    )
    return EXIT_UNSATISFIED if n else EXIT_OK


_COMMANDS = {
    "authority": cmd_authority,
    "deps": cmd_deps,
    "no-cargo": cmd_no_cargo,
    "init": cmd_init,
    "detect": cmd_detect,
    "doctor": cmd_doctor,
    "explain": cmd_explain,
    "check": cmd_check,
    "digest": cmd_digest,
    "setup": cmd_setup,
    "toolchain": cmd_toolchain,
    "provenance": cmd_provenance,
    "rollback": cmd_rollback,
    "evidence": cmd_evidence,
    "install": cmd_install,
    "update": cmd_update,
    "env": cmd_env,
    "dependency-snapshot": cmd_dependency_snapshot,
    "release": cmd_release,
    "plan": cmd_plan,
    "pr-check": cmd_pr_check,
    "infra": cmd_infra,
    "workflow": infra_cli.workflow,
    "validate": cmd_validate,
    "affected": cmd_affected,
    "assurance": cmd_assurance,
    "bazel": cmd_bazel,
}


def _write_sinks(args) -> list[tuple[Path | None, str]]:
    """Every destination the invocation may write that the caller chooses (`dev-platform.toml` by `install`,
    `update` and `init` is not one): refused when inside a consuming project or its Git metadata (ADR 0027).
    Release, toolchain, cache and infrastructure-store locations are guarded where they are calculated."""
    g = args.__dict__.get
    cmd = args.cmd
    if cmd == "check":
        return [(g("result"), "--result")]
    if cmd == "release":
        if args.rcmd in ("build", "pack", "retain", "environments"):
            return [(g("out"), "--out")]
        if args.rcmd == "install":
            return [(g("store") or default_store(), "release store")]
    if cmd == "toolchain":
        if args.tcmd in ("provision", "prepare"):
            return [(g("dest"), "--dest")]
        if args.tcmd == "prove-bazel-rust":
            return [(g("out"), "--out")]
    if cmd in ("provenance", "dependency-snapshot"):
        return [(g("out"), "--out")]
    if cmd == "evidence":
        return [(g("out"), "--out")] if args.ecmd == "bundle" else [(g("store"), "--store")]
    if cmd == "workflow":
        return [(g("output"), "--output")]
    if cmd == "authority":
        return [(g("record"), "--record")]
    if cmd == "bazel":
        return [
            (g("record"), "--record"),
            (g("cache"), "--cache"),
            (g("output_user_root"), "--output-user-root"),
            (g("repository_cache"), "--repository-cache"),
        ]
    if cmd == "infra":
        if args.icmd == "init" or (args.icmd == "release" and args.ircmd == "build"):
            return [(g("root"), "--root")]
        if args.icmd == "resolve":
            return [(g("evidence_out"), "--evidence-out")]
    return []


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    args = build_parser().parse_args(argv)
    args._argv = list(argv)
    try:
        pathguard.guard_all(_write_sinks(args), project=getattr(args, "project", None))
        return _COMMANDS[args.cmd](args)
    except _Delegated as d:
        return d.code
    except ConfigError as e:
        for p in e.problems:
            print(f"config error: {p}", file=sys.stderr)
        return e.exit_code
    except DevPlatformError as e:
        print(f"error: {e}", file=sys.stderr)
        return e.exit_code
