"""ADR 0036, O-1: the published assignment, and that only the trusted release process can publish one."""

import copy
import hashlib
import json
import os
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from dev_platform import environment, projectsetup, published
from dev_platform.errors import ConfigError
from tests.helpers import tmpdir
from tests.test_environment import platform

ROOT = Path(__file__).resolve().parents[1]
REPO = "syncom-systems/dev-platform"
REV = "b" * 40  # platform()'s source_revision
V = "0.26.0"
NAME = f"dev-platform-{V}.environments.json"
SOURCE = {
    "schema": published.SOURCE_SCHEMA,
    "default": {"release": V, "profile": None},
    "repositories": {"github.com/o/listed": {"release": V, "profile": "py"}},
}


def document(version=V, source=SOURCE, earlier=platform):
    return published.build(source, platform(version), earlier, REPO)


def attestation(data: bytes, version=V, **change):
    """What `gh attestation verify --format json` answers for a genuine document; `change` alters it."""
    uri = f"https://github.com/{REPO}"
    ref = f"refs/tags/v{version}"
    cert = {
        "issuer": "https://token.actions.githubusercontent.com",
        "sourceRepositoryURI": uri,
        "sourceRepositoryDigest": REV,
        "sourceRepositoryRef": ref,
        "buildSignerURI": f"{uri}/.github/workflows/release.yml@{ref}",
        "buildSignerDigest": REV,
        "runnerEnvironment": "github-hosted",
    }
    subject = {
        f"dev-platform-{version}.environments.json": hashlib.sha256(data).hexdigest(),
        f"dev-platform-{version}.tar.gz": "c" * 64,
    } | change.pop("subject", {})
    stmt = {
        "predicateType": change.pop("predicate", "https://slsa.dev/provenance/v1"),
        "subject": [{"name": k, "digest": {"sha256": v}} for k, v in subject.items() if v],
    }
    return [{"verificationResult": {"signature": {"certificate": cert | change}, "statement": stmt}}]


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tmpdir(self)
        self.calls = []

    def verify(self, doc=None, answer=None, code=0, version=V, data=None, **change):
        data = published.dump(doc or document()) if data is None else data
        path = self.dir / f"dev-platform-{version}.environments.json"
        path.write_bytes(data)
        answer = attestation(data, version, **change) if answer is None else answer

        def gh(argv, **_kw):
            self.calls.append(argv)
            return SimpleNamespace(returncode=code, stdout=json.dumps(answer), stderr="no attestations found")

        return published.verify(path, version, REV, gh)


class Authentication(Base):
    def test_a_document_of_the_release_workflow_is_accepted(self):
        pub = self.verify()
        self.assertEqual((pub.version, pub.doc["default"]["release"]), (V, V))
        argv = " ".join(self.calls[0])
        for want in (
            f"--repo {REPO}",
            f"--signer-workflow {REPO}/.github/workflows/release.yml",
            f"--source-digest {REV}",
            f"--source-ref refs/tags/v{V}",
            "--cert-oidc-issuer https://token.actions.githubusercontent.com",
            "--deny-self-hosted-runners",
        ):
            self.assertIn(want, argv)

    def test_no_attestation_is_refused(self):
        with self.assertRaisesRegex(ConfigError, "no attestation by the trusted release workflow"):
            self.verify(code=1)
        with self.assertRaisesRegex(ConfigError, "not as the policy requires"):
            self.verify(answer=[])

    def test_a_valid_attestation_that_is_not_the_release_process_is_refused(self):
        uri = f"https://github.com/{REPO}"
        for change in (
            {"issuer": "https://issuer.example"},
            {"sourceRepositoryURI": "https://github.com/other/dev-platform"},
            {"sourceRepositoryRef": "refs/heads/main"},
            {"sourceRepositoryDigest": "0" * 40},
            {"buildSignerDigest": "0" * 40},
            {"buildSignerURI": f"{uri}/.github/workflows/qualify-release.yml@refs/tags/v{V}"},
            {"buildSignerURI": f"{uri}/.github/workflows/release.yml@refs/tags/v0.27.0"},
            {
                "buildSignerURI": f"https://github.com/fork/dev-platform/.github/workflows/release.yml@refs/tags/v{V}"
            },
            {"runnerEnvironment": "self-hosted"},
            {"predicate": "https://example.com/other"},
            {"subject": {NAME: "0" * 64}},
            {"subject": {NAME: None, "other.json": "0" * 64}},
        ):
            with self.subTest(change), self.assertRaisesRegex(ConfigError, "not as the policy requires"):
                self.verify(**copy.deepcopy(change))

    def test_the_statement_must_also_name_the_archive_of_the_publishing_release(self):
        for archive in (None, "0" * 64):
            with self.assertRaisesRegex(ConfigError, "does not name dev-platform-0.26.0.tar.gz"):
                self.verify(subject={f"dev-platform-{V}.tar.gz": archive})

    def test_nothing_in_the_document_is_read_before_its_attestation_is_verified(self):
        with self.assertRaisesRegex(ConfigError, "no attestation"):
            self.verify(data=b"not json", code=1)
        with self.assertRaisesRegex(ConfigError, "not a published assignment"):
            self.verify(data=b"not json")

    def test_a_document_cannot_bring_its_own_policy(self):
        doc = document() | {"trust": {"repository": "evil/repo"}}
        with self.assertRaisesRegex(ConfigError, "unknown or missing keys"):
            self.verify(doc)

    def test_a_document_of_another_release_or_inconsistent_in_itself_is_refused(self):
        def changed(f):
            d = json.loads(published.dump(document()))
            f(d)
            return d

        for why, f in {
            "not by 0.26.0": lambda d: d["publisher"]["platform"].update(version="0.27.0"),
            "commit of the release's tag": lambda d: d["publisher"]["platform"].update(
                source_revision="0" * 40
            ),
            "not the trusted repository": lambda d: d["publisher"].update(repository="evil/repo"),
            "not the publisher's identity": lambda d: d["releases"][V].update(sha256="0" * 64),
            "not the identity of its release": lambda d: d["default"].update(
                environment="sha256:" + "0" * 64
            ),
            "of a release in `releases`": lambda d: d["default"].update(release="0.99.0"),
            "not a repository": lambda d: d["repositories"].update({"GitHub.com/X/y": d["default"]}),
            "newer than the release": lambda d: d["releases"].update({"0.30.0": platform("0.30.0")}),
        }.items():
            with self.subTest(why), self.assertRaisesRegex(ConfigError, why):
                self.verify(changed(f))

    def test_an_oversized_document_is_refused(self):
        with self.assertRaisesRegex(ConfigError, "larger than"):
            self.verify(data=b" " * (published.MAX_BYTES + 1))


class CarriedPolicy(unittest.TestCase):
    def test_it_names_the_same_release_process_as_the_release_trust_policy(self):
        self.assertEqual(published.release_policy_problems((ROOT / "trust/policy.json").read_bytes()), [])
        self.assertEqual(published.trust()["repository"], REPO)

    def test_a_policy_that_lets_anyone_else_sign_is_refused(self):
        good = json.loads((ROOT / "trust/policy.json").read_text())
        other = {**good["signers"][0], "repo": "evil/repo"}
        for bad in (
            good | {"signers": [other]},
            good | {"signers": [*good["signers"], other]},
            good | {"signers": []},
            good | {"signers": [{**good["signers"][0], "ref_pattern": ".*"}]},
            good | {"oidc_issuer": "https://issuer.example"},
            good | {"require_github_hosted_runner": False},
            {},
            [],
        ):
            self.assertTrue(published.release_policy_problems(json.dumps(bad).encode()), bad)

    def test_an_assigned_release_with_another_trust_policy_is_not_installed(self):
        from tests.test_setup import PINS, platform_repo

        repo, rev, tool_pins = platform_repo(self, {})  # its trust/policy.json is `{}`
        pins = {**PINS, "source_revision": rev, "verifier_pins": tool_pins}
        args = (str(repo), projectsetup.run_process, dict(os.environ))
        projectsetup.pinned_tools(pins, tmpdir(self), tmpdir(self), *args)  # a pin the repository reviewed
        out = tmpdir(self)
        with self.assertRaises(projectsetup.Refused) as cm:
            projectsetup.pinned_tools(pins, tmpdir(self), out, *args, assigned=True)
        self.assertEqual(cm.exception.exit_code, 3)
        self.assertIn("not the one this CLI carries", str(cm.exception))
        self.assertFalse((out / "policy.json").exists())


class TheSource(unittest.TestCase):
    """environments/assignments.json of this repository."""

    def test_it_names_exact_releases_that_are_recorded_or_the_one_being_prepared(self):
        from dev_platform import __version__

        doc = json.loads((ROOT / "environments/assignments.json").read_text())
        profiles = json.loads((ROOT / "toolchains/manifest.json").read_text())["profiles"]
        for where, c in [("default", doc["default"]), *doc["repositories"].items()]:
            release, profile = published._choice(where, c)
            known = (ROOT / "releases" / release / "identity.json").is_file()
            self.assertTrue(
                known or environment._version(release) >= environment._version(__version__), where
            )
            if profile:
                self.assertIn(profile, profiles)

    def test_the_document_of_this_checkout(self):
        source = json.loads((ROOT / "environments/assignments.json").read_text())
        version = source["default"]["release"]
        doc = published.of_checkout(ROOT, version, "c" * 64, "a" * 64, REV)
        self.assertEqual(doc["publisher"]["repository"], REPO)
        self.assertEqual(set(doc["repositories"]), set(source["repositories"]))
        pol = hashlib.sha256((ROOT / "trust/policy.json").read_bytes()).hexdigest()
        self.assertEqual(doc["publisher"]["platform"]["verifier_pins"]["trust_policy"], pol)

    def test_a_range_latest_or_a_release_that_reads_no_assignment_is_refused(self):
        for release in ("latest", "0.26", ">=0.26.0", "0.26.0-rc.1", "0.25.0"):
            with self.subTest(release), self.assertRaises(ConfigError):
                document(source=SOURCE | {"default": {"release": release, "profile": None}})


class Fetch(Base):
    def gh(self, latest="v0.26.0"):
        data = published.dump(document())

        def run(argv, **kw):
            self.calls.append(argv)
            out = b""
            if "releases/latest" in " ".join(argv):
                out = latest.encode()
            elif argv[1] == "api":
                out = REV.encode() + b"\n"
            elif argv[1] == "release":
                (Path(argv[argv.index("--dir") + 1]) / NAME).write_bytes(data)
            else:
                return SimpleNamespace(returncode=0, stdout=json.dumps(attestation(data)), stderr="")
            return SimpleNamespace(returncode=0, stdout=out, stderr=b"")

        return run

    def test_the_newest_release_is_only_where_the_document_is_read(self):
        pub = published.fetch(run=self.gh())
        self.assertEqual(pub.version, V)
        self.assertTrue(all(REPO in " ".join(c) for c in self.calls))

    def test_a_document_older_than_this_cli_needs_its_release_by_name(self):
        with mock.patch.object(published, "__version__", "0.27.0"):
            with self.assertRaisesRegex(ConfigError, "older than this CLI"):
                published.fetch(run=self.gh())
            self.assertEqual(published.fetch(V, run=self.gh()).version, V)

    def test_a_release_without_published_assignments_is_refused(self):
        for v in ("0.25.0", "latest", "0.26.0-rc.1"):
            with self.subTest(v), self.assertRaises(ConfigError):
                published.fetch(v, run=self.gh())


class Sync(unittest.TestCase):
    def setUp(self):
        self.store = tmpdir(self) / "environments"

    def repo(self, name, toml=None):
        d = tmpdir(self).resolve()
        subprocess.run(["git", "init", "-q"], cwd=d, check=True)
        subprocess.run(["git", "remote", "add", "origin", f"https://github.com/o/{name}"], cwd=d, check=True)
        if toml:
            (d / "dev-platform.toml").write_text(toml)
        return d

    def pub(self, version=V, release=None):
        src = copy.deepcopy(SOURCE)
        for c in (src["default"], src["repositories"]["github.com/o/listed"]):
            c["release"] = release or version
        return published.Published(version, "9" * 64, document(version, src))

    def test_a_listed_repository_gets_its_environment_without_naming_a_release(self):
        d = self.repo("listed")
        rec = published.sync(d, self.store, self.pub())
        self.assertEqual((rec["source"], rec["changed"], rec["profile"]), ("repository", True, "py"))
        now = environment.current(self.store, "github.com/o/listed")
        self.assertEqual(now.identity, self.pub().doc["repositories"]["github.com/o/listed"]["environment"])
        self.assertEqual(now.published, {"release": V, "document_sha256": "9" * 64, "entry": "repository"})
        self.assertFalse(published.sync(d, self.store, self.pub())["changed"])
        self.assertEqual(sorted(os.listdir(d)), [".git"])

    def test_any_other_repository_gets_the_public_default_and_chooses_its_profile(self):
        d = self.repo("other")
        with self.assertRaisesRegex(ConfigError, "pass --profile"):
            published.sync(d, self.store, self.pub())
        rec = published.sync(d, self.store, self.pub(), profile="rs")
        self.assertEqual((rec["source"], rec["profile"]), ("default", "rs"))
        again = published.sync(d, self.store, self.pub())  # the choice stands: no --profile a second time
        self.assertEqual((again["changed"], again["profile"]), (False, "rs"))
        newer = published.sync(d, self.store, self.pub("0.27.0"), update=True)
        self.assertEqual((newer["changed"], newer["profile"]), (True, "rs"))
        own = self.repo("own", '[platform]\nprofile = "mine"\n')
        rec = published.sync(own, self.store, self.pub())
        self.assertEqual((rec["profile"], rec["assignment"]["profile"]), ("mine", None))
        self.assertEqual(rec["environment"], environment.describe(own, self.store)["identity"])

    def test_a_newer_published_assignment_changes_nothing_until_it_is_asked_for(self):
        d = self.repo("listed")
        published.sync(d, self.store, self.pub())
        rec = published.sync(d, self.store, self.pub("0.27.0"))
        self.assertFalse(rec["changed"])
        self.assertIn("would_assign", rec)
        self.assertEqual(environment.current(self.store, "github.com/o/listed").platform["version"], V)
        # a newer release that still assigns the earlier one is no change either
        self.assertNotIn("would_assign", published.sync(d, self.store, self.pub("0.27.0", V)))
        self.assertTrue(published.sync(d, self.store, self.pub("0.27.0"), update=True)["changed"])

    def test_an_older_published_assignment_is_not_used_again_unless_named(self):
        d = self.repo("listed")
        published.sync(d, self.store, self.pub("0.27.0"))
        with self.assertRaisesRegex(ConfigError, "is older and not used"):
            published.sync(d, self.store, self.pub(), update=True)
        rec = published.sync(d, self.store, self.pub(), update=True, named=True)
        self.assertEqual(rec["assignment"]["platform"]["version"], V)

    def test_a_repository_that_pins_its_release_is_not_assigned_another(self):
        d = self.repo("listed", '[platform]\nversion = "0.25.0"\n')
        with self.assertRaisesRegex(ConfigError, "one source"):
            published.sync(d, self.store, self.pub())


if __name__ == "__main__":
    unittest.main()
